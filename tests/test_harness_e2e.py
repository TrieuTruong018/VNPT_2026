"""End-to-end offline mock tests across all 93 val.json items, 3-model routing & --resume."""

from __future__ import annotations

import csv
import json
import time
from pathlib import Path

import httpx
import pytest

from eval.evaluate import evaluate
from predict import run_pipeline
from src.config import Settings
from src.registry import build_harness
from src.schemas import QuestionSample
from src.vnpt_client import MockVNPTTransport


@pytest.mark.asyncio
async def test_low_logprob_triggers_single_pro_escalation_and_passes_reasoning_kwargs():
    settings = Settings(
        use_mock_llm=True,
        min_answer_logprob_margin=0.65,
        max_escalations_per_sample=1,
        pro_reasoning_effort="medium",
        pro_max_tokens=8192,
    )
    mock = MockVNPTTransport(low_conf_qids={"[LOW_CONF]"}, default_answer="B")
    controller, http_client = build_harness(settings=settings, mock_transport=mock)
    try:
        sample = QuestionSample(
            qid="esc_1",
            question="Câu hỏi dễ [LOW_CONF]?",
            choices=["Đáp án 1", "Đáp án 2", "Đáp án 3", "Đáp án 4"],
        )
        trace = await controller.solve(sample)
        assert trace.primary_model == "swift"
        assert trace.escalated is True
        assert trace.model_calls == ["swift", "pro"]
        assert trace.final_answer == "B"

        # Verify v-swift enabled thinking (Wave 2 accuracy-first) & v-pro sent reasoning_effort + 8192 max_tokens
        swift_req, pro_req = mock.requests[0], mock.requests[1]
        assert swift_req["model"] == "vnptai-hackathon-2026/v-swift"
        assert swift_req["max_tokens"] == 8192
        assert swift_req["extra_body"]["chat_template_kwargs"] == {"enable_thinking": True}
        assert pro_req["model"] == "vnptai-hackathon-2026/v-pro"
        assert pro_req["max_tokens"] == 8192
        assert pro_req["extra_body"]["reasoning_effort"] == "medium"
    finally:
        await http_client.aclose()


@pytest.mark.asyncio
async def test_full_val_93_mock_e2e_and_resume(tmp_path: Path):
    val_path = Path("data/val.json")
    trace_path = tmp_path / "trace.jsonl"

    # First partial run (10 items), then resume to 93 items
    partial = await run_pipeline(
        input_path=val_path,
        output_dir=tmp_path,
        trace_out=trace_path,
        use_mock=True,
        limit=10,
    )
    assert partial["samples"] == 10

    stats = await run_pipeline(
        input_path=val_path,
        output_dir=tmp_path,
        trace_out=trace_path,
        use_mock=True,
        resume=True,
    )
    assert stats["samples"] == 93
    assert stats["reused_from_resume"] == 10

    val_map = {
        row["qid"]: QuestionSample(**row)
        for row in json.loads(val_path.read_text(encoding="utf-8"))
    }
    with (tmp_path / "submission.csv").open("r", encoding="utf-8") as f:
        sub_rows = list(csv.reader(f))
    assert sub_rows[0] == ["qid", "answer"]
    assert len(sub_rows) == 94

    with (tmp_path / "submission_time.csv").open("r", encoding="utf-8") as f:
        time_rows = list(csv.reader(f))
    assert time_rows[0] == ["qid", "answer", "time"]
    assert len(time_rows) == 94

    for (qid, ans), (t_qid, t_ans, t_sec) in zip(sub_rows[1:], time_rows[1:]):
        assert qid == t_qid
        assert ans == t_ans
        assert ans in val_map[qid].valid_labels()
        assert float(t_sec) >= 0.0

    summary = evaluate(val_path, trace_path)
    assert summary["total"] == 93
    assert summary["flash_calls"] > 0
    assert summary["swift_calls"] > 0
    assert summary["pro_calls"] > 0


class _AlwaysLoopToolTransport(httpx.AsyncBaseTransport):
    """Returns a tool call to eval_math on every turn until tool_choice == 'none'."""

    def __init__(self, final_answer: str = "C") -> None:
        self.final_answer = final_answer
        self.requests: list[dict] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        self.requests.append(body)
        tool_choice = body.get("tool_choice")
        if tool_choice == "none":
            msg = {
                "role": "assistant",
                "content": json.dumps(
                    {"reasoning_brief": "finalized", "answer": self.final_answer},
                    ensure_ascii=False,
                ),
            }
            finish_reason = "stop"
        else:
            call_id = f"call_loop_{len(self.requests)}"
            msg = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": "eval_math",
                            "arguments": json.dumps({"expression": "2 + 2"}),
                        },
                    }
                ],
            }
            finish_reason = "tool_calls"

        payload = {
            "id": f"chatcmpl-loop-{len(self.requests)}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": body.get("model", "vnptai-hackathon-2026/v-pro"),
            "choices": [
                {
                    "index": 0,
                    "message": msg,
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {"prompt_tokens": 16, "completion_tokens": 8, "total_tokens": 24},
        }
        return httpx.Response(
            status_code=200,
            headers={"Content-Type": "application/json"},
            content=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            request=request,
        )


@pytest.mark.asyncio
async def test_max_turns_triggers_tool_choice_none_finalizer():
    settings = Settings(
        use_mock_llm=True,
        enable_stem_tool=True,
        pro_tool_max_turns=2,
        retry_min_wait_sec=0.01,
        retry_max_wait_sec=0.05,
    )
    mock = _AlwaysLoopToolTransport(final_answer="C")
    controller, http_client = build_harness(settings=settings, mock_transport=mock)
    try:
        sample = QuestionSample(
            qid="stem_loop_1",
            question="Tính phương trình $x^2 + 2x - 3 = 0$",
            choices=["1", "2", "3", "4"],
        )
        trace = await controller.solve(sample)
        assert trace.task_type == "stem_quant"
        assert trace.stem_tool_used is True
        assert trace.final_answer == "C"
        assert trace.fallback_used is False
        assert mock.requests[-1].get("tool_choice") == "none"
    finally:
        await http_client.aclose()

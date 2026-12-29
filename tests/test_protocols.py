"""Core protocol, adapter, compactor, LLM client, pacer, ATIF & agent loop tests (Lead)."""

from __future__ import annotations

import asyncio
import json
import pathlib
import time
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest

from track2_harness.agent import HarborEnvAdapter, VNPTAgent, select_turn_tier
from track2_harness.compactor import (
    ContextCompactor,
    estimate_messages_tokens,
    mask_old_observations,
    prune_old_images,
)
from track2_harness.llm_client import (
    VNPTLLMClient,
    VNPTModelRegistry,
    VProPacer,
    build_chat_kwargs,
    get_shared_vpro_pacer,
    is_retryable_api_error,
    parse_vnpt_models,
    reset_shared_vpro_pacers,
)
from track2_harness.protocols import (
    BootstrapInfo,
    ExecResult,
    ImagePayload,
    ToolResult,
    norm_to_screen_px,
    truncate_head_tail,
)
from track2_harness.trajectory import TrajectoryWriter, sanitize_for_trajectory


# =============================================================================
# Test helpers (0 Docker, 0 API tokens)
# =============================================================================


def _make_resp(
    *,
    content: str | None = "",
    tool_calls: list[tuple[str, str, str | dict[str, Any]]] | None = None,
    finish_reason: str = "tool_calls",
    prompt_tokens: int = 100,
    completion_tokens: int = 20,
    cached_tokens: int = 0,
    reasoning_content: str | None = None,
) -> Any:
    tc_objs = []
    for cid, fname, args in tool_calls or []:
        raw_args = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
        tc_objs.append(
            SimpleNamespace(
                id=cid,
                function=SimpleNamespace(name=fname, arguments=raw_args),
            )
        )
    msg = SimpleNamespace(
        content=content,
        tool_calls=tc_objs if tool_calls is not None else [],
        reasoning_content=reasoning_content,
    )
    usage = SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        prompt_tokens_details=SimpleNamespace(cached_tokens=cached_tokens),
    )
    choice = SimpleNamespace(message=msg, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice], usage=usage)


class FakeLLMClient:
    """Scripted fake matching `VNPTLLMClient.chat_completion` signature."""

    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.registry = VNPTModelRegistry(
            flash="vnptai-hackathon-2026/v-flash",
            swift="vnptai-hackathon-2026/v-swift",
            pro="vnptai-hackathon-2026/v-pro",
        )

    async def chat_completion(self, tier: str, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        snapshot = json.loads(json.dumps(messages, ensure_ascii=False))
        self.calls.append({"tier": tier, "messages": snapshot, **kwargs})
        if not self.responses:
            raise AssertionError("FakeLLMClient ran out of scripted responses")
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class FakeBootstrapper:
    def __init__(self, gui_mode: str = "none") -> None:
        self.gui_mode = gui_mode

    async def inspect(self, env: Any) -> BootstrapInfo:
        return BootstrapInfo(
            cwd="/app",
            files_tree="/app/files\n/app/files/doc.pdf",
            has_session_cookie=False,
            has_gui_token=(self.gui_mode == "http"),
            has_x11_display=(self.gui_mode == "x11"),
            gui_mode=self.gui_mode,  # type: ignore[arg-type]
            reachable_services=(),
            installed_tools={"curl": True},
            raw_summary=f"cwd=/app | gui_mode={self.gui_mode}",
        )


class FakeSkillStore:
    def list_skills(self) -> list[str]:
        return ["web_cookie_erp"]

    def load_skill(self, name: str) -> ToolResult:
        return ToolResult(output=f"Loaded skill: {name}", metadata={"skill": name})


class FakeShellTool:
    def __init__(self, results: list[ToolResult] | None = None) -> None:
        self.results = list(results or [])
        self.commands: list[tuple[str, int]] = []

    async def run(self, env: Any, command: str, timeout_sec: int = 60) -> ToolResult:
        self.commands.append((command, timeout_sec))
        if self.results:
            return self.results.pop(0)
        return ToolResult(output=f"[exit_code=0]\nran: {command}")


class FakeVerifier:
    def __init__(self, results: list[ToolResult] | None = None) -> None:
        self.results = list(results or [])
        self.summaries: list[str] = []

    async def verify_outputs(self, env: Any, summary: str, read_only_dirs: tuple[str, ...] = ()) -> ToolResult:
        self.summaries.append(summary)
        if self.results:
            return self.results.pop(0)
        return ToolResult(output="[finish_verify ok=True]\nVERIFY_OK", is_error=False)


class FakeContext:
    def __init__(self) -> None:
        self.n_input_tokens = 0
        self.n_output_tokens = 0
        self.n_cache_tokens = 0
        self.metadata: dict[str, Any] = {}


# =============================================================================
# Pure helper tests (existing)
# =============================================================================


def test_norm_to_screen_px_full_and_crop():
    # Axis 4 verified example: btn_duyet center ~(840, 644) on 1280x800 -> norm (656, 805)
    assert norm_to_screen_px(656, 805, 1280, 800) == (840, 644)
    # Full 1280x720 HTTP Desktop
    assert norm_to_screen_px(500, 500, 1280, 720) == (640, 360)
    # Zoom crop box mapping back to screen px
    px, py = norm_to_screen_px(815, 297, 1280, 800, crop_box=(960, 40, 1280, 240))
    assert 1200 <= px <= 1242 and 82 <= py <= 122
    # Out-of-bounds clamping
    assert norm_to_screen_px(-50, 1500, 1280, 720) == (0, 719)


def test_truncate_head_tail():
    short = "hello"
    assert truncate_head_tail(short, 100) == short
    long_text = "HEAD_" + ("x" * 2000) + "_TAIL"
    out = truncate_head_tail(long_text, 400)
    assert len(out) <= 400
    assert out.startswith("HEAD_")
    assert out.endswith("_TAIL")
    assert "truncated" in out


# =============================================================================
# HarborEnvAdapter tests
# =============================================================================


def test_harbor_env_adapter_maps_return_code_none_and_timeout(tmp_path: pathlib.Path):
    class RawHarborEnv:
        def __init__(self) -> None:
            self.uploaded: list[tuple[str, str]] = []
            self.downloaded: list[tuple[str, str]] = []

        async def exec(self, command: str, timeout_sec: int | None = None) -> Any:
            if command == "slow":
                await asyncio.sleep(10)
            return SimpleNamespace(stdout=None, stderr=None, return_code=7)

        async def upload_file(self, source_path: str, target_path: str) -> None:
            self.uploaded.append((source_path, target_path))

        async def download_file(self, source_path: str, target_path: str) -> None:
            self.downloaded.append((source_path, target_path))

    async def _run() -> None:
        raw = RawHarborEnv()
        adapter = HarborEnvAdapter(raw)

        res = await adapter.exec("ls", timeout_sec=5)
        assert isinstance(res, ExecResult)
        assert res.exit_code == 7
        assert res.stdout == ""
        assert res.stderr == ""
        assert not res.timed_out

        # Timeout guard returns exit_code=124, timed_out=True
        res_to = await adapter.exec("slow", timeout_sec=-4)  # wait_for timeout=1.0s
        assert res_to.exit_code == 124
        assert res_to.timed_out is True

        await adapter.upload_file(tmp_path / "a.txt", "/app/a.txt")
        await adapter.download_file("/app/a.txt", tmp_path / "b.txt")
        assert raw.uploaded == [(str(tmp_path / "a.txt"), "/app/a.txt")]
        assert raw.downloaded == [("/app/a.txt", str(tmp_path / "b.txt"))]

    asyncio.run(_run())


# =============================================================================
# LLM client, kwargs, retry filter, pacer & model registry tests
# =============================================================================


def test_build_chat_kwargs_all_tiers_and_validation():
    k_pro = build_chat_kwargs(
        "pro",
        "vnptai-hackathon-2026/v-pro",
        [{"role": "user", "content": "hi"}],
        reasoning_effort="medium",
    )
    assert k_pro["reasoning_effort"] == "medium"
    assert k_pro["max_tokens"] >= 8192
    assert "temperature" not in k_pro

    k_pro_plain = build_chat_kwargs("pro", "vnptai-hackathon-2026/v-pro", [])
    assert k_pro_plain["max_tokens"] == 4096
    assert k_pro_plain["temperature"] == 0.0
    assert "reasoning_effort" not in k_pro_plain

    with pytest.raises(ValueError):
        build_chat_kwargs("pro", "vnptai-hackathon-2026/v-pro", [], reasoning_effort="high")

    with pytest.raises(ValueError):
        build_chat_kwargs("ultra", "x", [])  # type: ignore[arg-type]

    k_swift = build_chat_kwargs("swift", "vnptai-hackathon-2026/v-swift", [], enable_thinking=False)
    assert k_swift["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}
    assert k_swift["max_tokens"] == 4096
    assert k_swift["temperature"] == 0.0

    k_flash_think = build_chat_kwargs("flash", "vnptai-hackathon-2026/v-flash", [], enable_thinking=True)
    assert k_flash_think["extra_body"] == {"chat_template_kwargs": {"enable_thinking": True}}
    assert k_flash_think["max_tokens"] >= 8192
    assert "temperature" not in k_flash_think


def test_is_retryable_api_error_including_service_unavailable_and_500_filter():
    req = httpx.Request("POST", "https://api.genai.vnpt.vn/llm/v1/chat/completions")

    class ServiceUnavailableError(Exception):
        pass

    assert is_retryable_api_error(openai.APITimeoutError(request=req))
    assert is_retryable_api_error(openai.APIConnectionError(request=req))
    assert is_retryable_api_error(
        openai.RateLimitError("429", response=httpx.Response(429, request=req), body=None)
    )
    assert is_retryable_api_error(ServiceUnavailableError("503"))
    for code in (502, 503, 504):
        err = openai.APIStatusError(f"{code}", response=httpx.Response(code, request=req), body=None)
        assert is_retryable_api_error(err)

    resp_500 = httpx.Response(500, request=req)
    assert is_retryable_api_error(
        openai.InternalServerError("transient backend blip", response=resp_500, body=None)
    )
    # Bare word "invalid" alone should NOT disable retries
    assert is_retryable_api_error(
        openai.InternalServerError("upstream returned invalid json chunk", response=resp_500, body=None)
    )
    # Parameter-specific tokens disable retries
    for msg in (
        "invalid_request_error: bad param",
        "unsupported parameter foo",
        "invalid reasoning_effort value",
        "unrecognized request argument bar",
        "invalid schema for tool",
        "invalid max_tokens: exceeds limit",
        "invalid model specified",
        "invalid parameter temperature",
        "unknown parameter top_k",
        "validation error on body",
        "maximum context length exceeded",
        "context_length_exceeded",
        "bad request payload",
    ):
        assert not is_retryable_api_error(
            openai.InternalServerError(msg, response=resp_500, body=None)
        )

    assert not is_retryable_api_error(
        openai.BadRequestError("400", response=httpx.Response(400, request=req), body=None)
    )
    assert not is_retryable_api_error(ValueError("bad"))


def test_vpro_pacer_no_first_sleep_and_shared_per_loop():
    reset_shared_vpro_pacers()

    async def _run() -> None:
        p1 = get_shared_vpro_pacer(max_concurrent=1, min_interval_sec=0.05)
        p2 = get_shared_vpro_pacer(max_concurrent=1, min_interval_sec=0.05)
        assert p1 is p2

        pacer = VProPacer(max_concurrent=1, min_interval_sec=0.15)
        assert pacer._last_call_ts is None
        t0 = time.monotonic()
        await pacer.run(lambda: asyncio.sleep(0))
        first_elapsed = time.monotonic() - t0
        assert first_elapsed < 0.08  # call #1 never sleeps

        await pacer.run(lambda: asyncio.sleep(0))
        second_elapsed = time.monotonic() - t0
        assert second_elapsed >= 0.12  # call #2 honors spacing

    asyncio.run(_run())
    reset_shared_vpro_pacers()


def test_vnpt_llm_client_disables_sdk_retries_and_retries_outside_pacer(monkeypatch: pytest.MonkeyPatch):
    captured_init: dict[str, Any] = {}

    class StubAsyncOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            captured_init.update(kwargs)
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        async def _create(self, **kwargs: Any) -> Any:
            return _make_resp(content="ok")

    monkeypatch.setattr(openai, "AsyncOpenAI", StubAsyncOpenAI)
    reg = VNPTModelRegistry(flash="v-flash", swift="v-swift", pro="v-pro")
    VNPTLLMClient(api_key="sk-test", base_url="https://example.test/v1", registry=reg)
    assert captured_init["max_retries"] == 0

    # Verify retries happen OUTSIDE pacer.run()
    events: list[str] = []

    class TrackingPacer:
        def __init__(self) -> None:
            self.in_pacer = False

        async def run(self, fn: Any) -> Any:
            self.in_pacer = True
            events.append("pacer_enter")
            try:
                return await fn()
            finally:
                events.append("pacer_exit")
                self.in_pacer = False

    req = httpx.Request("POST", "https://example.test/v1/chat/completions")
    attempts = {"n": 0}

    async def flaky_create(**kwargs: Any) -> Any:
        attempts["n"] += 1
        events.append(f"create_{attempts['n']}")
        if attempts["n"] == 1:
            raise openai.RateLimitError("429", response=httpx.Response(429, request=req), body=None)
        return _make_resp(content="recovered")

    fake_openai = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=flaky_create)))
    pacer = TrackingPacer()
    client = VNPTLLMClient(
        api_key="sk-test",
        base_url="https://example.test/v1",
        registry=reg,
        pacer=pacer,  # type: ignore[arg-type]
        max_attempts=2,
        rate_limit_waits=(0.01, 0.02),
        client=fake_openai,
    )

    resp = asyncio.run(client.chat_completion("pro", [{"role": "user", "content": "hi"}]))
    assert resp.choices[0].message.content == "recovered"
    assert events == ["pacer_enter", "create_1", "pacer_exit", "pacer_enter", "create_2", "pacer_exit"]


def test_parse_vnpt_models():
    reg = parse_vnpt_models(
        "vnptai-hackathon-2026/v-flash, vnptai-hackathon-2026/v-swift, vnptai-hackathon-2026/v-pro"
    )
    assert reg.for_tier("flash") == "vnptai-hackathon-2026/v-flash"
    assert reg.for_tier("swift") == "vnptai-hackathon-2026/v-swift"
    assert reg.for_tier("pro") == "vnptai-hackathon-2026/v-pro"

    fallback_reg = parse_vnpt_models("custom/v-pro", default_model="custom/default")
    assert fallback_reg.pro == "custom/v-pro"
    assert fallback_reg.swift == "custom/v-pro"
    assert fallback_reg.flash == "custom/v-pro"

    prefixed_reg = parse_vnpt_models("", default_model="openai/vnptai-hackathon-2026/v-swift")
    assert prefixed_reg.flash == prefixed_reg.swift == prefixed_reg.pro == "vnptai-hackathon-2026/v-swift"

    prefixed_csv = parse_vnpt_models(
        "openai/vnptai-hackathon-2026/v-flash, openai/vnptai-hackathon-2026/v-pro",
        default_model="openai/should-not-win",
    )
    assert prefixed_csv.flash == "vnptai-hackathon-2026/v-flash"
    assert prefixed_csv.pro == "vnptai-hackathon-2026/v-pro"
    assert prefixed_csv.swift == "vnptai-hackathon-2026/v-flash"

    single_reg = parse_vnpt_models("only-one-model")
    assert single_reg.flash == single_reg.swift == single_reg.pro == "only-one-model"

    with pytest.raises(ValueError):
        parse_vnpt_models("", None)


# =============================================================================
# Compactor tests
# =============================================================================


def test_compactor_handles_str_and_list_tool_content_and_zero_images():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA1"}}]},
        {"role": "tool", "content": "VERY_LONG_STR " * 100},
        {"role": "tool", "content": [{"type": "text", "text": "LIST_LONG " * 100}]},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA2"}}]},
        {"role": "tool", "content": "recent-1"},
        {"role": "tool", "content": "recent-2"},
    ]
    masked = mask_old_observations(msgs, keep_recent=2, max_old_chars=200)
    assert "omitted earlier tool output" in masked[2]["content"]
    assert "omitted earlier tool output" in masked[3]["content"]
    assert masked[5]["content"] == "recent-1"
    assert masked[6]["content"] == "recent-2"
    # Input not mutated
    assert "VERY_LONG_STR" in msgs[2]["content"]

    pruned_zero = prune_old_images(msgs, keep_recent_images=0)
    assert len(pruned_zero[1]["content"]) == 1
    assert pruned_zero[1]["content"][0]["type"] == "text"
    assert len(pruned_zero[4]["content"]) == 1
    assert pruned_zero[4]["content"][0]["type"] == "text"

    pruned_neg = prune_old_images(msgs, keep_recent_images=-5)
    flat_imgs = [
        p for m in pruned_neg if isinstance(m.get("content"), list) for p in m["content"] if p.get("type") == "image_url"
    ]
    assert flat_imgs == []


def test_compactor_token_estimation_ignores_base64_and_llm_summary_preserves_tool_pairs():
    huge_b64 = "data:image/png;base64," + ("X" * 500_000)
    img_msg = {
        "role": "user",
        "content": [{"type": "image_url", "image_url": {"url": huge_b64}}],
    }
    est = estimate_messages_tokens([img_msg])
    assert 1_400 <= est <= 1_700  # fixed 1,500 per image, never raw base64 len!

    # Delta estimate from last_prompt_tokens
    msgs_delta = [img_msg, {"role": "user", "content": "abcd" * 25}]  # 100 chars -> ~41 tokens
    assert estimate_messages_tokens(msgs_delta, last_prompt_tokens=2000, last_msg_count=1) > 2000
    assert estimate_messages_tokens(msgs_delta, last_prompt_tokens=2000, last_msg_count=1) < 2100

    # Full progressive compaction + LLM summarization preserving tool_calls/tool pairing
    conv: list[dict[str, Any]] = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "initial task"},
    ]
    for i in range(6):
        conv.append(
            {
                "role": "assistant",
                "content": f"step {i}",
                "tool_calls": [
                    {
                        "id": f"call_{i}",
                        "type": "function",
                        "function": {"name": "run_shell", "arguments": f'{{"command": "echo {i}"}}'},
                    }
                ],
            }
        )
        conv.append(
            {
                "role": "tool",
                "tool_call_id": f"call_{i}",
                "content": (("output_" * 80) if i < 5 else ("recent_big_" * 4_000)) + str(i),
            }
        )
        if i == 1:
            conv.append(
                {
                    "role": "user",
                    "content": [{"type": "image_url", "image_url": {"url": huge_b64}}],
                }
            )

    comp = ContextCompactor(
        keep_recent_tools=4,
        max_old_chars=1_500,
        keep_recent_images=3,
        summarize_threshold_tokens=500,
    )

    async def _run() -> None:
        called = {"text": ""}

        async def ok_summarizer(txt: str) -> str:
            called["text"] = txt
            return "Condensed facts: verified steps 0..3."

        out = await comp.compact_with_llm(conv, summarizer=ok_summarizer)
        assert called["text"] != ""
        assert "[WORKING SCRATCHPAD]" in out[1]["content"]
        assert "Condensed facts: verified steps 0..3." in out[1]["content"]
        # No consecutive user messages
        for a, b in zip(out, out[1:]):
            assert not (a["role"] == "user" and b["role"] == "user")
        # Every tool message has a preceding assistant tool_call with matching ID
        for idx, m in enumerate(out):
            if m["role"] == "tool":
                prev = out[idx - 1]
                assert prev["role"] in ("assistant", "tool")
        # Summarizer failure falls back safely
        async def bad_summarizer(_txt: str) -> str:
            raise RuntimeError("flash down")

        fallback = await comp.compact_with_llm(conv, summarizer=bad_summarizer)
        assert len(fallback) == len(conv)

    asyncio.run(_run())


# =============================================================================
# TrajectoryWriter ATIF v1.8 tests
# =============================================================================


def test_trajectory_writer_atif_v18_sanitization_and_atomic_flush(tmp_path: pathlib.Path):
    fake_img = "data:image/png;base64," + ("A" * 500)
    raw_b64 = "B" * 2500
    secret = "sk-1234567890abcdef123456"

    cleaned_tuple = sanitize_for_trajectory(({"base64_data": "C" * 80}, fake_img, secret, raw_b64))
    assert isinstance(cleaned_tuple, tuple)
    assert "raw base64 omitted" in cleaned_tuple[0]["base64_data"]
    assert "image omitted sha256=" in cleaned_tuple[1]
    assert cleaned_tuple[2] == "[REDACTED_SECRET]"
    assert "raw base64 omitted" in cleaned_tuple[3]

    tw = TrajectoryWriter(
        tmp_path,
        model_name="vnptai-hackathon-2026/v-swift",
        session_id="sess-test-123",
    )
    tw.record_step("system", "sys prompt")
    tw.record_step("user", f"do work {secret}")
    tw.record_step(
        "agent",
        "running command",
        model_name="vnptai-hackathon-2026/v-pro",
        reasoning_effort="medium",
        reasoning_content="thinking...",
        tool_calls=[
            {
                "tool_call_id": "call_1",
                "function_name": "run_shell",
                "arguments": '{"command": "echo hi"}',
            }
        ],
        observation_results=[{"source_call_id": "call_1", "content": f"ok {fake_img}"}],
        metrics={"prompt_tokens": 120, "completion_tokens": 30, "cached_tokens": 10},
    )
    tw.set_final_metrics(total_prompt_tokens=120, total_completion_tokens=30, total_cached_tokens=10)
    tw.flush()

    traj_path = tmp_path / "trajectory.json"
    assert traj_path.is_file()
    assert not traj_path.with_suffix(".json.tmp").exists()

    raw = traj_path.read_text(encoding="utf-8")
    assert "A" * 120 not in raw
    assert secret not in raw
    assert "[REDACTED_SECRET]" in raw

    data = json.loads(raw)
    assert data["schema_version"] == "ATIF-v1.8"
    assert data["session_id"] == "sess-test-123"
    assert isinstance(data["steps"][2]["tool_calls"][0]["arguments"], dict)

    # Validate strictly against Harbor ATIF v1.8 schema when harbor is installed
    try:
        from harbor.models.trajectories import Trajectory
        from harbor.utils.trajectory_validator import TrajectoryValidator
    except ImportError:
        return

    parsed = Trajectory.model_validate(data)
    assert parsed.schema_version == "ATIF-v1.8"
    validator = TrajectoryValidator()
    assert validator.validate(traj_path, validate_images=False), validator.get_errors()


def test_agent_metadata():
    assert VNPTAgent.name() == "vnpt-track2-harness"
    try:
        import harbor  # noqa: F401
    except ImportError:
        return
    assert VNPTAgent.MODEL_CONNECTION is not None


# =============================================================================
# VNPTAgent loop tests
# =============================================================================


def test_agent_loop_turn0_dynamic_tools_and_selective_routing(tmp_path: pathlib.Path, mock_env: Any):
    # Pure helper assertions
    assert select_turn_tier(
        step=1, consecutive_errors=0, repeated_call_streak=0,
        last_finish_rejected=False, gui_stuck_or_loop=False, last_turn_had_gui_screenshot=False,
    ) == ("pro", "medium")
    assert select_turn_tier(
        step=3, consecutive_errors=0, repeated_call_streak=0,
        last_finish_rejected=False, gui_stuck_or_loop=False, last_turn_had_gui_screenshot=False,
    ) == ("swift", None)
    assert select_turn_tier(
        step=3, consecutive_errors=0, repeated_call_streak=0,
        last_finish_rejected=False, gui_stuck_or_loop=False, last_turn_had_gui_screenshot=True,
    ) == ("pro", None)
    assert select_turn_tier(
        step=3, consecutive_errors=2, repeated_call_streak=0,
        last_finish_rejected=False, gui_stuck_or_loop=False, last_turn_had_gui_screenshot=False,
    ) == ("pro", "medium")
    assert select_turn_tier(
        step=3, consecutive_errors=0, repeated_call_streak=2,
        last_finish_rejected=False, gui_stuck_or_loop=False, last_turn_had_gui_screenshot=False,
    ) == ("pro", "medium")

    async def _run_case(gui_mode: str, expected_tools: int) -> None:
        llm = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "finish_task", {"summary": "done"})]),
            ]
        )
        agent = VNPTAgent(
            logs_dir=tmp_path / gui_mode,
            llm_client=llm,
            bootstrapper=FakeBootstrapper(gui_mode=gui_mode),
            shell_tool=FakeShellTool(),
            skill_store=FakeSkillStore(),
            verifier=FakeVerifier(),
        )
        ctx = FakeContext()
        await agent.run("Do task", mock_env, ctx)
        assert len(llm.calls[0]["tools"]) == expected_tools
        assert llm.calls[0]["tier"] == "pro"
        assert llm.calls[0]["reasoning_effort"] == "medium"
        assert llm.calls[1]["tier"] == "swift"
        assert llm.calls[1]["reasoning_effort"] is None
        assert ctx.metadata["finished"] is True
        assert ctx.n_input_tokens == 200

    asyncio.run(_run_case("none", 4))
    asyncio.run(_run_case("http", 5))
    asyncio.run(_run_case("x11", 5))

    # Post-GUI-screenshot routes to pro/None; stuck/loop routes to pro/medium
    class FakeGuiTool:
        def __init__(self, mode: str) -> None:
            self.mode = mode
            self.n = 0

        async def act(self, env: Any, **kwargs: Any) -> ToolResult:
            self.n += 1
            img = ImagePayload(media_type="image/png", base64_data="D" * 100, width=10, height=10)
            if self.n == 1:
                return ToolResult(output="shot", images=(img,), metadata={"screen_changed": True})
            return ToolResult(output="stuck", images=(img,), metadata={"loop_detected": True})

    async def _run_gui_routing() -> None:
        llm = FakeLLMClient(
            [
                _make_resp(tool_calls=[("g1", "gui_action", {"action": "screenshot"})]),
                _make_resp(tool_calls=[("g2", "gui_action", {"action": "click", "x_norm": 500, "y_norm": 500})]),
                _make_resp(tool_calls=[("g3", "finish_task", {"summary": "done"})]),
            ]
        )
        agent = VNPTAgent(
            logs_dir=tmp_path / "gui_route",
            llm_client=llm,
            bootstrapper=FakeBootstrapper(gui_mode="http"),
            shell_tool=FakeShellTool(),
            skill_store=FakeSkillStore(),
            verifier=FakeVerifier(),
            gui_tool_factory=FakeGuiTool,
        )
        await agent.run("GUI task", mock_env, FakeContext())
        assert (llm.calls[0]["tier"], llm.calls[0]["reasoning_effort"]) == ("pro", "medium")
        assert (llm.calls[1]["tier"], llm.calls[1]["reasoning_effort"]) == ("pro", None)
        assert (llm.calls[2]["tier"], llm.calls[2]["reasoning_effort"]) == ("pro", "medium")

    asyncio.run(_run_gui_routing())


def test_agent_loop_multimodal_ordering_and_pr2_vision_args(tmp_path: pathlib.Path, mock_env: Any):
    seen_vision_kwargs: dict[str, Any] = {}

    class PR2VisionTool:
        async def inspect_image(
            self,
            env: Any,
            path: str,
            page: int = 1,
            crop_box: tuple[int, int, int, int] | None = None,
            rotate_deg: int = 0,
            enhance: bool = False,
        ) -> ToolResult:
            seen_vision_kwargs.update(
                {"path": path, "page": page, "crop_box": crop_box, "rotate_deg": rotate_deg, "enhance": enhance}
            )
            img = ImagePayload(
                media_type="image/png",
                base64_data="Z" * 160,
                width=100,
                height=100,
                source_ref=path,
            )
            return ToolResult(output="image loaded", images=(img,))

    async def _run() -> None:
        llm = FakeLLMClient(
            [
                _make_resp(
                    tool_calls=[
                        (
                            "v1",
                            "inspect_image",
                            {
                                "path": "/app/files/hd.png",
                                "page": 2,
                                "crop_box": [10, 20, 300, 400],
                                "rotate_deg": 90,
                                "enhance": True,
                            },
                        ),
                        ("s1", "run_shell", {"command": "echo after"}),
                    ]
                ),
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
            ]
        )
        agent = VNPTAgent(
            logs_dir=tmp_path / "mm",
            llm_client=llm,
            bootstrapper=FakeBootstrapper(gui_mode="none"),
            shell_tool=FakeShellTool(),
            vision_tool=PR2VisionTool(),
            skill_store=FakeSkillStore(),
            verifier=FakeVerifier(),
        )
        await agent.run("Inspect invoice", mock_env, FakeContext())

        # PR #2 vision args forwarded
        assert seen_vision_kwargs == {
            "path": "/app/files/hd.png",
            "page": 2,
            "crop_box": (10, 20, 300, 400),
            "rotate_deg": 90,
            "enhance": True,
        }

        # Turn 2 messages MUST be: sys, user, assistant(tool_calls), tool(v1), tool(s1), user(image)
        t2_msgs = llm.calls[1]["messages"]
        roles = [m["role"] for m in t2_msgs]
        assert roles == ["system", "user", "assistant", "tool", "tool", "user"]
        assert isinstance(t2_msgs[-1]["content"], list)
        assert any(p.get("type") == "image_url" for p in t2_msgs[-1]["content"])

    asyncio.run(_run())


def test_agent_loop_handles_length_truncation_empty_nudges_and_bad_args(
    tmp_path: pathlib.Path,
    mock_env: Any,
):
    async def _run() -> None:
        llm = FakeLLMClient(
            [
                _make_resp(content="cut off...", tool_calls=[], finish_reason="length"),
                _make_resp(content="thinking no tools", tool_calls=[], finish_reason="stop"),
                _make_resp(content="still no tools", tool_calls=[], finish_reason="stop"),
                _make_resp(
                    tool_calls=[("bad1", "run_shell", "{not valid json")],
                    finish_reason="tool_calls",
                ),
                _make_resp(tool_calls=[("ok1", "finish_task", {"summary": "done"})]),
            ]
        )
        agent = VNPTAgent(
            logs_dir=tmp_path / "edge",
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            skill_store=FakeSkillStore(),
            verifier=FakeVerifier(),
        )
        ctx = FakeContext()
        await agent.run("Edge cases", mock_env, ctx)
        # Empty nudge 1 -> auto; empty nudge 2 -> next call gets tool_choice="required" & pro/medium
        assert llm.calls[2]["tool_choice"] == "auto"
        assert llm.calls[3]["tool_choice"] == "required"
        assert llm.calls[3]["tier"] == "pro"
        assert llm.calls[3]["reasoning_effort"] == "medium"
        assert ctx.metadata["finished"] is True

        # Also test stopping after 3 consecutive empty tool calls
        llm2 = FakeLLMClient(
            [
                _make_resp(content="n1", tool_calls=[], finish_reason="stop"),
                _make_resp(content="n2", tool_calls=[], finish_reason="stop"),
                _make_resp(content="n3", tool_calls=[], finish_reason="stop"),
            ]
        )
        agent2 = VNPTAgent(
            logs_dir=tmp_path / "empty_stop",
            llm_client=llm2,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            skill_store=FakeSkillStore(),
            verifier=FakeVerifier(),
        )
        ctx2 = FakeContext()
        await agent2.run("Always empty", mock_env, ctx2)
        assert ctx2.metadata["finished"] is False
        assert ctx2.metadata["steps"] == 3

    asyncio.run(_run())


def test_agent_loop_finish_task_gate_and_rejection_cap(tmp_path: pathlib.Path, mock_env: Any):
    async def _run() -> None:
        # Gate rejects finish_task in same turn as an earlier failed tool call
        verifier = FakeVerifier(
            results=[
                ToolResult(output="[finish_verify ok=False]\nEMPTY", is_error=True),
                ToolResult(output="[finish_verify ok=False]\nSTILL BAD", is_error=True),
            ]
        )
        shell = FakeShellTool(results=[ToolResult(output="[exit_code=1]\nfail", is_error=True)])
        llm = FakeLLMClient(
            [
                _make_resp(
                    tool_calls=[
                        ("s1", "run_shell", {"command": "false"}),
                        ("f1", "finish_task", {"summary": "premature"}),
                    ]
                ),
                _make_resp(tool_calls=[("f2", "finish_task", {"summary": "try1"})]),
                _make_resp(tool_calls=[("f3", "finish_task", {"summary": "try2"})]),
            ]
        )
        agent = VNPTAgent(
            logs_dir=tmp_path / "gate",
            llm_client=llm,
            max_finish_rejections=2,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell,
            skill_store=FakeSkillStore(),
            verifier=verifier,
        )
        ctx = FakeContext()
        await agent.run("Gate task", mock_env, ctx)
        # First finish_task was blocked before verifier ran
        assert verifier.summaries == ["try1", "try2"]
        assert ctx.metadata["finished"] is False
        assert ctx.metadata["finish_rejections"] == 2
        # After rejection, next turn escalates to pro/medium
        assert (llm.calls[2]["tier"], llm.calls[2]["reasoning_effort"]) == ("pro", "medium")

    asyncio.run(_run())


def test_agent_loop_bubbles_infra_errors_and_flushes_context(tmp_path: pathlib.Path, mock_env: Any):
    req = httpx.Request("POST", "https://api.genai.vnpt.vn/llm/v1/chat/completions")
    boom = openai.RateLimitError("429 exhausted", response=httpx.Response(429, request=req), body=None)

    async def _run() -> None:
        llm = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})], prompt_tokens=77, completion_tokens=11),
                boom,
            ]
        )
        agent = VNPTAgent(
            logs_dir=tmp_path / "infra",
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            skill_store=FakeSkillStore(),
            verifier=FakeVerifier(),
        )
        ctx = FakeContext()
        with pytest.raises(openai.RateLimitError):
            await agent.run("Infra fail", mock_env, ctx)

        # Context & trajectory were flushed in finally: before error bubbled
        assert ctx.n_input_tokens == 77
        assert ctx.n_output_tokens == 11
        traj_path = tmp_path / "infra" / "trajectory.json"
        assert traj_path.is_file()
        data = json.loads(traj_path.read_text(encoding="utf-8"))
        assert data["final_metrics"]["total_prompt_tokens"] == 77
        assert len(data["steps"]) == 3  # system + user + step 1

    asyncio.run(_run())


# =============================================================================
# Round 1 Audit Regression Tests
# =============================================================================


def test_is_retryable_api_error_503_internal_server_error_beats_param_filter():
    req = httpx.Request("POST", "https://api.genai.vnpt.vn/llm/v1/chat/completions")
    err_503 = openai.InternalServerError(
        "invalid_request_error: transient 503 gateway hiccup",
        response=httpx.Response(503, request=req),
        body=None,
    )
    assert is_retryable_api_error(err_503) is True


def test_agent_null_optional_numeric_args_and_invalid_type(tmp_path: pathlib.Path, mock_env: Any):
    seen: dict[str, Any] = {}

    class SpyVision:
        async def inspect_image(
            self,
            env: Any,
            path: str,
            page: int = 1,
            crop_box: tuple[int, int, int, int] | None = None,
        ) -> ToolResult:
            seen["vision_page"] = page
            return ToolResult(output="vision ok")

    class SpyGui:
        def __init__(self, mode: str) -> None:
            self.mode = mode

        async def act(self, env: Any, **kwargs: Any) -> ToolResult:
            seen["gui_amount"] = kwargs["amount"]
            seen["gui_wait_sec"] = kwargs["wait_sec"]
            return ToolResult(output="gui ok")

    shell = FakeShellTool()

    async def _run() -> None:
        llm = FakeLLMClient(
            [
                _make_resp(
                    tool_calls=[
                        ("s1", "run_shell", {"command": "echo hi", "timeout_sec": None}),
                        ("v1", "inspect_image", {"path": "/app/a.png", "page": None}),
                        ("g1", "gui_action", {"action": "scroll", "amount": None, "wait_sec": None}),
                    ]
                ),
                _make_resp(
                    tool_calls=[
                        ("v2", "inspect_image", {"path": "/app/a.png", "page": {"bad": 1}}),
                        ("s2", "run_shell", {"command": "echo bad", "timeout_sec": [123]}),
                    ]
                ),
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "ok"})]),
            ]
        )
        agent = VNPTAgent(
            logs_dir=tmp_path / "null_args",
            llm_client=llm,
            bootstrapper=FakeBootstrapper(gui_mode="http"),
            shell_tool=shell,
            vision_tool=SpyVision(),
            skill_store=FakeSkillStore(),
            verifier=FakeVerifier(),
            gui_tool_factory=SpyGui,
        )
        ctx = FakeContext()
        await agent.run("Null args test", mock_env, ctx)

        assert seen["vision_page"] == 1
        assert seen["gui_amount"] == 3
        assert seen["gui_wait_sec"] == 0.5
        assert shell.commands[0][0] == "echo hi"
        assert shell.commands[0][1] == 60
        assert ctx.metadata["finished"] is True

        # Turn 2 invalid types must return tool error messages, never crash
        t3_msgs = llm.calls[2]["messages"]
        tool_errors = [m["content"] for m in t3_msgs if m["role"] == "tool"]
        assert any("Invalid arguments for inspect_image" in c for c in tool_errors[-2:])
        assert any("Invalid arguments for run_shell" in c for c in tool_errors[-2:])

    asyncio.run(_run())


def test_compactor_multimodal_nudges_no_consecutive_user_and_double_compaction():
    huge_b64 = "data:image/png;base64," + ("Q" * 100_000)
    conv: list[dict[str, Any]] = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "task description"},
    ]
    for i in range(5):
        conv.append(
            {
                "role": "assistant",
                "content": f"thinking {i}",
                "tool_calls": [
                    {
                        "id": f"c_{i}",
                        "type": "function",
                        "function": {"name": "gui_action", "arguments": "{}"},
                    }
                ],
            }
        )
        conv.append(
            {
                "role": "tool",
                "tool_call_id": f"c_{i}",
                "content": (("res_" * 120) if i < 4 else ("res_big_" * 5_500)) + str(i),
            }
        )
        conv.append(
            {
                "role": "user",
                "content": [{"type": "image_url", "image_url": {"url": huge_b64}}],
            }
        )
        if i == 2:
            # Empty nudge / length text immediately after screenshot
            conv.append({"role": "assistant", "content": "no tool call"})
            conv.append({"role": "user", "content": "Please emit a tool call."})

    comp = ContextCompactor(
        keep_recent_tools=4,
        max_old_chars=1_200,
        keep_recent_images=3,
        summarize_threshold_tokens=400,
    )

    async def _run() -> None:
        prompts_seen: list[str] = []

        async def summarizer_1(txt: str) -> str:
            prompts_seen.append(txt)
            return "FACT_V1: invoice=/app/inv_99.pdf total=42000"

        first = await comp.compact_with_llm(conv, summarizer=summarizer_1)
        assert "[WORKING SCRATCHPAD]" in first[1]["content"]
        assert "FACT_V1: invoice=/app/inv_99.pdf total=42000" in first[1]["content"]
        for a, b in zip(first, first[1:]):
            assert not (a["role"] == "user" and b["role"] == "user")

        # Append more turns so a second compaction triggers
        for j in range(5, 9):
            first.append(
                {
                    "role": "assistant",
                    "content": f"step {j}",
                    "tool_calls": [
                        {
                            "id": f"c_{j}",
                            "type": "function",
                            "function": {"name": "run_shell", "arguments": "{}"},
                        }
                    ],
                }
            )
            first.append(
                {
                    "role": "tool",
                    "tool_call_id": f"c_{j}",
                    "content": (("more_" * 120) if j < 8 else ("more_big_" * 5_000)) + str(j),
                }
            )
            first.append(
                {
                    "role": "user",
                    "content": [{"type": "image_url", "image_url": {"url": huge_b64}}],
                }
            )

        async def summarizer_2(txt: str) -> str:
            prompts_seen.append(txt)
            return "FACT_V1 + FACT_V2: exported=/app/out.csv"

        second = await comp.compact_with_llm(first, summarizer=summarizer_2)
        assert len(prompts_seen) == 2
        assert "=== PREVIOUS SUMMARY ===" in prompts_seen[1]
        assert "FACT_V1: invoice=/app/inv_99.pdf total=42000" in prompts_seen[1]
        assert "=== NEWER TURNS ===" in prompts_seen[1]
        assert "FACT_V2: exported=/app/out.csv" in second[1]["content"]
        for a, b in zip(second, second[1:]):
            assert not (a["role"] == "user" and b["role"] == "user")

        # Leading non-assistant turns only -> returns unchanged without crashing
        user_only = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "init"},
            {"role": "user", "content": "x" * 2000},
            {"role": "user", "content": "y" * 2000},
        ]
        unchanged = await comp.compact_with_llm(user_only, summarizer=summarizer_1)
        assert unchanged == user_only

    asyncio.run(_run())


def test_agent_resolve_llm_and_registry_prefers_extra_env_and_base_url(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("VNPTAI_MODELS", "env/v-flash,env/v-swift,env/v-pro")
    monkeypatch.setenv("VNPTAI_BASE_URL", "https://env.example/v1")
    monkeypatch.setenv("VNPTAI_API_KEY", "sk-env-fallback")

    captured: dict[str, Any] = {}

    class StubClient:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setattr("track2_harness.agent.VNPTLLMClient", StubClient)

    agent = VNPTAgent(logs_dir=tmp_path / "cred", model_name="openai/custom/v-swift")
    # Simulate Harbor BaseAgent attributes directly (works with or without harbor installed)
    agent._extra_env = {
        "VNPTAI_MODELS": "extra/v-flash,extra/v-swift,extra/v-pro",
        "VNPTAI_BASE_URL": "https://extra.example/v1",
        "VNPTAI_API_KEY": "sk-extra-key",
    }
    agent._base_url = "https://agent-base.example/v1"
    agent.model_connection = None

    async def _run() -> None:
        _client, reg = agent._resolve_llm_and_registry()
        assert reg.flash == "extra/v-flash"
        assert reg.swift == "extra/v-swift"
        assert reg.pro == "extra/v-pro"
        assert captured["base_url"] == "https://agent-base.example/v1"
        assert captured["api_key"] == "sk-extra-key"

        # Also verify execution_base_url & model_id fallback when _extra_env has no VNPTAI_MODELS
        agent._extra_env = {"VNPTAI_API_KEY": "sk-extra-2"}
        monkeypatch.delenv("VNPTAI_MODELS", raising=False)
        agent.model_connection = SimpleNamespace(
            resolved_base_url=None,
            execution_base_url="https://exec.example/v1",
            api_key="sk-conn-key",
            model_id="openai/vnptai-hackathon-2026/v-pro",
        )
        _client2, reg2 = agent._resolve_llm_and_registry()
        assert captured["base_url"] == "https://exec.example/v1"
        assert captured["api_key"] == "sk-conn-key"
        assert reg2.pro == "vnptai-hackathon-2026/v-pro"

    asyncio.run(_run())
    reset_shared_vpro_pacers()


def test_trajectory_writer_special_types_ascii_and_omit_null_source_call_id(tmp_path: pathlib.Path):
    tw = TrajectoryWriter(tmp_path, model_name="v-swift", session_id="sess-ascii")
    tw.record_step(
        "agent",
        "Báo cáo tiếng Việt: đã xử lý 3 hóa đơn",
        observation_results=[
            {"source_call_id": None, "content": "no call id"},
            {"source_call_id": "call_9", "content": "has call id"},
        ],
        extra={
            "path_obj": tmp_path / "out.csv",
            "tags": {"alpha"},
            "utf8_bytes": "xin chào sk-1234567890abcdef123456".encode("utf-8"),
            "bin_bytes": b"\x89PNG\r\n\x1a\n\xff\xfe",
        },
    )
    tw.flush()

    traj_path = tmp_path / "trajectory.json"
    raw_bytes = traj_path.read_bytes()
    assert raw_bytes.isascii()  # ensure_ascii=True => Windows cp1252 safe

    data = json.loads(raw_bytes.decode("ascii"))
    results = data["steps"][0]["observation"]["results"]
    assert "source_call_id" not in results[0]
    assert results[1]["source_call_id"] == "call_9"
    extra = data["steps"][0]["extra"]
    assert extra["path_obj"] == str(tmp_path / "out.csv")
    assert "alpha" in extra["tags"]
    assert "[REDACTED_SECRET]" in extra["utf8_bytes"]
    assert extra["bin_bytes"] == "[bytes omitted len=10]"


def test_agent_early_abort_writes_non_empty_steps_and_never_masks_error(
    tmp_path: pathlib.Path,
    mock_env: Any,
    monkeypatch: pytest.MonkeyPatch,
):
    req = httpx.Request("POST", "https://api.genai.vnpt.vn/llm/v1/chat/completions")
    boom = openai.RateLimitError("429 early", response=httpx.Response(429, request=req), body=None)

    async def _run() -> None:
        # Force abort BEFORE Turn 0 writes system/user steps
        class ExplodingSkillStore:
            def list_skills(self) -> list[str]:
                raise boom

            def load_skill(self, name: str) -> ToolResult:
                raise boom

        agent = VNPTAgent(
            logs_dir=tmp_path / "early_abort",
            llm_client=FakeLLMClient([]),
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            skill_store=ExplodingSkillStore(),
            verifier=FakeVerifier(),
        )
        with pytest.raises(openai.RateLimitError):
            await agent.run("Early abort test", mock_env, FakeContext())

        traj_path = tmp_path / "early_abort" / "trajectory.json"
        data = json.loads(traj_path.read_text(encoding="ascii"))
        assert len(data["steps"]) == 1
        assert data["steps"][0]["source"] == "system"
        assert "before Turn 0" in data["steps"][0]["message"]
        assert data["final_metrics"]["total_steps"] == 1

        # Also verify flush failure does NOT mask RateLimitError
        def bad_flush(self: TrajectoryWriter) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(TrajectoryWriter, "flush", bad_flush)
        agent2 = VNPTAgent(
            logs_dir=tmp_path / "early_abort_disk_full",
            llm_client=FakeLLMClient([]),
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            skill_store=ExplodingSkillStore(),
            verifier=FakeVerifier(),
        )
        with pytest.raises(openai.RateLimitError):
            await agent2.run("Early abort disk full", mock_env, FakeContext())

    asyncio.run(_run())


def test_post_finish_tool_calls_are_skipped_and_instruction_forwarded(
    tmp_path: pathlib.Path,
    mock_env: Any,
):
    async def _run() -> None:
        class InstructionCapturingVerifier:
            def __init__(self) -> None:
                self.calls: list[tuple[str, str]] = []

            async def verify_outputs(
                self,
                env: Any,
                summary: str,
                read_only_dirs: tuple[str, ...] = (),
                *,
                instruction: str = "",
            ) -> ToolResult:
                self.calls.append((summary, instruction))
                return ToolResult(output="[finish_verify ok=True]\nVERIFY_OK", is_error=False)

        verifier = InstructionCapturingVerifier()
        shell = FakeShellTool()
        llm = FakeLLMClient(
            [
                _make_resp(
                    tool_calls=[
                        ("c1", "finish_task", {"summary": "done"}),
                        ("c2", "run_shell", {"command": "rm -rf /app/output/result.csv"}),
                    ]
                )
            ]
        )
        agent = VNPTAgent(
            logs_dir=tmp_path / "post_finish",
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell,
            verifier=verifier,
        )
        await agent.run("Write /app/output/result.csv", mock_env, FakeContext())

        assert verifier.calls == [("done", "Write /app/output/result.csv")]
        assert shell.commands == []
        traj = json.loads((tmp_path / "post_finish" / "trajectory.json").read_text(encoding="utf-8"))
        agent_steps = [s for s in traj["steps"] if s["source"] == "agent"]
        assert len(agent_steps) == 1
        obs = agent_steps[0]["observation"]["results"]
        assert [r["source_call_id"] for r in obs] == ["c1", "c2"]
        assert "Skipped: task already finished" in obs[1]["content"]

    asyncio.run(_run())


def test_call_with_bounded_retry_respects_deadline_ts():
    from track2_harness.llm_client import call_with_bounded_retry

    async def _run() -> None:
        req = httpx.Request("POST", "https://example.com/v1/chat/completions")
        calls = 0

        async def _always_429() -> Any:
            nonlocal calls
            calls += 1
            raise openai.RateLimitError("429", response=httpx.Response(429, request=req), body=None)

        # Already <1s remaining -> stops after 1st attempt and reraises RateLimitError
        with pytest.raises(openai.RateLimitError):
            await call_with_bounded_retry(
                _always_429,
                max_attempts=3,
                initial_wait=5.0,
                deadline_ts=time.monotonic() + 0.5,
            )
        assert calls == 1

        # VNPTLLMClient clamps attempt timeout to remaining deadline
        seen_timeouts: list[float] = []

        class _TimeoutSpy:
            def __init__(self) -> None:
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs: Any) -> Any:
                seen_timeouts.append(float(kwargs["timeout"]))
                return _make_resp(content="ok", tool_calls=[], finish_reason="stop")

        client = VNPTLLMClient(
            api_key="k",
            base_url="https://example.com/v1",
            registry=VNPTModelRegistry(flash="f", swift="s", pro="p"),
            client=_TimeoutSpy(),
        )
        await client.chat_completion(
            "swift",
            [{"role": "user", "content": "hi"}],
            timeout_sec=90.0,
            deadline_ts=time.monotonic() + 3.0,
        )
        assert len(seen_timeouts) == 1
        assert 1.0 <= seen_timeouts[0] <= 3.1

    asyncio.run(_run())


def test_compactor_tail_biased_summary_and_blank_line_tombstone():
    from track2_harness.compactor import _render_turns_for_summary

    turns = [
        [{"role": "user", "content": f"TURN_MARKER_{i:02d} " + ("x" * 500)}]
        for i in range(1, 90)
    ]
    rendered = _render_turns_for_summary(turns)
    assert len(rendered) <= 32_100
    assert "TURN_MARKER_01" in rendered
    assert "TURN_MARKER_89" in rendered
    assert "middle turns truncated" in rendered

    msgs = [
        {"role": "tool", "tool_call_id": "t1", "content": "\n   \nACTUAL_HEAD\n" + ("a" * 2000)},
        {
            "role": "tool",
            "tool_call_id": "t2",
            "content": [{"type": "text", "text": "\n\t\nLIST_HEAD\n" + ("b" * 2000)}],
        },
    ]
    masked = mask_old_observations(msgs, keep_recent=0, max_old_chars=100)
    assert "head: ACTUAL_HEAD" in masked[0]["content"]
    assert "head: LIST_HEAD" in masked[1]["content"]


def test_trajectory_writer_uses_unique_temp_file_and_cleans_up_on_error(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import os as _os

    seen_tmps: list[pathlib.Path] = []
    real_replace = _os.replace

    def spy_replace(src: Any, dst: Any) -> None:
        seen_tmps.append(pathlib.Path(src))
        real_replace(src, dst)

    monkeypatch.setattr(_os, "replace", spy_replace)
    w1 = TrajectoryWriter(tmp_path)
    w2 = TrajectoryWriter(tmp_path)
    w1.record_step("user", "one")
    w2.record_step("user", "two")
    assert len(seen_tmps) == 2
    assert seen_tmps[0] != seen_tmps[1]
    assert seen_tmps[0].name != "trajectory.json.tmp"
    assert not list(tmp_path.glob("*.tmp"))

    def failing_replace(src: Any, dst: Any) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(_os, "replace", failing_replace)
    with pytest.raises(OSError, match="replace failed"):
        w1.flush()
    assert not list(tmp_path.glob("*.tmp"))


# =============================================================================
# v1.1 upgrades: Gate 1, Gate 2, hard caps, stop_reason, wrap-up nudge
# =============================================================================


def test_v11_agent_defaults_and_external_http_mutation_classifier(tmp_path: pathlib.Path):
    from track2_harness.agent import _is_external_http_mutation

    agent = VNPTAgent(logs_dir=tmp_path / "defaults")
    assert agent.max_steps == 64
    assert agent.time_budget_sec == 550.0
    assert agent.token_budget_per_task == 700_000
    assert agent.enable_pre_commit_hold is True
    assert agent.enable_pre_finish_audit is True

    # External HTTP mutations -> True
    for cmd in (
        "curl -X POST http://mail.local/send",
        "curl --request=PUT http://erp.local/api/order/1",
        "curl -d 'a=1' http://shop.local/approve",
        "curl --data-raw '{\"ok\":1}' http://erp.local/update",
        "curl -F file=@x.csv http://erp.local/upload",
        "python3 -c \"import urllib.request; urllib.request.Request('http://mail.local/x', data=b'1')\"",
        "python3 -c \"import urllib.request; urllib.request.Request('http://mail.local/x', method='DELETE')\"",
        "python3 -c \"urllib.request.urlopen('http://erp.local/x', data=b'ok')\"",
        "python3 -c \"requests.post('http://shop.local/api', json={})\"",
        "python3 -c \"httpx.patch('http://erp.local/api', json={})\"",
        "python3 -c \"c.request('POST', 'http://mail.local/send')\"",
    ):
        assert _is_external_http_mutation(cmd), f"Expected mutation=True for: {cmd}"

    # Pure GET, gui.local, curl -f (--fail), local file writes -> False
    for cmd in (
        "curl -s -f http://mail.local/inbox",
        "curl -X GET http://erp.local/orders",
        "curl -X POST http://gui.local/click -d '{}'",
        "echo hello > /app/output/result.csv",
        "python3 -c \"urllib.request.urlopen('http://mail.local/list')\"",
    ):
        assert not _is_external_http_mutation(cmd), f"Expected mutation=False for: {cmd}"


def test_v11_gate1_pre_commit_hold_blocks_chained_mutation_and_finish_then_routes_pro(
    tmp_path: pathlib.Path,
    mock_env: Any,
):
    async def _run() -> None:
        shell = FakeShellTool()
        verifier = FakeVerifier()
        llm = FakeLLMClient(
            [
                # Step 1: pro (by design) -> read-only shell
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "ls /app"})]),
                # Step 2: swift -> 2 mutations + chained finish_task -> ALL held!
                _make_resp(
                    tool_calls=[
                        ("c2", "run_shell", {"command": "curl -X POST http://mail.local/send -d '{}'"}),
                        ("c3", "run_shell", {"command": "curl -X DELETE http://erp.local/order/9"}),
                        ("c4", "finish_task", {"summary": "early"}),
                    ]
                ),
                # Step 3: MUST be routed to pro (medium) -> re-issues mutation -> executes!
                _make_resp(
                    tool_calls=[
                        ("c5", "run_shell", {"command": "curl -X POST http://mail.local/send -d '{}'"}),
                    ]
                ),
                # Step 4: swift -> finish_task passes (step>=4, enable_pre_finish_audit=False)
                _make_resp(tool_calls=[("c6", "finish_task", {"summary": "done"})]),
            ]
        )
        ctx = FakeContext()
        agent = VNPTAgent(
            logs_dir=tmp_path / "gate1",
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell,
            verifier=verifier,
            enable_pre_finish_audit=False,
        )
        await agent.run("Send approved reply", mock_env, ctx)

        assert [c["tier"] for c in llm.calls] == ["pro", "swift", "pro", "swift"]
        assert llm.calls[2]["reasoning_effort"] == "medium"
        # Only step 1 ("ls /app") and step 3 (re-issued POST after review) actually ran
        assert [c[0] for c in shell.commands] == [
            "ls /app",
            "curl -X POST http://mail.local/send -d '{}'",
        ]
        # Chained finish_task on held turn did NOT call verifier
        assert verifier.summaries == ["done"]
        assert ctx.metadata["pre_commit_hold_used"] is True
        assert ctx.metadata["stop_reason"] == "finished"
        assert ctx.metadata["finished"] is True

        traj = json.loads((tmp_path / "gate1" / "trajectory.json").read_text(encoding="utf-8"))
        step2_obs = [s for s in traj["steps"] if s["source"] == "agent"][1]["observation"]["results"]
        assert all("[PRE-COMMIT HOLD]" in r["content"] for r in step2_obs)
        assert traj["final_metrics"]["extra"]["pre_commit_hold_used"] is True
        assert traj["final_metrics"]["extra"]["stop_reason"] == "finished"

    asyncio.run(_run())


def test_v11_gate1_disabled_or_already_pro_does_not_hold(
    tmp_path: pathlib.Path,
    mock_env: Any,
):
    async def _run() -> None:
        # Case A: disabled
        shell_a = FakeShellTool()
        llm_a = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "ls"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "curl -X POST http://mail.local/x"})]),
                _make_resp(tool_calls=[("c3", "finish_task", {"summary": "done"})]),
            ]
        )
        ctx_a = FakeContext()
        agent_a = VNPTAgent(
            logs_dir=tmp_path / "gate1_off",
            llm_client=llm_a,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell_a,
            verifier=FakeVerifier(),
            enable_pre_commit_hold=False,
            enable_pre_finish_audit=False,
        )
        await agent_a.run("Task", mock_env, ctx_a)
        assert len(shell_a.commands) == 2
        assert ctx_a.metadata["pre_commit_hold_used"] is False

        # Case B: step 1 is already pro -> no hold
        shell_b = FakeShellTool()
        llm_b = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "curl -X POST http://mail.local/x"})]),
                _make_resp(tool_calls=[("c2", "finish_task", {"summary": "done"})]),
            ]
        )
        ctx_b = FakeContext()
        agent_b = VNPTAgent(
            logs_dir=tmp_path / "gate1_pro",
            llm_client=llm_b,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell_b,
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
        )
        await agent_b.run("Task", mock_env, ctx_b)
        assert len(shell_b.commands) == 1
        assert ctx_b.metadata["pre_commit_hold_used"] is False

    asyncio.run(_run())


def test_v11_gate2_pre_finish_audit_and_skip_conditions(
    tmp_path: pathlib.Path,
    mock_env: Any,
):
    async def _run() -> None:
        # Triggers once on swift when step>=4, remaining_sec>75, remaining_steps>=2, tokens<90%
        verifier = FakeVerifier()
        llm = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                # Step 4 on swift -> Gate 2 audit fires!
                _make_resp(tool_calls=[("c4", "finish_task", {"summary": "attempt1"})]),
                # Step 5 MUST be routed to pro (medium) -> finish_task completes!
                _make_resp(tool_calls=[("c5", "finish_task", {"summary": "final"})]),
            ]
        )
        ctx = FakeContext()
        agent = VNPTAgent(
            logs_dir=tmp_path / "gate2_hit",
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=verifier,
            max_steps=12,
            time_budget_sec=550.0,
            token_budget_per_task=100_000,
            enable_fresh_critic=False,
        )
        await agent.run("Task", mock_env, ctx)
        assert [c["tier"] for c in llm.calls] == ["pro", "swift", "swift", "swift", "pro"]
        assert llm.calls[4]["reasoning_effort"] == "medium"
        assert ctx.metadata["pre_finish_audit_used"] is True
        assert ctx.metadata["finish_rejections"] == 0
        assert ctx.metadata["finished"] is True
        assert ctx.metadata["stop_reason"] == "finished"

        # Skip when remaining_steps < 2 OR tokens >= 90% OR step < 4 OR time <= 90s
        for label, kw in (
            ("low_steps", {"max_steps": 5, "time_budget_sec": 550.0, "token_budget_per_task": 100_000}),
            ("low_time", {"max_steps": 12, "time_budget_sec": 85.0, "token_budget_per_task": 100_000}),
            ("high_tokens", {"max_steps": 12, "time_budget_sec": 550.0, "token_budget_per_task": 500}),
            ("disabled", {"max_steps": 12, "time_budget_sec": 550.0, "token_budget_per_task": 100_000, "enable_pre_finish_audit": False}),
        ):
            llm_s = FakeLLMClient(
                [
                    _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                    _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                    _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                    _make_resp(tool_calls=[("c4", "finish_task", {"summary": "done"})]),
                ]
            )
            ctx_s = FakeContext()
            agent_s = VNPTAgent(
                logs_dir=tmp_path / f"gate2_{label}",
                llm_client=llm_s,
                bootstrapper=FakeBootstrapper(),
                shell_tool=FakeShellTool(),
                verifier=FakeVerifier(),
                **kw,
            )
            await agent_s.run("Task", mock_env, ctx_s)
            assert ctx_s.metadata["pre_finish_audit_used"] is False, label
            assert ctx_s.metadata["finished"] is True, label

        # Skip when step < 4 (step 2 on swift)
        llm_early = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "finish_task", {"summary": "done"})]),
            ]
        )
        ctx_early = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "gate2_early",
            llm_client=llm_early,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=FakeVerifier(),
        ).run("Task", mock_env, ctx_early)
        assert ctx_early.metadata["pre_finish_audit_used"] is False
        assert ctx_early.metadata["finished"] is True

    asyncio.run(_run())


def test_v11_token_cap_time_cap_stop_reasons_and_wrapup_nudge_no_consecutive_user(
    tmp_path: pathlib.Path,
    mock_env: Any,
):
    async def _run() -> None:
        # 1) Token budget hard cap + wrap-up nudge merged into trailing list user image message
        class FakeVisionWithImage:
            async def inspect_image(self, env: Any, path: str, page: int = 1, crop_box: Any = None) -> ToolResult:
                return ToolResult(
                    output="ok image",
                    images=[ImagePayload(media_type="image/png", base64_data="AAAA", width=10, height=10, source_ref=path)],
                )

        llm_tok = FakeLLMClient(
            [
                _make_resp(
                    tool_calls=[("c1", "inspect_image", {"path": "/app/a.png"})],
                    prompt_tokens=800,
                    completion_tokens=100,
                ),
                _make_resp(
                    tool_calls=[("c2", "run_shell", {"command": "echo more"})],
                    prompt_tokens=200,
                    completion_tokens=50,
                ),
            ]
        )
        ctx_tok = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "tok_cap",
            llm_client=llm_tok,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            vision_tool=FakeVisionWithImage(),
            verifier=FakeVerifier(),
            max_steps=20,
            token_budget_per_task=1_000,
        ).run("Task", mock_env, ctx_tok)

        assert ctx_tok.metadata["stop_reason"] == "token_budget"
        assert ctx_tok.metadata["wrapup_nudge_sent"] is True
        # Inspect messages sent on step 2: MUST have NO consecutive role="user" messages
        step2_msgs = llm_tok.calls[1]["messages"]
        roles = [m["role"] for m in step2_msgs]
        for a, b in zip(roles, roles[1:]):
            assert not (a == "user" and b == "user"), f"Consecutive user msgs found: {roles}"
        last_msg = step2_msgs[-1]
        assert last_msg["role"] == "user" and isinstance(last_msg["content"], list)
        assert any("[BUDGET WARNING]" in p.get("text", "") for p in last_msg["content"] if isinstance(p, dict))

        # 2) max_steps stop_reason + wrapup nudge as standalone user msg when no images
        llm_steps = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
            ]
        )
        ctx_steps = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "max_steps",
            llm_client=llm_steps,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=FakeVerifier(),
            max_steps=2,
        ).run("Task", mock_env, ctx_steps)
        assert ctx_steps.metadata["stop_reason"] == "max_steps"
        assert ctx_steps.metadata["wrapup_nudge_sent"] is True
        step2_roles = [m["role"] for m in llm_steps.calls[1]["messages"]]
        for a, b in zip(step2_roles, step2_roles[1:]):
            assert not (a == "user" and b == "user"), f"Consecutive user msgs found: {step2_roles}"
        assert "[BUDGET WARNING]" in llm_steps.calls[1]["messages"][-1]["content"]

        # 3) time_budget stop_reason
        ctx_time = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "time_cap",
            llm_client=FakeLLMClient([]),
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=FakeVerifier(),
            time_budget_sec=5.0,
        ).run("Task", mock_env, ctx_time)
        assert ctx_time.metadata["stop_reason"] == "time_budget"

        # 4) max_finish_rejections stop_reason
        rejecting_verifier = FakeVerifier(
            results=[ToolResult(output="bad", is_error=True) for _ in range(3)]
        )
        ctx_rej = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "rej_cap",
            llm_client=FakeLLMClient(
                [_make_resp(tool_calls=[(f"f{i}", "finish_task", {"summary": "x"})]) for i in range(3)]
            ),
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=rejecting_verifier,
            max_finish_rejections=3,
        ).run("Task", mock_env, ctx_rej)
        assert ctx_rej.metadata["stop_reason"] == "max_finish_rejections"

        # 5) empty_tool_calls stop_reason
        ctx_empty = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "empty_cap",
            llm_client=FakeLLMClient(
                [_make_resp(content="thinking", tool_calls=[], finish_reason="stop") for _ in range(3)]
            ),
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=FakeVerifier(),
        ).run("Task", mock_env, ctx_empty)
        assert ctx_empty.metadata["stop_reason"] == "empty_tool_calls"

    asyncio.run(_run())


def test_step_b_sticky_pro_gate1_and_gate2(
    tmp_path: pathlib.Path,
    mock_env: Any,
):
    async def _run() -> None:
        # Gate 1 (a): v-pro executes mutation on sticky turn 1 -> immediately releases back to v-swift
        shell_a = FakeShellTool()
        llm_a = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "ls"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "curl -X POST http://mail.local/send -d '{}'"})]),
                # Sticky turn 1 on v-pro -> commits immediately!
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "curl -X POST http://mail.local/send -d '{}'"})]),
                # Next turn MUST be back on v-swift (sticky released)
                _make_resp(tool_calls=[("c4", "finish_task", {"summary": "done"})]),
            ]
        )
        ctx_a = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "g1_release",
            llm_client=llm_a,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell_a,
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
        ).run("Send email", mock_env, ctx_a)
        assert [c["tier"] for c in llm_a.calls] == ["pro", "swift", "pro", "swift"]
        assert not any("[PRE-COMMIT FINAL TURN]" in json.dumps(c["messages"]) for c in llm_a.calls)
        assert ctx_a.metadata["pre_commit_hold_used"] is True
        assert ctx_a.metadata["finished"] is True

        # Gate 1 (b): v-pro does read-only check on sticky turn 1 -> stays v-pro on sticky turn 2
        # with [PRE-COMMIT FINAL TURN] in tool message -> expires to v-swift with NO re-hold
        shell_b = FakeShellTool()
        llm_b = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "ls"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "curl -X POST http://mail.local/send -d '{}'"})]),
                # Sticky turn 1 on v-pro -> read-only check
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "cat /tmp/draft.json"})]),
                # Sticky turn 2 on v-pro -> still read-only (must see [PRE-COMMIT FINAL TURN])
                _make_resp(tool_calls=[("c4", "run_shell", {"command": "echo checked"})]),
                # Turn 5 -> back on v-swift, mutation runs WITHOUT re-holding!
                _make_resp(tool_calls=[("c5", "run_shell", {"command": "curl -X POST http://mail.local/send -d '{}'"})]),
                _make_resp(tool_calls=[("c6", "finish_task", {"summary": "done"})]),
            ]
        )
        ctx_b = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "g1_two_turns",
            llm_client=llm_b,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell_b,
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
        ).run("Send email", mock_env, ctx_b)
        assert [c["tier"] for c in llm_b.calls] == ["pro", "swift", "pro", "pro", "swift", "swift"]
        turn4_msgs = llm_b.calls[3]["messages"]
        assert turn4_msgs[-1]["role"] == "tool"
        assert "[PRE-COMMIT FINAL TURN]" in turn4_msgs[-1]["content"]
        # Ensure mutation on step 5 executed (not re-held)
        assert "curl -X POST http://mail.local/send -d '{}'" in [c[0] for c in shell_b.commands]
        traj_b = json.loads((tmp_path / "g1_two_turns" / "trajectory.json").read_text(encoding="utf-8"))
        step3_obs = [s for s in traj_b["steps"] if s["source"] == "agent"][2]["observation"]["results"]
        assert "[PRE-COMMIT FINAL TURN]" in step3_obs[-1]["content"]

        # Gate 2 (a): v-pro finishes immediately on sticky turn 1
        llm_g2a = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                _make_resp(tool_calls=[("c4", "finish_task", {"summary": "try"})]),
                _make_resp(tool_calls=[("c5", "finish_task", {"summary": "ok"})]),
            ]
        )
        ctx_g2a = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "g2_immediate",
            llm_client=llm_g2a,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=FakeVerifier(),
            max_steps=12,
            time_budget_sec=550.0,
            token_budget_per_task=100_000,
            enable_fresh_critic=False,
        ).run("Task", mock_env, ctx_g2a)
        assert [c["tier"] for c in llm_g2a.calls] == ["pro", "swift", "swift", "swift", "pro"]
        assert ctx_g2a.metadata["pre_finish_audit_used"] is True
        assert ctx_g2a.metadata["finished"] is True

        # Gate 2 (b): v-pro fixes on sticky turn 1 and finishes on sticky turn 2 (BOTH v-pro!)
        llm_g2b = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                _make_resp(tool_calls=[("c4", "finish_task", {"summary": "try"})]),
                # Sticky turn 1 on v-pro: fixes output
                _make_resp(tool_calls=[("c5", "run_shell", {"command": "echo fix"})]),
                # Sticky turn 2 on v-pro: finalizes
                _make_resp(tool_calls=[("c6", "finish_task", {"summary": "fixed"})]),
            ]
        )
        ctx_g2b = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "g2_fix_then_finish",
            llm_client=llm_g2b,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=FakeVerifier(),
            max_steps=12,
            time_budget_sec=550.0,
            token_budget_per_task=100_000,
            enable_fresh_critic=False,
        ).run("Task", mock_env, ctx_g2b)
        assert [c["tier"] for c in llm_g2b.calls] == ["pro", "swift", "swift", "swift", "pro", "pro"]
        assert ctx_g2b.metadata["pre_finish_audit_used"] is True
        assert ctx_g2b.metadata["finished"] is True

    asyncio.run(_run())


def test_v12_gate1_failed_mutation_keeps_sticky_and_success_releases(
    tmp_path: pathlib.Path,
    mock_env: Any,
):
    async def _run() -> None:
        # Failed mutation at sticky turn 1 keeps sticky -> turn 2 stays pro/medium with [PRE-COMMIT FINAL TURN]
        shell_fail = FakeShellTool(
            results=[
                ToolResult(output="[exit_code=0]\nls ok", is_error=False),
                ToolResult(output="[exit_code=1]\n400 bad payload", is_error=True),
                ToolResult(output="[exit_code=0]\n200 sent", is_error=False),
            ]
        )
        llm_fail = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "ls"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "curl -X POST http://mail.local/send -d '{}'"})]),
                # Sticky turn 1 (pro): mutation fails (is_error=True) -> MUST keep sticky!
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "curl -X POST http://mail.local/send -d 'bad'"})]),
                # Sticky turn 2 (pro): MUST see [PRE-COMMIT FINAL TURN], succeeds -> releases
                _make_resp(tool_calls=[("c4", "run_shell", {"command": "curl -X POST http://mail.local/send -d 'ok'"})]),
                # Next turn returns to swift
                _make_resp(tool_calls=[("c5", "finish_task", {"summary": "done"})]),
            ]
        )
        ctx_fail = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "v12_g1_fail_keeps",
            llm_client=llm_fail,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell_fail,
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
        ).run("Send email", mock_env, ctx_fail)

        assert [c["tier"] for c in llm_fail.calls] == ["pro", "swift", "pro", "pro", "swift"]
        assert llm_fail.calls[2]["reasoning_effort"] == "medium"
        assert llm_fail.calls[3]["reasoning_effort"] == "medium"
        turn4_msgs = llm_fail.calls[3]["messages"]
        assert turn4_msgs[-1]["role"] == "tool"
        assert "[PRE-COMMIT FINAL TURN]" in turn4_msgs[-1]["content"]
        assert ctx_fail.metadata["pre_commit_hold_used"] is True
        assert ctx_fail.metadata["finished"] is True

        # Successful mutation at sticky turn 1 releases sticky immediately back to swift
        shell_ok = FakeShellTool(
            results=[
                ToolResult(output="[exit_code=0]\nls ok", is_error=False),
                ToolResult(output="[exit_code=0]\n200 sent", is_error=False),
            ]
        )
        llm_ok = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "ls"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "curl -X POST http://mail.local/send -d '{}'"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "curl -X POST http://mail.local/send -d 'ok'"})]),
                _make_resp(tool_calls=[("c4", "finish_task", {"summary": "done"})]),
            ]
        )
        ctx_ok = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "v12_g1_ok_releases",
            llm_client=llm_ok,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell_ok,
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
        ).run("Send email", mock_env, ctx_ok)
        assert [c["tier"] for c in llm_ok.calls] == ["pro", "swift", "pro", "swift"]
        assert not any("[PRE-COMMIT FINAL TURN]" in json.dumps(c["messages"]) for c in llm_ok.calls)

    asyncio.run(_run())


def test_v12_gate2_three_turn_sticky_with_final_turn_nudge(
    tmp_path: pathlib.Path,
    mock_env: Any,
):
    async def _run() -> None:
        llm = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                # Step 4 (swift): passes basic verifier -> Gate 2 starts 3-turn sticky v-pro
                _make_resp(tool_calls=[("c4", "finish_task", {"summary": "draft"})]),
                # Sticky turn 1 (pro): reads / recomputes
                _make_resp(tool_calls=[("c5", "run_shell", {"command": "python3 check.py"})]),
                # Sticky turn 2 (pro): writes corrected /app/output/ -> receives [PRE-FINISH FINAL TURN]
                _make_resp(tool_calls=[("c6", "run_shell", {"command": "python3 fix.py > /app/output/out.json"})]),
                # Sticky turn 3 (pro): calls finish_task
                _make_resp(tool_calls=[("c7", "finish_task", {"summary": "verified"})]),
            ]
        )
        ctx = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "v12_g2_3turn",
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=FakeVerifier(),
            max_steps=16,
            time_budget_sec=550.0,
            token_budget_per_task=100_000,
            enable_fresh_critic=False,
        ).run("Compute report", mock_env, ctx)

        assert [c["tier"] for c in llm.calls] == [
            "pro", "swift", "swift", "swift", "pro", "pro", "pro"
        ]
        assert llm.calls[4]["reasoning_effort"] == "medium"
        assert llm.calls[5]["reasoning_effort"] == "medium"
        assert llm.calls[6]["reasoning_effort"] == "medium"
        # Stronger audit-fix-finish prompt on step 4 result
        assert "YOU own the full audit-fix-finish cycle" in json.dumps(llm.calls[4]["messages"])
        # Turn 1 end (sticky_pro_turns_left == 2) MUST NOT carry final-turn nudge yet
        assert "[PRE-FINISH FINAL TURN]" not in json.dumps(llm.calls[5]["messages"])
        # Turn 2 end (sticky_pro_turns_left == 1) MUST append [PRE-FINISH FINAL TURN] to tool msg (no extra user msg)
        step7_msgs = llm.calls[6]["messages"]
        assert step7_msgs[-1]["role"] == "tool"
        assert "[PRE-FINISH FINAL TURN]" in step7_msgs[-1]["content"]
        roles = [m["role"] for m in step7_msgs]
        for a, b in zip(roles, roles[1:]):
            assert not (a == "user" and b == "user"), f"Consecutive user msgs found: {roles}"
        traj = json.loads((tmp_path / "v12_g2_3turn" / "trajectory.json").read_text(encoding="utf-8"))
        step6_obs = [s for s in traj["steps"] if s["source"] == "agent"][5]["observation"]["results"]
        assert "[PRE-FINISH FINAL TURN]" in step6_obs[-1]["content"]
        assert ctx.metadata["pre_finish_audit_used"] is True
        assert ctx.metadata["finished"] is True
        assert ctx.metadata["finish_rejections"] == 0
        assert ctx.metadata["stop_reason"] == "finished"

    asyncio.run(_run())


def test_v12_gate2_one_shot_early_exit(
    tmp_path: pathlib.Path,
    mock_env: Any,
):
    async def _run() -> None:
        llm = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                _make_resp(tool_calls=[("c4", "finish_task", {"summary": "draft"})]),
                # Sticky turn 1 (pro): calls finish_task immediately -> clears sticky & exits
                _make_resp(tool_calls=[("c5", "finish_task", {"summary": "ok"})]),
            ]
        )
        ctx = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "v12_g2_1shot",
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=FakeVerifier(),
            max_steps=16,
            time_budget_sec=550.0,
            token_budget_per_task=100_000,
            enable_fresh_critic=False,
        ).run("Task", mock_env, ctx)

        assert [c["tier"] for c in llm.calls] == ["pro", "swift", "swift", "swift", "pro"]
        assert llm.calls[4]["reasoning_effort"] == "medium"
        assert not any("[PRE-FINISH FINAL TURN]" in json.dumps(c["messages"]) for c in llm.calls)
        assert ctx.metadata["pre_finish_audit_used"] is True
        assert ctx.metadata["finished"] is True
        assert ctx.metadata["finish_rejections"] == 0
        assert ctx.metadata["stop_reason"] == "finished"

    asyncio.run(_run())


def test_shared_vswift_pacer_and_rate_limit_backoff_and_timeout_fallback(
    monkeypatch: pytest.MonkeyPatch,
):
    from track2_harness.llm_client import (
        DEFAULT_RATE_LIMIT_WAITS,
        _parse_retry_after_sec,
        call_with_bounded_retry,
        get_shared_vswift_pacer,
    )

    reset_shared_vpro_pacers()

    async def _run_pacer() -> None:
        sp1 = get_shared_vswift_pacer(max_concurrent=1, min_interval_sec=0.05)
        sp2 = get_shared_vswift_pacer(max_concurrent=1, min_interval_sec=0.05)
        assert sp1 is sp2
        events: list[str] = []

        class _SwiftSpyPacer:
            async def run(self, fn: Any) -> Any:
                events.append("swift_pacer_enter")
                try:
                    return await fn()
                finally:
                    events.append("swift_pacer_exit")

        fake_oai = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kw: asyncio.sleep(0, result=_make_resp(content="ok"))
                )
            )
        )
        client = VNPTLLMClient(
            api_key="k",
            base_url="https://example.test/v1",
            registry=VNPTModelRegistry(flash="f", swift="s", pro="p"),
            swift_pacer=_SwiftSpyPacer(),  # type: ignore[arg-type]
            client=fake_oai,
        )
        assert client.default_timeout_sec == 60.0
        assert client.max_attempts == 4
        assert client.rate_limit_waits == DEFAULT_RATE_LIMIT_WAITS
        await client.chat_completion("swift", [{"role": "user", "content": "hi"}])
        assert events == ["swift_pacer_enter", "swift_pacer_exit"]

    asyncio.run(_run_pacer())
    reset_shared_vpro_pacers()

    # Retry-After header parsing (numeric & missing) + 429 backoff clamped to deadline_ts
    req = httpx.Request("POST", "https://example.test/v1/chat/completions")
    exc_ra = openai.RateLimitError(
        "429",
        response=httpx.Response(429, headers={"Retry-After": "12"}, request=req),
        body=None,
    )
    assert _parse_retry_after_sec(exc_ra) == 12.0
    exc_no_ra = openai.RateLimitError("429", response=httpx.Response(429, request=req), body=None)
    assert _parse_retry_after_sec(exc_no_ra) is None

    slept: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)

    async def _run_backoff() -> None:
        n = 0

        async def _always_429() -> Any:
            nonlocal n
            n += 1
            raise exc_no_ra

        with pytest.raises(openai.RateLimitError):
            await call_with_bounded_retry(_always_429, max_attempts=4)
        assert n == 4
        assert slept == [15.0, 30.0, 45.0]

        slept.clear()
        with pytest.raises(openai.RateLimitError):
            await call_with_bounded_retry(
                lambda: (_ for _ in ()).throw(exc_ra),
                max_attempts=2,
                deadline_ts=time.monotonic() + 3.0,
            )
        assert len(slept) == 1 and 0.0 <= slept[0] <= 2.1

    asyncio.run(_run_backoff())

    # Honest 1x v-pro -> v-swift fallback on exhausted APITimeoutError
    async def _run_fallback() -> None:
        calls: list[dict[str, Any]] = []

        async def _pro_timeout_then_swift_ok(**kw: Any) -> Any:
            calls.append(kw)
            if kw["model"] == "p":
                raise openai.APITimeoutError(request=req)
            return _make_resp(content="fallback_ok")

        client = VNPTLLMClient(
            api_key="k",
            base_url="https://example.test/v1",
            registry=VNPTModelRegistry(flash="f", swift="s", pro="p"),
            max_attempts=2,
            client=SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=_pro_timeout_then_swift_ok))
            ),
        )
        resp = await client.chat_completion(
            "pro",
            [{"role": "user", "content": "hi"}],
            reasoning_effort="medium",
            deadline_ts=time.monotonic() + 30.0,
        )
        assert resp.choices[0].message.content == "fallback_ok"
        assert [c["model"] for c in calls] == ["p", "p", "s"]
        assert "reasoning_effort" not in calls[-1]
        assert calls[-1]["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}

        # If fallback also times out, authentic APITimeoutError bubbles untouched
        async def _always_timeout(**kw: Any) -> Any:
            raise openai.APITimeoutError(request=req)

        client2 = VNPTLLMClient(
            api_key="k",
            base_url="https://example.test/v1",
            registry=VNPTModelRegistry(flash="f", swift="s", pro="p"),
            max_attempts=1,
            client=SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=_always_timeout))
            ),
        )
        with pytest.raises(openai.APITimeoutError):
            await client2.chat_completion("pro", [{"role": "user", "content": "hi"}])

    asyncio.run(_run_fallback())


# =============================================================================
# Wave 3 Core Loop Hotfixes (b0003) Regression Tests
# =============================================================================


def test_w3_graceful_deadline_exit_and_honest_error_bubbling(
    tmp_path: pathlib.Path,
    mock_env: Any,
    monkeypatch: pytest.MonkeyPatch,
):
    req = httpx.Request("POST", "https://api.genai.vnpt.vn/llm/v1/chat/completions")

    async def _run() -> None:
        # 1) Pre-loop guard: remaining <= 15s exits cleanly with stop_reason="time_budget"
        llm_guard = FakeLLMClient([])
        ctx_guard = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "w3_guard15",
            llm_client=llm_guard,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=FakeVerifier(),
            time_budget_sec=14.0,
        ).run("Near deadline", mock_env, ctx_guard)
        assert ctx_guard.metadata["stop_reason"] == "time_budget"
        assert ctx_guard.metadata["finished"] is False
        assert llm_guard.calls == []

        # 2) APITimeoutError & TimeoutError when remaining <= 15s exit gracefully (no crash)
        for label, exc in (
            ("api_timeout_near_end", openai.APITimeoutError(request=req)),
            ("builtin_timeout_near_end", TimeoutError("deadline reached")),
        ):
            clock = {"now": 1000.0}
            monkeypatch.setattr("track2_harness.agent.time.monotonic", lambda: clock["now"])

            class ClockAdvancingLLM(FakeLLMClient):
                async def chat_completion(
                    self, tier: str, messages: list[dict[str, Any]], **kwargs: Any
                ) -> Any:
                    # Start with 20s left (>15s), advance 8s during call -> 12s left (<=15s)
                    clock["now"] += 8.0
                    raise exc

            ctx = FakeContext()
            await VNPTAgent(
                logs_dir=tmp_path / label,
                llm_client=ClockAdvancingLLM([]),
                bootstrapper=FakeBootstrapper(),
                shell_tool=FakeShellTool(),
                verifier=FakeVerifier(),
                time_budget_sec=20.0,
            ).run("Deadline timeout", mock_env, ctx)
            assert ctx.metadata["stop_reason"] == "time_budget", label
            assert ctx.metadata["finished"] is False, label
            assert (tmp_path / label / "trajectory.json").is_file()

        # 3) Mid-run APITimeoutError (>15s left) MUST still bubble honestly
        clock_mid = {"now": 2000.0}
        monkeypatch.setattr("track2_harness.agent.time.monotonic", lambda: clock_mid["now"])
        ctx_mid = FakeContext()
        with pytest.raises(openai.APITimeoutError):
            await VNPTAgent(
                logs_dir=tmp_path / "w3_mid_timeout",
                llm_client=FakeLLMClient([openai.APITimeoutError(request=req)]),
                bootstrapper=FakeBootstrapper(),
                shell_tool=FakeShellTool(),
                verifier=FakeVerifier(),
                time_budget_sec=300.0,
            ).run("Mid-run timeout", mock_env, ctx_mid)

        # 4) RateLimitError even when remaining <= 15s MUST still bubble honestly
        clock_rl = {"now": 3000.0}
        monkeypatch.setattr("track2_harness.agent.time.monotonic", lambda: clock_rl["now"])

        class NearEndRateLimitLLM(FakeLLMClient):
            async def chat_completion(
                self, tier: str, messages: list[dict[str, Any]], **kwargs: Any
            ) -> Any:
                clock_rl["now"] += 10.0  # remaining becomes 10s <= 15s
                raise openai.RateLimitError(
                    "429", response=httpx.Response(429, request=req), body=None
                )

        with pytest.raises(openai.RateLimitError):
            await VNPTAgent(
                logs_dir=tmp_path / "w3_near_rl",
                llm_client=NearEndRateLimitLLM([]),
                bootstrapper=FakeBootstrapper(),
                shell_tool=FakeShellTool(),
                verifier=FakeVerifier(),
                time_budget_sec=20.0,
            ).run("Near-end 429", mock_env, FakeContext())

    asyncio.run(_run())


def test_w3_gui_fast_routing_unit_and_loop(tmp_path: pathlib.Path, mock_env: Any):
    # Pure select_turn_tier checks
    for fast_act in ("scroll", "type_text", "wait"):
        assert select_turn_tier(
            step=3,
            consecutive_errors=0,
            repeated_call_streak=0,
            last_finish_rejected=False,
            gui_stuck_or_loop=False,
            last_turn_had_gui_screenshot=True,
            last_gui_action=fast_act,
        ) == ("swift", None), fast_act

    for precision_act in (
        "screenshot",
        "zoom",
        "key",
        "click",
        "double_click",
        "drag",
        "triple_click",
        "clear_and_type",
        None,
    ):
        assert select_turn_tier(
            step=3,
            consecutive_errors=0,
            repeated_call_streak=0,
            last_finish_rejected=False,
            gui_stuck_or_loop=False,
            last_turn_had_gui_screenshot=True,
            last_gui_action=precision_act,
        ) == ("pro", None), precision_act

    assert select_turn_tier(
        step=3,
        consecutive_errors=0,
        repeated_call_streak=0,
        last_finish_rejected=False,
        gui_stuck_or_loop=False,
        last_turn_had_gui_screenshot=True,
        last_gui_action="scroll",
        last_gui_screen_diff_pct=15.0,
    ) == ("pro", None)
    assert select_turn_tier(
        step=3,
        consecutive_errors=0,
        repeated_call_streak=0,
        last_finish_rejected=False,
        gui_stuck_or_loop=False,
        last_turn_had_gui_screenshot=True,
        last_gui_action="scroll",
        last_gui_screen_diff_pct=14.9,
    ) == ("swift", None)

    # Escalation conditions always override fast-routing to pro/medium
    assert select_turn_tier(
        step=3,
        consecutive_errors=0,
        repeated_call_streak=0,
        last_finish_rejected=False,
        gui_stuck_or_loop=True,
        last_turn_had_gui_screenshot=True,
        last_gui_action="scroll",
    ) == ("pro", "medium")

    # End-to-end agent loop tracks last_gui_action per turn
    class SequenceGuiTool:
        def __init__(self, mode: str) -> None:
            self.mode = mode
            self.calls = 0

        async def act(self, env: Any, **kwargs: Any) -> ToolResult:
            self.calls += 1
            img = ImagePayload(media_type="image/png", base64_data="E" * 80, width=10, height=10)
            stuck = kwargs.get("action") == "wait"
            return ToolResult(
                output=f"gui:{kwargs.get('action')}",
                images=(img,),
                metadata={"screen_changed": not stuck, "loop_detected": stuck},
            )

    async def _run() -> None:
        llm = FakeLLMClient(
            [
                # Step 1 (pro/medium): scroll -> Step 2 should route to swift/None
                _make_resp(tool_calls=[("g1", "gui_action", {"action": "scroll", "direction": "down"})]),
                # Step 2 (swift/None): click -> Step 3 should route to pro/None
                _make_resp(tool_calls=[("g2", "gui_action", {"action": "click", "x_norm": 500, "y_norm": 500})]),
                # Step 3 (pro/None): type_text -> Step 4 should route to swift/None
                _make_resp(tool_calls=[("g3", "gui_action", {"action": "type_text", "text": "hi"})]),
                # Step 4 (swift/None): zoom -> Step 5 should route to pro/None
                _make_resp(tool_calls=[("g4", "gui_action", {"action": "zoom", "crop_box": [0, 0, 500, 500]})]),
                # Step 5 (pro/None): wait with loop_detected=True -> Step 6 escalates to pro/medium
                _make_resp(tool_calls=[("g5", "gui_action", {"action": "wait"})]),
                # Step 6 (pro/medium): finish
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
            ]
        )
        ctx = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "w3_gui_fast",
            llm_client=llm,
            bootstrapper=FakeBootstrapper(gui_mode="http"),
            shell_tool=FakeShellTool(),
            skill_store=FakeSkillStore(),
            verifier=FakeVerifier(),
            gui_tool_factory=SequenceGuiTool,
            enable_pre_finish_audit=False,
        ).run("GUI fast routing", mock_env, ctx)

        got = [(c["tier"], c["reasoning_effort"]) for c in llm.calls]
        assert got == [
            ("pro", "medium"),
            ("swift", None),
            ("pro", None),
            ("swift", None),
            ("pro", None),
            ("pro", "medium"),
        ]
        assert ctx.metadata["finished"] is True

    asyncio.run(_run())


def test_w3_loop_detectors_turn_repeat_dedup_and_shell_stall(
    tmp_path: pathlib.Path,
    mock_env: Any,
):
    async def _run() -> None:
        # 1) Multi-call turn repeat (8 inspect_image calls repeated across turns)
        class QuietVisionTool:
            async def inspect_image(
                self, env: Any, path: str, page: int = 1, crop_box: Any = None
            ) -> ToolResult:
                return ToolResult(output=f"viewed {path} p{page}")

        eight_calls = [
            (f"v{i}", "inspect_image", {"path": f"/app/files/img_{i}.png", "page": 1})
            for i in range(1, 9)
        ]
        llm_turn_rep = FakeLLMClient(
            [
                _make_resp(tool_calls=[("s1", "run_shell", {"command": "ls /app/files"})]),
                _make_resp(tool_calls=eight_calls),  # initial turn (streak=0)
                _make_resp(tool_calls=eight_calls),  # repeat #1 (streak=1)
                _make_resp(tool_calls=eight_calls),  # repeat #2 (streak=2)
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
            ]
        )
        await VNPTAgent(
            logs_dir=tmp_path / "w3_turn_repeat",
            llm_client=llm_turn_rep,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            vision_tool=QuietVisionTool(),
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
        ).run("Inspect 8 images", mock_env, FakeContext())

        assert [(c["tier"], c["reasoning_effort"]) for c in llm_turn_rep.calls] == [
            ("pro", "medium"),
            ("swift", None),
            ("swift", None),
            ("swift", None),
            ("pro", "medium"),
        ]

        # 2) dedup_of_call (DUPLICATE OUTPUT) escalation across 2 consecutive turns
        shell_dedup = FakeShellTool(
            results=[
                ToolResult(output="[exit_code=0]\nfirst", metadata={"exit_code": 0}),
                ToolResult(
                    output="[exit_code=0]\n[DUPLICATE OUTPUT]",
                    metadata={"dedup_of_call": 1, "exit_code": 0},
                ),
                ToolResult(
                    output="[exit_code=0]\n[DUPLICATE OUTPUT]",
                    metadata={"dedup_of_call": 1, "exit_code": 0},
                ),
                ToolResult(output="[exit_code=0]\nfiltered ok", metadata={"exit_code": 0}),
            ]
        )
        llm_dedup = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "cat /tmp/a"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "cat /tmp/b"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "cat /tmp/c"})]),
                # Escalated to pro/medium! Runs non-dedup command -> resets streak
                _make_resp(tool_calls=[("c4", "run_shell", {"command": "grep key /tmp/a"})]),
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
            ]
        )
        await VNPTAgent(
            logs_dir=tmp_path / "w3_dedup",
            llm_client=llm_dedup,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell_dedup,
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
        ).run("Dedup test", mock_env, FakeContext())

        assert [(c["tier"], c["reasoning_effort"]) for c in llm_dedup.calls] == [
            ("pro", "medium"),
            ("swift", None),
            ("swift", None),
            ("pro", "medium"),
            ("swift", None),
        ]

        # 3) shell_fail_streak >= 3: 404 / curl (52) / empty-reply -> pro/medium + strategy note
        # Also verify non-run_shell turn does NOT reset streak, and clean run_shell DOES reset.
        shell_404 = FakeShellTool(
            results=[
                ToolResult(output="[exit_code=0]\nok", is_error=False),
                ToolResult(output="[exit_code=0]\nHTTP Error 404: Not Found", is_error=False),
                ToolResult(output="[exit_code=0]\n{\"status\": 404, \"msg\": \"Không tìm thấy\"}", is_error=False),
                ToolResult(output="[exit_code=0]\ncurl: (52) Empty reply from server", is_error=False),
                ToolResult(output="[exit_code=0]\n<form action='/real'>ok</form>", is_error=False),
            ]
        )
        llm_404 = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo start"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "curl http://erp.local/p1"})]),
                _make_resp(tool_calls=[("k1", "load_skill", {"name": "web_cookie_erp"})]),  # non-shell preserves streak=1
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "curl http://erp.local/p2"})]),
                _make_resp(tool_calls=[("c4", "run_shell", {"command": "curl http://erp.local/p3"})]),
                # Step 6 MUST be pro/medium and receive [STRATEGY SWITCH] in last tool message
                _make_resp(tool_calls=[("c5", "run_shell", {"command": "curl http://erp.local/home"})]),
                # Step 7 returns to swift/None (streak reset)
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
            ]
        )
        await VNPTAgent(
            logs_dir=tmp_path / "w3_shell_404",
            llm_client=llm_404,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell_404,
            skill_store=FakeSkillStore(),
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
        ).run("404 probe stall", mock_env, FakeContext())

        assert [(c["tier"], c["reasoning_effort"]) for c in llm_404.calls] == [
            ("pro", "medium"),
            ("swift", None),
            ("swift", None),
            ("swift", None),
            ("swift", None),
            ("pro", "medium"),
            ("swift", None),
        ]
        step6_last_tool = llm_404.calls[5]["messages"][-1]
        assert step6_last_tool["role"] == "tool"
        assert "[STRATEGY SWITCH]" in step6_last_tool["content"]

        # 4) shell_fail_streak >= 3 on repeated identical 60-char prefix returning (no output)
        shared_prefix = "curl -s http://erp.local/api/v1/orders/search/pending?filter="
        assert len(shared_prefix) >= 60
        shell_empty = FakeShellTool(
            results=[
                ToolResult(output="[exit_code=0]\n(no output)", is_error=False),
                ToolResult(output="[exit_code=0]\n(no output)", is_error=False),
                ToolResult(output="[exit_code=0]\n(no output)", is_error=False),
                ToolResult(output="[exit_code=0]\n(no output)", is_error=False),
            ]
        )
        llm_empty = FakeLLMClient(
            [
                _make_resp(tool_calls=[("e1", "run_shell", {"command": shared_prefix + "a"})]),  # seeds prefix
                _make_resp(tool_calls=[("e2", "run_shell", {"command": shared_prefix + "b"})]),  # streak=1
                _make_resp(tool_calls=[("e3", "run_shell", {"command": shared_prefix + "c"})]),  # streak=2
                _make_resp(tool_calls=[("e4", "run_shell", {"command": shared_prefix + "d"})]),  # streak=3 -> escalate
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
            ]
        )
        await VNPTAgent(
            logs_dir=tmp_path / "w3_shell_empty",
            llm_client=llm_empty,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell_empty,
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
        ).run("Empty output stall", mock_env, FakeContext())

        assert [(c["tier"], c["reasoning_effort"]) for c in llm_empty.calls] == [
            ("pro", "medium"),
            ("swift", None),
            ("swift", None),
            ("swift", None),
            ("pro", "medium"),
        ]
        assert "[STRATEGY SWITCH]" in llm_empty.calls[4]["messages"][-1]["content"]

    asyncio.run(_run())


def test_w3_gate1_codex_p2_and_gate2_double_finish_and_mutation_summary(
    tmp_path: pathlib.Path,
    mock_env: Any,
):
    async def _run() -> None:
        # 1) Double finish_task in same turn is held (no bypass) + 0-mutation audit warning
        verifier_dup = FakeVerifier()
        llm_dup = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                # Step 4 on swift: emits TWO finish_task calls in the same turn!
                _make_resp(
                    tool_calls=[
                        ("f1", "finish_task", {"summary": "first"}),
                        ("f2", "finish_task", {"summary": "bypass attempt"}),
                    ]
                ),
                # Step 5 MUST be pro/medium!
                _make_resp(tool_calls=[("f3", "finish_task", {"summary": "audited"})]),
            ]
        )
        ctx_dup = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "w3_double_finish",
            llm_client=llm_dup,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=verifier_dup,
            max_steps=16,
            time_budget_sec=550.0,
            token_budget_per_task=100_000,
            enable_fresh_critic=False,
        ).run("Double finish test", mock_env, ctx_dup)

        assert [c["tier"] for c in llm_dup.calls] == ["pro", "swift", "swift", "swift", "pro"]
        assert llm_dup.calls[4]["reasoning_effort"] == "medium"
        assert verifier_dup.summaries == ["first", "audited"]
        step5_msgs = llm_dup.calls[4]["messages"]
        assert "[EXTERNAL MUTATIONS RECORDED: 0]" in step5_msgs[-2]["content"]
        assert "POST/submit/reply/close" in step5_msgs[-2]["content"]
        assert step5_msgs[-1]["content"] == "[PRE-FINISH AUDIT] Pending senior audit before finishing."
        assert ctx_dup.metadata["pre_finish_audit_used"] is True
        assert ctx_dup.metadata["finished"] is True
        assert ctx_dup.metadata["finish_rejections"] == 0

        # 2) Codex P2: exit_code=0 with HTTP 400 / {"ok": false} / STATUS 500 keeps sticky pre_commit
        for label, bad_out in (
            ("http400", "[exit_code=0]\nHTTP 400 Bad Request"),
            ("ok_false", '[exit_code=0]\n{"ok": false, "error": "invalid_field"}'),
            ("status500", "[exit_code=0]\nSTATUS 500 internal error"),
            ("http_eq_422", "[exit_code=0]\nhttp=422 unprocessable"),
        ):
            shell_p2 = FakeShellTool(
                results=[
                    ToolResult(output="[exit_code=0]\nls ok", is_error=False),
                    # Sticky turn 1 mutation returns exit 0 (is_error=False) BUT body has HTTP error
                    ToolResult(output=bad_out, is_error=False),
                    # Sticky turn 2 mutation genuinely succeeds
                    ToolResult(output='[exit_code=0]\n{"ok": true, "id": 77}', is_error=False),
                ]
            )
            llm_p2 = FakeLLMClient(
                [
                    _make_resp(tool_calls=[("c1", "run_shell", {"command": "ls"})]),
                    _make_resp(
                        tool_calls=[
                            ("c2", "run_shell", {"command": "curl -X POST http://mail.local/send -d '{}'"})
                        ]
                    ),
                    # Sticky turn 1 (pro): soft HTTP failure -> MUST NOT release sticky!
                    _make_resp(
                        tool_calls=[
                            ("c3", "run_shell", {"command": "curl -X POST http://mail.local/send -d 'bad'"})
                        ]
                    ),
                    # Sticky turn 2 (pro): MUST still be pro/medium with [PRE-COMMIT FINAL TURN]
                    _make_resp(
                        tool_calls=[
                            ("c4", "run_shell", {"command": "curl -X POST http://mail.local/send -d 'good'"})
                        ]
                    ),
                    # Step 5 (swift): triggers Gate 2 -> MUST report 1 succeeded mutation (NOT the failed one!)
                    _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
                    # Step 6 (pro): confirms finish
                    _make_resp(tool_calls=[("f2", "finish_task", {"summary": "final"})]),
                ]
            )
            ctx_p2 = FakeContext()
            await VNPTAgent(
                logs_dir=tmp_path / f"w3_p2_{label}",
                llm_client=llm_p2,
                bootstrapper=FakeBootstrapper(),
                shell_tool=shell_p2,
                verifier=FakeVerifier(),
                max_steps=16,
                time_budget_sec=550.0,
                token_budget_per_task=100_000,
                enable_fresh_critic=False,
            ).run("Submit order", mock_env, ctx_p2)

            assert [c["tier"] for c in llm_p2.calls] == [
                "pro", "swift", "pro", "pro", "swift", "pro"
            ], label
            assert "[PRE-COMMIT FINAL TURN]" in llm_p2.calls[3]["messages"][-1]["content"], label
            audit_msg = llm_p2.calls[5]["messages"][-1]["content"]
            assert "[EXTERNAL MUTATIONS RECORDED: 1 succeeded]" in audit_msg, label
            assert "mail.local/send -d 'good'" in audit_msg, label
            assert "mail.local/send -d 'bad'" not in audit_msg, label
            assert "g=0" in audit_msg, label
            assert ctx_p2.metadata["finished"] is True, label

        # 3) Wrap-up nudge triggers at steps_left <= 6 and >= 80% token budget
        llm_nudge = FakeLLMClient(
            [
                _make_resp(
                    tool_calls=[("c1", "run_shell", {"command": "echo 1"})],
                    prompt_tokens=700,
                    completion_tokens=100,  # 800 / 1000 == 80%
                ),
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
            ]
        )
        ctx_nudge = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "w3_nudge_80pct",
            llm_client=llm_nudge,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=FakeVerifier(),
            max_steps=20,
            token_budget_per_task=1_000,
        ).run("Budget 80%", mock_env, ctx_nudge)
        assert ctx_nudge.metadata["wrapup_nudge_sent"] is True
        assert "[BUDGET WARNING]" in llm_nudge.calls[1]["messages"][-1]["content"]

    asyncio.run(_run())


def test_w3_llm_client_attempts_pro_timeout_cap_and_10s_fallback(
    monkeypatch: pytest.MonkeyPatch,
):
    req = httpx.Request("POST", "https://example.test/v1/chat/completions")

    async def _fake_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)

    async def _run() -> None:
        # 1) effective_attempts == 2 when < 120s left vs 4 when >= 120s left
        seen_attempts: list[dict[str, Any]] = []

        async def _always_503(**kw: Any) -> Any:
            seen_attempts.append(kw)
            raise openai.APIStatusError(
                "503", response=httpx.Response(503, request=req), body=None
            )

        client = VNPTLLMClient(
            api_key="k",
            base_url="https://example.test/v1",
            registry=VNPTModelRegistry(flash="f", swift="s", pro="p"),
            max_attempts=4,
            client=SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=_always_503))
            ),
        )
        with pytest.raises(openai.APIStatusError):
            await client.chat_completion(
                "swift",
                [{"role": "user", "content": "hi"}],
                deadline_ts=time.monotonic() + 90.0,
            )
        assert len(seen_attempts) == 2

        seen_attempts.clear()
        with pytest.raises(openai.APIStatusError):
            await client.chat_completion(
                "swift",
                [{"role": "user", "content": "hi"}],
                deadline_ts=time.monotonic() + 200.0,
            )
        assert len(seen_attempts) == 4

        # 2) v-pro timeout capped at 45.0s for reasoning_effort in (None, "low"), uncapped for "medium"
        seen_timeouts: list[tuple[str, float]] = []

        async def _record_timeout(**kw: Any) -> Any:
            seen_timeouts.append((kw["model"], float(kw["timeout"])))
            return _make_resp(content="ok")

        client_to = VNPTLLMClient(
            api_key="k",
            base_url="https://example.test/v1",
            registry=VNPTModelRegistry(flash="f", swift="s", pro="p"),
            client=SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=_record_timeout))
            ),
        )
        await client_to.chat_completion(
            "pro",
            [{"role": "user", "content": "hi"}],
            reasoning_effort=None,
            timeout_sec=60.0,
            deadline_ts=time.monotonic() + 300.0,
        )
        await client_to.chat_completion(
            "pro",
            [{"role": "user", "content": "hi"}],
            reasoning_effort="low",
            timeout_sec=60.0,
            deadline_ts=time.monotonic() + 300.0,
        )
        await client_to.chat_completion(
            "pro",
            [{"role": "user", "content": "hi"}],
            reasoning_effort="medium",
            timeout_sec=60.0,
            deadline_ts=time.monotonic() + 300.0,
        )
        assert seen_timeouts == [("p", 45.0), ("p", 45.0), ("p", 60.0)]

        # 3) Fallback allowed when >= 10s left (with 45s cap preserved for pro/None), skipped when < 10s
        fb_calls: list[dict[str, Any]] = []

        async def _pro_timeout_swift_ok(**kw: Any) -> Any:
            fb_calls.append(kw)
            if kw["model"] == "p":
                raise openai.APITimeoutError(request=req)
            return _make_resp(content="fb_ok")

        client_fb = VNPTLLMClient(
            api_key="k",
            base_url="https://example.test/v1",
            registry=VNPTModelRegistry(flash="f", swift="s", pro="p"),
            max_attempts=4,
            client=SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=_pro_timeout_swift_ok))
            ),
        )
        # >= 10s left (< 120s left -> 2 attempts on pro + 1 fallback swift with <= 45s timeout)
        resp = await client_fb.chat_completion(
            "pro",
            [{"role": "user", "content": "hi"}],
            reasoning_effort=None,
            timeout_sec=60.0,
            deadline_ts=time.monotonic() + 80.0,
        )
        assert resp.choices[0].message.content == "fb_ok"
        assert [c["model"] for c in fb_calls] == ["p", "p", "s"]
        assert all(float(c["timeout"]) <= 45.0 for c in fb_calls)

        # < 10s left -> fallback SKIPPED (no swift call, APITimeoutError bubbles directly)
        fb_calls.clear()
        with pytest.raises(openai.APITimeoutError):
            await client_fb.chat_completion(
                "pro",
                [{"role": "user", "content": "hi"}],
                reasoning_effort=None,
                timeout_sec=60.0,
                deadline_ts=time.monotonic() + 7.0,
            )
        assert [c["model"] for c in fb_calls] == ["p", "p"]

    asyncio.run(_run())


def test_w3_compactor_defaults():
    comp = ContextCompactor()
    assert comp.keep_recent_tools == 3
    assert comp.max_old_chars == 700
    assert comp.keep_recent_images == 2
    assert comp.summarize_threshold_tokens == 18_000
    assert comp.hard_summarize_threshold_tokens == 19_000
    assert comp.keep_turns == 5
    assert comp.max_llm_summaries == 2
    assert comp.enable_pinned_facts is True
    assert comp.llm_summary_count == 0
    assert comp.last_compaction_event is None


# =============================================================================
# Pha 1: Working memory 8K-12K, tightened mutation guard & fresh-context critic
# =============================================================================


def test_p1_working_memory_defaults_tombstone_and_scratchpad():
    comp = ContextCompactor()
    assert comp.keep_recent_tools == 3
    assert comp.max_old_chars == 700
    assert comp.keep_recent_images == 2
    assert comp.summarize_threshold_tokens == 18_000
    assert comp.hard_summarize_threshold_tokens == 19_000
    assert comp.keep_turns == 5
    assert comp.max_llm_summaries == 2
    assert comp.enable_pinned_facts is True
    assert comp.llm_summary_count == 0

    # Tombstone preserves /tmp/run_shell_... path for both str and list[dict] tool outputs
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "task"},
        {
            "role": "tool",
            "tool_call_id": "t1",
            "content": "[exit_code=0 | full output: /tmp/run_shell_abc123.txt]\n" + ("X" * 800),
        },
        {
            "role": "tool",
            "tool_call_id": "t2",
            "content": [
                {
                    "type": "text",
                    "text": "[saved /tmp/run_shell_list99.log]\n" + ("Y" * 800),
                }
            ],
        },
        {"role": "tool", "tool_call_id": "t3", "content": "S" * 600},
        {"role": "tool", "tool_call_id": "t4", "content": "Z" * 800},
        {"role": "tool", "tool_call_id": "t5", "content": "recent-1"},
        {"role": "tool", "tool_call_id": "t6", "content": "recent-2"},
    ]
    masked = mask_old_observations(msgs)
    assert "file: /tmp/run_shell_abc123.txt" in masked[2]["content"]
    assert "file: /tmp/run_shell_list99.log" in masked[3]["content"]
    assert masked[4]["content"] == "S" * 600  # <= max_old_chars=700 stays verbatim
    assert masked[5]["content"] == "Z" * 800  # keep_recent=3 protects t4..t6
    assert masked[6]["content"] == "recent-1"
    assert masked[7]["content"] == "recent-2"

    # Legacy [CONTEXT SUMMARY] is recognized and replaced with [WORKING SCRATCHPAD]
    conv: list[dict[str, Any]] = [
        {"role": "system", "content": "sys"},
        {
            "role": "user",
            "content": (
                "ORIGINAL_TASK_TEXT\n\n[CONTEXT SUMMARY]\n"
                "OLD_FACT=42\n[/CONTEXT SUMMARY]"
            ),
        },
    ]
    for i in range(6):
        conv.append(
            {
                "role": "assistant",
                "content": f"step {i}",
                "tool_calls": [
                    {
                        "id": f"c_{i}",
                        "type": "function",
                        "function": {"name": "run_shell", "arguments": "{}"},
                    }
                ],
            }
        )
        conv.append(
            {
                "role": "tool",
                "tool_call_id": f"c_{i}",
                "content": ("A" * 800) if i < 5 else ("B" * 52_000),
            }
        )

    async def _run() -> None:
        seen_prompts: list[str] = []

        async def fake_summarizer(txt: str) -> str:
            seen_prompts.append(txt)
            return "VERIFIED_IDS_NUMBERS: id=42\nREAD_FILES_AND_TABLES: none\nFILES: /app/out.csv\nMUTATIONS_DONE: none\nNEXT_STEP: finish"

        out = await comp.compact_with_llm(conv, summarizer=fake_summarizer)
        assert len(seen_prompts) == 1
        assert comp.llm_summary_count == 1
        assert len(out) == 12
        assert "OLD_FACT=42" in seen_prompts[0]
        assert out[0]["content"] == "sys"
        assert "ORIGINAL_TASK_TEXT" in out[1]["content"]
        assert "[WORKING SCRATCHPAD]" in out[1]["content"]
        assert "[CONTEXT SUMMARY]" not in out[1]["content"]
        # Atomic tool_calls <-> tool pairing preserved
        for idx, m in enumerate(out):
            if m["role"] == "tool":
                assert out[idx - 1]["role"] in ("assistant", "tool")

    asyncio.run(_run())


def test_p1_large_shell_output_offload_via_flash(tmp_path: pathlib.Path, mock_env: Any):
    big_out = (
        "[exit_code=0 | full output: /tmp/run_shell_big01.txt]\n"
        + ("row_id=101 amount=55000\n" * 600)
    )
    assert len(big_out) > 12_000

    async def _run() -> None:
        # 1) Normal offload when context > 12_000 and shell output > 12_000 (output_kind="text")
        shell_ok = FakeShellTool(
            results=[
                ToolResult(output="[exit_code=0]\ninit ok", is_error=False),
                ToolResult(
                    output=big_out,
                    is_error=False,
                    metadata={
                        "exit_code": 0,
                        "saved_path": "/tmp/run_shell_big01.txt",
                        "output_kind": "text",
                    },
                ),
            ]
        )
        llm_ok = FakeLLMClient(
            [
                # Step 1 reports prompt_tokens=13_000 so est > 12_000 on Step 2
                _make_resp(
                    tool_calls=[("c1", "run_shell", {"command": "ls"})],
                    prompt_tokens=13_000,
                    completion_tokens=20,
                ),
                # Step 2 (swift) calls shell returning > 12_000 chars -> triggers v-flash digest
                _make_resp(
                    tool_calls=[("c2", "run_shell", {"command": "cat /app/big.csv"})],
                    prompt_tokens=13_100,
                    completion_tokens=20,
                ),
                # v-flash offload call
                _make_resp(
                    content="- total rows: 600\n- key: row_id=101 amount=55000",
                    tool_calls=[],
                    finish_reason="stop",
                    prompt_tokens=600,
                    completion_tokens=40,
                ),
                # Step 3 finishes
                _make_resp(
                    tool_calls=[("f1", "finish_task", {"summary": "done"})],
                    prompt_tokens=13_200,
                    completion_tokens=20,
                ),
            ]
        )
        ctx_ok = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "p1_offload_ok",
            llm_client=llm_ok,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell_ok,
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
        ).run("Analyze big csv", mock_env, ctx_ok)

        assert llm_ok.calls[2]["tier"] == "flash"
        assert ctx_ok.metadata["doc_offload_count"] == 1
        assert ctx_ok.metadata["model_tier_counts"]["flash"] == 1
        step3_tool_msg = llm_ok.calls[3]["messages"][-1]["content"]
        assert "[v-flash digest | full output saved at /tmp/run_shell_big01.txt" in step3_tool_msg
        assert "row_id=101 amount=55000" in step3_tool_msg
        assert len(step3_tool_msg) < 1_000

        # 2) TimeoutError during optional offload falls back cleanly to original output
        shell_to = FakeShellTool(
            results=[
                ToolResult(output="[exit_code=0]\ninit ok", is_error=False),
                ToolResult(output=big_out, is_error=False, metadata={"output_kind": "text"}),
            ]
        )
        llm_to = FakeLLMClient(
            [
                _make_resp(
                    tool_calls=[("c1", "run_shell", {"command": "ls"})],
                    prompt_tokens=13_000,
                    completion_tokens=20,
                ),
                _make_resp(
                    tool_calls=[("c2", "run_shell", {"command": "cat /app/big.csv"})],
                    prompt_tokens=13_100,
                    completion_tokens=20,
                ),
                TimeoutError("flash timed out"),
                _make_resp(
                    tool_calls=[("f1", "finish_task", {"summary": "done"})],
                    prompt_tokens=13_200,
                    completion_tokens=20,
                ),
            ]
        )
        ctx_to = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "p1_offload_timeout",
            llm_client=llm_to,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell_to,
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
        ).run("Analyze big csv", mock_env, ctx_to)

        assert ctx_to.metadata["doc_offload_count"] == 0
        assert ctx_to.metadata["finished"] is True
        assert llm_to.calls[3]["messages"][-1]["content"] == big_out

    asyncio.run(_run())


def test_p2a_http_mutation_tightening():
    from track2_harness.agent import _is_external_http_mutation

    # 1) File-write-only heredoc without execution -> False
    write_only = (
        "cat <<'EOF' > /tmp/helper.py\n"
        "import urllib.request\n"
        "def post_form(url, data):\n"
        "    req = urllib.request.Request(url, data=data, method='POST')\n"
        "    return urllib.request.urlopen(req).read()\n"
        "URL = 'http://shop.local:8080/erp'\n"
        "EOF\n"
    )
    assert _is_external_http_mutation(write_only) is False

    # 2) Inline Python defining uncalled `def post_form(...)` while only calling `get_html()` -> False
    uncalled_helper = (
        "python3 - <<'EOF'\n"
        "import urllib.request\n"
        "def post_form(url, data):\n"
        "    req = urllib.request.Request(url, data=data, method='POST')\n"
        "    return urllib.request.urlopen(req).read()\n"
        "def get_html(url):\n"
        "    return urllib.request.urlopen(url).read().decode()\n"
        "print(get_html('http://shop.local:8080/erp'))\n"
        "EOF\n"
    )
    assert _is_external_http_mutation(uncalled_helper) is False

    # 3) Direct call to `post_form(...)` -> True
    direct_call = uncalled_helper.replace(
        "print(get_html('http://shop.local:8080/erp'))",
        "print(post_form('http://shop.local:8080/erp', b'x=1'))",
    )
    assert _is_external_http_mutation(direct_call) is True

    # 4) Transitive call: `get_html` calls `post_form(...)` -> True
    transitive_call = (
        "python3 - <<'EOF'\n"
        "import urllib.request\n"
        "def post_form(url, data):\n"
        "    return urllib.request.Request(url, data=data)\n"
        "def run_all():\n"
        "    return post_form('http://shop.local:8080/erp', b'a=1')\n"
        "run_all()\n"
        "EOF\n"
    )
    assert _is_external_http_mutation(transitive_call) is True

    # 5) Top-level Request(..., data=...) and curl -X POST -> True
    assert (
        _is_external_http_mutation(
            "python3 - <<'EOF'\n"
            "import urllib.request\n"
            "urllib.request.Request('http://shop.local:8080/erp', data=b'k=v')\n"
            "EOF\n"
        )
        is True
    )
    assert _is_external_http_mutation("curl -X POST http://shop.local:8080/erp") is True


def test_p2b_fresh_critic_pass_and_fail(tmp_path: pathlib.Path, mock_env: Any):
    async def _run() -> None:
        # Case A: PASS -> clean 2-message prompt, finishes immediately
        llm_pass = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "all done"})]),
                # Fresh critic call on v-pro
                _make_resp(
                    content=(
                        '```json\n'
                        '{"verdict": "PASS", "checks": [{"criterion": "output", '
                        '"status": "PASS", "evidence": "VERIFY_OK"}], "fix_instructions": ""}\n'
                        '```'
                    ),
                    tool_calls=[],
                    finish_reason="stop",
                    prompt_tokens=320,
                    completion_tokens=45,
                ),
            ]
        )
        ctx_pass = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "p2b_pass",
            llm_client=llm_pass,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=FakeVerifier(),
            max_steps=16,
            time_budget_sec=550.0,
            token_budget_per_task=100_000,
            enable_conditional_critic_gate=False,
        ).run("Write report", mock_env, ctx_pass)

        assert len(llm_pass.calls) == 5
        critic_call = llm_pass.calls[4]
        assert critic_call["tier"] == "pro"
        assert critic_call["reasoning_effort"] == "medium"
        assert critic_call["tools"] is None
        assert len(critic_call["messages"]) == 2
        assert [m["role"] for m in critic_call["messages"]] == ["system", "user"]
        assert "echo 1" not in critic_call["messages"][1]["content"]
        assert ctx_pass.metadata["fresh_critic_used"] is True
        assert ctx_pass.metadata["fresh_critic_verdict"] == "PASS"
        assert ctx_pass.metadata["fresh_critic_prompt_tokens"] == 320
        assert ctx_pass.metadata["fresh_critic_duration_sec"] is not None
        assert ctx_pass.metadata["finished"] is True
        assert ctx_pass.metadata["stop_reason"] == "finished"

        # Case B: FAIL -> blocks same-turn double finish_task, routes 2 turns to v-pro
        # with fix_instructions + executed_mutations anti-duplicate warning
        verifier_fail = FakeVerifier()
        llm_fail = FakeLLMClient(
            [
                _make_resp(
                    tool_calls=[
                        ("c1", "run_shell", {"command": "curl -X POST http://mail.local/send -d 'ok=1'"})
                    ]
                ),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo step2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo step3"})]),
                # Step 4 (swift): double finish_task attempt -> critic FAIL holds BOTH!
                _make_resp(
                    tool_calls=[
                        ("f1", "finish_task", {"summary": "draft"}),
                        ("f2", "finish_task", {"summary": "bypass"}),
                    ]
                ),
                # Fresh critic returns FAIL
                _make_resp(
                    content=json.dumps(
                        {
                            "verdict": "FAIL",
                            "checks": [
                                {
                                    "criterion": "date_format",
                                    "status": "FAIL",
                                    "evidence": "Found DD/MM/YYYY instead of YYYY-MM-DD",
                                }
                            ],
                            "fix_instructions": "Convert date column in /app/output/report.csv to YYYY-MM-DD.",
                        }
                    ),
                    tool_calls=[],
                    finish_reason="stop",
                    prompt_tokens=410,
                    completion_tokens=60,
                ),
                # Sticky turn 1 (pro): fixes output
                _make_resp(tool_calls=[("c4", "run_shell", {"command": "echo fixed"})]),
                # Sticky turn 2 (pro): finishes
                _make_resp(tool_calls=[("f3", "finish_task", {"summary": "fixed"})]),
            ]
        )
        ctx_fail = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "p2b_fail",
            llm_client=llm_fail,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=verifier_fail,
            max_steps=16,
            time_budget_sec=550.0,
            token_budget_per_task=100_000,
            enable_conditional_critic_gate=False,
        ).run("Send email and write report", mock_env, ctx_fail)

        assert [c["tier"] for c in llm_fail.calls] == [
            "pro", "swift", "swift", "swift", "pro", "pro", "pro"
        ]
        # Second finish_task in step 4 did NOT bypass critic to verifier
        assert verifier_fail.summaries == ["draft", "fixed"]
        step4_f1_out = llm_fail.calls[5]["messages"][-2]["content"]
        step4_f2_out = llm_fail.calls[5]["messages"][-1]["content"]
        assert "[FRESH CRITIC: FAIL]" in step4_f1_out
        assert "Convert date column in /app/output/report.csv to YYYY-MM-DD." in step4_f1_out
        assert "g=0" in step4_f1_out
        assert "[EXTERNAL MUTATIONS RECORDED: 1 succeeded]" in step4_f1_out
        assert step4_f2_out == "[PRE-FINISH AUDIT] Pending senior audit before finishing."
        assert ctx_fail.metadata["fresh_critic_used"] is True
        assert ctx_fail.metadata["fresh_critic_verdict"] == "FAIL"
        assert ctx_fail.metadata["fresh_critic_prompt_tokens"] == 410
        assert ctx_fail.metadata["finished"] is True

    asyncio.run(_run())


def test_p2b_fresh_critic_f_hard_and_fallback(tmp_path: pathlib.Path, mock_env: Any):
    async def _run() -> None:
        # (a1) Verifier returns metadata["f_hard"] -> Fresh Critic receives F_HARD JSON
        #      (independent of raw res.output) and handles PASS correctly
        f_hard_pass = {
            "accepted": True,
            "check_completed": True,
            "errors": [],
            "warnings": [],
            "file_count": 1,
            "files": {"/app/output/report.csv": "ok"},
        }
        verifier_pass = FakeVerifier(
            results=[
                ToolResult(
                    output="[finish_verify ok=True]\nRAW_OUTPUT_SHOULD_NOT_BE_USED_FOR_CRITIC",
                    is_error=False,
                    metadata={"verified_ok": True, "f_hard": f_hard_pass},
                )
            ]
        )
        llm_pass = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done with f_hard"})]),
                _make_resp(
                    content=json.dumps(
                        {
                            "verdict": "PASS",
                            "checks": [
                                {
                                    "criterion": "schema",
                                    "status": "PASS",
                                    "evidence": "f_hard file_count=1 and errors=[]",
                                }
                            ],
                            "fix_instructions": "",
                        }
                    ),
                    tool_calls=[],
                    finish_reason="stop",
                    prompt_tokens=290,
                    completion_tokens=40,
                ),
            ]
        )
        pass_dir = tmp_path / "f_hard_pass"
        ctx_pass = FakeContext()
        await VNPTAgent(
            logs_dir=pass_dir,
            llm_client=llm_pass,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=verifier_pass,
            max_steps=16,
            time_budget_sec=550.0,
            token_budget_per_task=100_000,
            enable_conditional_critic_gate=False,
        ).run("Generate report.csv", mock_env, ctx_pass)

        critic_sys = llm_pass.calls[4]["messages"][0]["content"]
        critic_user = llm_pass.calls[4]["messages"][1]["content"]
        assert '"check_completed": false' in critic_sys
        assert "=== OUTPUT VERIFIER (F_HARD) ===\n" in critic_user
        assert "=== OUTPUT VERIFIER ===\n" not in critic_user
        assert "RAW_OUTPUT_SHOULD_NOT_BE_USED_FOR_CRITIC" not in critic_user
        assert '"file_count": 1' in critic_user
        assert '"/app/output/report.csv": "ok"' in critic_user
        assert ctx_pass.metadata["fresh_critic_verdict"] == "PASS"
        assert ctx_pass.metadata["fresh_critic_f_hard_used"] is True
        assert ctx_pass.metadata["finished"] is True
        traj_pass = json.loads((pass_dir / "trajectory.json").read_text(encoding="utf-8"))
        critic_steps = [
            s for s in traj_pass["steps"] if (s.get("extra") or {}).get("fresh_critic") is True
        ]
        assert len(critic_steps) == 1
        assert critic_steps[0]["extra"]["f_hard_used"] is True

        # (a2) Verifier returns f_hard with check_completed=False -> Fresh Critic sees it
        #      and handles FAIL correctly (routes v-pro to fix)
        f_hard_fail = {
            "accepted": True,
            "check_completed": False,
            "errors": [],
            "warnings": ["verifier timed out"],
        }
        verifier_fail = FakeVerifier(
            results=[
                ToolResult(
                    output="RAW_OUTPUT_INCOMPLETE_IGNORED",
                    is_error=False,
                    metadata={"verified_ok": True, "f_hard": f_hard_fail},
                ),
                ToolResult(
                    output="[finish_verify ok=True]\nVERIFY_OK",
                    is_error=False,
                    metadata={"verified_ok": True, "f_hard": f_hard_pass},
                ),
            ]
        )
        llm_fail = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "draft"})]),
                _make_resp(
                    content=json.dumps(
                        {
                            "verdict": "FAIL",
                            "checks": [
                                {
                                    "criterion": "verifier_complete",
                                    "status": "FAIL",
                                    "evidence": "check_completed is false",
                                }
                            ],
                            "fix_instructions": "Inspect /app/output/report.csv manually before finishing.",
                        }
                    ),
                    tool_calls=[],
                    finish_reason="stop",
                    prompt_tokens=310,
                    completion_tokens=45,
                ),
                _make_resp(tool_calls=[("c4", "run_shell", {"command": "head /app/output/report.csv"})]),
                _make_resp(tool_calls=[("f2", "finish_task", {"summary": "verified"})]),
            ]
        )
        ctx_fail = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "f_hard_fail",
            llm_client=llm_fail,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=verifier_fail,
            max_steps=16,
            time_budget_sec=550.0,
            token_budget_per_task=100_000,
            enable_conditional_critic_gate=False,
        ).run("Generate report.csv", mock_env, ctx_fail)

        critic_fail_user = llm_fail.calls[4]["messages"][1]["content"]
        assert "=== OUTPUT VERIFIER (F_HARD) ===\n" in critic_fail_user
        assert '"check_completed": false' in critic_fail_user
        assert "RAW_OUTPUT_INCOMPLETE_IGNORED" not in critic_fail_user
        assert ctx_fail.metadata["fresh_critic_verdict"] == "FAIL"
        assert ctx_fail.metadata["fresh_critic_f_hard_used"] is True
        assert ctx_fail.metadata["finished"] is True
        assert [c["tier"] for c in llm_fail.calls] == [
            "pro", "swift", "swift", "swift", "pro", "pro", "pro"
        ]

        # (b) Verifier returns metadata={} (no f_hard) -> clean fallback to raw res.output
        verifier_fallback = FakeVerifier(
            results=[
                ToolResult(
                    output="[finish_verify ok=True]\nLEGACY_RAW_VERIFIER_OUTPUT",
                    is_error=False,
                    metadata={},
                )
            ]
        )
        llm_fallback = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done fallback"})]),
                _make_resp(
                    content=json.dumps(
                        {
                            "verdict": "PASS",
                            "checks": [
                                {
                                    "criterion": "output",
                                    "status": "PASS",
                                    "evidence": "LEGACY_RAW_VERIFIER_OUTPUT",
                                }
                            ],
                            "fix_instructions": "",
                        }
                    ),
                    tool_calls=[],
                    finish_reason="stop",
                    prompt_tokens=260,
                    completion_tokens=35,
                ),
            ]
        )
        fb_dir = tmp_path / "f_hard_fallback"
        ctx_fb = FakeContext()
        await VNPTAgent(
            logs_dir=fb_dir,
            llm_client=llm_fallback,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=verifier_fallback,
            max_steps=16,
            time_budget_sec=550.0,
            token_budget_per_task=100_000,
            enable_conditional_critic_gate=False,
        ).run("Generate report.csv", mock_env, ctx_fb)

        critic_fb_user = llm_fallback.calls[4]["messages"][1]["content"]
        assert "=== OUTPUT VERIFIER ===\n" in critic_fb_user
        assert "=== OUTPUT VERIFIER (F_HARD) ===" not in critic_fb_user
        assert "LEGACY_RAW_VERIFIER_OUTPUT" in critic_fb_user
        assert ctx_fb.metadata["fresh_critic_verdict"] == "PASS"
        assert ctx_fb.metadata["fresh_critic_f_hard_used"] is False
        assert ctx_fb.metadata["finished"] is True
        traj_fb = json.loads((fb_dir / "trajectory.json").read_text(encoding="utf-8"))
        fb_critic_steps = [
            s for s in traj_fb["steps"] if (s.get("extra") or {}).get("fresh_critic") is True
        ]
        assert len(fb_critic_steps) == 1
        assert fb_critic_steps[0]["extra"]["f_hard_used"] is False

    asyncio.run(_run())


# =============================================================================
# Pha 1b: Balanced compaction 15K/cap-2/keep-4, lossless JSON guard & critic grounding
# =============================================================================


def test_p1b_compactor_keep_turns4_boundary_and_max_llm_summaries_cap():
    def _build_conv(num_turns: int, last_size: int = 52_000, old_size: int = 800) -> list[dict[str, Any]]:
        msgs: list[dict[str, Any]] = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "task"},
        ]
        for i in range(num_turns):
            msgs.append(
                {
                    "role": "assistant",
                    "content": f"step {i}",
                    "tool_calls": [
                        {
                            "id": f"c_{i}",
                            "type": "function",
                            "function": {"name": "run_shell", "arguments": "{}"},
                        }
                    ],
                }
            )
            msgs.append(
                {
                    "role": "tool",
                    "tool_call_id": f"c_{i}",
                    "content": ("A" * old_size) if i < num_turns - 1 else ("B" * last_size),
                }
            )
        return msgs

    async def _run() -> None:
        comp = ContextCompactor()
        calls: list[str] = []

        async def counting_summarizer(txt: str) -> str:
            calls.append(txt)
            return f"SUMMARY_{len(calls)}"

        # 1) Pass A keeps 3/700/2 (when Pass A brings estimate <= 18_000)
        b64 = "data:image/png;base64," + ("X" * 50_000)
        pass_a_conv: list[dict[str, Any]] = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "task"},
            {"role": "assistant", "content": "a0", "tool_calls": [{"id": "t0", "type": "function", "function": {"name": "run_shell", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "t0", "content": "0" * 900},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": b64}}]},
            {"role": "assistant", "content": "a1", "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "run_shell", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "t1", "content": "1" * 650},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": b64}}]},
            {"role": "assistant", "content": "a2", "tool_calls": [{"id": "t2", "type": "function", "function": {"name": "run_shell", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "t2", "content": "2" * 800},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": b64}}]},
            {"role": "assistant", "content": "a3", "tool_calls": [{"id": "t3", "type": "function", "function": {"name": "run_shell", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "t3", "content": "3" * 800},
        ]
        pass_a_out = await comp.compact_with_llm(
            pass_a_conv,
            summarizer=counting_summarizer,
            last_prompt_tokens=18_500,
            last_msg_count=len(pass_a_conv),
        )
        assert calls == []
        assert comp.llm_summary_count == 0
        # t0 (4th from last, 900 > 700) masked; t1..t3 (last 3) kept verbatim
        tool_msgs_a = [m for m in pass_a_out if m["role"] == "tool"]
        assert "omitted earlier tool output" in tool_msgs_a[0]["content"]
        assert tool_msgs_a[1]["content"] == "1" * 650
        assert tool_msgs_a[2]["content"] == "2" * 800
        assert tool_msgs_a[3]["content"] == "3" * 800
        imgs_a = [
            p
            for m in pass_a_out
            if isinstance(m.get("content"), list)
            for p in m["content"]
            if isinstance(p, dict) and p.get("type") == "image_url"
        ]
        assert len(imgs_a) == 2

        # 2) len(turns) == 5 does NOT invoke summarizer (keep_turns=5)
        out_5 = await comp.compact_with_llm(_build_conv(5), summarizer=counting_summarizer)
        assert calls == []
        assert comp.llm_summary_count == 0
        assert len(out_5) == 12

        # 3) Exception and empty response do NOT increment llm_summary_count
        async def failing_summarizer(_txt: str) -> str:
            raise RuntimeError("boom")

        async def empty_summarizer(_txt: str) -> str:
            return "   "

        await comp.compact_with_llm(_build_conv(6), summarizer=failing_summarizer)
        assert comp.llm_summary_count == 0
        await comp.compact_with_llm(_build_conv(6), summarizer=empty_summarizer)
        assert comp.llm_summary_count == 0

        # 4) Cap at max_llm_summaries=2; 3rd attempt skipped while Pass B still masks/prunes
        out_1 = await comp.compact_with_llm(_build_conv(6), summarizer=counting_summarizer)
        assert comp.llm_summary_count == 1
        assert len(calls) == 1
        assert "SUMMARY_1" in out_1[1]["content"]

        out_2 = await comp.compact_with_llm(_build_conv(6), summarizer=counting_summarizer)
        assert comp.llm_summary_count == 2
        assert len(calls) == 2
        assert "SUMMARY_2" in out_2[1]["content"]

        third_conv = _build_conv(6)
        third_conv.insert(
            4,
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": b64}}]},
        )
        third_conv.insert(
            7,
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": b64}}]},
        )
        out_3 = await comp.compact_with_llm(third_conv, summarizer=counting_summarizer)
        assert comp.llm_summary_count == 2
        assert len(calls) == 2
        # Pass B still pruned images to <= 1 and masked older tools (>500 chars, keep_recent=2)
        imgs_3 = [
            p
            for m in out_3
            if isinstance(m.get("content"), list)
            for p in m["content"]
            if isinstance(p, dict) and p.get("type") == "image_url"
        ]
        assert len(imgs_3) == 1
        tool_msgs_3 = [m for m in out_3 if m["role"] == "tool"]
        assert "omitted earlier tool output" in tool_msgs_3[0]["content"]
        assert "omitted earlier tool output" in tool_msgs_3[3]["content"]
        assert tool_msgs_3[4]["content"] == "A" * 800

    asyncio.run(_run())


def test_p1b_scratchpad_prompt_includes_read_files_and_tables_and_tracks_count(
    tmp_path: pathlib.Path, mock_env: Any
):
    huge_text = "ROW=" + ("X" * 52_000)

    async def _run() -> None:
        shell = FakeShellTool(
            results=[
                ToolResult(output="a" * 800, is_error=False, metadata={"output_kind": "text"}),
                ToolResult(output="b" * 800, is_error=False, metadata={"output_kind": "text"}),
                ToolResult(output="c" * 800, is_error=False, metadata={"output_kind": "text"}),
                ToolResult(output="d" * 800, is_error=False, metadata={"output_kind": "text"}),
                ToolResult(output="e" * 800, is_error=False, metadata={"output_kind": "text"}),
                ToolResult(output=huge_text, is_error=False, metadata={"output_kind": "json"}),
            ]
        )
        llm = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})], prompt_tokens=1_000),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})], prompt_tokens=2_000),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})], prompt_tokens=3_000),
                _make_resp(tool_calls=[("c4", "run_shell", {"command": "echo 4"})], prompt_tokens=4_000),
                _make_resp(tool_calls=[("c5", "run_shell", {"command": "echo 5"})], prompt_tokens=5_000),
                _make_resp(tool_calls=[("c6", "run_shell", {"command": "cat big.json"})], prompt_tokens=6_000),
                # Summarizer call on Turn 7 (est > 19_000, turns == 6 > 5)
                _make_resp(
                    content=(
                        "VERIFIED_IDS_NUMBERS: id=1\n"
                        "READ_FILES_AND_TABLES: /tmp/run_shell_1.txt\n"
                        "FILES: none\n"
                        "MUTATIONS_DONE: none\n"
                        "NEXT_STEP: finish"
                    ),
                    tool_calls=[],
                    finish_reason="stop",
                    prompt_tokens=400,
                    completion_tokens=40,
                ),
                # Step 7 finishes
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})], prompt_tokens=4_000),
            ]
        )
        ctx = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "p1b_scratchpad",
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell,
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
            enable_fact_compactor=False,
        ).run("Summarize table", mock_env, ctx)

        flash_calls = [c for c in llm.calls if c["tier"] == "flash"]
        assert len(flash_calls) == 1
        sys_prompt = flash_calls[0]["messages"][0]["content"]
        assert "output_requirements" in sys_prompt
        assert "completed_actions" in sys_prompt
        assert "entities" in sys_prompt
        assert ctx.metadata["llm_summary_count"] == 1
        assert ctx.metadata["compaction_count"] == 1
        assert ctx.metadata["finished"] is True

    asyncio.run(_run())


def test_p1b_doc_offload_skips_pr21_lossless_json_and_under_12k_text(
    tmp_path: pathlib.Path, mock_env: Any
):
    cases = [
        ("json_9k", "json", "j" * 9_000),
        ("json_14k", "json", "j" * 14_000),
        ("table_14k", "table", "t" * 14_000),
        ("html_14k", "html", "h" * 14_000),
        ("log_14k", "log", "l" * 14_000),
        ("text_10k", "text", "x" * 10_000),
    ]

    async def _run() -> None:
        for name, kind, payload in cases:
            shell = FakeShellTool(
                results=[
                    ToolResult(output="[exit_code=0]\ninit", is_error=False),
                    ToolResult(
                        output=payload,
                        is_error=False,
                        metadata={"exit_code": 0, "output_kind": kind},
                    ),
                ]
            )
            llm = FakeLLMClient(
                [
                    _make_resp(
                        tool_calls=[("c1", "run_shell", {"command": "ls"})],
                        prompt_tokens=13_000,
                    ),
                    _make_resp(
                        tool_calls=[("c2", "run_shell", {"command": f"cat {name}"})],
                        prompt_tokens=13_100,
                    ),
                    _make_resp(
                        tool_calls=[("f1", "finish_task", {"summary": "done"})],
                        prompt_tokens=13_200,
                    ),
                ]
            )
            ctx = FakeContext()
            await VNPTAgent(
                logs_dir=tmp_path / f"p1b_skip_{name}",
                llm_client=llm,
                bootstrapper=FakeBootstrapper(),
                shell_tool=shell,
                verifier=FakeVerifier(),
                enable_pre_finish_audit=False,
            ).run("Check payload", mock_env, ctx)

            assert all(c["tier"] != "flash" for c in llm.calls), name
            assert ctx.metadata["doc_offload_count"] == 0, name
            assert llm.calls[2]["messages"][-1]["content"] == payload, name

    asyncio.run(_run())


def test_p1b_fresh_critic_skipped_on_pro_gui_turn_and_grounded_prompt(
    tmp_path: pathlib.Path, mock_env: Any
):
    class ClickGuiTool:
        def __init__(self, mode: str) -> None:
            self.mode = mode

        async def act(self, env: Any, **kwargs: Any) -> ToolResult:
            img = ImagePayload(media_type="image/png", base64_data="G" * 80, width=10, height=10)
            return ToolResult(
                output=f"gui:{kwargs.get('action')}",
                images=(img,),
                metadata={"screen_changed": True, "loop_detected": False},
            )

    async def _run() -> None:
        # 1) Turn immediately after gui_action(action="click") runs on tier == "pro" -> skips Fresh Critic
        llm_gui = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("g1", "gui_action", {"action": "click", "x_norm": 100, "y_norm": 200})]),
                # Turn 4 runs on v-pro (precision GUI click screenshot) -> Fresh Critic skipped
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done via gui"})]),
            ]
        )
        ctx_gui = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "p1b_critic_gui_pro",
            llm_client=llm_gui,
            bootstrapper=FakeBootstrapper(gui_mode="http"),
            shell_tool=FakeShellTool(),
            gui_tool_factory=ClickGuiTool,
            verifier=FakeVerifier(),
            max_steps=16,
            time_budget_sec=550.0,
            token_budget_per_task=100_000,
        ).run("Click button and finish", mock_env, ctx_gui)

        assert [c["tier"] for c in llm_gui.calls] == ["pro", "swift", "swift", "pro"]
        assert ctx_gui.metadata["fresh_critic_used"] is False
        assert ctx_gui.metadata["finished"] is True

        # 2) Grounded anti-hallucination sentence is present in Fresh Critic system prompt
        llm_critic = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
                _make_resp(
                    content=json.dumps({"verdict": "PASS", "checks": [], "fix_instructions": ""}),
                    tool_calls=[],
                    finish_reason="stop",
                ),
            ]
        )
        ctx_critic = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "p1b_critic_prompt",
            llm_client=llm_critic,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=FakeVerifier(),
            max_steps=16,
            time_budget_sec=550.0,
            token_budget_per_task=100_000,
            enable_conditional_critic_gate=False,
        ).run("Finish cleanly", mock_env, ctx_critic)

        critic_sys = llm_critic.calls[4]["messages"][0]["content"]
        assert "never invent requirements" in critic_sys
        assert ctx_critic.metadata["fresh_critic_used"] is True

    asyncio.run(_run())


# =============================================================================
# Pha 2c: PinnedFactTracker, pre-exec guards, compaction system step,
#         conditional Fresh Critic & 2-stage non-crashing timeout fallback
# =============================================================================


def test_p2c_pinned_fact_tracker_preserves_ids_files_forms_and_filters_example_email():
    from track2_harness.compactor import (
        PinnedFactTracker,
        _merge_pinned_facts_into_user_prompt,
        _merge_summary_into_user_prompt,
    )

    tracker = PinnedFactTracker()
    tracker.observe_instruction(
        "Review order PO-2026-014 and notify hr@corp.local. Ignore demo@example.com "
        "and bot@test.com and foo@example.org and x@example.net and a@localhost and b@invalid."
    )
    tracker.observe_shell_turn(
        "cat /app/files/orders.csv && curl -s http://erp.local:8080/orders",
        (
            "[exit_code=0]\n"
            "[full output: /tmp/run_shell_abc123.txt]\n"
            "HTTP/1.1 200 OK\n"
            "ID: INV-9901, status=OK, encoding UTF-8, mime text/html\n"
            "Contact: finance@company.local, fake@mail.example.com\n"
            '<form method="post" action="/orders/approve"><input name="id"></form>\n'
            '<a href="http://erp.local:8080/help">Help</a>'
        ),
        exit_code=0,
    )
    tracker.observe_shell_turn(
        "curl -s http://erp.local:8080/wrong-endpoint",
        "[exit_code=0]\nHTTP/1.1 404 Not Found",
        exit_code=0,
    )
    assert tracker.is_known_404("http://erp.local:8080/wrong-endpoint/")
    tracker.observe_shell_turn(
        "curl -s http://mail.local/nope",
        "[exit_code=0]\nHTTP/1.1 404 Not Found",
        exit_code=0,
    )
    tracker.observe_shell_turn(
        "python3 -c \"open('/app/output/report.csv', 'w').write('ok')\"",
        "[exit_code=0]\n(no output)",
        exit_code=0,
    )
    tracker.observe_vision_turn("/app/files/scan.pdf", 2, output="Seal code HD/2026/05")
    tracker.record_succeeded_mutation("POST http://erp.local:8080/orders/approve", "fp_1")

    data = tracker.to_dict()
    assert "PO-2026-014" in data["verified_ids"]
    assert "INV-9901" in data["verified_ids"]
    assert "HD/2026/05" in data["verified_ids"]
    assert "UTF-8" not in data["verified_ids"]
    assert "HTTP/1" not in data["verified_ids"]
    assert "/app/files/orders.csv" in data["files_read"]
    assert "/tmp/run_shell_abc123.txt" in data["saved_shell_paths"]
    assert "/app/output/report.csv" in data["written_outputs"]
    assert "POST /orders/approve" in data["known_endpoints_ok"]
    assert "http://erp.local:8080/orders" in data["known_endpoints_ok"]
    assert "http://erp.local:8080/help" in data["known_endpoints_ok"]
    # Same-host 404 invalidated by succeeded mutation on erp.local:8080; other-host 404 preserved
    assert not tracker.is_known_404("http://erp.local:8080/wrong-endpoint/")
    assert tracker.is_known_404("http://mail.local/nope/")
    assert "hr@corp.local" in data["internal_emails"]
    assert "finance@company.local" in data["internal_emails"]
    for bad in (
        "demo@example.com",
        "bot@test.com",
        "foo@example.org",
        "x@example.net",
        "a@localhost",
        "b@invalid",
        "fake@mail.example.com",
    ):
        assert bad not in data["internal_emails"]
    assert data["inspected_image_pages"] == [["/app/files/scan.pdf", 2]]
    assert tracker.has_mutation_fingerprint("fp_1")

    rendered = tracker.render_block(max_chars=3_500)
    assert len(rendered) <= 3_500
    assert "VERIFIED_IDS:" in rendered
    assert "KNOWN_ENDPOINTS_OK:" in rendered
    assert "ENDPOINTS_404:" in rendered
    assert "INTERNAL_EMAILS:" in rendered

    # [PINNED FACTS] and [WORKING SCRATCHPAD] update independently for both str and list[dict]
    msg_str: dict[str, Any] = {"role": "user", "content": "BASE TASK"}
    _merge_summary_into_user_prompt(msg_str, "SUM_V1")
    _merge_pinned_facts_into_user_prompt(msg_str, "PIN_V1")
    _merge_summary_into_user_prompt(msg_str, "SUM_V2")
    assert "BASE TASK" in msg_str["content"]
    assert "SUM_V2" in msg_str["content"]
    assert "SUM_V1" not in msg_str["content"]
    assert "PIN_V1" in msg_str["content"]

    msg_list: dict[str, Any] = {"role": "user", "content": [{"type": "text", "text": "LIST TASK"}]}
    _merge_pinned_facts_into_user_prompt(msg_list, "LPIN_1")
    _merge_summary_into_user_prompt(msg_list, "LSUM_1")
    _merge_pinned_facts_into_user_prompt(msg_list, "")
    assert "LPIN_1" not in msg_list["content"][0]["text"]
    assert "LSUM_1" in msg_list["content"][0]["text"]


def test_p2c_pinned_empty_pdf_strict_exit_zero_only():
    from track2_harness.compactor import PinnedFactTracker

    tracker = PinnedFactTracker()

    # Non-zero exit code -> MUST NOT flag
    tracker.observe_shell_turn("pdftotext /app/missing.pdf -", "[exit_code=1]\n(no output)")
    assert not tracker.is_empty_pdf("/app/missing.pdf")

    # Timeout -> MUST NOT flag even with exit_code=0 spoofed
    tracker.observe_shell_turn(
        "pdftotext /app/slow.pdf -",
        "[exit_code=0]\n(no output)",
        exit_code=0,
        timed_out=True,
    )
    assert not tracker.is_empty_pdf("/app/slow.pdf")

    # is_error=True -> MUST NOT flag
    tracker.observe_shell_turn(
        "pdftotext /app/err.pdf -",
        "[exit_code=0]\n(no output)",
        exit_code=0,
        is_error=True,
    )
    assert not tracker.is_empty_pdf("/app/err.pdf")

    # Missing exit_code -> MUST NOT flag
    tracker.observe_shell_turn("pdftotext /app/unknown.pdf -", "(no output)")
    assert not tracker.is_empty_pdf("/app/unknown.pdf")

    # Output written to a file (not stdout `-`) with no cat -> MUST NOT flag
    tracker.observe_shell_turn(
        "pdftotext /app/text_rich.pdf /tmp/out.txt",
        "[exit_code=0]\n(no output)",
        exit_code=0,
    )
    assert not tracker.is_empty_pdf("/app/text_rich.pdf")

    # Exit 0 + whitespace/form-feed only -> FLAG!
    tracker.observe_shell_turn(
        "pdftotext /app/scanned.pdf -",
        "[exit_code=0]\n  \t \x0c\n\x0c ",
    )
    assert tracker.is_empty_pdf("/app/scanned.pdf")

    # Exit 0 + explicit (no output) -> FLAG!
    tracker.observe_shell_turn(
        "pdftotext /app/scanned2.pdf -",
        "[exit_code=0]\n(no output)",
        exit_code=0,
    )
    assert tracker.is_empty_pdf("/app/scanned2.pdf")

    rendered = tracker.render_block()
    assert "pdf_text=EMPTY" in rendered
    assert "/app/scanned.pdf" in rendered
    assert "/app/scanned2.pdf" in rendered


def test_p2c_duplicate_mutation_guard_and_404_guard(tmp_path: pathlib.Path, mock_env: Any):
    async def _run() -> None:
        shell = FakeShellTool(
            results=[
                # 1) Initial mutation succeeds
                ToolResult(output='[exit_code=0]\n{"ok": true}', is_error=False, metadata={"exit_code": 0}),
                # 2) pdftotext on scanned pdf returns empty with exit_code=0
                ToolResult(output="[exit_code=0]\n\x0c\n", is_error=False, metadata={"exit_code": 0}),
                # 3) curl GET returns 404
                ToolResult(output="[exit_code=0]\nHTTP/1.1 404 Not Found", is_error=False, metadata={"exit_code": 0}),
                # 4) Distinct mutation payload MUST STILL execute
                ToolResult(output='[exit_code=0]\n{"ok": true, "id": 2}', is_error=False, metadata={"exit_code": 0}),
            ]
        )
        llm = FakeLLMClient(
            [
                # Step 1 (pro): first POST succeeds
                _make_resp(
                    tool_calls=[
                        ("m1", "run_shell", {"command": "curl -s -X POST http://erp.local/api/submit -d '{\"id\":1}'"})
                    ]
                ),
                # Step 2 (swift): duplicate exact POST -> BLOCKED (0 shell exec)
                _make_resp(
                    tool_calls=[
                        ("m2", "run_shell", {"command": "curl -s -X POST http://erp.local/api/submit -d '{\"id\": 1}'"})
                    ]
                ),
                # Step 3 (swift): pdftotext empty scan (exec #2)
                _make_resp(tool_calls=[("p1", "run_shell", {"command": "pdftotext /app/scan.pdf -"})]),
                # Step 4 (swift): repeat single pdftotext on empty pdf -> PINNED HINT (0 exec)
                _make_resp(tool_calls=[("p2", "run_shell", {"command": "pdftotext /app/scan.pdf -"})]),
                # Step 5 (swift): GET unknown endpoint returns 404 (exec #3)
                _make_resp(tool_calls=[("g1", "run_shell", {"command": "curl -s http://erp.local/missing"})]),
                # Step 6 (swift): repeat GET on known 404 -> PINNED HINT (0 exec)
                _make_resp(tool_calls=[("g2", "run_shell", {"command": "curl -s http://erp.local/missing"})]),
                # Step 7 (swift): distinct payload mutation -> pre_commit_hold (first on swift)
                _make_resp(
                    tool_calls=[
                        ("m3", "run_shell", {"command": "curl -s -X POST http://erp.local/api/submit -d '{\"id\":2}'"})
                    ]
                ),
                # Step 8 (pro): distinct payload mutation executes (exec #4)
                _make_resp(
                    tool_calls=[
                        ("m4", "run_shell", {"command": "curl -s -X POST http://erp.local/api/submit -d '{\"id\":2}'"})
                    ]
                ),
                # Step 9: finish
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
            ]
        )
        ctx = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "p2c_guards",
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell,
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
        ).run("Submit orders", mock_env, ctx)

        # Only 4 actual shell execs occurred; duplicate POST, repeat pdftotext, repeat 404 GET were intercepted
        assert len(shell.commands) == 4
        assert ctx.metadata["duplicate_mutation_blocks"] == 1
        assert "[DUPLICATE MUTATION BLOCKED]" in llm.calls[2]["messages"][-1]["content"]
        assert "[PINNED HINT]" in llm.calls[4]["messages"][-1]["content"]
        assert "inspect_image" in llm.calls[4]["messages"][-1]["content"]
        assert "[PINNED HINT]" in llm.calls[6]["messages"][-1]["content"]
        assert "<form>" in llm.calls[6]["messages"][-1]["content"]
        assert ctx.metadata["finished"] is True

    asyncio.run(_run())


def test_p2c_compaction_logs_system_step_atif_valid_and_profiler_compat(
    tmp_path: pathlib.Path, mock_env: Any
):
    from eval.context_profiler import profile_job_dir

    huge_text = "ROW=" + ("X" * 52_000)
    job_dir = tmp_path / "job_p2c"
    trial_dir = job_dir / "task_compaction__t1"
    agent_dir = trial_dir / "agent"

    async def _run() -> None:
        shell = FakeShellTool(
            results=[
                ToolResult(output="[exit_code=0]\nPO-2026-77 " + ("a" * 800), is_error=False, metadata={"output_kind": "text"}),
                ToolResult(output="[exit_code=0]\n" + ("b" * 800), is_error=False, metadata={"output_kind": "text"}),
                ToolResult(output="[exit_code=0]\n" + ("c" * 800), is_error=False, metadata={"output_kind": "text"}),
                ToolResult(output="[exit_code=0]\n" + ("d" * 800), is_error=False, metadata={"output_kind": "text"}),
                ToolResult(output="[exit_code=0]\n" + ("e" * 800), is_error=False, metadata={"output_kind": "text"}),
                ToolResult(output=huge_text, is_error=False, metadata={"output_kind": "json"}),
            ]
        )
        llm = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "cat /app/orders.txt"})], prompt_tokens=1_000),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})], prompt_tokens=2_000),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})], prompt_tokens=3_000),
                _make_resp(tool_calls=[("c4", "run_shell", {"command": "echo 4"})], prompt_tokens=4_000),
                _make_resp(tool_calls=[("c5", "run_shell", {"command": "echo 5"})], prompt_tokens=5_000),
                _make_resp(tool_calls=[("c6", "run_shell", {"command": "cat /app/big.json"})], prompt_tokens=6_000),
                # v-flash summarizer
                _make_resp(
                    content=(
                        "VERIFIED_IDS_NUMBERS: PO-2026-77\n"
                        "READ_FILES_AND_TABLES: /app/orders.txt\n"
                        "FILES: none\n"
                        "MUTATIONS_DONE: none\n"
                        "NEXT_STEP: finish"
                    ),
                    tool_calls=[],
                    finish_reason="stop",
                    prompt_tokens=420,
                    completion_tokens=48,
                ),
                # finish_task (conditional critic fires because compacted!)
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})], prompt_tokens=4_000),
                # critic PASS
                _make_resp(
                    content=json.dumps({"verdict": "PASS", "checks": [], "fix_instructions": ""}),
                    tool_calls=[],
                    finish_reason="stop",
                    prompt_tokens=300,
                    completion_tokens=20,
                ),
            ]
        )
        ctx = FakeContext()
        await VNPTAgent(
            logs_dir=agent_dir,
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell,
            verifier=FakeVerifier(),
            enable_pre_finish_audit=True,
            enable_fact_compactor=False,
        ).run("Process PO-2026-77", mock_env, ctx)

        assert ctx.metadata["compaction_count"] == 1
        assert ctx.metadata["llm_summary_count"] == 1
        assert ctx.metadata["fresh_critic_used"] is True
        assert "compacted" in (ctx.metadata["fresh_critic_gate_reason"] or "")

        traj_path = agent_dir / "trajectory.json"
        traj_data = json.loads(traj_path.read_text(encoding="utf-8"))
        comp_steps = [
            s
            for s in traj_data["steps"]
            if s.get("source") == "system" and (s.get("extra") or {}).get("event") == "context_compaction"
        ]
        assert len(comp_steps) == 1
        cstep = comp_steps[0]
        assert "[WORKING SCRATCHPAD]" in cstep["message"]
        assert "[PINNED FACTS]" in cstep["message"]
        assert "PO-2026-77" in cstep["message"]
        assert cstep["extra"]["compaction_index"] == 1
        assert cstep["extra"]["turns_compacted"] == 1
        assert cstep["extra"]["turns_kept"] == 5
        assert cstep["extra"]["summary_prompt_tokens"] == 420
        assert cstep["extra"]["summary_completion_tokens"] == 48
        assert cstep["extra"]["enable_pinned_facts"] is True
        assert cstep["extra"]["summary_model"] == "vnptai-hackathon-2026/v-flash"

        # Critic received PINNED FACTS
        critic_user = llm.calls[8]["messages"][1]["content"]
        assert "=== PINNED FACTS ===" in critic_user
        assert "PO-2026-77" in critic_user

        # Harbor ATIF validation if available
        try:
            from harbor.models.trajectories import Trajectory
            from harbor.utils.trajectory_validator import TrajectoryValidator

            parsed = Trajectory.model_validate(traj_data)
            assert parsed.schema_version == "ATIF-v1.8"
            validator = TrajectoryValidator()
            assert validator.validate(traj_path, validate_images=False), validator.get_errors()
        except ImportError:
            pass

        # context_profiler compatibility
        report = profile_job_dir(job_dir)
        assert report["ok"] is True
        tsum = report["trials"][0]
        assert tsum["compaction_count"] == 1
        assert tsum["tier_counts"]["v-flash"] == 0

    asyncio.run(_run())


def test_p2c_conditional_fresh_critic_gate_pro_risk_and_gui_skip(
    tmp_path: pathlib.Path, mock_env: Any
):
    from track2_harness.critic_gate import evaluate_fresh_critic_gate

    # 1) Pure gate checks: clean no-risk -> SKIP (including GUI pro)
    gate_clean = evaluate_fresh_critic_gate(
        enable_pre_finish_audit=True,
        enable_fresh_critic=True,
        enable_conditional_critic_gate=True,
        pre_finish_audit_used=False,
        tier="swift",
        step=5,
        remaining_sec=200.0,
        remaining_steps=10,
        total_tokens_now=10_000,
        token_budget_per_task=100_000,
        verifier_result=ToolResult(
            output="[finish_verify ok=True]",
            is_error=False,
            metadata={"f_hard": {"check_completed": True, "warnings": []}},
        ),
        llm_summary_count=0,
    )
    assert (gate_clean.should_run, gate_clean.reason, gate_clean.risk_signals) == (
        False,
        "clean_no_risk_signals",
        (),
    )

    gate_gui = evaluate_fresh_critic_gate(
        enable_pre_finish_audit=True,
        enable_fresh_critic=True,
        enable_conditional_critic_gate=True,
        pre_finish_audit_used=False,
        tier="pro",
        step=5,
        remaining_sec=200.0,
        remaining_steps=10,
        total_tokens_now=10_000,
        token_budget_per_task=100_000,
        verifier_result=ToolResult(
            output="[finish_verify ok=True]",
            is_error=False,
            metadata={"f_hard": {"check_completed": True, "warnings": []}},
        ),
        llm_summary_count=0,
    )
    assert (gate_gui.should_run, gate_gui.reason) == (False, "clean_no_risk_signals")

    # 2) Risk signal fires EVEN on tier="pro", remaining_sec=50 (>45), and 95% token budget (<100%)
    gate_pro_risk = evaluate_fresh_critic_gate(
        enable_pre_finish_audit=True,
        enable_fresh_critic=True,
        enable_conditional_critic_gate=True,
        pre_finish_audit_used=False,
        tier="pro",
        step=5,
        remaining_sec=50.0,
        remaining_steps=2,
        total_tokens_now=95_000,
        token_budget_per_task=100_000,
        verifier_result=ToolResult(
            output="[finish_verify ok=True]",
            is_error=False,
            metadata={"f_hard": {"check_completed": False, "warnings": ["timeout"]}},
        ),
        llm_summary_count=1,
    )
    assert gate_pro_risk.should_run is True
    assert gate_pro_risk.reason == "triggered:warnings+check_incomplete+compacted"
    assert set(gate_pro_risk.risk_signals) == {"warnings", "check_incomplete", "compacted"}

    # 3) End-to-end: clean non-GUI run skips Fresh Critic under enable_conditional_critic_gate=True
    async def _run() -> None:
        llm_clean = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
            ]
        )
        ctx_clean = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "p2c_clean_skip",
            llm_client=llm_clean,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=FakeVerifier(),
        ).run("Write summary", mock_env, ctx_clean)
        assert ctx_clean.metadata["fresh_critic_used"] is False
        assert ctx_clean.metadata["fresh_critic_gate_reason"] == "clean_no_risk_signals"
        assert ctx_clean.metadata["finished"] is True

        # 4) End-to-end: pro turn WITH f_hard warnings triggers Fresh Critic!
        class GuiRiskTool:
            def __init__(self, mode: str) -> None:
                self.mode = mode

            async def act(self, env: Any, **kwargs: Any) -> ToolResult:
                img = ImagePayload(media_type="image/png", base64_data="G" * 80, width=10, height=10)
                return ToolResult(output="clicked", images=(img,), metadata={"screen_changed": True})

        llm_pro_risk = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("g1", "gui_action", {"action": "click", "x_norm": 100, "y_norm": 200})]),
                # Step 4 runs on v-pro (GUI screenshot)
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
                # Fresh critic fires because of f_hard warnings!
                _make_resp(
                    content=json.dumps({"verdict": "PASS", "checks": [], "fix_instructions": ""}),
                    tool_calls=[],
                    finish_reason="stop",
                ),
            ]
        )
        ctx_pro_risk = FakeContext()
        verifier_warn = FakeVerifier(
            results=[
                ToolResult(
                    output="[finish_verify ok=True]",
                    is_error=False,
                    metadata={"f_hard": {"check_completed": True, "warnings": ["missing column"]}},
                )
            ]
        )
        await VNPTAgent(
            logs_dir=tmp_path / "p2c_pro_risk",
            llm_client=llm_pro_risk,
            bootstrapper=FakeBootstrapper(gui_mode="http"),
            shell_tool=FakeShellTool(),
            gui_tool_factory=GuiRiskTool,
            verifier=verifier_warn,
        ).run("Click and finish", mock_env, ctx_pro_risk)
        assert [c["tier"] for c in llm_pro_risk.calls] == ["pro", "swift", "swift", "pro", "pro"]
        assert ctx_pro_risk.metadata["fresh_critic_used"] is True
        assert ctx_pro_risk.metadata["fresh_critic_gate_reason"] == "triggered:warnings"
        assert ctx_pro_risk.metadata["fresh_critic_model_tier"] == "pro"
        assert ctx_pro_risk.metadata["fresh_critic_fallback_attempted"] is False

    asyncio.run(_run())


def test_p2c_fresh_critic_timeout_vpro_fallback_vswift_and_failopen(
    tmp_path: pathlib.Path, mock_env: Any
):
    req = httpx.Request("POST", "https://example.test/v1/chat/completions")

    async def _run() -> None:
        # Case A: v-pro times out -> fallback to v-swift succeeds with PASS
        verifier_warn = FakeVerifier(
            results=[
                ToolResult(
                    output="[finish_verify ok=True]",
                    is_error=False,
                    metadata={"f_hard": {"check_completed": False, "warnings": ["slow"]}},
                )
            ]
        )
        llm_fb = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
                # Stage 1: v-pro timeout
                openai.APITimeoutError(request=req),
                # Stage 2: v-swift PASS
                _make_resp(
                    content=json.dumps({"verdict": "PASS", "checks": [], "fix_instructions": ""}),
                    tool_calls=[],
                    finish_reason="stop",
                    prompt_tokens=180,
                    completion_tokens=20,
                ),
            ]
        )
        fb_dir = tmp_path / "p2c_fb_swift"
        ctx_fb = FakeContext()
        await VNPTAgent(
            logs_dir=fb_dir,
            llm_client=llm_fb,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=verifier_warn,
            time_budget_sec=300.0,
        ).run("Write report", mock_env, ctx_fb)

        assert [c["tier"] for c in llm_fb.calls] == ["pro", "swift", "swift", "swift", "pro", "swift"]
        assert llm_fb.calls[5]["max_tokens"] == 2048
        assert llm_fb.calls[5]["enable_thinking"] is False
        assert ctx_fb.metadata["fresh_critic_used"] is True
        assert ctx_fb.metadata["fresh_critic_verdict"] == "PASS"
        assert ctx_fb.metadata["fresh_critic_model_tier"] == "swift"
        assert ctx_fb.metadata["fresh_critic_fallback_attempted"] is True
        assert ctx_fb.metadata["finished"] is True

        # Case B: both v-pro AND v-swift time out -> TIMEOUT fail-open (does NOT raise!)
        verifier_warn2 = FakeVerifier(
            results=[
                ToolResult(
                    output="[finish_verify ok=True]",
                    is_error=False,
                    metadata={"f_hard": {"check_completed": False, "warnings": ["slow"]}},
                )
            ]
        )
        llm_to = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
                openai.APITimeoutError(request=req),
                TimeoutError("swift critic timed out"),
            ]
        )
        to_dir = tmp_path / "p2c_timeout_failopen"
        ctx_to = FakeContext()
        await VNPTAgent(
            logs_dir=to_dir,
            llm_client=llm_to,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=verifier_warn2,
            time_budget_sec=300.0,
        ).run("Write report", mock_env, ctx_to)

        assert ctx_to.metadata["fresh_critic_used"] is True
        assert ctx_to.metadata["fresh_critic_verdict"] == "TIMEOUT"
        assert ctx_to.metadata["fresh_critic_model_tier"] is None
        assert ctx_to.metadata["fresh_critic_fallback_attempted"] is True
        assert ctx_to.metadata["finished"] is True
        traj_to = json.loads((to_dir / "trajectory.json").read_text(encoding="utf-8"))
        c_steps = [
            s for s in traj_to["steps"] if (s.get("extra") or {}).get("fresh_critic") is True
        ]
        assert len(c_steps) == 1
        assert c_steps[0]["source"] == "system"
        assert "model_name" not in c_steps[0]
        assert "reasoning_effort" not in c_steps[0]
        assert c_steps[0]["extra"]["verdict"] == "TIMEOUT"
        assert c_steps[0]["extra"]["critic_fallback_attempted"] is True

        # Harbor ATIF validation if available
        try:
            from harbor.models.trajectories import Trajectory
            from harbor.utils.trajectory_validator import TrajectoryValidator

            parsed = Trajectory.model_validate(traj_to)
            assert parsed.schema_version == "ATIF-v1.8"
            validator = TrajectoryValidator()
            assert validator.validate(to_dir / "trajectory.json", validate_images=False), validator.get_errors()
        except ImportError:
            pass

    asyncio.run(_run())


def test_p2c_neon_regressions_pdftotext_fingerprint_404_failopen_and_submit_re(
    tmp_path: pathlib.Path, mock_env: Any
):
    from eval.context_profiler import profile_job_dir
    from track2_harness.agent import (
        _compute_mutation_fingerprint,
        _extract_single_curl_get_url,
    )
    from track2_harness.compactor import PinnedFactTracker

    # 1) Strict pdftotext empty_pdfs + overwrite removal
    tracker = PinnedFactTracker()
    for false_cmd in (
        "pdftotext /app/a.pdf",
        "pdftotext /app/b.pdf - > /tmp/x.txt",
        'python3 -c "import subprocess; subprocess.run([\'pdftotext\', \'/app/c.pdf\', \'-\'])"',
        "pdftotext /app/d.pdf - | grep NOMATCH || true",
    ):
        tracker.observe_shell_turn(false_cmd, "[exit_code=0]\n(no output)", exit_code=0)
    assert tracker.empty_pdfs == []

    # True standalone `pdftotext ... file.pdf -` (with harmless 2>/dev/null) flags it
    tracker.observe_shell_turn(
        "pdftotext -layout /app/output/gen.pdf - 2>/dev/null",
        "[exit_code=0]\n\x0c",
        exit_code=0,
    )
    assert tracker.is_empty_pdf("/app/output/gen.pdf")
    # Overwriting that PDF removes it from empty_pdfs
    tracker.observe_shell_turn(
        "cp /tmp/new.pdf /app/output/gen.pdf",
        "[exit_code=0]\n(no output)",
        exit_code=0,
    )
    assert not tracker.is_empty_pdf("/app/output/gen.pdf")

    # 2) Mutation fingerprint: attached -d, --json, and conservative fail-open on -T / unknown flags
    fp_d1 = _compute_mutation_fingerprint("curl -s -X POST http://erp.local/api -d'{\"id\":1}'")
    fp_d2 = _compute_mutation_fingerprint("curl -s -X POST http://erp.local/api -d'{\"id\":2}'")
    assert fp_d1 is not None and fp_d2 is not None and fp_d1 != fp_d2

    fp_j1 = _compute_mutation_fingerprint("curl -s --json '{\"id\":1}' http://erp.local/api")
    fp_j2 = _compute_mutation_fingerprint("curl -s --json '{\"id\":2}' http://erp.local/api")
    assert fp_j1 is not None and fp_j2 is not None and fp_j1 != fp_j2

    assert _compute_mutation_fingerprint("curl -s -T /tmp/a.csv http://erp.local/upload") is None
    assert _compute_mutation_fingerprint("curl -s -K /tmp/cfg http://erp.local/api") is None
    assert _compute_mutation_fingerprint("curl -s --next http://erp.local/api -d 'a=1'") is None
    assert _compute_mutation_fingerprint("curl -s --bogus http://erp.local/api -d 'a=1'") is None
    assert _compute_mutation_fingerprint("curl -s -X POST http://erp.local/api -d \"$PAYLOAD\"") is None
    assert _compute_mutation_fingerprint("curl -s -X POST http://erp.local/api -d @/tmp/body.json") is None

    # 3) Known-404 precision: multi-URL, POST 404, auth GET retry, mutation invalidation
    t404 = PinnedFactTracker()
    t404.observe_shell_turn(
        "curl -s http://erp.local/ok && curl -s http://erp.local/missing",
        "[exit_code=0]\nHTTP/1.1 200 OK\nHTTP/1.1 404 Not Found",
        exit_code=0,
    )
    assert not t404.is_known_404("http://erp.local/ok")
    assert not t404.is_known_404("http://erp.local/missing")

    t404.observe_shell_turn(
        "curl -s -X POST http://erp.local/submit -d 'x=1'",
        "[exit_code=0]\nHTTP/1.1 404 Not Found",
        exit_code=0,
    )
    assert not t404.is_known_404("http://erp.local/submit")

    # Auth/cookie/header GET retry must NOT be blocked by Guard B
    assert _extract_single_curl_get_url("curl -b /tmp/c.txt http://erp.local/secret") is None
    assert _extract_single_curl_get_url("curl --cookie k=v http://erp.local/secret") is None
    assert _extract_single_curl_get_url("curl -u user:pass http://erp.local/secret") is None
    assert _extract_single_curl_get_url("curl -H 'Authorization: Bearer x' http://erp.local/secret") is None
    assert _extract_single_curl_get_url("curl -s http://erp.local/plain") == "http://erp.local/plain"

    # Standalone GET 404 IS recorded, then invalidated after a succeeded mutation on same host
    t404.observe_shell_turn(
        "curl -s http://erp.local/item/99",
        "[exit_code=0]\nHTTP/1.1 404 Not Found",
        exit_code=0,
    )
    assert t404.is_known_404("http://erp.local/item/99")
    t404.observe_shell_turn(
        "curl -s http://mail.local/old",
        "[exit_code=0]\nHTTP/1.1 404 Not Found",
        exit_code=0,
    )
    assert t404.is_known_404("http://mail.local/old")
    t404.record_succeeded_mutation("POST http://erp.local/item/create", "POST|erp.local|/item/create|abc")
    assert not t404.is_known_404("http://erp.local/item/99")
    assert t404.is_known_404("http://mail.local/old")

    # 4b) TIMEOUT fail-open step (source="system") is NOT counted as v-pro turn by context_profiler
    req = httpx.Request("POST", "https://example.test/v1/chat/completions")
    job_dir = tmp_path / "job_failopen_prof"
    agent_dir = job_dir / "task_fo__t1" / "agent"

    async def _run_fo() -> None:
        llm = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})]),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})]),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})]),
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
                openai.APITimeoutError(request=req),
                TimeoutError("swift timed out"),
            ]
        )
        verifier_w = FakeVerifier(
            results=[
                ToolResult(
                    output="[finish_verify ok=True]",
                    is_error=False,
                    metadata={"f_hard": {"check_completed": False, "warnings": ["w"]}},
                )
            ]
        )
        await VNPTAgent(
            logs_dir=agent_dir,
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            verifier=verifier_w,
            time_budget_sec=300.0,
        ).run("Write report", mock_env, FakeContext())

    asyncio.run(_run_fo())
    report = profile_job_dir(job_dir)
    assert report["ok"] is True
    tsum = report["trials"][0]
    # 4 main agent turns: step1 (v-pro) + step2..4 (v-swift). TIMEOUT_FAILOPEN is source="system"!
    assert tsum["n_turns"] == 4
    assert tsum["tier_counts"]["v-pro"] == 1
    assert tsum["tier_counts"]["v-swift"] == 3


# =============================================================================
# M3: 4-Layer Robust Compaction (SA-6 Part B)
# =============================================================================


def _build_m3_conv(num_turns: int, *, old_size: int = 800, last_size: int = 52_000) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "Process PO-2026-88 and save /app/output/final_report.csv"},
    ]
    for i in range(num_turns):
        msgs.append(
            {
                "role": "assistant",
                "content": f"step {i}",
                "tool_calls": [
                    {
                        "id": f"m3_{i}",
                        "type": "function",
                        "function": {"name": "run_shell", "arguments": json.dumps({"command": f"echo {i}"})},
                    }
                ],
            }
        )
        msgs.append(
            {
                "role": "tool",
                "tool_call_id": f"m3_{i}",
                "content": f"[exit_code=0]\n" + (("A" * old_size) if i < num_turns - 1 else ("B" * last_size)),
            }
        )
    return msgs


def test_m3_layer1_truncation_retry_and_fallback_masked_atif_compat(
    tmp_path: pathlib.Path, mock_env: Any
):
    from track2_harness.compactor import _detect_summary_truncation

    # Direct detector edge cases
    assert _detect_summary_truncation("", "stop") == (True, "empty_response")
    assert _detect_summary_truncation('{"goal":"ok"}', "length") == (True, "finish_reason_length")
    assert _detect_summary_truncation('```json\n{"goal":"ok"}', "stop") == (True, "unclosed_code_fence")
    assert _detect_summary_truncation('{"goal":"cut', "stop") == (True, "truncated_or_invalid_json")
    assert _detect_summary_truncation("SUMMARY_1", None) == (False, None)
    assert _detect_summary_truncation("prefix " + ("x" * 130) + " ->", None) == (True, "mid_sentence_cutoff")
    assert _detect_summary_truncation("prefix " + ("x" * 130) + ' "unclosed', None) == (True, "mid_sentence_cutoff")
    assert _detect_summary_truncation('```json\n{"goal":"ok"}\n```', "stop") == (False, None)

    async def _run_unit() -> None:
        comp = ContextCompactor(max_consecutive_summary_failures=3)
        calls: list[bool] = []

        # Attempt 1 returns finish_reason="length", retry (ultra_compact=True) succeeds
        async def recover_on_retry(payload: str, *, ultra_compact: bool = False) -> dict[str, Any]:
            calls.append(ultra_compact)
            if not ultra_compact:
                return {"text": '{"goal":"partial', "finish_reason": "length"}
            return {
                "text": json.dumps(
                    {
                        "goal": "done",
                        "entities": {"PO-2026-88": "verified"},
                        "output_requirements": {"/app/output/final_report.csv": "utf8 csv"},
                        "completed_actions": {"read": "/tmp/run_shell_1.txt"},
                        "open_items": ["finish"],
                    }
                ),
                "finish_reason": "stop",
            }

        out_ok = await comp.compact_with_llm(
            _build_m3_conv(6),
            summarizer=recover_on_retry,
            pinned_facts_text="REQUIRED_OUTPUT_FILES: /app/output/final_report.csv",
        )
        assert calls == [False, True]
        assert comp.llm_summary_count == 1
        assert comp.consecutive_summary_failures == 0
        assert comp.last_compaction_event is not None
        assert comp.last_compaction_event["status"] == "compacted"
        assert comp.last_compaction_event["retries_used"] == 1
        assert comp.last_compaction_event["structured_state"] is True
        assert "[WORKING SCRATCHPAD]" in out_ok[1]["content"]

        # Both attempts truncated -> fallback_masked, NO history overwrite, counter incremented
        conv_fb = _build_m3_conv(6)
        always_trunc_calls = {"n": 0}

        async def always_truncated(payload: str, *, ultra_compact: bool = False) -> dict[str, Any]:
            always_trunc_calls["n"] += 1
            return {"text": '{"goal":"broken', "finish_reason": "length"}

        out_fb = await comp.compact_with_llm(
            conv_fb,
            summarizer=always_truncated,
            pinned_facts_text="REQUIRED_OUTPUT_FILES: /app/output/final_report.csv",
        )
        assert always_trunc_calls["n"] == 2
        assert len(out_fb) == len(conv_fb)
        assert "[WORKING SCRATCHPAD]" not in out_fb[1]["content"]
        assert "[PINNED FACTS]" in out_fb[1]["content"]
        assert comp.llm_summary_count == 1
        assert comp.consecutive_summary_failures == 1
        assert comp.last_compaction_event is not None
        assert comp.last_compaction_event["status"] == "fallback_masked"
        assert comp.last_compaction_event["fallback_reason"] == "finish_reason_length"
        assert comp.last_compaction_event["chunk_failed"] == 1
        assert comp.last_compaction_event["chunks_total"] == 1
        assert comp.last_compaction_event["retry_attempted"] is True

        # Cap anti-infinite-loop at max_consecutive_summary_failures=3
        await comp.compact_with_llm(conv_fb, summarizer=always_truncated)
        await comp.compact_with_llm(conv_fb, summarizer=always_truncated)
        assert comp.consecutive_summary_failures == 3
        before_n = always_trunc_calls["n"]
        await comp.compact_with_llm(conv_fb, summarizer=always_truncated)
        assert always_trunc_calls["n"] == before_n  # gated off!

        # Exception aborts immediately on attempt 0 WITHOUT firing ultra_compact=True retry
        comp_exc = ContextCompactor(max_consecutive_summary_failures=3)
        exc_calls = {"n": 0}

        async def raising_summarizer(payload: str, *, ultra_compact: bool = False) -> dict[str, Any]:
            exc_calls["n"] += 1
            raise RuntimeError("api down")

        out_exc = await comp_exc.compact_with_llm(conv_fb, summarizer=raising_summarizer)
        assert exc_calls["n"] == 1
        assert len(out_exc) == len(conv_fb)
        assert comp_exc.consecutive_summary_failures == 1
        assert comp_exc.last_compaction_event is not None
        assert comp_exc.last_compaction_event["status"] == "fallback_masked"
        assert comp_exc.last_compaction_event["fallback_reason"] == "exception:RuntimeError"
        assert comp_exc.last_compaction_event["retry_attempted"] is False

    asyncio.run(_run_unit())

    # End-to-end VNPTAgent fallback_masked ATIF step + usage accumulation
    async def _run_e2e() -> None:
        huge_text = "ROW=" + ("X" * 52_000)
        shell = FakeShellTool(
            results=[
                ToolResult(output="[exit_code=0]\n" + ("a" * 800), metadata={"output_kind": "text"}),
                ToolResult(output="[exit_code=0]\n" + ("b" * 800), metadata={"output_kind": "text"}),
                ToolResult(output="[exit_code=0]\n" + ("c" * 800), metadata={"output_kind": "text"}),
                ToolResult(output="[exit_code=0]\n" + ("d" * 800), metadata={"output_kind": "text"}),
                ToolResult(output="[exit_code=0]\n" + ("e" * 800), metadata={"output_kind": "text"}),
                ToolResult(output=huge_text, metadata={"output_kind": "json"}),
            ]
        )
        llm = FakeLLMClient(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo 1"})], prompt_tokens=1_000),
                _make_resp(tool_calls=[("c2", "run_shell", {"command": "echo 2"})], prompt_tokens=2_000),
                _make_resp(tool_calls=[("c3", "run_shell", {"command": "echo 3"})], prompt_tokens=3_000),
                _make_resp(tool_calls=[("c4", "run_shell", {"command": "echo 4"})], prompt_tokens=4_000),
                _make_resp(tool_calls=[("c5", "run_shell", {"command": "echo 5"})], prompt_tokens=5_000),
                _make_resp(tool_calls=[("c6", "run_shell", {"command": "cat /app/big.json"})], prompt_tokens=6_000),
                # Attempt 1: truncated
                _make_resp(content='{"goal":"cut', tool_calls=[], finish_reason="length", prompt_tokens=300, completion_tokens=90),
                # Retry (ultra_compact=True): still truncated
                _make_resp(content='{"goal":"still_cut', tool_calls=[], finish_reason="length", prompt_tokens=250, completion_tokens=80),
                # Step 7 finishes (note: next step triggers compaction again since fallback didn't shrink)
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})], prompt_tokens=4_000),
            ]
        )
        agent_dir = tmp_path / "m3_fallback_e2e"
        ctx = FakeContext()
        await VNPTAgent(
            logs_dir=agent_dir,
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell,
            verifier=FakeVerifier(),
            enable_pre_finish_audit=False,
            enable_fact_compactor=False,
        ).run("Write /app/output/final_report.csv", mock_env, ctx)

        assert ctx.metadata["compaction_count"] == 0
        flash_calls = [c for c in llm.calls if c["tier"] == "flash"]
        assert len(flash_calls) == 2
        assert flash_calls[0]["max_tokens"] == 1280
        assert flash_calls[1]["max_tokens"] == 1920
        sys_p0 = flash_calls[0]["messages"][0]["content"]
        assert "EXISTING STATE KEY INDEX" in sys_p0
        assert "add_open_items" in sys_p0
        assert "done_open_items" in sys_p0
        assert "DO NOT list raw /tmp/run_shell_* paths" in sys_p0
        traj_path = agent_dir / "trajectory.json"
        traj_data = json.loads(traj_path.read_text(encoding="utf-8"))
        fb_steps = [
            s
            for s in traj_data["steps"]
            if s.get("source") == "system" and (s.get("extra") or {}).get("status") == "fallback_masked"
        ]
        assert len(fb_steps) == 1
        assert "[COMPACTION FALLBACK: masked + pinned facts preserved]" in fb_steps[0]["message"]
        assert "[PINNED FACTS]" in fb_steps[0]["message"]
        assert fb_steps[0]["extra"]["summary_prompt_tokens"] == 550
        assert fb_steps[0]["extra"]["summary_completion_tokens"] == 170
        assert fb_steps[0]["extra"]["fallback_reason"] == "finish_reason_length"

        try:
            from harbor.models.trajectories import Trajectory
            from harbor.utils.trajectory_validator import TrajectoryValidator

            parsed = Trajectory.model_validate(traj_data)
            assert parsed.schema_version == "ATIF-v1.8"
            validator = TrajectoryValidator()
            assert validator.validate(traj_path, validate_images=False), validator.get_errors()
        except ImportError:
            pass

    asyncio.run(_run_e2e())


def test_m3_layer2_structured_json_merge_overwrites_stale_entity_and_bounds_size():
    from track2_harness.compactor import (
        _merge_scratchpad_state,
        _parse_scratchpad_state,
        _render_scratchpad_state,
    )

    prev, has_open_prev = _parse_scratchpad_state(
        json.dumps(
            {
                "goal": "Reconcile invoices",
                "entities": {"INV-01": "pending", "INV-02": "verified"},
                "output_requirements": {"/app/output/out.csv": "sorted by id"},
                "completed_actions": {"read_orders": "/tmp/run_shell_1.txt"},
                "open_items": ["check INV-01"],
            }
        )
    )
    assert prev is not None and has_open_prev is True

    # Incoming omits open_items -> previous open_items MUST be preserved; INV-01 updated and moved to newest end
    inc, has_open_inc = _parse_scratchpad_state(
        '```json\n'
        + json.dumps(
            {
                "entities": {"INV-01": "approved", "INV-03": "flagged"},
                "completed_actions": {"post_erp": "HTTP 200"},
            }
        )
        + "\n```"
    )
    assert inc is not None and has_open_inc is False

    merged = _merge_scratchpad_state(prev, inc, has_explicit_open_items=has_open_inc)
    assert merged["goal"] == "Reconcile invoices"
    assert merged["entities"]["INV-01"] == "approved"
    assert list(merged["entities"].keys()) == ["INV-02", "INV-01", "INV-03"]
    assert merged["output_requirements"] == {"/app/output/out.csv": "sorted by id"}
    assert merged["completed_actions"] == {"read_orders": "/tmp/run_shell_1.txt", "post_erp": "HTTP 200"}
    assert merged["open_items"] == ["check INV-01"]

    # Oversized state always renders as valid JSON <= max_chars while protecting output_requirements
    huge_state = {
        "goal": "Deliver final reconciliation report",
        "entities": {f"E_{i:03d}": "status_" + ("X" * 220) for i in range(40)},
        "output_requirements": {"/app/output/must_keep.csv": "exact schema"},
        "completed_actions": {f"A_{i:03d}": "result_" + ("Y" * 180) for i in range(30)},
        "open_items": ["finalize"],
    }
    rendered = _render_scratchpad_state(huge_state, max_chars=1_200)
    assert len(rendered) <= 1_200
    parsed = json.loads(rendered)
    assert parsed["output_requirements"] == {"/app/output/must_keep.csv": "exact schema"}
    assert parsed["goal"] == "Deliver final reconciliation report"


def test_m3_layer3_chunked_folding_large_old_turns_and_single_compaction_count():
    from track2_harness.compactor import _split_turns_into_chunks

    big_turns = [
        [
            {"role": "assistant", "content": f"TURN_{i:02d} " + ("x" * 400)},
            {"role": "tool", "tool_call_id": f"t_{i}", "content": f"OUT_{i:02d} " + ("y" * 500)},
        ]
        for i in range(1, 13)
    ]
    chunks = _split_turns_into_chunks(big_turns, max_chars=2_200, max_turns=4, max_chunks=3)
    assert len(chunks) == 3
    assert "TURN_12" in chunks[-1]
    assert "older chunks truncated" in chunks[0] or "TURN_01" in chunks[0]

    async def _run() -> None:
        comp = ContextCompactor(
            keep_turns=2,
            chunk_max_chars=1_800,
            chunk_max_turns=3,
            max_chunks_per_compaction=3,
            summarize_threshold_tokens=500,
            hard_summarize_threshold_tokens=600,
        )
        conv = _build_m3_conv(11, old_size=400, last_size=20_000)
        seen_payloads: list[str] = []

        async def fold_summarizer(payload: str, *, ultra_compact: bool = False) -> dict[str, Any]:
            seen_payloads.append(payload)
            idx = len(seen_payloads)
            return {
                "text": json.dumps(
                    {
                        "goal": "Batch fold",
                        "entities": {f"C{idx}": f"ok_{idx}", "SHARED": f"v{idx}"},
                        "output_requirements": {"/app/output/final_report.csv": "required"},
                        "completed_actions": {f"step_{idx}": f"/tmp/run_shell_{idx}.txt"},
                        "open_items": [f"after_{idx}"],
                    }
                ),
                "finish_reason": "stop",
            }

        out = await comp.compact_with_llm(conv, summarizer=fold_summarizer)
        assert len(seen_payloads) == 3
        assert "=== EXISTING STATE KEY INDEX (reuse exact keys; emit ONLY new/changed keys) ===" in seen_payloads[1]
        assert "Chunk 2/3" in seen_payloads[1]
        assert "Chunk 3/3" in seen_payloads[2]
        assert comp.llm_summary_count == 1
        assert comp.last_compaction_event is not None
        assert comp.last_compaction_event["status"] == "compacted"
        assert comp.last_compaction_event["chunks_processed"] == 3
        assert comp.last_compaction_event["structured_state"] is True
        assert '"SHARED": "v3"' in out[1]["content"]

        # Chunk 2 fails after retry -> preserve Chunk 1 running_state, keep old_turns intact
        comp2 = ContextCompactor(
            keep_turns=2,
            chunk_max_chars=1_800,
            chunk_max_turns=3,
            max_chunks_per_compaction=3,
            summarize_threshold_tokens=500,
            hard_summarize_threshold_tokens=600,
        )
        call_n = {"n": 0}

        async def fail_chunk2(payload: str, *, ultra_compact: bool = False) -> dict[str, Any]:
            call_n["n"] += 1
            if call_n["n"] == 1:
                return {"text": json.dumps({"goal": "ok", "entities": {"A": "1"}}), "finish_reason": "stop"}
            return {"text": '{"goal":"cut', "finish_reason": "length"}

        conv2 = _build_m3_conv(11, old_size=400, last_size=20_000)
        out2 = await comp2.compact_with_llm(conv2, summarizer=fail_chunk2)
        assert len(out2) == len(conv2)
        assert "[WORKING SCRATCHPAD]" in out2[1]["content"]
        assert '"A": "1"' in out2[1]["content"]
        assert comp2.llm_summary_count == 0
        assert comp2.canonical_state is not None
        assert comp2.canonical_state["entities"] == {"A": "1"}
        assert comp2.last_compaction_event is not None
        assert comp2.last_compaction_event["status"] == "fallback_masked"
        assert comp2.last_compaction_event["chunk_failed"] == 2
        assert comp2.last_compaction_event["chunks_total"] == 3
        assert comp2.last_compaction_event["partial_chunks_merged"] == 1
        assert comp2.last_compaction_event["structured_state"] is True
        assert '"A": "1"' in comp2.last_compaction_event["summary_text"]

    asyncio.run(_run())


def test_m3_layer4a_verified_ids_skip_app_output_self_poisoning():
    from track2_harness.compactor import PinnedFactTracker

    tracker = PinnedFactTracker()
    # Legitimate input read -> extracted
    tracker.observe_shell_turn(
        "cat /app/files/orders.csv",
        "[exit_code=0]\nPO-2026-101, real@corp.local",
        exit_code=0,
    )
    # Reading/writing /app/output -> MUST NOT pollute verified_ids or internal_emails
    tracker.observe_shell_turn(
        "cat /app/output/draft.json",
        "[exit_code=0]\nFAKE-9999, hallucinated@corp.local",
        exit_code=0,
    )
    tracker.observe_shell_turn(
        "python3 -c \"print(open('/app/output').read())\"",
        "[exit_code=0]\nBAD-1234, bad@corp.local",
        exit_code=0,
    )
    assert "PO-2026-101" in tracker.verified_ids
    assert "real@corp.local" in tracker.internal_emails
    assert "FAKE-9999" not in tracker.verified_ids
    assert "BAD-1234" not in tracker.verified_ids
    assert "hallucinated@corp.local" not in tracker.internal_emails
    assert "bad@corp.local" not in tracker.internal_emails


def test_m3_layer4b_batch_and_piped_empty_pdf_detection_without_grep_fp():
    from track2_harness.agent import _extract_single_pdftotext_target
    from track2_harness.compactor import PinnedFactTracker

    tracker = PinnedFactTracker()

    # 1) Piped safe passthroughs detected
    tracker.observe_shell_turn(
        "pdftotext /app/scan_head.pdf - | head -c 500",
        "[exit_code=0]\n\x0c\n",
        exit_code=0,
    )
    tracker.observe_shell_turn(
        "pdftotext /app/scan_wc.pdf - | wc -c",
        "[exit_code=0]\n0",
        exit_code=0,
    )
    assert tracker.is_empty_pdf("/app/scan_head.pdf")
    assert tracker.is_empty_pdf("/app/scan_wc.pdf")

    # 2) Filtering pipes MUST NOT be flagged as empty
    tracker.observe_shell_turn(
        "pdftotext /app/text_grep.pdf - | grep NOMATCH",
        "[exit_code=0]\n(no output)",
        exit_code=0,
    )
    tracker.observe_shell_turn(
        "pdftotext /app/text_awk.pdf - | awk '/NOPE/'",
        "[exit_code=0]\n(no output)",
        exit_code=0,
    )
    tracker.observe_shell_turn(
        "pdftotext /app/text_sed.pdf - | sed -n '/NOPE/p'",
        "[exit_code=0]\n(no output)",
        exit_code=0,
    )
    assert not tracker.is_empty_pdf("/app/text_grep.pdf")
    assert not tracker.is_empty_pdf("/app/text_awk.pdf")
    assert not tracker.is_empty_pdf("/app/text_sed.pdf")

    # 3) Batch loop adds empties and removes non-empties
    tracker.observe_shell_turn(
        "for f in /app/files/*.pdf; do echo \"=== $f ===\"; pdftotext \"$f\" -; done",
        (
            "[exit_code=0]\n"
            "=== /app/files/batch_empty.pdf ===\n"
            "\x0c\n"
            "=== /app/files/batch_marker.pdf ===\n"
            "(empty)\n"
            "=== /app/files/batch_good.pdf ===\n"
            "Invoice #77 total 1000\n"
            "=== /app/scan_head.pdf ===\n"
            "Now contains OCR text\n"
        ),
        exit_code=0,
    )
    assert tracker.is_empty_pdf("/app/files/batch_empty.pdf")
    assert tracker.is_empty_pdf("/app/files/batch_marker.pdf")
    assert not tracker.is_empty_pdf("/app/files/batch_good.pdf")
    assert not tracker.is_empty_pdf("/app/scan_head.pdf")

    # 4) Batch loop piped through grep MUST NOT flag
    tracker.observe_shell_turn(
        "for f in /app/files/*.pdf; do echo \"=== $f ===\"; pdftotext \"$f\" - | grep NOMATCH; done",
        "[exit_code=0]\n=== /app/files/batch_grep_ok.pdf ===\n",
        exit_code=0,
    )
    assert not tracker.is_empty_pdf("/app/files/batch_grep_ok.pdf")

    # 4b) SA-9 P2-1 negative assertions: multi-stage pipe, file output, python wrapper, tr filter
    tracker.observe_shell_turn(
        'for f in /app/*.pdf; do echo "=== $f ==="; pdftotext "$f" - | head -n 50 | grep -i invoice; done',
        "[exit_code=0]\n=== /app/multi_pipe.pdf ===\n",
        exit_code=0,
    )
    tracker.observe_shell_turn(
        'for f in /app/*.pdf; do echo "=== $f ==="; pdftotext "$f" "${f%.pdf}.txt"; done',
        "[exit_code=0]\n=== /app/to_file.pdf ===\n",
        exit_code=0,
    )
    tracker.observe_shell_turn(
        "python3 -c \"import subprocess; print('=== /app/a.pdf ==='); print(subprocess.check_output(['pdftotext', '/app/a.pdf', '-']).decode())\"",
        "[exit_code=0]\n=== /app/a.pdf ===\n",
        exit_code=0,
    )
    tracker.observe_shell_turn(
        'for f in /app/*.pdf; do echo "=== $f ==="; pdftotext "$f" - | tr -cd "0-9"; done',
        "[exit_code=0]\n=== /app/tr_filtered.pdf ===\n",
        exit_code=0,
    )
    assert not tracker.is_empty_pdf("/app/multi_pipe.pdf")
    assert not tracker.is_empty_pdf("/app/to_file.pdf")
    assert not tracker.is_empty_pdf("/app/a.pdf")
    assert not tracker.is_empty_pdf("/app/tr_filtered.pdf")

    # 5) agent._extract_single_pdftotext_target intercepts standalone & safe pipes, never grep or batch loops
    assert _extract_single_pdftotext_target("pdftotext /app/scan.pdf -") == "/app/scan.pdf"
    assert _extract_single_pdftotext_target("pdftotext /app/scan.pdf - | head -c 200") == "/app/scan.pdf"
    assert _extract_single_pdftotext_target("pdftotext /app/scan.pdf - | wc -c") == "/app/scan.pdf"
    assert _extract_single_pdftotext_target("pdftotext /app/scan.pdf - | grep foo") is None
    assert _extract_single_pdftotext_target(
        "for f in /app/*.pdf; do pdftotext \"$f\" -; done"
    ) is None


def test_m3_layer4c_pinned_required_output_filenames_and_code_map():
    from track2_harness.compactor import PinnedFactTracker

    tracker = PinnedFactTracker()
    tracker.observe_instruction(
        "Save outputs:\n"
        "1. /app/output/summary_a1.csv\n"
        "2. reconciliation.xlsx\n"
        "DOC_01 -> /app/output/doc_01.json\n"
        "FILE: ignore_me.csv\n"
    )
    # Read-only input command MAY extract additional required filenames/mappings
    tracker.observe_shell_turn(
        "cat /app/files/spec.txt",
        "[exit_code=0]\nRPT_Q4 => quarterly_report.pdf\nPOST: ignore_post.json\n",
        exit_code=0,
    )
    # Non-read or /app/output command MUST NOT extract required_outputs
    tracker.observe_shell_turn(
        "cat /app/output/fake.txt",
        "[exit_code=0]\nBAD_01 -> /app/output/bogus.csv\n",
        exit_code=0,
    )
    tracker.observe_shell_turn(
        "echo 'NOPE_01 -> /app/output/echoed.csv'",
        "[exit_code=0]\nNOPE_01 -> /app/output/echoed.csv\n",
        exit_code=0,
    )
    req = tracker.to_dict()["required_outputs"]
    assert "/app/output/summary_a1.csv" in req
    assert "reconciliation.xlsx" in req
    assert "DOC_01->/app/output/doc_01.json" in req
    assert "RPT_Q4->quarterly_report.pdf" in req
    assert not any("ignore_me.csv" in r for r in req)
    assert not any("ignore_post.json" in r for r in req)
    assert not any("bogus.csv" in r for r in req)
    assert not any("echoed.csv" in r for r in req)

    rendered = tracker.render_block()
    assert rendered.startswith("REQUIRED_OUTPUT_FILES: ")

    # >40 noisy shell numbered PDF lines must NOT evict instruction-defined /app/output entries
    noisy_lines = "\n".join(f"{i}. doc_{i:02d}.pdf" for i in range(1, 55))
    tracker.observe_shell_turn(
        "cat /app/files/index.txt",
        f"[exit_code=0]\n{noisy_lines}\n",
        exit_code=0,
    )
    req_after = tracker.to_dict()["required_outputs"]
    assert len(req_after) == 40
    assert "/app/output/summary_a1.csv" in req_after
    assert "reconciliation.xlsx" in req_after
    assert "DOC_01->/app/output/doc_01.json" in req_after
    assert "RPT_Q4->quarterly_report.pdf" in req_after


# =============================================================================
# SA-12: Delta-JSON Compaction + Partial Chunk Preservation + Python pdftotext
# =============================================================================


def test_sa12_a1_delta_json_merge_key_index_and_case_insensitive_keys():
    from track2_harness.compactor import (
        _merge_scratchpad_state,
        _parse_scratchpad_state,
        _render_state_key_index,
    )

    prev, has_open_prev = _parse_scratchpad_state(
        json.dumps(
            {
                "goal": "Audit claims",
                "entities": {
                    "KH-203": "pending verification " + ("V" * 90),
                    "DOC-09": "verified signed contract",
                },
                "output_requirements": {"/app/output/audit.csv": "UTF-8 with header"},
                "completed_actions": {"read_orders": "ok"},
                "open_items": ["Verify KH-203", "Draft audit.csv"],
            }
        )
    )
    assert prev is not None and has_open_prev is True

    # Delta JSON: lowercase key `kh-203` updates canonical `KH-203`, null skipped,
    # `done_open_items` removes case-insensitively, `add_open_items` appends deduped.
    delta_raw = json.dumps(
        {
            "entities": {
                "kh-203": "approved",
                "DROP-ME": None,
                "KH-204": "flagged",
            },
            "completed_actions": {"submit_kh203": "HTTP 200", "skip_null": None},
            "add_open_items": ["Send summary", "draft audit.csv"],
            "done_open_items": ["verify kh-203"],
        }
    )
    inc, has_open_inc = _parse_scratchpad_state(delta_raw)
    assert inc is not None and has_open_inc is False
    assert "DROP-ME" not in inc["entities"]
    assert "skip_null" not in inc["completed_actions"]
    assert inc["add_open_items"] == ["Send summary", "draft audit.csv"]
    assert inc["done_open_items"] == ["verify kh-203"]

    merged = _merge_scratchpad_state(prev, inc, has_explicit_open_items=has_open_inc)
    # Canonical 5 keys ONLY (no delta key leakage)
    assert set(merged.keys()) == {
        "goal",
        "entities",
        "output_requirements",
        "completed_actions",
        "open_items",
    }
    assert merged["goal"] == "Audit claims"
    # Canonical key preserved & moved to newest LRU end; untouched DOC-09 preserved
    assert list(merged["entities"].keys()) == ["DOC-09", "KH-203", "KH-204"]
    assert merged["entities"]["KH-203"] == "approved"
    assert merged["entities"]["DOC-09"] == "verified signed contract"
    assert merged["output_requirements"] == {"/app/output/audit.csv": "UTF-8 with header"}
    assert merged["completed_actions"] == {"read_orders": "ok", "submit_kh203": "HTTP 200"}
    assert merged["open_items"] == ["Draft audit.csv", "Send summary"]

    # Key index contains ONLY keys + goal + open_items, NEVER long map values
    key_index_str = _render_state_key_index(prev, max_chars=1_200)
    assert len(key_index_str) <= 1_200
    assert "VVVVVVVVVV" not in key_index_str
    ki = json.loads(key_index_str)
    assert set(ki.keys()) == {
        "goal",
        "entities_keys",
        "output_requirements_keys",
        "completed_actions_keys",
        "open_items",
    }
    assert ki["entities_keys"] == ["KH-203", "DOC-09"]
    assert ki["output_requirements_keys"] == ["/app/output/audit.csv"]
    assert ki["completed_actions_keys"] == ["read_orders"]

    # Oversized key index trims strictly in order:
    # entities_keys -> completed_actions_keys -> open_items -> output_requirements_keys -> goal
    big_state = {
        "goal": "G" * 160,
        "entities": {f"ENT_{i:03d}": "val" for i in range(60)},
        "output_requirements": {f"/app/output/req_{i:02d}.csv": "req" for i in range(25)},
        "completed_actions": {f"ACT_{i:03d}": "done" for i in range(35)},
        "open_items": [f"OPEN_ITEM_{i:02d}_" + ("x" * 60) for i in range(15)],
    }
    trimmed_str = _render_state_key_index(big_state, max_chars=450)
    assert len(trimmed_str) <= 450
    trimmed = json.loads(trimmed_str)
    assert trimmed["entities_keys"] == []
    assert trimmed["completed_actions_keys"] == []

    # P2-2: floor at 104 stays valid JSON <= 104, and >40/80/20 keys keep newest LRU tail
    floor_str = _render_state_key_index(big_state, max_chars=104)
    assert len(floor_str) <= 104
    assert set(json.loads(floor_str).keys()) == {
        "goal",
        "entities_keys",
        "output_requirements_keys",
        "completed_actions_keys",
        "open_items",
    }
    lru_state = {
        "goal": "LRU",
        "entities": {f"E{i:03d}": "v" for i in range(95)},
        "output_requirements": {f"O{i:02d}": "v" for i in range(50)},
        "completed_actions": {f"A{i:02d}": "v" for i in range(50)},
        "open_items": [f"I{i:02d}" for i in range(30)],
    }
    lru_ki = json.loads(_render_state_key_index(lru_state, max_chars=10_000))
    assert lru_ki["entities_keys"][0] == "E015" and lru_ki["entities_keys"][-1] == "E094"
    assert lru_ki["output_requirements_keys"][0] == "O10" and lru_ki["output_requirements_keys"][-1] == "O49"
    assert lru_ki["completed_actions_keys"][0] == "A10" and lru_ki["completed_actions_keys"][-1] == "A49"
    assert lru_ki["open_items"][0] == "I10" and lru_ki["open_items"][-1] == "I29"

    # Second compaction sends ONLY key index (not long old values) using RAM canonical_state
    async def _run_key_index_reuse() -> None:
        comp = ContextCompactor(
            keep_turns=2,
            chunk_max_chars=12_000,
            chunk_max_turns=20,
            max_chunks_per_compaction=3,
            summarize_threshold_tokens=500,
            hard_summarize_threshold_tokens=600,
            max_llm_summaries=3,
        )
        seen: list[str] = []

        async def summarizer(payload: str, *, ultra_compact: bool = False) -> dict[str, Any]:
            seen.append(payload)
            if len(seen) == 1:
                return {
                    "text": json.dumps(
                        {
                            "goal": "Audit claims",
                            "entities": {"KH-203": "UNIQUE_LONG_OLD_VALUE_1234567890"},
                            "output_requirements": {"/app/output/audit.csv": "UTF-8"},
                            "open_items": ["Check KH-203"],
                        }
                    ),
                    "finish_reason": "stop",
                }
            return {
                "text": json.dumps(
                    {
                        "entities": {"kh-203": "verified"},
                        "add_open_items": ["Finish audit.csv"],
                        "done_open_items": ["check kh-203"],
                    }
                ),
                "finish_reason": "stop",
            }

        conv1 = _build_m3_conv(6)
        conv1[3]["content"] = "[exit_code=0] KH-203 pending\n" + conv1[3]["content"]
        out1 = await comp.compact_with_llm(conv1, summarizer=summarizer)
        assert comp.canonical_state is not None
        assert "UNIQUE_LONG_OLD_VALUE_1234567890" in out1[1]["content"]

        # Append extra turns to trigger a second compaction
        conv2 = list(out1)
        for j in range(6, 11):
            conv2.append(
                {
                    "role": "assistant",
                    "content": f"step {j}",
                    "tool_calls": [
                        {
                            "id": f"m3_{j}",
                            "type": "function",
                            "function": {"name": "run_shell", "arguments": json.dumps({"command": f"echo {j}"})},
                        }
                    ],
                }
            )
            conv2.append(
                {
                    "role": "tool",
                    "tool_call_id": f"m3_{j}",
                    "content": "[exit_code=0]\n" + ("Z" * (40_000 if j == 10 else 800)),
                }
            )

        out2 = await comp.compact_with_llm(conv2, summarizer=summarizer)
        assert len(seen) == 2
        assert "=== EXISTING STATE KEY INDEX" in seen[1]
        assert "UNIQUE_LONG_OLD_VALUE_1234567890" not in seen[1]
        assert '"KH-203": "verified"' in out2[1]["content"]
        assert '"Finish audit.csv"' in out2[1]["content"]
        assert "Check KH-203" not in out2[1]["content"]
        assert "/app/output/audit.csv" in out2[1]["content"]

    asyncio.run(_run_key_index_reuse())


def test_sa12_a4b_python_subprocess_pdftotext_empty_pdf_detection():
    from track2_harness.compactor import PinnedFactTracker

    tracker = PinnedFactTracker()
    py_cmd = (
        "python3 -c \"import subprocess; "
        "print(subprocess.check_output(['pdftotext', 'tl_100_01.pdf', '-']).decode())\""
    )

    # d5 Step 12: form-feed-only section under Python subprocess pdftotext -> detected!
    tracker.observe_shell_turn(
        py_cmd,
        "[exit_code=0]\n=== tl_100_01.pdf ===\n\x0c\x0c\x0c",
        exit_code=0,
    )
    assert tracker.is_empty_pdf("tl_100_01.pdf")

    # P2-1: inline form-feed-only line `file.pdf: \x0c\x0c\x0c` MUST NOT be swallowed as bare header
    inline_ff_tracker = PinnedFactTracker()
    inline_ff_tracker.observe_shell_turn(
        py_cmd,
        "[exit_code=0]\ntl_100_01.pdf: \x0c\x0c\x0c",
        exit_code=0,
    )
    assert inline_ff_tracker.is_empty_pdf("tl_100_01.pdf")

    # d5 Step 17: summary script printing page count -> MUST NOT wipe empty_pdfs!
    tracker.observe_shell_turn(
        py_cmd,
        "[exit_code=0]\ntl_100_01.pdf: 3 trang\n",
        exit_code=0,
    )
    assert tracker.is_empty_pdf("tl_100_01.pdf")

    # d5 Step 19: explicit scanned/no-text inline marker -> detected!
    tracker.observe_shell_turn(
        py_cmd,
        "[exit_code=0]\ntl_200_02.pdf: (no text layer, need image inspection)\n",
        exit_code=0,
    )
    assert tracker.is_empty_pdf("tl_200_02.pdf")

    # Additional positive cue: scanned pdf section
    tracker.observe_shell_turn(
        py_cmd,
        "[exit_code=0]\n=== tl_300_03.pdf ===\nscanned pdf\n",
        exit_code=0,
    )
    assert tracker.is_empty_pdf("tl_300_03.pdf")

    # Negative check: bare header with zero \x0c and zero empty marker STILL returns ([], [])
    tracker.observe_shell_turn(
        "python3 -c \"import subprocess; print('=== /app/a.pdf ==='); print(subprocess.check_output(['pdftotext', '/app/a.pdf', '-']).decode())\"",
        "[exit_code=0]\n=== /app/a.pdf ===\n",
        exit_code=0,
    )
    assert not tracker.is_empty_pdf("/app/a.pdf")

    # Negative check: normal prose mentioning "scanned pdf" inside sentence must NOT false-positive
    tracker.observe_shell_turn(
        py_cmd,
        "[exit_code=0]\n=== /app/real.pdf ===\nThis is a scanned pdf summary with total 1000 VND\n",
        exit_code=0,
    )
    assert not tracker.is_empty_pdf("/app/real.pdf")


def test_sa12_e2e_partial_fallback_masked_and_atif_validation(
    tmp_path: pathlib.Path, mock_env: Any
):
    async def _run() -> None:
        # Build enough turns to trigger ONE chunked compaction on Turn 13 (>1 chunk):
        # turns 0..10 stay below threshold; turn 11 returns BIG output pushing est > 14_000.
        shell_results = [
            ToolResult(
                output=f"[exit_code=0]\n{'KH-901 ' if i == 0 else ''}" + (f"turn_{i} " * 80),
                metadata={"output_kind": "text"},
            )
            for i in range(11)
        ]
        shell_results.append(
            ToolResult(output="[exit_code=0]\n" + ("BIG " * 12_000), metadata={"output_kind": "text"})
        )
        llm_seq: list[Any] = [
            _make_resp(
                tool_calls=[(f"s{i}", "run_shell", {"command": f"echo {i}"})],
                prompt_tokens=1_000 + i * 200,
            )
            for i in range(12)
        ]
        # Chunk 1 succeeds (structured JSON)
        llm_seq.append(
            _make_resp(
                content=json.dumps(
                    {
                        "goal": "Reconcile batch",
                        "entities": {"KH-901": "verified"},
                        "output_requirements": {"/app/output/out.csv": "required"},
                        "open_items": ["Complete export"],
                    }
                ),
                tool_calls=[],
                finish_reason="stop",
                prompt_tokens=400,
                completion_tokens=60,
            )
        )
        # Chunk 2 attempt 1 (max_tokens=1280) truncated
        llm_seq.append(
            _make_resp(
                content='{"entities":{"KH-902":"cut',
                tool_calls=[],
                finish_reason="length",
                prompt_tokens=350,
                completion_tokens=1280,
            )
        )
        # Chunk 2 attempt 2 (max_tokens=1920) still truncated -> partial fallback_masked
        llm_seq.append(
            _make_resp(
                content='{"entities":{"KH-902":"still_cut',
                tool_calls=[],
                finish_reason="length",
                prompt_tokens=320,
                completion_tokens=1920,
            )
        )
        # Step 13 calls finish_task
        llm_seq.append(
            _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})], prompt_tokens=3_000)
        )
        # Critic v-pro + v-swift timeout -> fail-open TIMEOUT
        req = httpx.Request("POST", "https://example.test/v1/chat/completions")
        llm_seq.append(openai.APITimeoutError(request=req))
        llm_seq.append(TimeoutError("swift critic timeout"))

        verifier_w = FakeVerifier(
            results=[
                ToolResult(
                    output="[finish_verify ok=True]",
                    is_error=False,
                    metadata={"f_hard": {"check_completed": False, "warnings": ["w"]}},
                )
            ]
        )
        agent_dir = tmp_path / "sa12_partial_e2e"
        comp = ContextCompactor(
            keep_turns=2,
            chunk_max_chars=1_800,
            chunk_max_turns=3,
            max_chunks_per_compaction=3,
            summarize_threshold_tokens=12_000,
            hard_summarize_threshold_tokens=14_000,
        )
        llm = FakeLLMClient(llm_seq)
        ctx = FakeContext()
        await VNPTAgent(
            logs_dir=agent_dir,
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(results=shell_results),
            verifier=verifier_w,
            compactor=comp,
            time_budget_sec=300.0,
        ).run("Write /app/output/out.csv", mock_env, ctx)

        flash_calls = [c for c in llm.calls if c["tier"] == "flash"]
        assert len(flash_calls) == 3
        assert flash_calls[0]["max_tokens"] == 1280
        assert flash_calls[1]["max_tokens"] == 1280
        assert flash_calls[2]["max_tokens"] == 1920
        assert "=== EXISTING STATE KEY INDEX" in flash_calls[1]["messages"][1]["content"]
        assert comp.canonical_state is not None
        assert comp.canonical_state["entities"]["KH-901"] == "verified"

        traj_path = agent_dir / "trajectory.json"
        traj_data = json.loads(traj_path.read_text(encoding="utf-8"))
        fb_steps = [
            s
            for s in traj_data["steps"]
            if s.get("source") == "system" and (s.get("extra") or {}).get("status") == "fallback_masked"
        ]
        assert len(fb_steps) == 1
        assert "[WORKING SCRATCHPAD]" in fb_steps[0]["message"]
        assert '"KH-901": "verified"' in fb_steps[0]["message"]
        assert fb_steps[0]["extra"]["partial_chunks_merged"] == 1
        assert fb_steps[0]["extra"]["structured_state"] is True
        assert fb_steps[0]["extra"]["chunk_failed"] == 2
        assert ctx.metadata["fresh_critic_verdict"] == "TIMEOUT"
        assert ctx.metadata["finished"] is True

        try:
            from harbor.models.trajectories import Trajectory
            from harbor.utils.trajectory_validator import TrajectoryValidator

            parsed = Trajectory.model_validate(traj_data)
            assert parsed.schema_version == "ATIF-v1.8"
            validator = TrajectoryValidator()
            assert validator.validate(traj_path, validate_images=False), validator.get_errors()
        except ImportError:
            pass

    asyncio.run(_run())


# =============================================================================
# SA-16: Grounding Filter & Conditional Retry
# =============================================================================


def test_sa16_grounding_filter_strips_fabricated_ids_and_dates_preserves_valid_text():
    from track2_harness.compactor import _filter_ungrounded_delta_state

    source_text = (
        "Turn 1: run_shell echo ok -> DA-201 status=ok file=/app/tl_100_33.csv\n"
        "Turn 2: inspect_image /app/scan_01.png [+1 image(s)]\n"
    )
    incoming = {
        "goal": "Reconcile DA-201 and DA-205 by 15/05/2025",
        "entities": {
            "DA-201": "status=ok; linked note DA-206 due 15/05/2025",
            "DA-205": "approved on 15/05/2025",
            "inspect_csv_tl_100_33": "tl_100_33.csv inspected",
            "entry_with_DA-206": "should be dropped",
        },
        "output_requirements": {"/app/output/report.csv": "UTF-8"},
        "completed_actions": {"read_DA-201": "ok", "write_DA-205": "fabricated"},
        "open_items": ["Check DA-201 before 15/05/2025"],
        "add_open_items": ["Confirm DA-205 status"],
        "done_open_items": ["Verify DA-205"],
    }
    incoming_snapshot = json.loads(json.dumps(incoming))
    filtered, ungrounded = _filter_ungrounded_delta_state(incoming, source_text)

    # Does not mutate caller's incoming dict
    assert incoming == incoming_snapshot

    # Fabricated tokens completely gone from canonical fields; valid facts preserved
    assert "DA-205" not in json.dumps(filtered["entities"])
    assert "DA-206" not in json.dumps(filtered["entities"])
    assert "15/05/2025" not in json.dumps(filtered["entities"])
    assert "DA-205" not in filtered["goal"]
    assert "15/05/2025" not in filtered["goal"]
    assert "[unverified]" in filtered["goal"]
    assert "DA-201" in filtered["goal"]

    assert "DA-205" not in filtered["entities"]
    assert "entry_with_DA-206" not in filtered["entities"]
    assert filtered["entities"]["DA-201"] == "status=ok; linked note [unverified] due [unverified]"
    assert filtered["entities"]["inspect_csv_tl_100_33"] == "tl_100_33.csv inspected"
    assert filtered["output_requirements"] == {"/app/output/report.csv": "UTF-8"}
    assert filtered["completed_actions"] == {"read_DA-201": "ok"}
    assert filtered["open_items"] == ["Check DA-201 before [unverified]"]
    assert filtered["add_open_items"] == ["Confirm [unverified] status"]
    # done_open_items skipped (only removes items)
    assert filtered["done_open_items"] == ["Verify DA-205"]

    assert ungrounded == ["DA-205", "15/05/2025", "DA-206"]


def test_sa16_grounding_filter_normalizes_dates_and_case_no_false_positive():
    from track2_harness.compactor import _filter_ungrounded_delta_state

    source_text = (
        "log: project kh-203 updated on 2025-05-15; DA-201 checked; "
        "filename tl_100_33.csv; step_2 done; HTTP-404; UTF-8; SHA256; PNG200"
    )
    incoming = {
        "goal": "Track KH-203 deadline 15/05/2025",
        "entities": {
            "KH-203": "verified on 15/05/2025 and 15.05.2025 (alias KH_203, KH203)",
            "DA-201": "seen in log",
            "tl_100_33.csv": "kept intact",
            "run_shell_1": "lowercase descriptor",
            "HTTP-404": "noise prefix ignored",
            "SHA256": "noise prefix ignored",
            "PNG200": "file ext prefix ignored",
        },
        "output_requirements": {},
        "completed_actions": {},
        "open_items": [],
    }
    filtered, ungrounded = _filter_ungrounded_delta_state(incoming, source_text)
    assert ungrounded == []
    assert filtered["entities"]["KH-203"] == incoming["entities"]["KH-203"]
    assert filtered["entities"]["tl_100_33.csv"] == "kept intact"

    # DA-201 in source must NOT falsely ground DA-205; 2025-05-15 must NOT ground 16/05/2025
    bad_inc = {
        "entities": {"DA-205": "wrong id", "DA-201": "wrong date 16/05/2025"},
        "output_requirements": {},
        "completed_actions": {},
        "open_items": [],
    }
    bad_filt, bad_toks = _filter_ungrounded_delta_state(bad_inc, source_text)
    assert "DA-205" not in bad_filt["entities"]
    assert bad_filt["entities"]["DA-201"] == "wrong date [unverified]"
    assert bad_toks == ["DA-205", "16/05/2025"]


def test_sa16_conditional_retry_only_on_3plus_ungrounded_and_image_only_no_retry():
    async def _run() -> None:
        # Case A1: >= 3 fabricated tokens triggers 1 retry with feedback_note naming them; clean retry succeeds
        comp_a1 = ContextCompactor(
            keep_turns=2,
            chunk_max_chars=12_000,
            chunk_max_turns=20,
            max_chunks_per_compaction=3,
            summarize_threshold_tokens=500,
            hard_summarize_threshold_tokens=600,
        )
        seen_a1: list[tuple[str, bool, str]] = []

        async def summarizer_a1(
            payload: str, *, ultra_compact: bool = False, feedback_note: str = ""
        ) -> dict[str, Any]:
            seen_a1.append((payload, ultra_compact, feedback_note))
            if len(seen_a1) == 1:
                return {
                    "text": json.dumps(
                        {
                            "entities": {
                                "DA-205": "fake 1",
                                "DA-206": "fake 2",
                                "note": "due 15/05/2025",
                            }
                        }
                    ),
                    "finish_reason": "stop",
                }
            return {
                "text": json.dumps({"entities": {"/app/ok.txt": "image inspected (text not transcribed)"}}),
                "finish_reason": "stop",
            }

        await comp_a1.compact_with_llm(_build_m3_conv(6), summarizer=summarizer_a1)
        ev_a1 = comp_a1.last_compaction_event
        assert ev_a1 is not None
        assert len(seen_a1) == 2
        assert seen_a1[1][1] is False  # non-shrinking retry (ultra_compact=False)
        for tok in ("DA-205", "DA-206", "15/05/2025"):
            assert tok in seen_a1[1][2]
        assert ev_a1["ungrounded_retry_triggered"] is True
        assert ev_a1["retries_used"] == 1
        assert ev_a1["ungrounded_tokens_before_filter"] == 3
        assert ev_a1["ungrounded_tokens_filtered"] == 0
        assert set(ev_a1["ungrounded_tokens_sample"]) >= {"DA-205", "DA-206", "15/05/2025"}

        # Case A2: Retry still sneaks 1 fake token in -> 0-token filter ALWAYS strips it before canonical_state
        comp_a2 = ContextCompactor(
            keep_turns=2,
            chunk_max_chars=12_000,
            chunk_max_turns=20,
            max_chunks_per_compaction=3,
            summarize_threshold_tokens=500,
            hard_summarize_threshold_tokens=600,
        )
        calls_a2 = 0

        async def summarizer_a2(
            payload: str, *, ultra_compact: bool = False, feedback_note: str = ""
        ) -> dict[str, Any]:
            nonlocal calls_a2
            calls_a2 += 1
            if calls_a2 == 1:
                return {
                    "text": json.dumps({"entities": {"DA-205": "x", "DA-206": "y", "d": "15/05/2025"}}),
                    "finish_reason": "stop",
                }
            return {
                "text": json.dumps({"entities": {"note": "verified with DA-209"}}),
                "finish_reason": "stop",
            }

        await comp_a2.compact_with_llm(_build_m3_conv(6), summarizer=summarizer_a2)
        ev_a2 = comp_a2.last_compaction_event
        assert ev_a2 is not None
        assert calls_a2 == 2
        assert ev_a2["ungrounded_retry_triggered"] is True
        assert ev_a2["ungrounded_tokens_before_filter"] == 3
        assert ev_a2["ungrounded_tokens_filtered"] == 1
        assert "DA-209" not in json.dumps(comp_a2.canonical_state)
        assert comp_a2.canonical_state["entities"]["note"] == "verified with [unverified]"

        # Case B: < 3 ungrounded tokens or image-only note -> 0 retries (calls == 1)
        comp_b = ContextCompactor(
            keep_turns=2,
            chunk_max_chars=12_000,
            chunk_max_turns=20,
            max_chunks_per_compaction=3,
            summarize_threshold_tokens=500,
            hard_summarize_threshold_tokens=600,
        )
        calls_b = 0

        async def summarizer_b(
            payload: str, *, ultra_compact: bool = False, feedback_note: str = ""
        ) -> dict[str, Any]:
            nonlocal calls_b
            calls_b += 1
            return {
                "text": json.dumps(
                    {
                        "entities": {
                            "scan_01.png": "image inspected (text not transcribed)",
                            "note": "stray DA-205 and 15/05/2025",
                        }
                    }
                ),
                "finish_reason": "stop",
            }

        await comp_b.compact_with_llm(_build_m3_conv(6), summarizer=summarizer_b)
        ev_b = comp_b.last_compaction_event
        assert ev_b is not None
        assert calls_b == 1
        assert ev_b["ungrounded_retry_triggered"] is False
        assert ev_b["retries_used"] == 0
        assert ev_b["ungrounded_tokens_before_filter"] == 2
        assert ev_b["ungrounded_tokens_filtered"] == 2
        assert "DA-205" not in json.dumps(comp_b.canonical_state)
        assert "15/05/2025" not in json.dumps(comp_b.canonical_state)
        assert comp_b.canonical_state["entities"]["scan_01.png"] == "image inspected (text not transcribed)"

        # Case C1: Conditional retry hits finish_reason="length" -> falls back to filtered attempt 0
        comp_c1 = ContextCompactor(
            keep_turns=2,
            chunk_max_chars=12_000,
            chunk_max_turns=20,
            max_chunks_per_compaction=3,
            summarize_threshold_tokens=500,
            hard_summarize_threshold_tokens=600,
        )
        calls_c1 = 0

        async def summarizer_c1(
            payload: str, *, ultra_compact: bool = False, feedback_note: str = ""
        ) -> dict[str, Any]:
            nonlocal calls_c1
            calls_c1 += 1
            if calls_c1 == 1:
                return {
                    "text": json.dumps(
                        {
                            "entities": {
                                "keep_me": "valid fact with DA-205",
                                "DA-206": "drop",
                                "d": "15/05/2025",
                            }
                        }
                    ),
                    "finish_reason": "stop",
                }
            return {"text": '{"entities":{"cut', "finish_reason": "length"}

        await comp_c1.compact_with_llm(_build_m3_conv(6), summarizer=summarizer_c1)
        ev_c1 = comp_c1.last_compaction_event
        assert ev_c1 is not None and ev_c1["status"] == "compacted"
        assert ev_c1["ungrounded_retry_triggered"] is True
        assert ev_c1["ungrounded_tokens_filtered"] == 3
        assert comp_c1.canonical_state["entities"]["keep_me"] == "valid fact with [unverified]"
        assert "DA-206" not in comp_c1.canonical_state["entities"]

        # Case C2: Conditional retry raises exception -> falls back to filtered attempt 0
        comp_c2 = ContextCompactor(
            keep_turns=2,
            chunk_max_chars=12_000,
            chunk_max_turns=20,
            max_chunks_per_compaction=3,
            summarize_threshold_tokens=500,
            hard_summarize_threshold_tokens=600,
        )
        calls_c2 = 0

        async def summarizer_c2(
            payload: str, *, ultra_compact: bool = False, feedback_note: str = ""
        ) -> dict[str, Any]:
            nonlocal calls_c2
            calls_c2 += 1
            if calls_c2 == 1:
                return {
                    "text": json.dumps(
                        {
                            "entities": {
                                "keep_me": "alive DA-205",
                                "DA-206": "drop",
                                "d": "15/05/2025",
                            }
                        }
                    ),
                    "finish_reason": "stop",
                }
            raise RuntimeError("transient retry boom")

        await comp_c2.compact_with_llm(_build_m3_conv(6), summarizer=summarizer_c2)
        ev_c2 = comp_c2.last_compaction_event
        assert ev_c2 is not None and ev_c2["status"] == "compacted"
        assert ev_c2["ungrounded_retry_triggered"] is True
        assert comp_c2.canonical_state["entities"]["keep_me"] == "alive [unverified]"
        assert "DA-206" not in comp_c2.canonical_state["entities"]

        # Case D: can_retry_ungrounded returning False suppresses retry while still filtering
        comp_d = ContextCompactor(
            keep_turns=2,
            chunk_max_chars=12_000,
            chunk_max_turns=20,
            max_chunks_per_compaction=3,
            summarize_threshold_tokens=500,
            hard_summarize_threshold_tokens=600,
        )
        calls_d = 0

        async def summarizer_d(
            payload: str, *, ultra_compact: bool = False, feedback_note: str = ""
        ) -> dict[str, Any]:
            nonlocal calls_d
            calls_d += 1
            return {
                "text": json.dumps({"entities": {"DA-205": "a", "DA-206": "b", "d": "15/05/2025"}}),
                "finish_reason": "stop",
            }

        await comp_d.compact_with_llm(
            _build_m3_conv(6),
            summarizer=summarizer_d,
            can_retry_ungrounded=lambda: False,
        )
        ev_d = comp_d.last_compaction_event
        assert ev_d is not None
        assert calls_d == 1
        assert ev_d["ungrounded_retry_triggered"] is False
        assert ev_d["ungrounded_tokens_before_filter"] == 3
        assert ev_d["ungrounded_tokens_filtered"] == 3

        # Case E: legacy 1-arg summarizer gets [CORRECTION: ...] prepended to payload
        comp_e = ContextCompactor(
            keep_turns=2,
            chunk_max_chars=12_000,
            chunk_max_turns=20,
            max_chunks_per_compaction=3,
            summarize_threshold_tokens=500,
            hard_summarize_threshold_tokens=600,
        )
        legacy_payloads: list[str] = []

        async def summarizer_legacy(payload: str) -> str:
            legacy_payloads.append(payload)
            if len(legacy_payloads) == 1:
                return json.dumps({"entities": {"DA-205": "a", "DA-206": "b", "d": "15/05/2025"}})
            return json.dumps({"entities": {"ok_key": "clean"}})

        await comp_e.compact_with_llm(_build_m3_conv(6), summarizer=summarizer_legacy)
        assert len(legacy_payloads) == 2
        assert legacy_payloads[1].startswith("[CORRECTION: ")
        assert "DA-205" in legacy_payloads[1]

    asyncio.run(_run())


def test_sa16_agent_grounding_prompt_feedback_note_and_atif_keys(
    tmp_path: pathlib.Path, mock_env: Any
):
    async def _run() -> None:
        shell_results = [
            ToolResult(output="[exit_code=0]\n" + (f"turn_{i} " * 80), metadata={"output_kind": "text"})
            for i in range(5)
        ]
        shell_results.append(
            ToolResult(output="[exit_code=0]\n" + ("BIG " * 12_000), metadata={"output_kind": "text"})
        )
        llm_seq: list[Any] = [
            _make_resp(
                tool_calls=[(f"s{i}", "run_shell", {"command": f"echo {i}"})],
                prompt_tokens=1_000 + i * 200,
            )
            for i in range(6)
        ]
        # Compaction attempt 0: emits 3 fabricated tokens -> triggers conditional grounding retry
        llm_seq.append(
            _make_resp(
                content=json.dumps(
                    {"entities": {"DA-205": "fake1", "DA-206": "fake2", "note": "due 15/05/2025"}}
                ),
                tool_calls=[],
                finish_reason="stop",
                prompt_tokens=300,
                completion_tokens=40,
            )
        )
        # Compaction attempt 1 (grounding retry): clean output
        llm_seq.append(
            _make_resp(
                content=json.dumps(
                    {"entities": {"tl_100_33.csv": "image inspected (text not transcribed)"}}
                ),
                tool_calls=[],
                finish_reason="stop",
                prompt_tokens=320,
                completion_tokens=30,
            )
        )
        # Finish task (1st on swift may hit Gate 2 pre-finish audit -> 2nd on pro succeeds)
        llm_seq.append(
            _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})], prompt_tokens=2_000)
        )
        llm_seq.append(
            _make_resp(tool_calls=[("f2", "finish_task", {"summary": "done"})], prompt_tokens=2_100)
        )

        agent_dir = tmp_path / "sa16_e2e"
        comp = ContextCompactor(
            keep_turns=2,
            chunk_max_chars=12_000,
            chunk_max_turns=20,
            max_chunks_per_compaction=3,
            summarize_threshold_tokens=12_000,
            hard_summarize_threshold_tokens=14_000,
        )
        llm = FakeLLMClient(llm_seq)
        ctx = FakeContext()
        await VNPTAgent(
            logs_dir=agent_dir,
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(results=shell_results),
            verifier=FakeVerifier(),
            compactor=comp,
            enable_fresh_critic=False,
            time_budget_sec=300.0,
        ).run("Write /app/output/out.csv", mock_env, ctx)

        flash_calls = [c for c in llm.calls if c["tier"] == "flash"]
        assert len(flash_calls) == 2
        sys0 = flash_calls[0]["messages"][0]["content"]
        assert "CANNOT see images" in sys0
        assert "image inspected (text not transcribed)" in sys0
        assert "tl_100_33.csv" in sys0
        assert flash_calls[0]["max_tokens"] == 1280

        sys1 = flash_calls[1]["messages"][0]["content"]
        assert "CORRECTION REQUIRED:" in sys1
        assert "DA-205" in sys1
        assert flash_calls[1]["max_tokens"] == 1920

        traj_path = agent_dir / "trajectory.json"
        traj_data = json.loads(traj_path.read_text(encoding="utf-8"))
        comp_steps = [
            s
            for s in traj_data["steps"]
            if s.get("source") == "system" and (s.get("extra") or {}).get("event") == "context_compaction"
        ]
        assert len(comp_steps) == 1
        extra = comp_steps[0]["extra"]
        assert extra["status"] == "compacted"
        assert extra["ungrounded_tokens_filtered"] == 0
        assert extra["ungrounded_tokens_before_filter"] == 3
        assert set(extra["ungrounded_tokens_sample"]) >= {"DA-205", "DA-206", "15/05/2025"}
        assert extra["ungrounded_retry_triggered"] is True

        try:
            from harbor.models.trajectories import Trajectory
            from harbor.utils.trajectory_validator import TrajectoryValidator

            parsed = Trajectory.model_validate(traj_data)
            assert parsed.schema_version == "ATIF-v1.8"
            validator = TrajectoryValidator()
            assert validator.validate(traj_path, validate_images=False), validator.get_errors()
        except ImportError:
            pass

    asyncio.run(_run())


def test_sa17_grounding_regex_lookaheads_noise_prefixes_and_truncation_retry_filter():
    from track2_harness.compactor import _filter_ungrounded_delta_state

    # (a) P1: prefixed source filenames ground inner 2-segment IDs
    source_p1 = "files: scan_DA-201.png file_KH-203.pdf status_ok_HD-105 report_INV-900.csv"
    inc_p1 = {
        "entities": {
            "DA-201": "ok",
            "KH-203": "ok",
            "HD-105": "ok",
            "INV-900": "ok",
        },
        "output_requirements": {},
        "completed_actions": {},
        "open_items": [],
    }
    filt_p1, ungr_p1 = _filter_ungrounded_delta_state(inc_p1, source_p1)
    assert ungr_p1 == []
    assert set(filt_p1["entities"].keys()) == {"DA-201", "KH-203", "HD-105", "INV-900"}

    # (b) P2: mixed-separator valid wrappers pass; fabricated inner IDs caught; structural noise ignored
    source_p2 = "DA-201 verified; KH-203 verified"
    inc_p2 = {
        "entities": {
            "READ_DA-201": "ok",
            "CHECK_KH-203": "ok",
            "POST_DA-201": "ok",
            "MAX_LEN_100": "ok",
            "ERR_404": "ok",
            "PAGE_2": "ok",
            "PART_1": "ok",
            "API_V2": "ok",
            "FILE_01": "ok",
            "PDF_DA-205": "drop1",
            "PNG_KH-999": "drop2",
            "IMAGE_DA-206": "drop3",
            "STATUS_OK_DA-205": "drop4",
            "CHECK_ID_KH-999": "drop5",
            "PDF_DA_205": "drop6",
        },
        "output_requirements": {},
        "completed_actions": {},
        "open_items": [],
    }
    filt_p2, ungr_p2 = _filter_ungrounded_delta_state(inc_p2, source_p2)
    for keep_key in (
        "READ_DA-201",
        "CHECK_KH-203",
        "POST_DA-201",
        "MAX_LEN_100",
        "ERR_404",
        "PAGE_2",
        "PART_1",
        "API_V2",
        "FILE_01",
    ):
        assert keep_key in filt_p2["entities"], keep_key
    for drop_key in (
        "PDF_DA-205",
        "PNG_KH-999",
        "IMAGE_DA-206",
        "STATUS_OK_DA-205",
        "CHECK_ID_KH-999",
        "PDF_DA_205",
    ):
        assert drop_key not in filt_p2["entities"], drop_key
    assert set(ungr_p2) == {"DA-205", "KH-999", "DA-206", "DA_205"}

    # (c) P3: attempt 0 truncated -> attempt 1 (ultra_compact=True) with >=3 fake tokens
    # MUST run unconditional 0-token filter and NEVER trigger a 3rd call!
    async def _run_trunc_then_fake() -> None:
        comp = ContextCompactor(
            keep_turns=2,
            chunk_max_chars=12_000,
            chunk_max_turns=20,
            max_chunks_per_compaction=3,
            summarize_threshold_tokens=500,
            hard_summarize_threshold_tokens=600,
        )
        calls: list[bool] = []

        async def summarizer(
            payload: str, *, ultra_compact: bool = False, feedback_note: str = ""
        ) -> dict[str, Any]:
            calls.append(ultra_compact)
            if len(calls) == 1:
                return {"text": '{"entities":{"cut', "finish_reason": "length"}
            return {
                "text": json.dumps(
                    {
                        "entities": {
                            "keep": "note with DA-205",
                            "DA-206": "fake",
                            "due": "15/05/2025",
                        }
                    }
                ),
                "finish_reason": "stop",
            }

        await comp.compact_with_llm(_build_m3_conv(6), summarizer=summarizer)
        assert calls == [False, True]
        ev = comp.last_compaction_event
        assert ev is not None
        assert ev["status"] == "compacted"
        assert ev["ungrounded_retry_triggered"] is False
        assert ev["retries_used"] == 1
        assert ev["ungrounded_tokens_before_filter"] == 3
        assert ev["ungrounded_tokens_filtered"] == 3
        assert comp.canonical_state["entities"]["keep"] == "note with [unverified]"
        assert "DA-206" not in comp.canonical_state["entities"]
        assert "15/05/2025" not in json.dumps(comp.canonical_state)

    asyncio.run(_run_trunc_then_fake())


def test_parallel_image_guards_do_not_pollute_pinned_tracker(
    tmp_path: pathlib.Path,
    mock_env: Any,
) -> None:
    """blocked_text_image, dedup_inspect_image, and deferred_image_burst must not be pinned."""

    class _CapturingCompactor:
        llm_summary_count = 0
        last_compaction_event = None

        def __init__(self) -> None:
            self.pinned_snapshots: list[str] = []

        async def compact_with_llm(self, messages: list[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
            self.pinned_snapshots.append(str(kwargs.get("pinned_facts_text", "")))
            return messages

    class _RecordingVision:
        def __init__(self) -> None:
            self.calls: list[tuple[str, int]] = []

        async def inspect_image(
            self, env: Any, path: str, page: int = 1, crop_box: Any = None, **kwargs: Any
        ) -> ToolResult:
            self.calls.append((path, page))
            return ToolResult(output=f"Loaded {path} page {page}", is_error=False)

    async def _run() -> None:
        comp = _CapturingCompactor()
        vision = _RecordingVision()
        llm = FakeLLMClient(
            [
                _make_resp(
                    tool_calls=[
                        ("i1", "inspect_image", {"path": "/app/scan.pdf", "page": 1}),
                        ("i2", "inspect_image", {"path": "/app/notes.txt", "page": 1}),
                        ("i3", "inspect_image", {"path": "/app/scan.pdf", "page": 1}),
                        ("i4", "inspect_image", {"path": "/app/scan.pdf", "page": 2}),
                    ],
                    prompt_tokens=500,
                    completion_tokens=40,
                ),
                _make_resp(
                    tool_calls=[("f1", "finish_task", {"summary": "done"})],
                    prompt_tokens=600,
                    completion_tokens=20,
                ),
            ]
        )
        ctx = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "parallel_img_guard_pinned",
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=FakeShellTool(),
            vision_tool=vision,
            verifier=FakeVerifier(),
            compactor=comp,
            enable_pre_finish_audit=False,
            enable_parallel_read_tools=True,
            parallel_max_images_per_turn=1,
        ).run("Inspect scan pages", mock_env, ctx)

        assert vision.calls == [("/app/scan.pdf", 1)]
        assert ctx.metadata["dedup_image_calls"] == 1
        assert ctx.metadata["deferred_image_calls"] == 1
        latest_pinned = comp.pinned_snapshots[-1]
        assert "/app/scan.pdf#p1" in latest_pinned
        assert "/app/scan.pdf#p2" not in latest_pinned
        assert "/app/notes.txt" not in latest_pinned

    asyncio.run(_run())


def test_doc_offload_api_error_fails_open_under_parallel_batch(
    tmp_path: pathlib.Path,
    mock_env: Any,
) -> None:
    """RateLimitError/InternalServerError in optional v-flash offload keeps succeeded shell output."""
    req = httpx.Request("POST", "https://example.local/v1/chat/completions")
    big_out = "row_id=42\n" + ("alpha beta gamma delta\n" * 700)
    assert len(big_out) > 12_000

    class _CapturingCompactor:
        llm_summary_count = 0
        last_compaction_event = None

        def __init__(self) -> None:
            self.pinned_snapshots: list[str] = []

        async def compact_with_llm(self, messages: list[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
            self.pinned_snapshots.append(str(kwargs.get("pinned_facts_text", "")))
            return messages

    async def _run_case(label: str, api_exc: Exception) -> None:
        comp = _CapturingCompactor()
        shell = FakeShellTool(
            results=[
                ToolResult(output="[exit_code=0]\ninit ok", is_error=False),
                ToolResult(
                    output=big_out,
                    is_error=False,
                    metadata={
                        "exit_code": 0,
                        "saved_path": "/tmp/run_shell_big_apierr.txt",
                        "output_kind": "text",
                    },
                ),
            ]
        )
        llm = FakeLLMClient(
            [
                _make_resp(
                    tool_calls=[("c1", "run_shell", {"command": "ls"})],
                    prompt_tokens=13_000,
                    completion_tokens=20,
                ),
                _make_resp(
                    tool_calls=[("c2", "run_shell", {"command": "cat /app/big.txt"})],
                    prompt_tokens=13_100,
                    completion_tokens=20,
                ),
                api_exc,
                _make_resp(
                    tool_calls=[("f1", "finish_task", {"summary": "done"})],
                    prompt_tokens=13_200,
                    completion_tokens=20,
                ),
            ]
        )
        ctx = FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / f"offload_fail_open_{label}",
            llm_client=llm,
            bootstrapper=FakeBootstrapper(),
            shell_tool=shell,
            verifier=FakeVerifier(),
            compactor=comp,
            enable_pre_finish_audit=False,
            enable_parallel_read_tools=True,
        ).run("Analyze big file", mock_env, ctx)

        assert ctx.metadata["doc_offload_count"] == 0
        assert ctx.metadata["finished"] is True
        step3_tool_msg = llm.calls[3]["messages"][-1]["content"]
        assert step3_tool_msg == big_out
        assert "Tool execution error for run_shell" not in step3_tool_msg
        assert "/tmp/run_shell_big_apierr.txt" in comp.pinned_snapshots[-1]

    asyncio.run(
        _run_case(
            "429",
            openai.RateLimitError("429", response=httpx.Response(429, request=req), body=None),
        )
    )
    asyncio.run(
        _run_case(
            "500",
            openai.InternalServerError("500", response=httpx.Response(500, request=req), body=None),
        )
    )

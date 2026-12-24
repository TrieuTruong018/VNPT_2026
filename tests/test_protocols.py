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
        conv.append({"role": "tool", "tool_call_id": f"call_{i}", "content": ("output_" * 80) + str(i)})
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
        assert "[CONTEXT SUMMARY]" in out[1]["content"]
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
    ) == ("pro", "low")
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

    # Post-GUI-screenshot routes to pro/low; stuck/loop routes to pro/medium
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
        assert (llm.calls[1]["tier"], llm.calls[1]["reasoning_effort"]) == ("pro", "low")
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
        conv.append({"role": "tool", "tool_call_id": f"c_{i}", "content": ("res_" * 120) + str(i)})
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
        assert "[CONTEXT SUMMARY]" in first[1]["content"]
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
            first.append({"role": "tool", "tool_call_id": f"c_{j}", "content": ("more_" * 120) + str(j)})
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
    assert agent.max_steps == 56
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
        )
        await agent.run("Task", mock_env, ctx)
        assert [c["tier"] for c in llm.calls] == ["pro", "swift", "swift", "swift", "pro"]
        assert llm.calls[4]["reasoning_effort"] == "medium"
        assert ctx.metadata["pre_finish_audit_used"] is True
        assert ctx.metadata["finish_rejections"] == 0
        assert ctx.metadata["finished"] is True
        assert ctx.metadata["stop_reason"] == "finished"

        # Skip when remaining_steps < 2 OR tokens >= 90% OR step < 4 OR time <= 75s
        for label, kw in (
            ("low_steps", {"max_steps": 5, "time_budget_sec": 550.0, "token_budget_per_task": 100_000}),
            ("low_time", {"max_steps": 12, "time_budget_sec": 60.0, "token_budget_per_task": 100_000}),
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
        ).run("Task", mock_env, ctx_g2b)
        assert [c["tier"] for c in llm_g2b.calls] == ["pro", "swift", "swift", "swift", "pro", "pro"]
        assert ctx_g2b.metadata["pre_finish_audit_used"] is True
        assert ctx_g2b.metadata["finished"] is True

    asyncio.run(_run())

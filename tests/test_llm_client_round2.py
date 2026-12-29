"""Unit tests for Round 2 zero-crash LLM resilience, Retry-After clamping & tier fallback."""

from __future__ import annotations

import asyncio
import datetime
import email.utils
import json
import pathlib
import time
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest

from track2_harness.agent import VNPTAgent
from track2_harness.compactor import ContextCompactor
from track2_harness.llm_client import (
    ROUND2_SURVIVE_ERRORS_ENV_VAR,
    Round2TransientExhaustedError,
    VNPTLLMClient,
    VNPTModelRegistry,
    call_with_bounded_retry,
    is_round2_survive_errors_enabled,
    is_round2_transient_error,
)
from track2_harness.protocols import BootstrapInfo, ToolResult


_REQ = httpx.Request("POST", "https://api.genai.vnpt.vn/llm/v1/chat/completions")
_REG = VNPTModelRegistry(
    flash="vnptai-hackathon-2026/v-flash",
    swift="vnptai-hackathon-2026/v-swift",
    pro="vnptai-hackathon-2026/v-pro",
)


class _ServiceUnavailableError(Exception):
    """Mimic gateway ServiceUnavailableError class name."""


_ServiceUnavailableError.__name__ = "ServiceUnavailableError"


def _make_resp(
    *,
    content: str | None = "ok",
    tool_calls: list[tuple[str, str, dict[str, Any]]] | None = None,
    finish_reason: str = "stop",
    prompt_tokens: int = 50,
    completion_tokens: int = 10,
) -> Any:
    tc_objs = [
        SimpleNamespace(
            id=cid,
            function=SimpleNamespace(name=fname, arguments=json.dumps(args, ensure_ascii=False)),
        )
        for cid, fname, args in (tool_calls or [])
    ]
    msg = SimpleNamespace(
        content=content,
        tool_calls=tc_objs,
        reasoning_content=None,
    )
    usage = SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        prompt_tokens_details=SimpleNamespace(cached_tokens=0),
    )
    return SimpleNamespace(
        choices=[SimpleNamespace(message=msg, finish_reason=finish_reason)],
        usage=usage,
    )


def _make_429(retry_after: str | None = None) -> openai.RateLimitError:
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    return openai.RateLimitError(
        "rate limit exceeded",
        response=httpx.Response(429, headers=headers, request=_REQ),
        body=None,
    )


def _make_status_err(code: int, message: str | None = None) -> openai.APIStatusError:
    resp = httpx.Response(code, request=_REQ)
    if code == 500:
        return openai.InternalServerError(message or "backend failure", response=resp, body=None)
    if code == 400:
        return openai.BadRequestError(message or "bad request", response=resp, body=None)
    if code == 401:
        return openai.AuthenticationError(message or "unauthorized", response=resp, body=None)
    return openai.APIStatusError(message or f"http {code}", response=resp, body=None)


def _make_transient_error(kind: str) -> BaseException:
    if kind == "500":
        return _make_status_err(500, "temporary upstream failure")
    if kind == "502":
        return _make_status_err(502)
    if kind == "503":
        return _make_status_err(503)
    if kind == "504":
        return _make_status_err(504)
    if kind == "ServiceUnavailableError":
        return _ServiceUnavailableError("service unavailable")
    if kind == "APIConnectionError":
        return openai.APIConnectionError(request=_REQ)
    if kind == "APITimeoutError":
        return openai.APITimeoutError(request=_REQ)
    raise ValueError(f"Unknown error kind: {kind}")


class _FakeBootstrapper:
    async def inspect(self, env: Any) -> BootstrapInfo:
        return BootstrapInfo(
            cwd="/app",
            files_tree="/app/input.txt",
            has_session_cookie=False,
            has_gui_token=False,
            has_x11_display=False,
            gui_mode="none",
            reachable_services=(),
            installed_tools={"python3": True},
            raw_summary="cwd=/app | gui_mode=none",
        )


class _FakeSkillStore:
    def list_skills(self) -> list[str]:
        return []

    def load_skill(self, name: str) -> ToolResult:
        return ToolResult(output=f"Loaded {name}")


class _FakeShellTool:
    async def run(self, env: Any, command: str, timeout_sec: int = 60) -> ToolResult:
        return ToolResult(output=f"[exit_code=0]\nran: {command}")


class _FakeVerifier:
    def __init__(self, result: ToolResult | None = None) -> None:
        self._result = result or ToolResult(
            output="[finish_verify ok=True]\nVERIFY_OK",
            is_error=False,
            metadata={"check_completed": True, "warnings": []},
        )

    async def verify_outputs(
        self, env: Any, summary: str, instruction: str = ""
    ) -> ToolResult:
        return self._result


class _FakeContext:
    def __init__(self) -> None:
        self.n_input_tokens = 0
        self.n_output_tokens = 0
        self.n_cache_tokens = 0
        self.metadata: dict[str, Any] = {}


# =============================================================================
# 1. 429 Retry-After (seconds, HTTP-date, absent) & deadline clamping
# =============================================================================


def test_429_retry_after_seconds_http_date_and_default_clamped(monkeypatch: pytest.MonkeyPatch):
    sleeps: list[float] = []

    async def _fake_sleep(sec: float) -> None:
        sleeps.append(float(sec))

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)

    async def _run() -> None:
        # Case A: numeric Retry-After honored within deadline_ts
        calls_a = 0

        async def _fn_a() -> str:
            nonlocal calls_a
            calls_a += 1
            if calls_a == 1:
                raise _make_429("7")
            return "ok_seconds"

        assert await call_with_bounded_retry(_fn_a, max_attempts=3, deadline_ts=time.monotonic() + 30.0) == "ok_seconds"
        assert calls_a == 2
        assert sleeps[-1] == pytest.approx(7.0, abs=0.05)

        # Case B: HTTP-date Retry-After honored and clamped to rem - 2.0 when near deadline
        sleeps.clear()
        future_dt = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=25)
        http_date = email.utils.format_datetime(future_dt, usegmt=True)
        calls_b = 0

        async def _fn_b() -> str:
            nonlocal calls_b
            calls_b += 1
            if calls_b == 1:
                raise _make_429(http_date)
            return "ok_date"

        assert await call_with_bounded_retry(_fn_b, max_attempts=3, deadline_ts=time.monotonic() + 10.0) == "ok_date"
        assert calls_b == 2
        # rem ~ 10s, Retry-After ~ 25s -> clamped to ~8s (>= 2s left to retry)
        assert 6.5 <= sleeps[-1] <= 8.5

        # Case C: no Retry-After -> uses rate_limit_waits, clamped to rem - 2.0
        sleeps.clear()
        calls_c = 0

        async def _fn_c() -> str:
            nonlocal calls_c
            calls_c += 1
            if calls_c == 1:
                raise _make_429(None)
            return "ok_default"

        assert await call_with_bounded_retry(
            _fn_c,
            max_attempts=3,
            rate_limit_waits=(15.0, 30.0, 45.0),
            deadline_ts=time.monotonic() + 40.0,
        ) == "ok_default"
        assert calls_c == 2
        assert sleeps[-1] == pytest.approx(15.0, abs=0.1)

        sleeps.clear()
        calls_d = 0

        async def _fn_d() -> str:
            nonlocal calls_d
            calls_d += 1
            if calls_d == 1:
                raise _make_429(None)
            return "ok_clamped"

        assert await call_with_bounded_retry(
            _fn_d,
            max_attempts=3,
            rate_limit_waits=(15.0, 30.0, 45.0),
            deadline_ts=time.monotonic() + 6.0,
        ) == "ok_clamped"
        assert calls_d == 2
        assert 2.5 <= sleeps[-1] <= 4.5

    asyncio.run(_run())


# =============================================================================
# 2. Continuous transient errors on v-pro -> fallback pro -> swift -> flash
# =============================================================================


@pytest.mark.parametrize(
    "err_kind",
    ["500", "502", "503", "504", "ServiceUnavailableError", "APIConnectionError", "APITimeoutError"],
)
def test_round2_fallback_pro_swift_flash_recovers(
    err_kind: str, monkeypatch: pytest.MonkeyPatch
):
    async def _fast_sleep(_sec: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)
    models_called: list[str] = []

    async def _create(**kwargs: Any) -> Any:
        model = kwargs["model"]
        models_called.append(model)
        if model in (_REG.pro, _REG.swift):
            raise _make_transient_error(err_kind)
        return _make_resp(content=f"recovered_on_flash_{err_kind}")

    fake_openai = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))
    client = VNPTLLMClient(
        api_key="sk-test",
        base_url="https://example.test/v1",
        registry=_REG,
        max_attempts=2,
        rate_limit_waits=(0.01, 0.02),
        round2_survive_errors=True,
        client=fake_openai,
    )

    resp = asyncio.run(
        client.chat_completion(
            "pro",
            [{"role": "user", "content": "hi"}],
            reasoning_effort="medium",
            deadline_ts=time.monotonic() + 180.0,
        )
    )
    assert resp.choices[0].message.content == f"recovered_on_flash_{err_kind}"
    assert _REG.pro in models_called
    assert _REG.swift in models_called
    assert models_called[-1] == _REG.flash


# =============================================================================
# 3. Non-transient / param / auth errors ALWAYS bubble immediately even in Round 2
# =============================================================================


@pytest.mark.parametrize(
    "exc",
    [
        _make_status_err(500, "invalid_request_error: bad reasoning_effort"),
        _make_status_err(500, "unsupported parameter: foo"),
        _make_status_err(401, "invalid api key"),
        _make_status_err(400, "bad request"),
    ],
)
def test_round2_non_transient_errors_bubble_without_retry_or_fallback(
    exc: BaseException, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv(ROUND2_SURVIVE_ERRORS_ENV_VAR, "1")
    assert not is_round2_transient_error(exc)

    calls: list[str] = []

    async def _create(**kwargs: Any) -> Any:
        calls.append(kwargs["model"])
        raise exc

    fake_openai = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))
    client = VNPTLLMClient(
        api_key="sk-test",
        base_url="https://example.test/v1",
        registry=_REG,
        max_attempts=4,
        client=fake_openai,
    )
    assert client.round2_survive_errors is True

    with pytest.raises(type(exc)):
        asyncio.run(client.chat_completion("pro", [{"role": "user", "content": "hi"}]))
    assert calls == [_REG.pro]


# =============================================================================
# 4. Deadline exhausted while hitting 429/5xx -> time_budget graceful exit
# =============================================================================


def test_round2_deadline_exhausted_exits_cleanly(
    tmp_path: pathlib.Path, mock_env: Any, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv(ROUND2_SURVIVE_ERRORS_ENV_VAR, "1")

    async def _fast_sleep(_sec: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)

    async def _create(**kwargs: Any) -> Any:
        raise _make_429("30")

    fake_openai = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))
    client = VNPTLLMClient(
        api_key="sk-test",
        base_url="https://example.test/v1",
        registry=_REG,
        max_attempts=3,
        round2_survive_errors=True,
        client=fake_openai,
    )

    with pytest.raises(Round2TransientExhaustedError) as exc_info:
        asyncio.run(
            client.chat_completion(
                "pro",
                [{"role": "user", "content": "hi"}],
                deadline_ts=time.monotonic() + 3.0,
            )
        )
    assert exc_info.value.stop_reason == "time_budget"

    agent = VNPTAgent(
        logs_dir=tmp_path / "deadline_exit",
        llm_client=client,
        bootstrapper=_FakeBootstrapper(),
        shell_tool=_FakeShellTool(),
        skill_store=_FakeSkillStore(),
        verifier=_FakeVerifier(),
        time_budget_sec=20.0,
    )
    ctx = _FakeContext()
    asyncio.run(agent.run("Test deadline", mock_env, ctx))

    assert ctx.metadata["stop_reason"] in {"time_budget", "api_error_exhausted"}
    assert ctx.metadata["round2_survive_errors"] is True
    traj_path = tmp_path / "deadline_exit" / "trajectory.json"
    assert traj_path.is_file()
    data = json.loads(traj_path.read_text(encoding="utf-8"))
    assert data["schema_version"] == "ATIF-v1.8"
    assert data["final_metrics"]["extra"]["round2_survive_errors"] is True


# =============================================================================
# 5. All 3 tiers exhausted on 503/429 -> api_error_exhausted + round2_graceful_stop
# =============================================================================


def test_round2_all_tiers_exhausted_graceful_stop(
    tmp_path: pathlib.Path, mock_env: Any, monkeypatch: pytest.MonkeyPatch
):
    async def _fast_sleep(_sec: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)
    seq = {"n": 0}

    async def _create(**kwargs: Any) -> Any:
        seq["n"] += 1
        if seq["n"] % 2 == 1:
            raise _make_status_err(503, "down")
        raise _make_429("1")

    fake_openai = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))
    client = VNPTLLMClient(
        api_key="sk-test",
        base_url="https://example.test/v1",
        registry=_REG,
        max_attempts=2,
        rate_limit_waits=(0.01,),
        round2_survive_errors=True,
        client=fake_openai,
    )
    agent = VNPTAgent(
        logs_dir=tmp_path / "all_exhausted",
        llm_client=client,
        bootstrapper=_FakeBootstrapper(),
        shell_tool=_FakeShellTool(),
        skill_store=_FakeSkillStore(),
        verifier=_FakeVerifier(),
        time_budget_sec=300.0,
    )
    ctx = _FakeContext()
    asyncio.run(agent.run("Test full exhaustion", mock_env, ctx))

    assert ctx.metadata["stop_reason"] == "api_error_exhausted"
    assert ctx.metadata["round2_survive_errors"] is True
    traj_path = tmp_path / "all_exhausted" / "trajectory.json"
    data = json.loads(traj_path.read_text(encoding="utf-8"))
    graceful_steps = [
        s for s in data["steps"] if (s.get("extra") or {}).get("event") == "round2_graceful_stop"
    ]
    assert len(graceful_steps) == 1
    assert graceful_steps[0]["extra"]["tiers_tried"] == ["pro", "swift", "flash"]


# =============================================================================
# 6. Round 2 VNPTAI_MODELS order (v-flash first) maps accurately; step 1 uses v-pro
# =============================================================================


def test_round2_models_order_maps_all_tiers_and_step1_uses_vpro(
    tmp_path: pathlib.Path, mock_env: Any, monkeypatch: pytest.MonkeyPatch
):
    models_seen: list[str] = []

    class _StubAsyncOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        async def _create(self, **kwargs: Any) -> Any:
            models_seen.append(kwargs["model"])
            return _make_resp(
                content="done",
                tool_calls=[("f1", "finish_task", {"summary": "complete"})],
                finish_reason="tool_calls",
            )

    monkeypatch.setattr(openai, "AsyncOpenAI", _StubAsyncOpenAI)
    monkeypatch.setenv(
        "VNPTAI_MODELS",
        "vnptai-hackathon-2026/v-flash,vnptai-hackathon-2026/v-swift,vnptai-hackathon-2026/v-pro",
    )
    monkeypatch.setenv("VNPTAI_API_KEY", "sk-test-r2")
    monkeypatch.setenv("VNPTAI_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv(ROUND2_SURVIVE_ERRORS_ENV_VAR, "1")

    agent = VNPTAgent(
        logs_dir=tmp_path / "r2_models",
        model_name="vnptai-hackathon-2026/v-flash",
        bootstrapper=_FakeBootstrapper(),
        shell_tool=_FakeShellTool(),
        skill_store=_FakeSkillStore(),
        verifier=_FakeVerifier(),
    )
    agent.model_connection = SimpleNamespace(
        model_id="vnptai-hackathon-2026/v-flash",
        resolved_base_url="https://example.test/v1",
        execution_base_url=None,
        api_key="sk-test-r2",
    )

    async def _run() -> None:
        llm, reg = agent._resolve_llm_and_registry()
        assert reg.flash == "vnptai-hackathon-2026/v-flash"
        assert reg.swift == "vnptai-hackathon-2026/v-swift"
        assert reg.pro == "vnptai-hackathon-2026/v-pro"
        assert llm.round2_survive_errors is True

        ctx = _FakeContext()
        await agent.run("Simple task", mock_env, ctx)
        assert models_seen[0] == "vnptai-hackathon-2026/v-pro"
        assert ctx.metadata["finished"] is True
        assert ctx.metadata["round2_survive_errors"] is True

    asyncio.run(_run())


# =============================================================================
# 7. Flag off (0 and unset) preserves Round 1 honest bubbling
# =============================================================================


@pytest.mark.parametrize("env_val", [None, "0"])
@pytest.mark.parametrize("err_kind", ["429", "500", "APIConnectionError", "ServiceUnavailableError"])
def test_round1_flag_off_bubbles_infra_errors(
    env_val: str | None, err_kind: str, monkeypatch: pytest.MonkeyPatch
):
    if env_val is None:
        monkeypatch.delenv(ROUND2_SURVIVE_ERRORS_ENV_VAR, raising=False)
    else:
        monkeypatch.setenv(ROUND2_SURVIVE_ERRORS_ENV_VAR, env_val)
    assert is_round2_survive_errors_enabled() is False

    async def _fast_sleep(_sec: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)
    exc_to_raise = _make_429() if err_kind == "429" else _make_transient_error(err_kind)
    calls: list[str] = []

    async def _create(**kwargs: Any) -> Any:
        calls.append(kwargs["model"])
        raise exc_to_raise

    fake_openai = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))
    client = VNPTLLMClient(
        api_key="sk-test",
        base_url="https://example.test/v1",
        registry=_REG,
        max_attempts=2,
        rate_limit_waits=(0.01,),
        client=fake_openai,
    )
    assert client.round2_survive_errors is False

    with pytest.raises(type(exc_to_raise)):
        asyncio.run(client.chat_completion("pro", [{"role": "user", "content": "hi"}]))
    # Round 1 must NOT cascade to swift/flash on 429/500/connection/ServiceUnavailable
    assert all(m == _REG.pro for m in calls)


# =============================================================================
# 8. Compaction _summarize_with_flash hitting Round2TransientExhaustedError
# =============================================================================


def test_compaction_flash_exhausted_falls_back_to_masked(
    tmp_path: pathlib.Path, mock_env: Any
):
    class _CompactionFailLLM:
        round2_survive_errors = True
        registry = _REG

        def __init__(self) -> None:
            self.turn = 0
            self.flash_calls = 0

        async def chat_completion(
            self, tier: str, messages: list[dict[str, Any]], **kwargs: Any
        ) -> Any:
            if tier == "flash":
                self.flash_calls += 1
                raise Round2TransientExhaustedError(
                    "flash down",
                    stop_reason="api_error_exhausted",
                    last_error=_make_status_err(503),
                    tiers_tried=("flash",),
                )
            self.turn += 1
            if self.turn <= 3:
                return _make_resp(
                    content=f"step {self.turn}",
                    tool_calls=[
                        (
                            f"c{self.turn}",
                            "run_shell",
                            {"command": f"echo {'X' * 1200}_{self.turn}"},
                        )
                    ],
                    finish_reason="tool_calls",
                )
            return _make_resp(
                content="done",
                tool_calls=[("f1", "finish_task", {"summary": "done"})],
                finish_reason="tool_calls",
            )

    llm = _CompactionFailLLM()
    compactor = ContextCompactor(
        keep_recent_tools=1,
        max_old_chars=200,
        summarize_threshold_tokens=100,
        hard_summarize_threshold_tokens=100,
        keep_turns=1,
        max_llm_summaries=2,
    )
    agent = VNPTAgent(
        logs_dir=tmp_path / "comp_fallback",
        llm_client=llm,
        bootstrapper=_FakeBootstrapper(),
        shell_tool=_FakeShellTool(),
        skill_store=_FakeSkillStore(),
        verifier=_FakeVerifier(),
        compactor=compactor,
        enable_fresh_critic=False,
    )
    ctx = _FakeContext()
    asyncio.run(agent.run("Compact fallback task", mock_env, ctx))

    assert llm.flash_calls >= 1
    assert ctx.metadata["finished"] is True
    assert ctx.metadata["round2_survive_errors"] is True
    traj = json.loads((tmp_path / "comp_fallback" / "trajectory.json").read_text(encoding="utf-8"))
    fb_events = [
        s
        for s in traj["steps"]
        if (s.get("extra") or {}).get("event") == "context_compaction"
        and (s.get("extra") or {}).get("status") == "fallback_masked"
    ]
    assert len(fb_events) >= 1


# =============================================================================
# 9. run_fresh_critic hitting Round2TransientExhaustedError -> fail open cleanly
# =============================================================================


def test_fresh_critic_exhausted_fails_open_cleanly(tmp_path: pathlib.Path, mock_env: Any):
    class _CriticExhaustLLM:
        round2_survive_errors = True
        registry = _REG

        def __init__(self) -> None:
            self.calls = 0

        async def chat_completion(
            self, tier: str, messages: list[dict[str, Any]], **kwargs: Any
        ) -> Any:
            self.calls += 1
            if self.calls == 1:
                return _make_resp(
                    content="finishing",
                    tool_calls=[("f1", "finish_task", {"summary": "all outputs ready"})],
                    finish_reason="tool_calls",
                )
            # Second call is run_fresh_critic (tools=None)
            raise Round2TransientExhaustedError(
                "all tiers exhausted during critic",
                stop_reason="api_error_exhausted",
                last_error=_make_status_err(503),
                tiers_tried=("pro", "swift", "flash"),
            )

    risky_verifier = _FakeVerifier(
        ToolResult(
            output="[finish_verify ok=True]\nWARN: minor check warning",
            is_error=False,
            metadata={"check_completed": True, "warnings": ["minor check warning"]},
        )
    )
    agent = VNPTAgent(
        logs_dir=tmp_path / "critic_fail_open",
        llm_client=_CriticExhaustLLM(),
        bootstrapper=_FakeBootstrapper(),
        shell_tool=_FakeShellTool(),
        skill_store=_FakeSkillStore(),
        verifier=risky_verifier,
        enable_fresh_critic=True,
        enable_conditional_critic_gate=True,
    )
    ctx = _FakeContext()
    asyncio.run(agent.run("Critic fail-open task", mock_env, ctx))

    assert ctx.metadata["finished"] is True
    assert ctx.metadata["fresh_critic_used"] is True
    assert ctx.metadata["fresh_critic_verdict"] == "API_ERROR"
    assert ctx.metadata["round2_survive_errors"] is True


def test_explicit_round2_false_not_overridden_by_env(
    tmp_path: pathlib.Path, mock_env: Any, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv(ROUND2_SURVIVE_ERRORS_ENV_VAR, "1")

    async def _fast_sleep(_sec: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)

    async def _create(**kwargs: Any) -> Any:
        raise _make_429("1")

    fake_openai = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))
    client = VNPTLLMClient(
        api_key="sk-test",
        base_url="https://example.test/v1",
        registry=_REG,
        max_attempts=1,
        rate_limit_waits=(0.01,),
        round2_survive_errors=False,
        client=fake_openai,
    )
    assert client.round2_survive_errors is False

    agent = VNPTAgent(
        logs_dir=tmp_path / "explicit_false",
        llm_client=client,
        bootstrapper=_FakeBootstrapper(),
        shell_tool=_FakeShellTool(),
        skill_store=_FakeSkillStore(),
        verifier=_FakeVerifier(),
    )
    ctx = _FakeContext()
    with pytest.raises(openai.RateLimitError):
        asyncio.run(agent.run("Test explicit false", mock_env, ctx))
    assert ctx.metadata["round2_survive_errors"] is False


def test_fresh_critic_exhausted_records_duration_and_fallback_metadata(
    tmp_path: pathlib.Path, mock_env: Any
):
    class _CriticPartialFallbackLLM:
        round2_survive_errors = True
        registry = _REG

        def __init__(self) -> None:
            self.calls = 0

        async def chat_completion(
            self, tier: str, messages: list[dict[str, Any]], **kwargs: Any
        ) -> Any:
            self.calls += 1
            if self.calls == 1:
                return _make_resp(
                    content="finishing",
                    tool_calls=[("f1", "finish_task", {"summary": "all outputs ready"})],
                    finish_reason="tool_calls",
                )
            raise Round2TransientExhaustedError(
                "critic failed after fallback",
                stop_reason="api_error_exhausted",
                last_error=_make_status_err(503),
                tiers_tried=("pro", "swift"),
            )

    risky_verifier = _FakeVerifier(
        ToolResult(
            output="[finish_verify ok=True]\nWARN: minor check warning",
            is_error=False,
            metadata={"check_completed": True, "warnings": ["minor check warning"]},
        )
    )
    agent = VNPTAgent(
        logs_dir=tmp_path / "critic_meta",
        llm_client=_CriticPartialFallbackLLM(),
        bootstrapper=_FakeBootstrapper(),
        shell_tool=_FakeShellTool(),
        skill_store=_FakeSkillStore(),
        verifier=risky_verifier,
        enable_fresh_critic=True,
        enable_conditional_critic_gate=True,
    )
    ctx = _FakeContext()
    asyncio.run(agent.run("Critic metadata task", mock_env, ctx))

    assert ctx.metadata["finished"] is True
    assert ctx.metadata["fresh_critic_verdict"] == "API_ERROR"
    assert isinstance(ctx.metadata["fresh_critic_duration_sec"], float)
    assert ctx.metadata["fresh_critic_duration_sec"] >= 0.0
    assert ctx.metadata["fresh_critic_fallback_attempted"] is True
    assert ctx.metadata["fresh_critic_f_hard_used"] is False

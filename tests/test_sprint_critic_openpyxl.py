"""Unit & integration tests for Issue #29: Conditional Fresh Critic Gate & Offline openpyxl bundle."""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest

from eval.context_profiler import profile_job_dir
from track2_harness.agent import VNPTAgent
from track2_harness.critic_gate import (
    DEFAULT_CRITIC_TIMEOUT_CAP_SEC,
    CriticGateDecision,
    evaluate_fresh_critic_gate,
    parse_critic_json,
    run_fresh_critic,
)
from track2_harness.trajectory import TrajectoryWriter
from track2_harness.llm_client import VNPTModelRegistry
from track2_harness.offline_packages import (
    CONTAINER_PYLIBS_DIR,
    build_extract_and_verify_command,
    extract_wheels_to_local_dir,
    get_bundled_wheels,
    provision_offline_openpyxl,
    should_provision_openpyxl,
    update_bootstrap_with_openpyxl,
)
from track2_harness.protocols import BootstrapInfo, ExecResult, ToolResult
from track2_harness.tools.shell import wrap_command


def _make_resp(
    *,
    content: str = "",
    tool_calls: list[tuple[str, str, dict[str, Any]]] | None = None,
    finish_reason: str = "tool_calls",
    prompt_tokens: int = 100,
    completion_tokens: int = 20,
) -> Any:
    tc_objs = []
    for cid, fname, args in tool_calls or []:
        tc_objs.append(
            SimpleNamespace(
                id=cid,
                function=SimpleNamespace(name=fname, arguments=json.dumps(args, ensure_ascii=False)),
            )
        )
    msg = SimpleNamespace(content=content, tool_calls=tc_objs, reasoning_content=None)
    choice = SimpleNamespace(message=msg, finish_reason=finish_reason)
    usage = SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        prompt_tokens_details=SimpleNamespace(cached_tokens=0),
    )
    return SimpleNamespace(choices=[choice], usage=usage)


class _FakeLLM:
    def __init__(self, responses: list[Any]) -> None:
        self.registry = VNPTModelRegistry(flash="v-flash", swift="v-swift", pro="v-pro")
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def chat_completion(self, tier: str, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        self.calls.append({"tier": tier, "messages": list(messages), **kwargs})
        item = self._responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class _FakeContext:
    def __init__(self) -> None:
        self.n_input_tokens = 0
        self.n_output_tokens = 0
        self.n_cache_tokens = 0
        self.metadata: dict[str, Any] = {}


class _FakeBootstrapper:
    def __init__(self, info: BootstrapInfo | None = None) -> None:
        self.info = info or BootstrapInfo(
            cwd="/app",
            files_tree="/app/ (1 files, 0 dirs)\n  readme.txt (100 B)",
            has_session_cookie=False,
            has_gui_token=False,
            has_x11_display=False,
            gui_mode="none",
            reachable_services=(),
            installed_tools={"python3": True, "py:openpyxl": False},
            raw_summary="cwd=/app | gui_mode=none | available_tools=['python3'] | missing_tools=['py:openpyxl']",
        )

    async def inspect(self, env: Any) -> BootstrapInfo:
        return self.info


class _FakeShell:
    async def run(self, env: Any, command: str, timeout_sec: int = 60) -> ToolResult:
        return ToolResult(output=f"[exit_code=0]\nran: {command}", is_error=False)


class _FakeVerifier:
    def __init__(self, results: list[ToolResult]) -> None:
        self._results = list(results)
        self.summaries: list[str] = []

    async def verify_outputs(self, env: Any, summary: str, *, instruction: str = "") -> ToolResult:
        self.summaries.append(summary)
        return self._results.pop(0) if self._results else ToolResult(output="VERIFY_OK", is_error=False)


# =============================================================================
# Mục tiêu A — Fresh Critic Conditional Gate tests
# =============================================================================


def test_critic_gate_skips_clean_and_triggers_on_all_risk_signals():
    clean_res = ToolResult(
        output="[finish_verify ok=True]\nVERIFY_OK",
        is_error=False,
        metadata={"verified_ok": True, "check_completed": True, "warnings": []},
    )
    # 1. Clean run (no warnings, check_completed=True, llm_summary_count=0) -> SKIP!
    dec_clean = evaluate_fresh_critic_gate(
        enable_pre_finish_audit=True,
        enable_fresh_critic=True,
        enable_conditional_critic_gate=True,
        pre_finish_audit_used=False,
        tier="swift",
        step=12,
        remaining_sec=300.0,
        remaining_steps=50,
        total_tokens_now=200_000,
        token_budget_per_task=700_000,
        verifier_result=clean_res,
        llm_summary_count=0,
    )
    assert dec_clean.should_run is False
    assert dec_clean.reason == "clean_no_risk_signals"
    assert dec_clean.risk_signals == ()

    # 2. Warnings present -> TRIGGER (even at 95% token budget and remaining_sec=55s in (45, 90]!)
    warn_res = ToolResult(
        output="[finish_verify ok=True]\nWARN: EMPTY_JSON",
        is_error=False,
        metadata={
            "verified_ok": True,
            "check_completed": True,
            "warnings": ["EMPTY_JSON: /app/output/a.json"],
        },
    )
    dec_warn = evaluate_fresh_critic_gate(
        enable_pre_finish_audit=True,
        enable_fresh_critic=True,
        enable_conditional_critic_gate=True,
        pre_finish_audit_used=False,
        tier="swift",
        step=30,
        remaining_sec=55.0,
        remaining_steps=10,
        total_tokens_now=665_000,  # 95% of 700_000 -> MUST NOT be blocked by old 90% cap!
        token_budget_per_task=700_000,
        verifier_result=warn_res,
        llm_summary_count=0,
    )
    assert dec_warn.should_run is True
    assert dec_warn.reason == "triggered:warnings"
    assert dec_warn.timeout_sec <= DEFAULT_CRITIC_TIMEOUT_CAP_SEC

    # 3. check_completed=False -> TRIGGER
    incomplete_res = ToolResult(
        output="[finish_verify ok=True]",
        is_error=False,
        metadata={"verified_ok": True, "f_hard": {"check_completed": False, "warnings": []}},
    )
    dec_inc = evaluate_fresh_critic_gate(
        enable_pre_finish_audit=True,
        enable_fresh_critic=True,
        enable_conditional_critic_gate=True,
        pre_finish_audit_used=False,
        tier="pro",
        step=20,
        remaining_sec=46.0,
        remaining_steps=5,
        total_tokens_now=690_000,  # 98.5% of 700_000
        token_budget_per_task=700_000,
        verifier_result=incomplete_res,
        llm_summary_count=0,
    )
    assert dec_inc.should_run is True
    assert dec_inc.reason == "triggered:check_incomplete"
    assert dec_inc.timeout_sec <= 30.0

    # 4. Compacted (llm_summary_count > 0) -> TRIGGER even if verifier clean & 99% tokens!
    dec_comp = evaluate_fresh_critic_gate(
        enable_pre_finish_audit=True,
        enable_fresh_critic=True,
        enable_conditional_critic_gate=True,
        pre_finish_audit_used=False,
        tier="swift",
        step=60,
        remaining_sec=60.0,
        remaining_steps=4,
        total_tokens_now=696_839,
        token_budget_per_task=700_000,
        verifier_result=clean_res,
        llm_summary_count=2,
    )
    assert dec_comp.should_run is True
    assert dec_comp.reason == "triggered:compacted"
    assert dec_comp.timeout_sec == 30.0

    # 5. Boundary guards: remaining_sec <= 45s -> SKIP; total_tokens_now >= 100% -> SKIP; steps < 2 -> SKIP
    dec_low_time = evaluate_fresh_critic_gate(
        enable_pre_finish_audit=True,
        enable_fresh_critic=True,
        enable_conditional_critic_gate=True,
        pre_finish_audit_used=False,
        tier="swift",
        step=30,
        remaining_sec=45.0,
        remaining_steps=10,
        total_tokens_now=100_000,
        token_budget_per_task=700_000,
        verifier_result=warn_res,
        llm_summary_count=1,
    )
    assert dec_low_time.should_run is False
    assert dec_low_time.reason == "low_time_budget"

    dec_tok_cap = evaluate_fresh_critic_gate(
        enable_pre_finish_audit=True,
        enable_fresh_critic=True,
        enable_conditional_critic_gate=True,
        pre_finish_audit_used=False,
        tier="swift",
        step=30,
        remaining_sec=200.0,
        remaining_steps=10,
        total_tokens_now=700_000,
        token_budget_per_task=700_000,
        verifier_result=warn_res,
        llm_summary_count=1,
    )
    assert dec_tok_cap.should_run is False
    assert dec_tok_cap.reason == "token_budget_exhausted"

    # 6. Feature flag OFF (enable_conditional_critic_gate=False) -> legacy PR #25 behavior
    dec_legacy = evaluate_fresh_critic_gate(
        enable_pre_finish_audit=True,
        enable_fresh_critic=True,
        enable_conditional_critic_gate=False,
        pre_finish_audit_used=False,
        tier="swift",
        step=10,
        remaining_sec=200.0,
        remaining_steps=10,
        total_tokens_now=100_000,
        token_budget_per_task=700_000,
        verifier_result=clean_res,
        llm_summary_count=0,
    )
    assert dec_legacy.should_run is True
    assert dec_legacy.reason == "unconditional_gate_off"

    # Parse helper sanity
    assert parse_critic_json('```json\n{"verdict":"PASS"}\n```')[0] == "PASS"
    assert parse_critic_json('text {"verdict":"FAIL","fix_instructions":"fix"}')[0] == "FAIL"
    assert parse_critic_json("not json")[0] is None


def test_agent_conditional_critic_skip_trigger_and_timeout_fail_open(
    tmp_path: pathlib.Path,
    mock_env: Any,
):
    async def _run() -> None:
        # Case 1 (like d6.duyet-nghi-phep.s0102): clean run -> skips Fresh Critic completely!
        llm_clean = _FakeLLM(
            [
                _make_resp(tool_calls=[("c1", "run_shell", {"command": "echo ok"})]),
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "all clean"})]),
            ]
        )
        verifier_clean = _FakeVerifier(
            [
                ToolResult(
                    output="[finish_verify ok=True]\nVERIFY_OK",
                    is_error=False,
                    metadata={"verified_ok": True, "check_completed": True, "warnings": []},
                )
            ]
        )
        ctx_clean = _FakeContext()
        clean_dir = tmp_path / "critic_skip_clean"
        await VNPTAgent(
            logs_dir=clean_dir,
            llm_client=llm_clean,
            bootstrapper=_FakeBootstrapper(),
            shell_tool=_FakeShell(),
            verifier=verifier_clean,
            enable_offline_openpyxl=False,
        ).run("Approve leave on UI", mock_env, ctx_clean)

        assert len(llm_clean.calls) == 2  # No extra Critic call!
        assert ctx_clean.metadata["fresh_critic_used"] is False
        assert ctx_clean.metadata["fresh_critic_gate_reason"] == "clean_no_risk_signals"
        assert ctx_clean.metadata["finished"] is True
        traj_clean = json.loads((clean_dir / "trajectory.json").read_text(encoding="utf-8"))
        assert traj_clean["final_metrics"]["extra"]["fresh_critic_gate_reason"] == "clean_no_risk_signals"

        # Case 2 (like d3.sua-cau-hinh.s0101): verifier warning + 95% tokens + 55s left -> triggers Critic!
        llm_risk = _FakeLLM(
            [
                _make_resp(
                    tool_calls=[("c1", "run_shell", {"command": "echo work"})],
                    prompt_tokens=940,
                    completion_tokens=10,  # 950 / 1000 == 95% (> old 90% cap!)
                ),
                _make_resp(
                    tool_calls=[("f1", "finish_task", {"summary": "done"})],
                    prompt_tokens=20,
                    completion_tokens=5,  # 975 / 1000 (< 100%)
                ),
                # Fresh Critic returns FAIL
                _make_resp(
                    content=json.dumps(
                        {
                            "verdict": "FAIL",
                            "checks": [{"criterion": "codes", "status": "FAIL", "evidence": "Missing YC-102"}],
                            "fix_instructions": "Add YC-102 to /app/output/config.json",
                        }
                    ),
                    tool_calls=[],
                    finish_reason="stop",
                    prompt_tokens=10,
                    completion_tokens=10,
                ),
                # Sticky v-pro fixes & finishes
                _make_resp(
                    tool_calls=[("f2", "finish_task", {"summary": "added YC-102"})],
                    prompt_tokens=10,
                    completion_tokens=5,
                ),
            ]
        )
        verifier_risk = _FakeVerifier(
            [
                ToolResult(
                    output="[finish_verify ok=True]\nWARN: UNREQUESTED_FILE",
                    is_error=False,
                    metadata={
                        "verified_ok": True,
                        "check_completed": True,
                        "warnings": ["UNREQUESTED_FILE: draft.tmp"],
                        "f_hard": {
                            "accepted": True,
                            "check_completed": True,
                            "errors": [],
                            "warnings": ["UNREQUESTED_FILE: draft.tmp"],
                        },
                    },
                ),
                ToolResult(
                    output="[finish_verify ok=True]\nVERIFY_OK",
                    is_error=False,
                    metadata={"verified_ok": True, "check_completed": True, "warnings": []},
                ),
            ]
        )
        ctx_risk = _FakeContext()
        risk_dir = tmp_path / "critic_trigger_risk"
        await VNPTAgent(
            logs_dir=risk_dir,
            llm_client=llm_risk,
            bootstrapper=_FakeBootstrapper(),
            shell_tool=_FakeShell(),
            verifier=verifier_risk,
            time_budget_sec=65.0,  # remaining ~65s is in (45s, 90s]!
            token_budget_per_task=1_000,
            enable_offline_openpyxl=False,
        ).run("Update YC-100..YC-102", mock_env, ctx_risk)

        assert ctx_risk.metadata["fresh_critic_used"] is True
        assert ctx_risk.metadata["fresh_critic_gate_reason"] == "triggered:warnings"
        assert ctx_risk.metadata["fresh_critic_verdict"] == "FAIL"
        assert ctx_risk.metadata["fresh_critic_f_hard_used"] is True
        assert ctx_risk.metadata["finished"] is True
        critic_call = llm_risk.calls[2]
        assert critic_call["tier"] == "pro"
        assert critic_call["timeout_sec"] <= 30.0
        assert "[FRESH CRITIC: FAIL]" in llm_risk.calls[3]["messages"][-1]["content"]

        # Case 3: Fresh Critic Stage 1 timeout -> Stage 2 v-swift timeout -> fail-open safely!
        llm_timeout = _FakeLLM(
            [
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
                TimeoutError("pro timed out"),
                TimeoutError("swift timed out"),
            ]
        )
        verifier_to = _FakeVerifier(
            [
                ToolResult(
                    output="[finish_verify ok=True]",
                    is_error=False,
                    metadata={"verified_ok": True, "check_completed": False, "warnings": []},
                )
            ]
        )
        ctx_to = _FakeContext()
        to_dir = tmp_path / "critic_timeout_failopen"
        await VNPTAgent(
            logs_dir=to_dir,
            llm_client=llm_timeout,
            bootstrapper=_FakeBootstrapper(),
            shell_tool=_FakeShell(),
            verifier=verifier_to,
            enable_offline_openpyxl=False,
        ).run("Task", mock_env, ctx_to)

        assert len(llm_timeout.calls) == 3
        assert [c["tier"] for c in llm_timeout.calls[1:]] == ["pro", "swift"]
        assert ctx_to.metadata["fresh_critic_used"] is True
        assert ctx_to.metadata["fresh_critic_verdict"] == "TIMEOUT"
        assert ctx_to.metadata["fresh_critic_fallback_attempted"] is True
        assert ctx_to.metadata["fresh_critic_model_tier"] is None
        # Turn 1 is routed to v-pro by select_turn_tier(step=1); neither timed-out critic stage is counted.
        assert ctx_to.metadata["model_tier_counts"]["pro"] == 1
        assert ctx_to.metadata["model_tier_counts"]["swift"] == 0
        assert ctx_to.metadata["finished"] is True
        traj_to = json.loads((to_dir / "trajectory.json").read_text(encoding="utf-8"))
        failopen_steps = [
            s for s in traj_to["steps"] if (s.get("extra") or {}).get("fresh_critic") is True
        ]
        assert len(failopen_steps) == 1
        assert failopen_steps[0]["source"] == "system"
        assert failopen_steps[0]["extra"]["critic_fallback_attempted"] is True
        assert failopen_steps[0]["extra"]["verdict"] == "TIMEOUT"

    asyncio.run(_run())


def _make_httpx_request() -> httpx.Request:
    return httpx.Request("POST", "https://example.invalid/v1/chat/completions")


def _make_api_timeout_error() -> openai.APITimeoutError:
    return openai.APITimeoutError(request=_make_httpx_request())


def _make_rate_limit_error() -> openai.RateLimitError:
    req = _make_httpx_request()
    resp = httpx.Response(429, request=req)
    return openai.RateLimitError("rate limited", response=resp, body=None)


def _make_internal_server_error() -> openai.InternalServerError:
    req = _make_httpx_request()
    resp = httpx.Response(500, request=req)
    return openai.InternalServerError("server error", response=resp, body=None)


def _make_api_connection_error() -> openai.APIConnectionError:
    return openai.APIConnectionError(request=_make_httpx_request())


def test_fresh_critic_stage1_pro_timeout_falls_back_to_swift(
    tmp_path: pathlib.Path,
    mock_env: Any,
):
    async def _run() -> None:
        # Subcase A: Stage 1 APITimeoutError -> Stage 2 v-swift returns PASS
        llm_pass = _FakeLLM(
            [
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})]),
                _make_api_timeout_error(),
                _make_resp(
                    content=json.dumps({"verdict": "PASS", "checks": []}),
                    tool_calls=[],
                    finish_reason="stop",
                    prompt_tokens=40,
                    completion_tokens=10,
                ),
            ]
        )
        verifier_pass = _FakeVerifier(
            [
                ToolResult(
                    output="[finish_verify ok=True]",
                    is_error=False,
                    metadata={"verified_ok": True, "check_completed": False, "warnings": []},
                )
            ]
        )
        ctx_pass = _FakeContext()
        pass_dir = tmp_path / "critic_fallback_pass"
        await VNPTAgent(
            logs_dir=pass_dir,
            llm_client=llm_pass,
            bootstrapper=_FakeBootstrapper(),
            shell_tool=_FakeShell(),
            verifier=verifier_pass,
            enable_offline_openpyxl=False,
        ).run("Task", mock_env, ctx_pass)

        assert [c["tier"] for c in llm_pass.calls[1:]] == ["pro", "swift"]
        pro_call = llm_pass.calls[1]
        assert pro_call["timeout_sec"] <= 25.0
        swift_call = llm_pass.calls[2]
        assert swift_call["tier"] == "swift"
        assert swift_call["enable_thinking"] is False
        assert swift_call["reasoning_effort"] is None
        assert swift_call["tools"] is None
        assert swift_call["max_tokens"] == 2048
        assert swift_call["timeout_sec"] <= 15.0

        assert ctx_pass.metadata["fresh_critic_verdict"] == "PASS"
        assert ctx_pass.metadata["fresh_critic_model_tier"] == "swift"
        assert ctx_pass.metadata["fresh_critic_fallback_attempted"] is True
        # Turn 1 is routed to v-pro by select_turn_tier(step=1); Stage 1 timed-out v-pro is NOT counted,
        # and Stage 2 v-swift fallback IS counted (+1).
        assert ctx_pass.metadata["model_tier_counts"]["pro"] == 1
        assert ctx_pass.metadata["model_tier_counts"]["swift"] == 1
        assert ctx_pass.metadata["finished"] is True

        traj_pass = json.loads((pass_dir / "trajectory.json").read_text(encoding="utf-8"))
        critic_steps = [
            s for s in traj_pass["steps"] if (s.get("extra") or {}).get("fresh_critic") is True
        ]
        assert len(critic_steps) == 1
        assert critic_steps[0]["source"] == "agent"
        assert critic_steps[0]["model_name"] == "v-swift"
        assert "reasoning_effort" not in critic_steps[0]
        assert critic_steps[0]["extra"]["critic_fallback_attempted"] is True
        assert critic_steps[0]["extra"]["critic_model_tier"] == "swift"

        # Subcase B: Stage 1 APITimeoutError -> Stage 2 v-swift returns FAIL -> sticky v-pro fix
        llm_fail = _FakeLLM(
            [
                _make_resp(tool_calls=[("f1", "finish_task", {"summary": "draft"})]),
                _make_api_timeout_error(),
                _make_resp(
                    content=json.dumps(
                        {
                            "verdict": "FAIL",
                            "checks": [{"criterion": "rows", "status": "FAIL", "evidence": "Missing row 2"}],
                            "fix_instructions": "Write row 2",
                        }
                    ),
                    tool_calls=[],
                    finish_reason="stop",
                    prompt_tokens=30,
                    completion_tokens=15,
                ),
                _make_resp(tool_calls=[("f2", "finish_task", {"summary": "fixed"})]),
            ]
        )
        verifier_fail = _FakeVerifier(
            [
                ToolResult(
                    output="[finish_verify ok=True]",
                    is_error=False,
                    metadata={"verified_ok": True, "check_completed": False, "warnings": []},
                ),
                ToolResult(
                    output="[finish_verify ok=True]\nVERIFY_OK",
                    is_error=False,
                    metadata={"verified_ok": True, "check_completed": True, "warnings": []},
                ),
            ]
        )
        ctx_fail = _FakeContext()
        fail_dir = tmp_path / "critic_fallback_fail"
        await VNPTAgent(
            logs_dir=fail_dir,
            llm_client=llm_fail,
            bootstrapper=_FakeBootstrapper(),
            shell_tool=_FakeShell(),
            verifier=verifier_fail,
            enable_offline_openpyxl=False,
        ).run("Task", mock_env, ctx_fail)

        assert ctx_fail.metadata["fresh_critic_verdict"] == "FAIL"
        assert ctx_fail.metadata["fresh_critic_model_tier"] == "swift"
        assert ctx_fail.metadata["fresh_critic_fallback_attempted"] is True
        # Turn 1 (v-pro) + sticky fix turn (v-pro) = 2 (NOT 3; timed-out Stage 1 critic NOT counted);
        # Stage 2 v-swift critic fallback = 1.
        assert ctx_fail.metadata["model_tier_counts"]["pro"] == 2
        assert ctx_fail.metadata["model_tier_counts"]["swift"] == 1
        assert ctx_fail.metadata["finished"] is True
        assert "[FRESH CRITIC: FAIL]" in llm_fail.calls[3]["messages"][-1]["content"]

    asyncio.run(_run())


def test_fresh_critic_stage1_timeout_low_remaining_skips_stage2_fail_open(tmp_path: pathlib.Path):
    async def _run() -> None:
        llm = _FakeLLM([_make_api_timeout_error()])
        registry = VNPTModelRegistry(flash="v-flash", swift="v-swift", pro="v-pro")
        writer = TrajectoryWriter(tmp_path / "low_rem", model_name="v-swift")
        verifier_res = ToolResult(
            output="[finish_verify ok=True]",
            is_error=False,
            metadata={"verified_ok": True, "check_completed": False, "warnings": []},
        )
        decision = CriticGateDecision(
            should_run=True,
            reason="triggered:check_incomplete",
            risk_signals=("check_incomplete",),
            timeout_sec=30.0,
        )
        outcome = await run_fresh_critic(
            llm=llm,
            registry=registry,
            writer=writer,
            instruction="Do task",
            finish_summary="done",
            verifier_result=verifier_res,
            executed_mutations=[],
            executed_mutations_total=0,
            decision=decision,
            deadline=time.monotonic() + 10.0,  # < 12.0s remaining -> skip Stage 2
        )

        assert len(llm.calls) == 1
        assert outcome.accepted is True
        assert outcome.verdict == "TIMEOUT"
        assert outcome.model_tier_used is None
        assert outcome.fallback_attempted is False
        assert outcome.timed_out_budget is True
        assert len(writer.steps) == 1
        assert writer.steps[0]["source"] == "system"
        assert writer.steps[0]["extra"]["critic_fallback_attempted"] is False
        assert writer.steps[0]["extra"]["verdict"] == "TIMEOUT"

    asyncio.run(_run())


def test_fresh_critic_api_error_fail_open_and_context_profiler_clean(tmp_path: pathlib.Path):
    async def _run() -> None:
        registry = VNPTModelRegistry(flash="v-flash", swift="v-swift", pro="v-pro")
        verifier_res = ToolResult(
            output="[finish_verify ok=True]",
            is_error=False,
            metadata={"verified_ok": True, "check_completed": False, "warnings": []},
        )
        decision = CriticGateDecision(
            should_run=True,
            reason="triggered:check_incomplete",
            risk_signals=("check_incomplete",),
            timeout_sec=30.0,
        )

        cases = [
            ("rate_limit", [_make_rate_limit_error()], False, "RateLimitError"),
            ("server_err", [_make_internal_server_error()], False, "InternalServerError"),
            (
                "swift_conn_err",
                [_make_api_timeout_error(), _make_api_connection_error()],
                True,
                "APIConnectionError",
            ),
        ]
        job_dir = tmp_path / "job_api_err"
        for name, errs, expect_fallback, expect_err_type in cases:
            trial_dir = job_dir / f"{name}__trial1"
            agent_dir = trial_dir / "agent"
            writer = TrajectoryWriter(agent_dir, model_name="v-swift")
            writer.record_step(
                "agent",
                "finished",
                model_name="v-swift",
                metrics={"prompt_tokens": 100, "completion_tokens": 20, "cached_tokens": 0},
            )
            llm = _FakeLLM(errs)
            outcome = await run_fresh_critic(
                llm=llm,
                registry=registry,
                writer=writer,
                instruction="Do task",
                finish_summary="done",
                verifier_result=verifier_res,
                executed_mutations=[],
                executed_mutations_total=0,
                decision=decision,
                deadline=time.monotonic() + 120.0,
            )
            writer.set_final_metrics(
                total_prompt_tokens=100,
                total_completion_tokens=20,
                total_cached_tokens=0,
                extra={"model_tier_counts": {"flash": 0, "swift": 1, "pro": 0}},
            )
            writer.flush()

            assert len(llm.calls) == len(errs)
            assert outcome.accepted is True
            assert outcome.verdict == "API_ERROR"
            assert outcome.model_tier_used is None
            assert outcome.fallback_attempted is expect_fallback
            fail_step = writer.steps[-1]
            assert fail_step["source"] == "system"
            assert fail_step["extra"]["verdict"] == "API_ERROR"
            assert fail_step["extra"]["critic_fallback_attempted"] is expect_fallback
            assert fail_step["extra"]["critic_error_type"] == expect_err_type

        prof = profile_job_dir(job_dir)
        assert prof["ok"] is True
        assert prof["by_tier"]["v-pro"]["overall"]["n_turns"] == 0
        assert prof["by_tier"]["v-swift"]["overall"]["n_turns"] == 3

    asyncio.run(_run())


# =============================================================================
# Mục tiêu B — Offline openpyxl==3.1.5 + et_xmlfile==2.0.0 bundle tests
# =============================================================================


def test_offline_openpyxl_wheel_bundle_extracts_and_imports_via_pythonpath(tmp_path: pathlib.Path):
    wheels = get_bundled_wheels()
    assert [w.name for w in wheels] == [
        "et_xmlfile-2.0.0-py3-none-any.whl",
        "openpyxl-3.1.5-py2.py3-none-any.whl",
    ]
    total_size = sum(w.stat().st_size for w in wheels)
    assert 200_000 <= total_size <= 350_000

    pylibs = tmp_path / ".vnpt_pylibs"
    extracted = extract_wheels_to_local_dir(pylibs)
    assert len(extracted) == 2

    # Run isolated Python (`-S` skips site-packages!) with ONLY PYTHONPATH=pylibs to prove 100% offline import
    xlsx_out = tmp_path / "offline_test.xlsx"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(pylibs)
    code = (
        "import sys, openpyxl\n"
        f"assert openpyxl.__version__ == '3.1.5', openpyxl.__version__\n"
        f"assert str({str(pylibs)!r}) in openpyxl.__file__, openpyxl.__file__\n"
        "wb = openpyxl.Workbook()\n"
        "ws = wb.active\n"
        "ws.title = 'BaoCao'\n"
        "ws['A1'] = 'MaNV'\n"
        "ws['B1'] = 'Luong'\n"
        "ws['A2'] = 'NV001'\n"
        "ws['B2'] = 15000000\n"
        "ws['B3'] = '=SUM(B2:B2)'\n"
        f"wb.save({str(xlsx_out)!r})\n"
        f"wb2 = openpyxl.load_workbook({str(xlsx_out)!r})\n"
        "assert wb2['BaoCao']['B2'].value == 15000000\n"
        "print('OFFLINE_OPENPYXL_OK', openpyxl.__version__)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-S", "-c", code],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout}"
    assert "OFFLINE_OPENPYXL_OK 3.1.5" in proc.stdout
    assert xlsx_out.is_file()


def test_offline_openpyxl_trigger_bootstrap_update_and_shell_pythonpath(tmp_path: pathlib.Path, mock_env: Any):
    base_no_xlsx = BootstrapInfo(
        cwd="/app",
        files_tree="/app/ (1 files, 0 dirs)\n  notes.txt (120 B)",
        has_session_cookie=False,
        has_gui_token=False,
        has_x11_display=False,
        gui_mode="none",
        reachable_services=(),
        installed_tools={"python3": True, "py:openpyxl": False},
        raw_summary="cwd=/app | available_tools=['python3'] | missing_tools=['py:openpyxl']",
    )
    base_with_xlsx = BootstrapInfo(
        cwd="/app",
        files_tree="/app/ (1 files, 0 dirs)\n  data.xlsx (24 KB)",
        has_session_cookie=False,
        has_gui_token=False,
        has_x11_display=False,
        gui_mode="none",
        reachable_services=(),
        installed_tools={"python3": True, "py:openpyxl": False},
        raw_summary="cwd=/app | available_tools=['python3'] | missing_tools=['py:openpyxl']",
    )
    base_already_installed = BootstrapInfo(
        cwd="/app",
        files_tree="/app/ (1 files, 0 dirs)\n  data.xlsx (24 KB)",
        has_session_cookie=False,
        has_gui_token=False,
        has_x11_display=False,
        gui_mode="none",
        reachable_services=(),
        installed_tools={"python3": True, "py:openpyxl": True},
        raw_summary="cwd=/app | available_tools=['py:openpyxl', 'python3'] | missing_tools=[]",
    )

    assert should_provision_openpyxl(base_no_xlsx, "Đọc file notes.txt") is False
    assert should_provision_openpyxl(base_no_xlsx, "Tạo báo cáo /app/output/kq.xlsx") is True
    assert should_provision_openpyxl(base_with_xlsx, "Tính max theo nhóm") is True
    assert should_provision_openpyxl(base_already_installed, "Tính max theo nhóm") is False

    updated = update_bootstrap_with_openpyxl(base_with_xlsx)
    assert updated.installed_tools["py:openpyxl"] is True
    assert "'py:openpyxl'" in updated.raw_summary.split("available_tools=")[1].split("|")[0]
    assert "offline_openpyxl=ready" in updated.raw_summary

    # Verify ShellTool wrap_command exports PYTHONPATH when /tmp/.vnpt_pylibs exists
    wrapped = wrap_command("python3 -c 'import openpyxl'", 30, "/tmp/run_shell_1.txt")
    assert f"[ -d {CONTAINER_PYLIBS_DIR} ] && export PYTHONPATH=" in wrapped
    assert "pip install" not in wrapped.lower()

    extract_cmd = build_extract_and_verify_command(["et_xmlfile-2.0.0-py3-none-any.whl"])
    assert "zipfile.ZipFile" in extract_cmd
    assert "pip" not in extract_cmd.lower()

    # End-to-end VNPTAgent Turn 0 provisioning with MockEnvironment
    async def _run() -> None:
        mock_env.when("mkdir -p", lambda cmd: ExecResult(stdout="", stderr="", exit_code=0))
        mock_env.when("OPENPYXL_READY=", lambda cmd: ExecResult(stdout="OPENPYXL_READY=3.1.5\n", stderr="", exit_code=0))

        res = await provision_offline_openpyxl(mock_env, base_with_xlsx, "Xuất file Excel")
        assert res.attempted is True
        assert res.provisioned is True
        assert res.reason == "provisioned"
        assert len(res.wheels_uploaded) == 2
        assert len(mock_env.files) == 2
        assert all(dst.startswith(f"{CONTAINER_PYLIBS_DIR}/") for dst in mock_env.files)
        assert res.updated_bootstrap is not None
        assert res.updated_bootstrap.installed_tools["py:openpyxl"] is True

        # Agent Turn 0 sees updated bootstrap in initial user prompt & records metadata
        llm = _FakeLLM([_make_resp(tool_calls=[("f1", "finish_task", {"summary": "done"})])])
        ctx = _FakeContext()
        await VNPTAgent(
            logs_dir=tmp_path / "agent_openpyxl",
            llm_client=llm,
            bootstrapper=_FakeBootstrapper(base_with_xlsx),
            shell_tool=_FakeShell(),
            verifier=_FakeVerifier([ToolResult(output="VERIFY_OK", is_error=False)]),
            enable_offline_openpyxl=True,
        ).run("Tính max theo nhóm trên data.xlsx", mock_env, ctx)

        assert ctx.metadata["offline_openpyxl_provisioned"] is True
        assert ctx.metadata["offline_openpyxl_reason"] == "provisioned"
        initial_user_msg = llm.calls[0]["messages"][1]["content"]
        assert "offline_openpyxl=ready" in initial_user_msg

    asyncio.run(_run())

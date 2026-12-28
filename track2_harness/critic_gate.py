"""Conditional Fresh Critic Gate & fresh-context rubric auditor for Track 2.

Owner: Trần Cẩm Tú (@trancamtu3518) — Issue #29 (`feat/sprint-conditional-critic-openpyxl`).

Giải quyết tình trạng Fresh Critic bắn lệch mục tiêu ở `smoke6_wave4_pha1b`:
- Bỏ qua (skip) Critic khi bài chạy sạch: verifier không có `warnings`, `check_completed=True`,
  và chưa từng nén ngữ cảnh (`llm_summary_count == 0`) → tiết kiệm 15–60s mỗi bài sạch.
- Chỉ kích hoạt Critic khi có ít nhất 1 tín hiệu rủi ro:
  1. Verifier trả `warnings` không rỗng;
  2. Verifier chưa chạy xong (`check_completed is False`);
  3. Bài đã từng nén ngữ cảnh (`llm_summary_count > 0`).
- Nới ngưỡng thời gian còn lại xuống `remaining_sec > 45.0` (thay vì 90s), bỏ chặn 90% token
  (chỉ cần `total_tokens_now < token_budget_per_task`), và siết timeout gọi Critic `<= 30.0s`.
- Fail-open an toàn trên timeout của Critic để không bao giờ làm rớt bài đã qua verifier ở Vòng 2.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any

import openai

from track2_harness.protocols import ToolResult, truncate_head_tail

DEFAULT_MIN_REMAINING_SEC = 45.0
LEGACY_MIN_REMAINING_SEC = 90.0
DEFAULT_CRITIC_TIMEOUT_CAP_SEC = 30.0
LEGACY_CRITIC_TIMEOUT_CAP_SEC = 45.0
DEFAULT_MIN_REMAINING_STEPS = 2

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


def env_flag(name: str, default: bool) -> bool:
    """Parse boolean feature flag from environment variable with safe fallback."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    low = raw.strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    return default


@dataclass(frozen=True)
class CriticGateDecision:
    """Decision record emitted by `evaluate_fresh_critic_gate` and stored in trajectory metadata."""

    should_run: bool
    reason: str
    risk_signals: tuple[str, ...] = ()
    timeout_sec: float = DEFAULT_CRITIC_TIMEOUT_CAP_SEC


@dataclass(frozen=True)
class FreshCriticOutcome:
    """Result of executing the fresh-context critic on a `finish_task` attempt."""

    accepted: bool
    verdict: str
    duration_sec: float
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    f_hard_used: bool
    tool_result: ToolResult
    sticky_pro_turns: int = 0
    hold_this_turn: bool = False
    timed_out_budget: bool = False
    model_tier_used: str | None = "pro"
    fallback_attempted: bool = False


def extract_verifier_risk_signals(
    verifier_result: ToolResult,
    *,
    llm_summary_count: int = 0,
) -> tuple[list[str], bool, tuple[str, ...]]:
    """Extract `(warnings, check_completed, risk_signals)` from verifier `ToolResult` metadata."""
    meta = verifier_result.metadata if isinstance(verifier_result.metadata, dict) else {}
    f_hard = meta.get("f_hard") if isinstance(meta.get("f_hard"), dict) else {}

    raw_warnings = meta.get("warnings")
    if raw_warnings is None and isinstance(f_hard, dict):
        raw_warnings = f_hard.get("warnings")
    warnings = [str(w).strip() for w in (raw_warnings or []) if str(w).strip()]

    if "check_completed" in meta and isinstance(meta.get("check_completed"), bool):
        check_completed = bool(meta["check_completed"])
    elif isinstance(f_hard, dict) and isinstance(f_hard.get("check_completed"), bool):
        check_completed = bool(f_hard["check_completed"])
    else:
        check_completed = True

    signals: list[str] = []
    if warnings:
        signals.append("warnings")
    if not check_completed:
        signals.append("check_incomplete")
    if int(llm_summary_count or 0) > 0:
        signals.append("compacted")
    return warnings, check_completed, tuple(signals)


def evaluate_fresh_critic_gate(
    *,
    enable_pre_finish_audit: bool,
    enable_fresh_critic: bool,
    enable_conditional_critic_gate: bool,
    pre_finish_audit_used: bool,
    tier: str,
    step: int,
    remaining_sec: float,
    remaining_steps: int,
    total_tokens_now: int,
    token_budget_per_task: int,
    verifier_result: ToolResult,
    llm_summary_count: int = 0,
    min_remaining_sec: float = DEFAULT_MIN_REMAINING_SEC,
    max_critic_timeout_sec: float = DEFAULT_CRITIC_TIMEOUT_CAP_SEC,
    min_remaining_steps: int = DEFAULT_MIN_REMAINING_STEPS,
) -> CriticGateDecision:
    """Decide whether to invoke Fresh Critic, returning an auditable `CriticGateDecision`.

    When `enable_conditional_critic_gate=True`:
      - Skips clean runs (`warnings=[]`, `check_completed=True`, `llm_summary_count == 0`).
      - Triggers on any risk signal (`warnings`, `check_completed=False`, `llm_summary_count > 0`).
      - Uses relaxed thresholds: `remaining_sec > 45s`, NO 90% token block (only
        `total_tokens_now < token_budget_per_task`), and critic timeout strictly `<= 30s`.
    When `enable_conditional_critic_gate=False`:
      - Preserves the legacy PR #25 unconditional trigger (`tier != "pro"`, `step >= 4`,
        `remaining_sec > 90s`, `total_tokens_now < 90% budget`, timeout `<= 45s`) for A/B tests.
    """
    if not enable_pre_finish_audit or not enable_fresh_critic:
        return CriticGateDecision(should_run=False, reason="disabled")
    if pre_finish_audit_used:
        return CriticGateDecision(should_run=False, reason="already_used")

    _warnings, _check_completed, risk_signals = extract_verifier_risk_signals(
        verifier_result, llm_summary_count=llm_summary_count
    )

    if enable_conditional_critic_gate:
        if not risk_signals:
            return CriticGateDecision(
                should_run=False,
                reason="clean_no_risk_signals",
                risk_signals=(),
            )
        if remaining_sec <= float(min_remaining_sec):
            return CriticGateDecision(
                should_run=False,
                reason="low_time_budget",
                risk_signals=risk_signals,
            )
        if remaining_steps < int(min_remaining_steps):
            return CriticGateDecision(
                should_run=False,
                reason="low_steps_budget",
                risk_signals=risk_signals,
            )
        if total_tokens_now >= int(token_budget_per_task):
            return CriticGateDecision(
                should_run=False,
                reason="token_budget_exhausted",
                risk_signals=risk_signals,
            )
        timeout_sec = min(float(max_critic_timeout_sec), max(5.0, float(remaining_sec) - 15.0))
        return CriticGateDecision(
            should_run=True,
            reason=f"triggered:{'+'.join(risk_signals)}",
            risk_signals=risk_signals,
            timeout_sec=round(timeout_sec, 2),
        )

    # Legacy unconditional mode (for A/B comparison against PR #25)
    if tier == "pro":
        return CriticGateDecision(should_run=False, reason="legacy_already_pro", risk_signals=risk_signals)
    if step < 4:
        return CriticGateDecision(should_run=False, reason="legacy_early_step", risk_signals=risk_signals)
    if remaining_sec <= LEGACY_MIN_REMAINING_SEC:
        return CriticGateDecision(should_run=False, reason="legacy_low_time_budget", risk_signals=risk_signals)
    if remaining_steps < int(min_remaining_steps):
        return CriticGateDecision(should_run=False, reason="legacy_low_steps_budget", risk_signals=risk_signals)
    if total_tokens_now >= int(token_budget_per_task * 0.90):
        return CriticGateDecision(should_run=False, reason="legacy_token_90pct_cap", risk_signals=risk_signals)
    timeout_sec = min(LEGACY_CRITIC_TIMEOUT_CAP_SEC, max(10.0, float(remaining_sec) - 15.0))
    return CriticGateDecision(
        should_run=True,
        reason="unconditional_gate_off",
        risk_signals=risk_signals,
        timeout_sec=round(timeout_sec, 2),
    )


def parse_critic_json(raw_text: str) -> tuple[str | None, dict[str, Any] | None]:
    """Parse JSON verdict (`PASS` or `FAIL`) from raw/fenced Fresh Critic output."""
    text = (raw_text or "").strip()
    if not text:
        return None, None
    fence_match = _CODE_FENCE_RE.match(text)
    if fence_match:
        text = fence_match.group(1).strip()
    obj: Any = None
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            try:
                obj = json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                return None, None
        else:
            return None, None
    if not isinstance(obj, dict):
        return None, None
    verdict = str(obj.get("verdict", "")).strip().upper()
    if verdict in ("PASS", "FAIL"):
        return verdict, obj
    return None, obj


def build_critic_messages(
    *,
    instruction: str,
    finish_summary: str,
    verifier_result: ToolResult,
    executed_mutations: list[str],
    executed_mutations_total: int,
    latest_scratchpad: str = "",
) -> tuple[list[dict[str, Any]], bool]:
    """Build fresh 2-message (`system`, `user`) prompt for the binary-rubric Fresh Critic."""
    meta = verifier_result.metadata if isinstance(verifier_result.metadata, dict) else {}
    f_hard = meta.get("f_hard")
    f_hard_used = isinstance(f_hard, dict) and bool(f_hard)
    if f_hard_used:
        f_hard_text = truncate_head_tail(json.dumps(f_hard, ensure_ascii=False), 8_000)
        verifier_section = "=== OUTPUT VERIFIER (F_HARD) ===\n" + f_hard_text
    else:
        verifier_section = "=== OUTPUT VERIFIER ===\n" + truncate_head_tail(
            verifier_result.output or "", 4_000
        )

    recent_muts_str = (
        "; ".join(f"({i}) {m}" for i, m in enumerate(executed_mutations, start=1))
        if executed_mutations
        else "none"
    )
    user_parts = [
        "=== TASK INSTRUCTION ===\n" + truncate_head_tail(instruction, 6_000),
        "=== FINISH_TASK SUMMARY ===\n" + truncate_head_tail(finish_summary, 1_000),
        verifier_section,
        f"=== EXECUTED MUTATIONS ===\ntotal={executed_mutations_total}\nrecent={recent_muts_str}",
    ]
    if latest_scratchpad:
        user_parts.append(
            "=== WORKING SCRATCHPAD ===\n" + truncate_head_tail(latest_scratchpad, 2_000)
        )

    messages = [
        {
            "role": "system",
            "content": (
                "You are a strict binary-rubric task auditor with fresh context. "
                "Return ONLY valid JSON:\n"
                '{"verdict": "PASS" | "FAIL", '
                '"checks": [{"criterion": "...", "status": "PASS" | "FAIL", "evidence": "..."}], '
                '"fix_instructions": "..."}\n'
                "Audit: (1) output files, schema, and non-empty results; "
                "(2) all explicit constraints in TASK INSTRUCTION; "
                "(3) exact formats, codes, units, dates, and field names; "
                "(4) whether required external mutations (POST/submit/reply/close) succeeded "
                "without duplicates (g=0 risk). "
                'If F_HARD has "check_completed": false, do NOT treat an empty "errors" list as a '
                "clean pass. "
                "Only return FAIL for concrete, verifiable defects grounded in TASK INSTRUCTION, "
                "F_HARD, or EXECUTED MUTATIONS — never invent requirements not stated in "
                "TASK INSTRUCTION. Be concrete and evidence-based."
            ),
        },
        {
            "role": "user",
            "content": "\n\n".join(user_parts),
        },
    ]
    return messages, f_hard_used


def _extract_usage_tuple(resp: Any) -> tuple[int, int, int] | None:
    usage = getattr(resp, "usage", None)
    if usage is None:
        return None
    pt = int(getattr(usage, "prompt_tokens", 0) or 0)
    ct = int(getattr(usage, "completion_tokens", 0) or 0)
    details = getattr(usage, "prompt_tokens_details", None)
    cached = int(getattr(details, "cached_tokens", 0) or 0) if details is not None else 0
    return pt, ct, cached


async def run_fresh_critic(
    *,
    llm: Any,
    registry: Any,
    writer: Any,
    instruction: str,
    finish_summary: str,
    verifier_result: ToolResult,
    executed_mutations: list[str],
    executed_mutations_total: int,
    decision: CriticGateDecision,
    deadline: float,
    latest_scratchpad: str = "",
) -> FreshCriticOutcome:
    """Run a 3-stage Fresh Critic audit: `v-pro (medium)` -> `v-swift` fallback -> fail-open."""
    critic_messages, f_hard_used = build_critic_messages(
        instruction=instruction,
        finish_summary=finish_summary,
        verifier_result=verifier_result,
        executed_mutations=executed_mutations,
        executed_mutations_total=executed_mutations_total,
        latest_scratchpad=latest_scratchpad,
    )
    critic_t0 = time.monotonic()
    critic_timeout = max(5.0, float(decision.timeout_sec))
    pro_timeout = min(25.0, critic_timeout)

    critic_resp: Any = None
    critic_tier: str = "pro"
    critic_reasoning_effort: str | None = "medium"
    critic_fallback_attempted = False
    fail_open_verdict: str | None = None
    fail_open_error_type: str | None = None

    # Stage 1: v-pro (medium)
    try:
        critic_resp = await llm.chat_completion(
            "pro",
            critic_messages,
            tools=None,
            enable_thinking=False,
            reasoning_effort="medium",
            max_tokens=2048,
            timeout_sec=pro_timeout,
            deadline_ts=min(deadline - 10.0, critic_t0 + pro_timeout + 1.0),
        )
    except (openai.APITimeoutError, TimeoutError) as pro_to_exc:
        fail_open_error_type = type(pro_to_exc).__name__
        remaining_after_pro = deadline - time.monotonic()
        # Stage 2: v-swift fallback on Stage 1 timeout ONLY when >= 12.0s remain
        if remaining_after_pro >= 12.0:
            critic_fallback_attempted = True
            swift_t0 = time.monotonic()
            swift_timeout = min(15.0, max(5.0, (deadline - swift_t0) - 8.0))
            try:
                critic_resp = await llm.chat_completion(
                    "swift",
                    critic_messages,
                    tools=None,
                    enable_thinking=False,
                    reasoning_effort=None,
                    max_tokens=2048,
                    timeout_sec=swift_timeout,
                    deadline_ts=min(deadline - 5.0, swift_t0 + swift_timeout + 1.0),
                )
                critic_tier = "swift"
                critic_reasoning_effort = None
                fail_open_error_type = None
            except (openai.APITimeoutError, TimeoutError) as swift_to_exc:
                fail_open_verdict = "TIMEOUT"
                fail_open_error_type = type(swift_to_exc).__name__
            except openai.APIError as swift_api_exc:
                fail_open_verdict = "API_ERROR"
                fail_open_error_type = type(swift_api_exc).__name__
        else:
            fail_open_verdict = "TIMEOUT"
    except openai.APIError as pro_api_exc:
        fail_open_verdict = "API_ERROR"
        fail_open_error_type = type(pro_api_exc).__name__

    critic_dur = round(time.monotonic() - critic_t0, 3)

    # Stage 3: Fail-open safely on timeout / low remaining time / any APIError
    if critic_resp is None:
        verdict = fail_open_verdict or "API_ERROR"
        writer.record_step(
            "system",
            f"[fresh critic fail-open ({verdict}) — accepting verifier pass]",
            extra={
                "fresh_critic": True,
                "verdict": verdict,
                "critic_duration_sec": critic_dur,
                "critic_prompt_tokens": 0,
                "critic_fallback_attempted": critic_fallback_attempted,
                "critic_error_type": fail_open_error_type,
                "f_hard_used": f_hard_used,
                "fresh_critic_gate_reason": decision.reason,
            },
        )
        if verdict == "TIMEOUT":
            detail = (
                f"Critic exceeded {critic_timeout:.0f}s cap "
                f"(fallback_attempted={critic_fallback_attempted}); accepting verified outputs."
            )
        else:
            detail = (
                f"Critic API error ({fail_open_error_type or 'APIError'}, "
                f"fallback_attempted={critic_fallback_attempted}); accepting verified outputs."
            )
        return FreshCriticOutcome(
            accepted=True,
            verdict=verdict,
            duration_sec=critic_dur,
            prompt_tokens=0,
            completion_tokens=0,
            cached_tokens=0,
            f_hard_used=f_hard_used,
            tool_result=ToolResult(
                output=f"{verifier_result.output}\n\n[FRESH CRITIC: {verdict}] {detail}",
                is_error=False,
                metadata={
                    **(verifier_result.metadata or {}),
                    "fresh_critic": True,
                    "verdict": verdict,
                    "critic_fallback_attempted": critic_fallback_attempted,
                    "f_hard_used": f_hard_used,
                    "fresh_critic_gate_reason": decision.reason,
                },
            ),
            timed_out_budget=(deadline - time.monotonic()) <= 15.0,
            model_tier_used=None,
            fallback_attempted=critic_fallback_attempted,
        )

    usage = _extract_usage_tuple(critic_resp)
    pt, ct, cached = usage if usage is not None else (0, 0, 0)
    critic_metrics = (
        {"prompt_tokens": pt, "completion_tokens": ct, "cached_tokens": cached}
        if usage is not None
        else None
    )
    critic_raw = str(getattr(critic_resp.choices[0].message, "content", None) or "")
    parsed_verdict, critic_obj = parse_critic_json(critic_raw)
    verdict = parsed_verdict or "UNPARSED"

    writer.record_step(
        "agent",
        critic_raw or "[empty critic response]",
        model_name=registry.for_tier(critic_tier),
        reasoning_effort=critic_reasoning_effort,
        metrics=critic_metrics,
        extra={
            "fresh_critic": True,
            "verdict": verdict,
            "critic_duration_sec": critic_dur,
            "critic_prompt_tokens": pt,
            "f_hard_used": f_hard_used,
            "fresh_critic_gate_reason": decision.reason,
            "critic_model_tier": critic_tier,
            "critic_fallback_attempted": critic_fallback_attempted,
        },
    )

    if parsed_verdict == "PASS":
        return FreshCriticOutcome(
            accepted=True,
            verdict="PASS",
            duration_sec=critic_dur,
            prompt_tokens=pt,
            completion_tokens=ct,
            cached_tokens=cached,
            f_hard_used=f_hard_used,
            model_tier_used=critic_tier,
            fallback_attempted=critic_fallback_attempted,
            tool_result=ToolResult(
                output=(
                    f"{verifier_result.output}\n\n[FRESH CRITIC: PASS] "
                    "All binary-rubric checks passed."
                ),
                is_error=False,
                metadata={
                    **(verifier_result.metadata or {}),
                    "fresh_critic": True,
                    "verdict": "PASS",
                    "f_hard_used": f_hard_used,
                    "fresh_critic_gate_reason": decision.reason,
                    "critic_model_tier": critic_tier,
                    "critic_fallback_attempted": critic_fallback_attempted,
                },
            ),
        )

    failed_items: list[str] = []
    fix_instructions = ""
    if isinstance(critic_obj, dict):
        checks = critic_obj.get("checks")
        if isinstance(checks, list):
            for chk in checks:
                if isinstance(chk, dict) and str(chk.get("status", "")).strip().upper() == "FAIL":
                    failed_items.append(
                        f"- {chk.get('criterion', '?')}: {chk.get('evidence', '')}"
                    )
        fix_instructions = str(critic_obj.get("fix_instructions", "") or "").strip()
    if not fix_instructions and not failed_items:
        fix_instructions = truncate_head_tail(
            critic_raw or "Critic response unparseable.", 800
        )

    recent_muts_str = (
        "; ".join(f"({i}) {m}" for i, m in enumerate(executed_mutations, start=1))
        if executed_mutations
        else "none"
    )
    if executed_mutations_total == 0:
        mut_warn = (
            "\n[EXTERNAL MUTATIONS RECORDED: 0] Verify whether the task requires an "
            "external POST/submit/reply/close action before finishing."
        )
    else:
        mut_warn = (
            f"\n[EXTERNAL MUTATIONS RECORDED: {executed_mutations_total} succeeded] "
            f"Recent: {recent_muts_str}. "
            "DO NOT duplicate or re-POST already-succeeded records (duplicate submission "
            "risks g=0); only fix missing items or local /app/output/ files."
        )

    detail_lines: list[str] = []
    if failed_items:
        detail_lines.append("Failed checks:\n" + "\n".join(failed_items))
    if fix_instructions:
        detail_lines.append(f"Fix instructions: {fix_instructions}")

    return FreshCriticOutcome(
        accepted=False,
        verdict=verdict,
        duration_sec=critic_dur,
        prompt_tokens=pt,
        completion_tokens=ct,
        cached_tokens=cached,
        f_hard_used=f_hard_used,
        sticky_pro_turns=2,
        hold_this_turn=True,
        model_tier_used=critic_tier,
        fallback_attempted=critic_fallback_attempted,
        tool_result=ToolResult(
            output=(
                f"{verifier_result.output}\n\n[FRESH CRITIC: FAIL]\n"
                + "\n".join(detail_lines)
                + "\nNext 2 turns are routed to v-pro (medium) to fix and re-call `finish_task`."
                + mut_warn
            ),
            is_error=False,
            metadata={
                **(verifier_result.metadata or {}),
                "fresh_critic": True,
                "verdict": verdict,
                "f_hard_used": f_hard_used,
                "fresh_critic_gate_reason": decision.reason,
                "critic_model_tier": critic_tier,
                "critic_fallback_attempted": critic_fallback_attempted,
            },
        ),
    )

"""Compare two Harbor job runs side-by-side (e.g., terminus-2 vs VNPTAgent).

Owner: Trần Cẩm Tú (@trancamtu3518) — branch: feat/eval-ops

Usage:
    python -m eval.compare_runs probes/results/terminus2_baseline.json probes/results/vnpt_v1.json
"""

from __future__ import annotations

import argparse
import json
import math
import pathlib
import re
import sys
from typing import Any

TOKEN_BUDGET = 150_000_000
DOMAIN_ORDER = ("d1", "d2", "d3", "d4", "d5", "d6", "other")
ERROR_CATEGORY_ORDER = (
    "timeout_600s",
    "format_error",
    "gui_loop_or_unchanged",
    "api_error",
    "infra_docker",
    "other_failure",
)
ERROR_CATEGORY_LABELS = {
    "timeout_600s": "Timeout (600s)",
    "format_error": "Lỗi format / output",
    "gui_loop_or_unchanged": "Lỗi GUI loop / unchanged",
    "api_error": "Lỗi API / rate limit",
    "infra_docker": "Lỗi hạ tầng Docker",
    "other_failure": "Lỗi logic / khác",
}
_DOMAIN_RE = re.compile(r"^(d[1-6])(?:\b|[._-])")
_GUI_TOKEN_RE = re.compile(r"(?:^|[._\-\s/])(gui|x11|xvfb|desktop|viewer)(?:$|[._\-\s/])")
_API_HTTP_CODE_RE = re.compile(
    r"(?:http[/\s]*|status[=:\s]+|code[=:\s]+|error[=:\s]+)(?:429|50[234])\b"
)
_FORMAT_TERM_RE = re.compile(
    r"\b(?:format|json|csv|xlsx|schema|parse|encoding|unicode|utf-8|column|header|atif)\b"
)
_EPS = 1e-6


def extract_domain(task_name: str) -> str:
    """Extract Track 2 domain prefix (`d1`..`d6`) from a task name."""
    match = _DOMAIN_RE.match(task_name.strip().lower())
    return match.group(1) if match else "other"


def is_gui_trial(trial: dict[str, Any] | None) -> bool:
    """Detect whether a trial belongs to the GUI group from explicit metadata or signals."""
    if not trial:
        return False
    for key in ("is_gui", "has_gui", "gui"):
        if isinstance(trial.get(key), bool):
            return trial[key]

    protocol = str(trial.get("protocol") or trial.get("mode") or "").lower()
    if any(tok in protocol for tok in ("gui", "x11", "xvfb", "desktop")):
        return True

    tags = trial.get("tags") or []
    if isinstance(tags, (list, tuple, set)):
        if any(str(tag).lower() in ("gui", "x11", "http_gui", "desktop") for tag in tags):
            return True

    haystack = " ".join(
        [
            str(trial.get("task_name") or ""),
            str(trial.get("exception_message") or ""),
            " ".join(str(x) for x in (trial.get("verifier_summary") or [])),
        ]
    ).lower()
    if any(tok in haystack for tok in ("gui_diff", "gui.local", "display=:99", "xdotool", "gui_action")):
        return True
    return bool(_GUI_TOKEN_RE.search(str(trial.get("task_name") or "").lower()))


def categorize_error(trial: dict[str, Any] | None) -> str:
    """Classify a failed or errored trial into primary Track 2 failure buckets.

    Returns ``none`` if the trial passed with no exception, otherwise one of
    ``ERROR_CATEGORY_ORDER``.
    """
    if not trial:
        return "other_failure"

    exc_type = str(trial.get("exception_type") or trial.get("error") or "")
    exc_msg = str(trial.get("exception_message") or "")
    exc_text = f"{exc_type} {exc_msg}".lower().strip()
    verifier_text = " ".join(str(x) for x in (trial.get("verifier_summary") or [])).lower()
    combined = f"{exc_text} {verifier_text}".strip()

    if _is_passed(trial) and not exc_type:
        return "none"

    dur = trial.get("agent_duration_sec")
    if (
        any(tok in combined for tok in ("timeout", "timed out", "600s", "time limit", "deadline"))
        or (isinstance(dur, (int, float)) and float(dur) >= 595.0)
    ):
        return "timeout_600s"

    if any(
        tok in combined
        for tok in (
            "dockerdesktoplinuxengine",
            "docker platform",
            "docker daemon",
            "npipe://",
            "container exited",
            "failed to start container",
        )
    ):
        return "infra_docker"

    if (
        any(
            tok in exc_text
            for tok in (
                "ratelimit",
                "rate limit",
                "serviceunavailable",
                "internalservererror",
                "apiconnection",
                "apitimeout",
                "openai",
                "api error",
                "http 5",
            )
        )
        or bool(_API_HTTP_CODE_RE.search(exc_text))
    ):
        return "api_error"

    if any(
        tok in combined
        for tok in (
            "gui_diff",
            "gui loop",
            "gui_loop",
            "screen unchanged",
            "gui unchanged",
            "stuck in gui",
            "gui.local",
            "xdotool",
            "click miss",
            "x11",
        )
    ):
        return "gui_loop_or_unchanged"

    if _FORMAT_TERM_RE.search(combined) or any(
        tok in combined
        for tok in (
            "missing file",
            "no such file",
            "not found",
            "thiếu",
            "sai định dạng",
        )
    ):
        return "format_error"

    return "other_failure"


def _percentile(values: list[float], pct: float) -> float:
    """Compute percentile (0..100) via linear interpolation on sorted values."""
    if not values:
        return 0.0
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    rank = (pct / 100.0) * (len(xs) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return xs[lo]
    frac = rank - lo
    return xs[lo] + (xs[hi] - xs[lo]) * frac


def _fmt_pct(value: float | None, *, signed: bool = True) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.1f}%" if signed else f"{value:.1f}%"


def _fmt_budget_pct(tokens: int, budget: int = TOKEN_BUDGET) -> str:
    if budget <= 0:
        return "n/a"
    return f"{(tokens / budget) * 100.0:.2f}%"


def _pct_change(base_val: float, cand_val: float) -> float | None:
    if abs(base_val) < _EPS:
        return 0.0 if abs(cand_val) < _EPS else None
    return ((cand_val - base_val) / base_val) * 100.0


def _token_savings_pct(base_tok: int, cand_tok: int) -> float | None:
    if base_tok == 0:
        return 0.0 if cand_tok == 0 else None
    return ((base_tok - cand_tok) / base_tok) * 100.0


def _numeric_reward(trial: dict[str, Any] | None) -> float | None:
    if not trial:
        return None
    reward = trial.get("reward")
    if isinstance(reward, (int, float)) and not isinstance(reward, bool):
        return float(reward)
    return None


def _is_passed(trial: dict[str, Any]) -> bool:
    reward = _numeric_reward(trial)
    return reward is not None and reward >= 0.999


def classify_task_delta(
    base_trial: dict[str, Any] | None,
    cand_trial: dict[str, Any] | None,
) -> str:
    """Classify per-task change between baseline and candidate runs.

    Returns one of: ``REG+``, ``REG-``, ``SAME``, ``UNGRADED``, ``NEW``, ``MISSING``.
    Unavailable (``None``) rewards are kept distinct from a measured ``0.0`` score.
    """
    if base_trial is None:
        return "NEW"
    if cand_trial is None:
        return "MISSING"

    br = _numeric_reward(base_trial)
    cr = _numeric_reward(cand_trial)

    if br is not None and cr is not None:
        if cr - br > _EPS:
            return "REG+"
        if br - cr > _EPS:
            return "REG-"
        return "SAME"

    if br is None and cr is not None:
        return "REG+" if cr > _EPS else "UNGRADED"
    if br is not None and cr is None:
        return "REG-" if br > _EPS else "UNGRADED"
    return "UNGRADED"


def _trial_error_label(trial: dict[str, Any] | None) -> str:
    if not trial:
        return "-"
    cat = categorize_error(trial)
    if cat == "none":
        return "-"
    exc = trial.get("exception_type") or trial.get("error")
    if exc:
        return f"`{cat}` (`{exc}`)"
    return f"`{cat}`"


def _summarize_subset(trials: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(trials)
    passed = sum(1 for t in trials if _is_passed(t))
    rewards = [float(t["reward"]) for t in trials if isinstance(t.get("reward"), (int, float))]
    mean_reward = (sum(rewards) / len(rewards)) if rewards else 0.0
    total_tokens = sum(int(t.get("total_tokens") or 0) for t in trials)
    prompt_tokens = sum(int(t.get("prompt_tokens") or 0) for t in trials)
    durs = [float(t["agent_duration_sec"]) for t in trials if isinstance(t.get("agent_duration_sec"), (int, float))]
    avg_dur = (sum(durs) / len(durs)) if durs else 0.0
    p95_dur = _percentile(durs, 95.0)
    total_dur = sum(durs)
    steps_vals = [float(t["n_steps"]) for t in trials if isinstance(t.get("n_steps"), (int, float)) and t["n_steps"] > 0]
    total_steps = sum(steps_vals)
    avg_steps = (sum(steps_vals) / len(steps_vals)) if steps_vals else 0.0
    p95_steps = _percentile(steps_vals, 95.0)
    sec_per_step = (total_dur / total_steps) if total_steps > 0 else 0.0
    prompt_per_step = (prompt_tokens / total_steps) if total_steps > 0 else 0.0
    near_timeout_530 = sum(
        1 for t in trials if isinstance(t.get("agent_duration_sec"), (int, float)) and float(t["agent_duration_sec"]) >= 530.0
    )
    errors = sum(1 for t in trials if categorize_error(t) != "none")
    return {
        "n": n,
        "passed": passed,
        "pass_rate_pct": (passed / n * 100.0) if n else 0.0,
        "mean_reward": mean_reward,
        "total_tokens": total_tokens,
        "prompt_tokens": prompt_tokens,
        "avg_dur": avg_dur,
        "p95_dur": p95_dur,
        "total_dur": total_dur,
        "avg_steps": avg_steps,
        "p95_steps": p95_steps,
        "sec_per_step": sec_per_step,
        "prompt_per_step": prompt_per_step,
        "near_timeout_530": near_timeout_530,
        "errors": errors,
    }


def compare_summaries(
    base: dict[str, Any],
    cand: dict[str, Any],
    *,
    token_budget: int = TOKEN_BUDGET,
) -> str:
    """Render a side-by-side Markdown comparison report of two job summaries."""
    base_name = pathlib.Path(base.get("job_dir", "baseline")).name
    cand_name = pathlib.Path(cand.get("job_dir", "candidate")).name

    base_trials = list(base.get("trials", []))
    cand_trials = list(cand.get("trials", []))
    base_map = {t["task_name"]: t for t in base_trials if "task_name" in t}
    cand_map = {t["task_name"]: t for t in cand_trials if "task_name" in t}
    all_tasks = sorted(set(base_map) | set(cand_map))

    base_sub_all = _summarize_subset(base_trials)
    cand_sub_all = _summarize_subset(cand_trials)

    base_n = int(base.get("n_trials", len(base_trials)))
    cand_n = int(cand.get("n_trials", len(cand_trials)))
    base_passed = int(base.get("passed", base_sub_all["passed"]))
    cand_passed = int(cand.get("passed", cand_sub_all["passed"]))
    base_pass_pct = (base_passed / base_n * 100.0) if base_n else 0.0
    cand_pass_pct = (cand_passed / cand_n * 100.0) if cand_n else 0.0
    delta_pass_pp = cand_pass_pct - base_pass_pct

    base_mean = float(base.get("mean_reward", base_sub_all["mean_reward"]))
    cand_mean = float(cand.get("mean_reward", cand_sub_all["mean_reward"]))

    base_tok = int(base.get("total_tokens", base_sub_all["total_tokens"]))
    cand_tok = int(cand.get("total_tokens", cand_sub_all["total_tokens"]))
    tok_delta = cand_tok - base_tok
    tok_saved = _token_savings_pct(base_tok, cand_tok)
    base_budget_pct = _fmt_budget_pct(base_tok, token_budget)
    cand_budget_pct = _fmt_budget_pct(cand_tok, token_budget)
    delta_budget_pp = ((cand_tok - base_tok) / token_budget * 100.0) if token_budget > 0 else 0.0

    base_dur = float(base.get("avg_agent_duration_sec", base_sub_all["avg_dur"]))
    cand_dur = float(cand.get("avg_agent_duration_sec", cand_sub_all["avg_dur"]))
    dur_delta = cand_dur - base_dur
    dur_pct = _pct_change(base_dur, cand_dur)

    base_p95 = float(base.get("p95_agent_duration_sec", base_sub_all["p95_dur"]))
    cand_p95 = float(cand.get("p95_agent_duration_sec", cand_sub_all["p95_dur"]))
    p95_delta = cand_p95 - base_p95
    p95_pct = _pct_change(base_p95, cand_p95)

    base_err_count = base_sub_all["errors"]
    cand_err_count = cand_sub_all["errors"]
    base_to530 = base_sub_all["near_timeout_530"]
    cand_to530 = cand_sub_all["near_timeout_530"]
    base_avg_steps = base_sub_all["avg_steps"]
    cand_avg_steps = cand_sub_all["avg_steps"]
    base_p95_steps = base_sub_all["p95_steps"]
    cand_p95_steps = cand_sub_all["p95_steps"]
    base_sps = base_sub_all["sec_per_step"]
    cand_sps = cand_sub_all["sec_per_step"]
    base_pps = base_sub_all["prompt_per_step"]
    cand_pps = cand_sub_all["prompt_per_step"]

    task_statuses = {task: classify_task_delta(base_map.get(task), cand_map.get(task)) for task in all_tasks}
    reg_plus_tasks = [t for t in all_tasks if task_statuses[t] == "REG+"]
    reg_minus_tasks = [t for t in all_tasks if task_statuses[t] == "REG-"]
    same_count = sum(1 for s in task_statuses.values() if s == "SAME")
    ungraded_count = sum(1 for s in task_statuses.values() if s == "UNGRADED")

    lines = [
        f"# So sánh Harbor Runs: `{base_name}` vs `{cand_name}`",
        "",
        "| Metric | Baseline | Candidate | Delta |",
        "| :--- | :---: | :---: | :---: |",
        (
            f"| Pass rate | {base_passed}/{base_n} ({base_pass_pct:.1f}%) "
            f"| {cand_passed}/{cand_n} ({cand_pass_pct:.1f}%) "
            f"| {cand_passed - base_passed:+d} ({delta_pass_pp:+.1f}pp) |"
        ),
        f"| Mean reward | {base_mean:.4f} | {cand_mean:.4f} | {cand_mean - base_mean:+.4f} |",
        (
            f"| Total tokens (% / 150M) | {base_tok:,} ({base_budget_pct}) | {cand_tok:,} ({cand_budget_pct}) "
            f"| {tok_delta:+,} (tiết kiệm {_fmt_pct(tok_saved)}, {delta_budget_pp:+.2f}pp budget) |"
        ),
        (
            f"| Avg agent (s) | {base_dur:.1f} | {cand_dur:.1f} "
            f"| {dur_delta:+.1f} ({_fmt_pct(dur_pct)}) |"
        ),
        (
            f"| P95 agent (s) | {base_p95:.1f} | {cand_p95:.1f} "
            f"| {p95_delta:+.1f} ({_fmt_pct(p95_pct)}) |"
        ),
        (
            f"| Avg / P95 steps | {base_avg_steps:.1f} / {base_p95_steps:.1f} "
            f"| {cand_avg_steps:.1f} / {cand_p95_steps:.1f} "
            f"| {cand_avg_steps - base_avg_steps:+.1f} ({_fmt_pct(_pct_change(base_avg_steps, cand_avg_steps))}) |"
        ),
        (
            f"| Sec / step | {base_sps:.1f}s | {cand_sps:.1f}s "
            f"| {cand_sps - base_sps:+.1f}s ({_fmt_pct(_pct_change(base_sps, cand_sps))}) |"
        ),
        (
            f"| Prompt tok / step | {base_pps:,.0f} | {cand_pps:,.0f} "
            f"| {cand_pps - base_pps:+,.0f} ({_fmt_pct(_pct_change(base_pps, cand_pps))}) |"
        ),
        f"| Near/Soft timeout (>=530s) | {base_to530} | {cand_to530} | {cand_to530 - base_to530:+d} |",
        f"| Failed / errored trials | {base_err_count} | {cand_err_count} | {cand_err_count - base_err_count:+d} |",
        "",
        "## Tổng hợp cải thiện / tụt điểm (`REG+` / `REG-`)",
        "",
        f"- **REG+ (Cải thiện): {len(reg_plus_tasks)}** — "
        + (", ".join(f"`{t}`" for t in reg_plus_tasks) if reg_plus_tasks else "không có"),
        f"- **REG- (Tụt điểm): {len(reg_minus_tasks)}** — "
        + (", ".join(f"`{t}`" for t in reg_minus_tasks) if reg_minus_tasks else "không có"),
        f"- **SAME (Không đổi): {same_count}**",
        f"- **UNGRADED (Thiếu điểm/lỗi): {ungraded_count}**",
        "",
        "## Phân nhóm theo domain (`d1`..`d6`)",
        "",
        "| Domain | Base Pass | Cand Pass | Delta Pass | Base Mean | Cand Mean | Token Saved | Avg / P95 (s) | Time Delta | REG+ / REG- |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]

    domain_tasks: dict[str, list[str]] = {}
    for task in all_tasks:
        dom = extract_domain(task)
        domain_tasks.setdefault(dom, []).append(task)

    for dom in DOMAIN_ORDER:
        tasks_in_dom = domain_tasks.get(dom)
        if not tasks_in_dom:
            continue
        b_sub = _summarize_subset([base_map[t] for t in tasks_in_dom if t in base_map])
        c_sub = _summarize_subset([cand_map[t] for t in tasks_in_dom if t in cand_map])
        d_tok_delta = c_sub["total_tokens"] - b_sub["total_tokens"]
        d_tok_saved = _token_savings_pct(b_sub["total_tokens"], c_sub["total_tokens"])
        d_dur_pct = _pct_change(b_sub["avg_dur"], c_sub["avg_dur"])
        d_reg_plus = sum(1 for t in tasks_in_dom if task_statuses[t] == "REG+")
        d_reg_minus = sum(1 for t in tasks_in_dom if task_statuses[t] == "REG-")
        lines.append(
            f"| `{dom}` | {b_sub['passed']}/{b_sub['n']} | {c_sub['passed']}/{c_sub['n']} "
            f"| {c_sub['passed'] - b_sub['passed']:+d} "
            f"| {b_sub['mean_reward']:.2f} | {c_sub['mean_reward']:.2f} "
            f"| {d_tok_delta:+,} ({_fmt_pct(d_tok_saved)}) "
            f"| {c_sub['avg_dur']:.1f} / {c_sub['p95_dur']:.1f} "
            f"| {_fmt_pct(d_dur_pct)} "
            f"| +{d_reg_plus} / -{d_reg_minus} |"
        )

    gui_tasks = [t for t in all_tasks if is_gui_trial(base_map.get(t)) or is_gui_trial(cand_map.get(t))]
    gui_task_set = set(gui_tasks)
    non_gui_tasks = [t for t in all_tasks if t not in gui_task_set]
    if gui_tasks:
        lines += [
            "",
            "## Phân nhóm GUI vs Non-GUI",
            "",
            "| Nhóm | Base Pass | Cand Pass | Delta Pass | Token Saved | Avg / P95 (s) | REG+ / REG- |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
        for label, group_tasks in (("GUI", gui_tasks), ("Non-GUI", non_gui_tasks)):
            if not group_tasks:
                continue
            b_sub = _summarize_subset([base_map[t] for t in group_tasks if t in base_map])
            c_sub = _summarize_subset([cand_map[t] for t in group_tasks if t in cand_map])
            g_tok_delta = c_sub["total_tokens"] - b_sub["total_tokens"]
            g_tok_saved = _token_savings_pct(b_sub["total_tokens"], c_sub["total_tokens"])
            g_reg_plus = sum(1 for t in group_tasks if task_statuses[t] == "REG+")
            g_reg_minus = sum(1 for t in group_tasks if task_statuses[t] == "REG-")
            lines.append(
                f"| `{label}` | {b_sub['passed']}/{b_sub['n']} | {c_sub['passed']}/{c_sub['n']} "
                f"| {c_sub['passed'] - b_sub['passed']:+d} "
                f"| {g_tok_delta:+,} ({_fmt_pct(g_tok_saved)}) "
                f"| {c_sub['avg_dur']:.1f} / {c_sub['p95_dur']:.1f} "
                f"| +{g_reg_plus} / -{g_reg_minus} |"
            )

    base_err_buckets: dict[str, list[str]] = {c: [] for c in ERROR_CATEGORY_ORDER}
    cand_err_buckets: dict[str, list[str]] = {c: [] for c in ERROR_CATEGORY_ORDER}
    for task in all_tasks:
        if task in base_map:
            bcat = categorize_error(base_map[task])
            if bcat != "none":
                base_err_buckets[bcat].append(task)
        if task in cand_map:
            ccat = categorize_error(cand_map[task])
            if ccat != "none":
                cand_err_buckets[ccat].append(task)

    active_cats = [
        cat for cat in ERROR_CATEGORY_ORDER if base_err_buckets[cat] or cand_err_buckets[cat]
    ]
    lines += [
        "",
        "## Phân loại nhóm lỗi chính",
        "",
    ]
    if active_cats:
        lines += [
            "| Nhóm lỗi | Baseline | Candidate | Delta | Task lỗi ở Candidate |",
            "| :--- | :---: | :---: | :---: | :--- |",
        ]
        for cat in active_cats:
            b_cnt = len(base_err_buckets[cat])
            c_cnt = len(cand_err_buckets[cat])
            c_list = ", ".join(f"`{t}`" for t in cand_err_buckets[cat][:5])
            if len(cand_err_buckets[cat]) > 5:
                c_list += f" (+{len(cand_err_buckets[cat]) - 5})"
            lines.append(
                f"| `{cat}` ({ERROR_CATEGORY_LABELS[cat]}) | {b_cnt} | {c_cnt} | {c_cnt - b_cnt:+d} | {c_list or '-'} |"
            )
    else:
        lines.append("- Không phát hiện lỗi ở cả Baseline và Candidate.")

    lines += [
        "",
        "## Chi tiết từng task",
        "",
        "| Task | Domain | Status | Base Reward | Cand Reward | Base Tok | Cand Tok | Tok Saved | Base (s) | Cand (s) | Time Delta | Error (Base / Cand) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for task in all_tasks:
        bt = base_map.get(task)
        ct = cand_map.get(task)
        dom = extract_domain(task)
        status = task_statuses[task]
        status_cell = f"**{status}**" if status in ("REG+", "REG-") else status

        br = f"{bt['reward']:.2f}" if bt and isinstance(bt.get("reward"), (int, float)) else "-"
        cr = f"{ct['reward']:.2f}" if ct and isinstance(ct.get("reward"), (int, float)) else "-"

        b_tok = int((bt or {}).get("total_tokens") or 0)
        c_tok = int((ct or {}).get("total_tokens") or 0)
        t_saved = _fmt_pct(_token_savings_pct(b_tok, c_tok))

        b_dur_val = bt.get("agent_duration_sec") if bt else None
        c_dur_val = ct.get("agent_duration_sec") if ct else None
        bd = f"{b_dur_val:.1f}" if isinstance(b_dur_val, (int, float)) else "-"
        cd = f"{c_dur_val:.1f}" if isinstance(c_dur_val, (int, float)) else "-"
        if isinstance(b_dur_val, (int, float)) and isinstance(c_dur_val, (int, float)):
            t_dur_delta = _fmt_pct(_pct_change(float(b_dur_val), float(c_dur_val)))
        else:
            t_dur_delta = "n/a"

        err_cell = f"{_trial_error_label(bt)} / {_trial_error_label(ct)}"
        lines.append(
            f"| `{task}` | `{dom}` | {status_cell} | {br} | {cr} "
            f"| {b_tok:,} | {c_tok:,} | {t_saved} "
            f"| {bd} | {cd} | {t_dur_delta} | {err_cell} |"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("baseline_json", type=pathlib.Path)
    ap.add_argument("candidate_json", type=pathlib.Path)
    ap.add_argument("--out", type=pathlib.Path, default=None)
    args = ap.parse_args()

    base = json.loads(args.baseline_json.read_text(encoding="utf-8"))
    cand = json.loads(args.candidate_json.read_text(encoding="utf-8"))
    md = compare_summaries(base, cand)
    if args.out:
        args.out.write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

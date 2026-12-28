"""Offline Context & Latency Profiler for Harbor / track2 runs (stdlib-only, 0 token, 0 Docker).

Owner: Trần Cẩm Tú (@trancamtu3518) — branch: feat/eval-round2-profiler

Phân tích tương quan giữa `prompt_tokens` (theo 5 bucket: `0-5K`, `5-12K`, `12-20K`,
`20-30K`, `30K+`) với **median / P90 latency** và **tỷ lệ spike `>= 45s`** cho từng
model tier (`v-flash`, `v-swift`, `v-pro`), kèm `n_cache_tokens` (cache hit rate),
số lần compaction, token/turn trung bình và top trial phình context nặng nhất.

Hỗ trợ cả:
- Thư mục job Harbor đầy đủ (ví dụ `data/kit/jobs/b0002`, `data/kit/jobs/wave3_smoke4_nongui`)
  → đo chính xác từng step từ `agent/trajectory.json`.
- Tệp JSON tóm tắt (ví dụ `probes/results/batch_b0002.json`)
  → ước lượng mức trial (`prompt_tokens / n_steps` vs `agent_duration_sec / n_steps`).

Usage:
    python -m eval.context_profiler data/kit/jobs/b0002 --out probes/results/context_b0002
    python -m eval.context_profiler probes/results/batch_b0002.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import pathlib
import sys
from typing import Any

TOKEN_BUDGET = 150_000_000
DEFAULT_SPIKE_SEC = 45.0
TIER_ORDER = ("v-flash", "v-swift", "v-pro")
BUCKET_SPECS: tuple[tuple[str, int, int | None], ...] = (
    ("0-5K", 0, 5_000),
    ("5-12K", 5_000, 12_000),
    ("12-20K", 12_000, 20_000),
    ("20-30K", 20_000, 30_000),
    ("30K+", 30_000, None),
)
BUCKET_ORDER = tuple(name for name, _, _ in BUCKET_SPECS)


def _safe_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float | None = None) -> float | None:
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _parse_iso_ts(raw: Any) -> dt.datetime | None:
    if not raw:
        return None
    try:
        return dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None


def _normalize_tier(model_name: str | None) -> str:
    if not model_name:
        return "v-swift"
    low = str(model_name).lower()
    if "flash" in low:
        return "v-flash"
    if "pro" in low:
        return "v-pro"
    if "swift" in low:
        return "v-swift"
    return "v-swift"


def prompt_token_bucket(prompt_tokens: int) -> str:
    """Map a step's `prompt_tokens` into one of `0-5K`, `5-12K`, `12-20K`, `20-30K`, `30K+`."""
    pt = max(0, int(prompt_tokens))
    for name, lo, hi in BUCKET_SPECS:
        if hi is None:
            if pt >= lo:
                return name
        elif lo <= pt < hi:
            return name
    return "30K+"


def _percentile(values: list[float], pct: float) -> float:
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
    return xs[lo] + (xs[hi] - xs[lo]) * (rank - lo)


def _read_json_safe(path: pathlib.Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.is_file():
        return None, "missing"
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-16") if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else raw.decode("utf-8-sig", errors="replace")
        obj = json.loads(text)
    except OSError as exc:
        return None, f"unreadable: {exc}"
    except Exception as exc:
        return None, f"corrupt_json: {exc}"
    if not isinstance(obj, dict):
        return None, "invalid_shape"
    return obj, None


def _summarize_observations(
    records: list[dict[str, Any]],
    *,
    spike_sec: float = DEFAULT_SPIKE_SEC,
) -> dict[str, Any]:
    n = len(records)
    prompts = [int(r["prompt_tokens"]) for r in records]
    comps = [int(r["completion_tokens"]) for r in records]
    caches = [int(r["cached_tokens"]) for r in records]
    lats = [float(r["latency_sec"]) for r in records if isinstance(r.get("latency_sec"), (int, float))]
    spikes = sum(1 for v in lats if v >= spike_sec)

    sum_prompt = sum(prompts)
    sum_comp = sum(comps)
    sum_cache = sum(caches)
    return {
        "n_turns": n,
        "n_with_latency": len(lats),
        "total_prompt_tokens": sum_prompt,
        "total_completion_tokens": sum_comp,
        "total_tokens": sum_prompt + sum_comp,
        "n_cache_tokens": sum_cache,
        "cache_hit_rate_pct": round((sum_cache / sum_prompt) * 100.0, 2) if sum_prompt > 0 else 0.0,
        "avg_prompt_tokens": round(sum_prompt / n, 1) if n else 0.0,
        "avg_tokens_per_turn": round((sum_prompt + sum_comp) / n, 1) if n else 0.0,
        "median_latency_sec": round(_percentile(lats, 50.0), 2) if lats else 0.0,
        "p90_latency_sec": round(_percentile(lats, 90.0), 2) if lats else 0.0,
        "max_latency_sec": round(max(lats), 2) if lats else 0.0,
        "spike_count": spikes,
        "spike_rate_pct": round((spikes / len(lats)) * 100.0, 2) if lats else 0.0,
    }


def _profile_trial_dir(
    trial_dir: pathlib.Path,
    *,
    spike_sec: float = DEFAULT_SPIKE_SEC,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    res_obj, _ = _read_json_safe(trial_dir / "result.json")
    traj_obj, traj_err = _read_json_safe(trial_dir / "agent" / "trajectory.json")

    raw_task = (res_obj or {}).get("task_name") if isinstance(res_obj, dict) else None
    if raw_task:
        task_name = str(raw_task).strip().split("/")[-1]
    else:
        prefix, sep, _ = trial_dir.name.rpartition("__")
        task_name = prefix if (sep and prefix) else trial_dir.name

    steps = list((traj_obj or {}).get("steps") or []) if isinstance(traj_obj, dict) else []
    fm = (traj_obj or {}).get("final_metrics") or {} if isinstance(traj_obj, dict) else {}
    fm_extra = fm.get("extra") or {} if isinstance(fm, dict) else {}
    if not isinstance(fm_extra, dict):
        fm_extra = {}
    default_model = ((traj_obj or {}).get("agent") or {}).get("model_name") if isinstance(traj_obj, dict) else None

    turn_records: list[dict[str, Any]] = []
    step_tier_counts: dict[str, int] = {t: 0 for t in TIER_ORDER}
    prev_ts: dt.datetime | None = None
    prev_prompt: int | None = None
    prompt_drop_events = 0

    for idx, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            continue
        ts = _parse_iso_ts(step.get("timestamp"))
        gap_sec: float | None = None
        if ts is not None and prev_ts is not None:
            delta = (ts - prev_ts).total_seconds()
            if delta >= 0:
                gap_sec = round(delta, 3)
        if ts is not None:
            prev_ts = ts

        if str(step.get("source") or "") != "agent":
            continue

        tier = _normalize_tier(step.get("model_name") or default_model)
        step_tier_counts[tier] += 1

        metrics = step.get("metrics") or {}
        if not isinstance(metrics, dict):
            metrics = {}
        pt = _safe_int(metrics.get("prompt_tokens"), 0)
        ct = _safe_int(metrics.get("completion_tokens"), 0)
        cache_t = _safe_int(metrics.get("cached_tokens"), _safe_int(metrics.get("n_cache_tokens"), 0))

        # Prefer explicit per-step latency if logged, otherwise consecutive timestamp delta
        m_extra = metrics.get("extra") if isinstance(metrics.get("extra"), dict) else {}
        explicit_lat = _safe_float(m_extra.get("latency_sec")) if isinstance(m_extra, dict) else None
        lat = explicit_lat if explicit_lat is not None else gap_sec

        if pt > 0:
            if prev_prompt is not None and prev_prompt >= 15_000 and pt <= prev_prompt * 0.70:
                prompt_drop_events += 1
            prev_prompt = pt

        turn_records.append(
            {
                "task_name": task_name,
                "step_id": _safe_int(step.get("step_id"), idx),
                "tier": tier,
                "prompt_tokens": pt,
                "completion_tokens": ct,
                "cached_tokens": cache_t,
                "bucket": prompt_token_bucket(pt),
                "latency_sec": lat,
            }
        )

    # Extract final_metrics & result.json cache/compaction totals
    fm_prompt = _safe_int(fm.get("total_prompt_tokens"), 0) if isinstance(fm, dict) else 0
    fm_comp = _safe_int(fm.get("total_completion_tokens"), 0) if isinstance(fm, dict) else 0
    fm_cache = _safe_int(fm.get("total_cached_tokens"), 0) if isinstance(fm, dict) else 0

    res_agent = (res_obj or {}).get("agent_result") if isinstance(res_obj, dict) else None
    if isinstance(res_agent, dict) and fm_cache == 0:
        fm_cache = _safe_int(res_agent.get("n_cache_tokens"), 0)

    step_prompt_sum = sum(r["prompt_tokens"] for r in turn_records)
    step_comp_sum = sum(r["completion_tokens"] for r in turn_records)
    step_cache_sum = sum(r["cached_tokens"] for r in turn_records)

    total_prompt = fm_prompt or step_prompt_sum
    total_comp = fm_comp or step_comp_sum
    total_cache = max(fm_cache, step_cache_sum)

    flash_total = step_tier_counts["v-flash"]
    raw_tier_counts = fm_extra.get("model_tier_counts")
    if isinstance(raw_tier_counts, dict):
        for k, v in raw_tier_counts.items():
            if _normalize_tier(str(k)) == "v-flash":
                flash_total = max(flash_total, _safe_int(v, 0))
    flash_compactions = max(0, flash_total - step_tier_counts["v-flash"])
    if "compaction_count" in fm_extra and not isinstance(fm_extra.get("compaction_count"), bool):
        compactions = _safe_int(fm_extra.get("compaction_count"), max(flash_compactions, prompt_drop_events))
    else:
        compactions = max(flash_compactions, prompt_drop_events)

    lats = [float(r["latency_sec"]) for r in turn_records if isinstance(r.get("latency_sec"), (int, float))]
    peak_prompt = max((r["prompt_tokens"] for r in turn_records), default=0)
    spikes = sum(1 for v in lats if v >= spike_sec)
    n_turns = len(turn_records)

    trial_summary = {
        "trial": trial_dir.name,
        "task_name": task_name,
        "n_turns": n_turns,
        "total_prompt_tokens": total_prompt,
        "total_completion_tokens": total_comp,
        "total_tokens": total_prompt + total_comp,
        "n_cache_tokens": total_cache,
        "cache_hit_rate_pct": round((total_cache / total_prompt) * 100.0, 2) if total_prompt > 0 else 0.0,
        "avg_tokens_per_turn": round((total_prompt + total_comp) / n_turns, 1) if n_turns else 0.0,
        "avg_prompt_per_turn": round(total_prompt / n_turns, 1) if n_turns else 0.0,
        "peak_prompt_tokens": peak_prompt,
        "compaction_count": compactions,
        "flash_compactions": flash_compactions,
        "prompt_drop_events": prompt_drop_events,
        "median_latency_sec": round(_percentile(lats, 50.0), 2) if lats else 0.0,
        "p90_latency_sec": round(_percentile(lats, 90.0), 2) if lats else 0.0,
        "spike_count": spikes,
        "tier_counts": step_tier_counts,
        "trajectory_error": traj_err,
    }
    return trial_summary, turn_records


def _build_profile_report(
    *,
    source_path: pathlib.Path,
    source_type: str,
    trial_summaries: list[dict[str, Any]],
    turn_records: list[dict[str, Any]],
    spike_sec: float,
) -> dict[str, Any]:
    overall_turns = _summarize_observations(turn_records, spike_sec=spike_sec)
    total_prompt = sum(t["total_prompt_tokens"] for t in trial_summaries)
    total_comp = sum(t["total_completion_tokens"] for t in trial_summaries)
    total_tokens = total_prompt + total_comp
    total_cache = sum(t["n_cache_tokens"] for t in trial_summaries)
    total_turns = sum(t["n_turns"] for t in trial_summaries)
    total_compactions = sum(t["compaction_count"] for t in trial_summaries)
    trials_with_compaction = sum(1 for t in trial_summaries if t["compaction_count"] > 0)
    peaks = [float(t["peak_prompt_tokens"]) for t in trial_summaries if t["peak_prompt_tokens"] > 0]
    turn_prompts = [float(r["prompt_tokens"]) for r in turn_records if r["prompt_tokens"] > 0]

    overall = {
        "n_trials": len(trial_summaries),
        "n_turns": total_turns,
        "total_prompt_tokens": total_prompt,
        "total_completion_tokens": total_comp,
        "total_tokens": total_tokens,
        "budget_pct_150m": round((total_tokens / TOKEN_BUDGET) * 100.0, 2),
        "n_cache_tokens": total_cache,
        "cache_hit_rate_pct": round((total_cache / total_prompt) * 100.0, 2) if total_prompt > 0 else 0.0,
        "avg_tokens_per_turn": round(total_tokens / total_turns, 1) if total_turns else 0.0,
        "avg_prompt_per_turn": round(total_prompt / total_turns, 1) if total_turns else 0.0,
        "median_prompt_per_turn": round(_percentile(turn_prompts, 50.0), 1) if turn_prompts else 0.0,
        "p90_prompt_per_turn": round(_percentile(turn_prompts, 90.0), 1) if turn_prompts else 0.0,
        "avg_peak_prompt_per_trial": round(sum(peaks) / len(peaks), 1) if peaks else 0.0,
        "p90_peak_prompt_per_trial": round(_percentile(peaks, 90.0), 1) if peaks else 0.0,
        "total_compactions": total_compactions,
        "trials_with_compaction": trials_with_compaction,
        "median_latency_sec": overall_turns["median_latency_sec"],
        "p90_latency_sec": overall_turns["p90_latency_sec"],
        "spike_count": overall_turns["spike_count"],
        "spike_rate_pct": overall_turns["spike_rate_pct"],
    }

    by_bucket: dict[str, dict[str, Any]] = {}
    for bname in BUCKET_ORDER:
        subset = [r for r in turn_records if r["bucket"] == bname]
        stats = _summarize_observations(subset, spike_sec=spike_sec)
        stats["turn_share_pct"] = round((stats["n_turns"] / len(turn_records)) * 100.0, 2) if turn_records else 0.0
        by_bucket[bname] = stats

    by_tier: dict[str, dict[str, Any]] = {}
    for tier in TIER_ORDER:
        tier_records = [r for r in turn_records if r["tier"] == tier]
        tier_overall = _summarize_observations(tier_records, spike_sec=spike_sec)
        tier_buckets: dict[str, dict[str, Any]] = {}
        for bname in BUCKET_ORDER:
            b_sub = [r for r in tier_records if r["bucket"] == bname]
            b_stats = _summarize_observations(b_sub, spike_sec=spike_sec)
            b_stats["turn_share_pct"] = (
                round((b_stats["n_turns"] / len(tier_records)) * 100.0, 2) if tier_records else 0.0
            )
            tier_buckets[bname] = b_stats
        by_tier[tier] = {
            "overall": tier_overall,
            "by_bucket": tier_buckets,
        }

    heaviest_trials = sorted(
        trial_summaries,
        key=lambda t: (-t["peak_prompt_tokens"], -t["total_tokens"], t["task_name"]),
    )[:10]

    return {
        "ok": True,
        "source_path": str(source_path),
        "source_name": source_path.name,
        "source_type": source_type,
        "spike_sec": spike_sec,
        "overall": overall,
        "by_bucket": by_bucket,
        "by_tier": by_tier,
        "heaviest_trials": heaviest_trials,
        "trials": trial_summaries,
    }


def profile_job_dir(
    job_dir: pathlib.Path,
    *,
    spike_sec: float = DEFAULT_SPIKE_SEC,
) -> dict[str, Any]:
    """Profile context token buckets vs latency/spikes across all trials in a Harbor job dir."""
    if not job_dir.is_dir():
        return {
            "ok": False,
            "error": f"Job dir not found: {job_dir}",
            "source_path": str(job_dir),
            "source_type": "job_dir",
            "trials": [],
        }

    trial_dirs = sorted(p for p in job_dir.iterdir() if p.is_dir() and not p.name.startswith("."))
    trial_summaries: list[dict[str, Any]] = []
    all_turns: list[dict[str, Any]] = []
    for td in trial_dirs:
        tsum, trecs = _profile_trial_dir(td, spike_sec=spike_sec)
        trial_summaries.append(tsum)
        all_turns.extend(trecs)

    return _build_profile_report(
        source_path=job_dir,
        source_type="job_dir",
        trial_summaries=trial_summaries,
        turn_records=all_turns,
        spike_sec=spike_sec,
    )


def profile_summary_json(
    summary_path: pathlib.Path,
    *,
    spike_sec: float = DEFAULT_SPIKE_SEC,
) -> dict[str, Any]:
    """Fallback trial-level context profiler for `probes/summarize_job.py` JSON outputs."""
    obj, err = _read_json_safe(summary_path)
    if obj is None:
        return {
            "ok": False,
            "error": f"Cannot read summary JSON ({err}): {summary_path}",
            "source_path": str(summary_path),
            "source_type": "summary_json",
            "trials": [],
        }

    trial_summaries: list[dict[str, Any]] = []
    turn_records: list[dict[str, Any]] = []
    for raw in obj.get("trials") or []:
        if not isinstance(raw, dict):
            continue
        task_name = str(raw.get("task_name") or raw.get("trial") or "unknown")
        n_steps = max(0, _safe_int(raw.get("n_steps"), 0))
        pt = max(0, _safe_int(raw.get("prompt_tokens"), 0))
        ct = max(0, _safe_int(raw.get("completion_tokens"), 0))
        cache_t = max(0, _safe_int(raw.get("cached_tokens"), _safe_int(raw.get("n_cache_tokens"), 0)))
        dur = _safe_float(raw.get("agent_duration_sec"))
        tier = _normalize_tier(raw.get("model_name"))

        avg_pt = int(round(pt / n_steps)) if n_steps > 0 else 0
        avg_ct = int(round(ct / n_steps)) if n_steps > 0 else 0
        avg_cache = int(round(cache_t / n_steps)) if n_steps > 0 else 0
        avg_lat = round(dur / n_steps, 3) if (dur is not None and n_steps > 0) else None

        if n_steps > 0:
            turn_records.append(
                {
                    "task_name": task_name,
                    "step_id": 0,
                    "tier": tier,
                    "prompt_tokens": avg_pt,
                    "completion_tokens": avg_ct,
                    "cached_tokens": avg_cache,
                    "bucket": prompt_token_bucket(avg_pt),
                    "latency_sec": avg_lat,
                }
            )
        trial_summaries.append(
            {
                "trial": str(raw.get("trial") or task_name),
                "task_name": task_name,
                "n_turns": n_steps,
                "total_prompt_tokens": pt,
                "total_completion_tokens": ct,
                "total_tokens": pt + ct,
                "n_cache_tokens": cache_t,
                "cache_hit_rate_pct": round((cache_t / pt) * 100.0, 2) if pt > 0 else 0.0,
                "avg_tokens_per_turn": round((pt + ct) / n_steps, 1) if n_steps else 0.0,
                "avg_prompt_per_turn": round(pt / n_steps, 1) if n_steps else 0.0,
                "peak_prompt_tokens": avg_pt,
                "compaction_count": 0,
                "flash_compactions": 0,
                "prompt_drop_events": 0,
                "median_latency_sec": avg_lat or 0.0,
                "p90_latency_sec": avg_lat or 0.0,
                "spike_count": 1 if (avg_lat is not None and avg_lat >= spike_sec) else 0,
                "tier_counts": {t: (n_steps if t == tier else 0) for t in TIER_ORDER},
                "trajectory_error": None,
            }
        )

    return _build_profile_report(
        source_path=summary_path,
        source_type="summary_json",
        trial_summaries=trial_summaries,
        turn_records=turn_records,
        spike_sec=spike_sec,
    )


def profile_target(
    target: pathlib.Path,
    *,
    spike_sec: float = DEFAULT_SPIKE_SEC,
) -> dict[str, Any]:
    """Auto-dispatch to `profile_job_dir` (directory) or `profile_summary_json` (JSON file)."""
    if target.is_dir():
        return profile_job_dir(target, spike_sec=spike_sec)
    if target.is_file():
        return profile_summary_json(target, spike_sec=spike_sec)
    return {
        "ok": False,
        "error": f"Target path not found: {target}",
        "source_path": str(target),
        "source_type": "missing",
        "trials": [],
    }


def render_context_profile_markdown(report: dict[str, Any]) -> str:
    """Render a concise Markdown Context Profile Report from `profile_target()`."""
    if not report.get("ok"):
        return f"# Context Profiler Error\n\n- {report.get('error', 'unknown error')}\n"

    ov = report["overall"]
    spike_lbl = int(report["spike_sec"])
    lines = [
        f"# Context & Latency Profile — `{report['source_name']}`",
        "",
        f"*(Nguồn: `{report['source_type']}` | Ngưỡng spike: `>= {spike_lbl}s`)*",
        "",
        "## 1. Tổng quan Context, Cache & Compaction",
        "",
        f"- **Trials / Agent turns:** `{ov['n_trials']}` trials / `{ov['n_turns']:,}` turns",
        f"- **Tổng token:** `{ov['total_tokens']:,}` (**{ov['budget_pct_150m']:.2f}%** quỹ 150M; prompt `{ov['total_prompt_tokens']:,}`, completion `{ov['total_completion_tokens']:,}`)",
        f"- **Cache (`n_cache_tokens`):** `{ov['n_cache_tokens']:,}` (**{ov['cache_hit_rate_pct']:.2f}%** prompt tokens)",
        f"- **Token / turn:** TB `{ov['avg_tokens_per_turn']:,.1f}` tok/turn | Prompt/turn: Avg `{ov['avg_prompt_per_turn']:,.1f}`, Median `{ov['median_prompt_per_turn']:,.1f}`, P90 `{ov['p90_prompt_per_turn']:,.1f}`",
        f"- **Peak prompt / trial:** Avg `{ov['avg_peak_prompt_per_trial']:,.1f}` | P90 `{ov['p90_peak_prompt_per_trial']:,.1f}`",
        f"- **Compaction:** `{ov['total_compactions']}` lần trên `{ov['trials_with_compaction']}/{ov['n_trials']}` trial",
        f"- **Latency & Spike `>= {spike_lbl}s`:** Median `{ov['median_latency_sec']:.2f}s` | P90 `{ov['p90_latency_sec']:.2f}s` | Spike: `{ov['spike_count']}` (**{ov['spike_rate_pct']:.2f}%**)",
        "",
        "## 2. Tương quan Prompt Token Bucket vs Latency & Spike (Toàn bộ model)",
        "",
        f"| Prompt Bucket | Turns | Share | Avg Prompt | Cache Hit % | Median (s) | P90 (s) | Spike >= {spike_lbl}s | Spike % |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for bname in BUCKET_ORDER:
        b = report["by_bucket"][bname]
        lines.append(
            f"| `{bname}` | {b['n_turns']} | {b['turn_share_pct']:.1f}% "
            f"| {b['avg_prompt_tokens']:,.0f} | {b['cache_hit_rate_pct']:.1f}% "
            f"| {b['median_latency_sec']:.2f} | {b['p90_latency_sec']:.2f} "
            f"| {b['spike_count']} | {b['spike_rate_pct']:.1f}% |"
        )

    lines += [
        "",
        "## 3. Phân rã theo từng Model Tier (`v-flash` / `v-swift` / `v-pro`)",
        "",
        f"| Tier | Turns | Avg Tok/Turn | Cache (`n_cache_tokens`) | Cache Hit % | Median (s) | P90 (s) | Spike >= {spike_lbl}s | Spike % |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for tier in TIER_ORDER:
        t_ov = report["by_tier"][tier]["overall"]
        lines.append(
            f"| `{tier}` | {t_ov['n_turns']} | {t_ov['avg_tokens_per_turn']:,.1f} "
            f"| {t_ov['n_cache_tokens']:,} | {t_ov['cache_hit_rate_pct']:.1f}% "
            f"| {t_ov['median_latency_sec']:.2f} | {t_ov['p90_latency_sec']:.2f} "
            f"| {t_ov['spike_count']} | {t_ov['spike_rate_pct']:.1f}% |"
        )

    for tier in TIER_ORDER:
        tier_data = report["by_tier"][tier]
        if tier_data["overall"]["n_turns"] == 0:
            continue
        lines += [
            "",
            f"### Bucket chi tiết — `{tier}`",
            "",
            f"| Prompt Bucket | Turns | Share | Avg Tok/Turn | Cache Hit % | Median (s) | P90 (s) | Spike >= {spike_lbl}s | Spike % |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
        for bname in BUCKET_ORDER:
            b = tier_data["by_bucket"][bname]
            lines.append(
                f"| `{bname}` | {b['n_turns']} | {b['turn_share_pct']:.1f}% "
                f"| {b['avg_tokens_per_turn']:,.0f} | {b['cache_hit_rate_pct']:.1f}% "
                f"| {b['median_latency_sec']:.2f} | {b['p90_latency_sec']:.2f} "
                f"| {b['spike_count']} | {b['spike_rate_pct']:.1f}% |"
            )

    heaviest = report.get("heaviest_trials") or []
    if heaviest:
        lines += [
            "",
            "## 4. Top Trial phình Context nặng nhất",
            "",
            "| Task | Turns | Peak Prompt | Avg Prompt/Turn | Cache Hit % | Compactions | P90 Lat (s) | Spikes |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
        for t in heaviest:
            lines.append(
                f"| `{t['task_name']}` | {t['n_turns']} | {t['peak_prompt_tokens']:,} "
                f"| {t['avg_prompt_per_turn']:,.0f} | {t['cache_hit_rate_pct']:.1f}% "
                f"| {t['compaction_count']} | {t['p90_latency_sec']:.2f} | {t['spike_count']} |"
            )

    return "\n".join(lines) + "\n"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(
        description="Offline Context Token Bucket vs Latency/Spike Profiler (stdlib-only)."
    )
    ap.add_argument(
        "target",
        type=pathlib.Path,
        help="Path to Harbor job dir (e.g., data/kit/jobs/b0002) or summary JSON",
    )
    ap.add_argument(
        "--out",
        type=pathlib.Path,
        default=None,
        help="Output prefix (writes <out>.json and <out>.md)",
    )
    ap.add_argument(
        "--spike-sec",
        type=float,
        default=DEFAULT_SPIKE_SEC,
        help="Latency spike threshold in seconds (default: 45)",
    )
    args = ap.parse_args()

    report = profile_target(args.target, spike_sec=args.spike_sec)
    md = render_context_profile_markdown(report)
    if args.out is not None:
        out_prefix = args.out
        if out_prefix.suffix in (".json", ".md"):
            out_prefix = out_prefix.with_suffix("")
        out_prefix.parent.mkdir(parents=True, exist_ok=True)
        out_prefix.with_suffix(".json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        out_prefix.with_suffix(".md").write_text(md, encoding="utf-8")
    print(md)
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

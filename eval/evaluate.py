"""Member 5 — Offline Evaluation & Error Analysis CLI for val.json traces (3-tier 2026)."""

from __future__ import annotations

import argparse
import collections
import json
import statistics
import sys
from pathlib import Path

from src.schemas import QuestionSample, SampleTrace


def evaluate(val_path: Path, trace_path: Path, max_errors: int = 50) -> dict:
    val_items = {
        row["qid"]: QuestionSample(**row)
        for row in json.loads(val_path.read_text(encoding="utf-8"))
    }
    traces: list[SampleTrace] = []
    with trace_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                traces.append(SampleTrace.model_validate_json(line))

    if not traces:
        return {"total": 0, "accuracy": 0.0}

    correct = 0
    total = 0
    by_task: dict[str, list[int]] = collections.defaultdict(list)
    call_counts: collections.Counter[str] = collections.Counter()
    escalations = 0
    fallbacks = 0
    latencies: list[float] = []
    errors: list[dict] = []

    for tr in traces:
        sample = val_items.get(tr.qid)
        if sample is None or sample.answer is None:
            continue
        total += 1
        is_ok = int(tr.final_answer.upper() == sample.answer.upper())
        correct += is_ok
        by_task[tr.task_type].append(is_ok)
        for tier in tr.model_calls:
            call_counts[tier] += 1
        if tr.escalated:
            escalations += 1
        if tr.fallback_used:
            fallbacks += 1
        latencies.append(tr.elapsed_sec)
        if not is_ok:
            errors.append(
                {
                    "qid": tr.qid,
                    "task": tr.task_type,
                    "pred": tr.final_answer,
                    "gold": sample.answer,
                    "models": tr.model_calls,
                    "margin": tr.logprob_margin,
                    "error": tr.error,
                }
            )

    total_calls = sum(call_counts.values())
    s_lat = sorted(latencies) if latencies else [0.0]
    summary = {
        "total": total,
        "correct": correct,
        "accuracy": round(correct / max(total, 1), 4),
        "by_task": {
            k: {
                "n": len(v),
                "correct": sum(v),
                "acc": round(sum(v) / len(v), 4),
            }
            for k, v in sorted(by_task.items())
        },
        "flash_calls": call_counts.get("flash", 0),
        "swift_calls": call_counts.get("swift", 0),
        "pro_calls": call_counts.get("pro", 0),
        "avg_calls_per_item": round(total_calls / max(total, 1), 3),
        "escalations": escalations,
        "fallbacks": fallbacks,
        "avg_latency_sec": round(statistics.mean(s_lat), 4),
        "p95_latency_sec": round(s_lat[min(int(0.95 * len(s_lat)), len(s_lat) - 1)], 4),
        "max_latency_sec": round(max(s_lat), 4),
        "errors": errors[:max_errors],
    }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate VNPT Track 2 trace on val.json")
    parser.add_argument("--val", type=Path, default=Path("data/val.json"))
    parser.add_argument("--trace", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=None, help="Optional JSON report path")
    parser.add_argument("--max-errors", type=int, default=50)
    args = parser.parse_args()

    summary = evaluate(args.val, args.trace, max_errors=args.max_errors)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

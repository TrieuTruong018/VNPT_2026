"""Compare two Harbor job runs side-by-side (e.g., terminus-2 vs VNPTAgent).

Owner: Trần Cẩm Tú (@trancamtu3518) — branch: feat/eval-ops

Usage:
    python -m eval.compare_runs probes/results/terminus2_baseline.json probes/results/vnpt_v1.json
"""

from __future__ import annotations

import argparse
import json
import pathlib
from typing import Any


def compare_summaries(base: dict[str, Any], cand: dict[str, Any]) -> str:
    """Render a side-by-side Markdown comparison table of two job summaries."""
    base_name = pathlib.Path(base.get("job_dir", "baseline")).name
    cand_name = pathlib.Path(cand.get("job_dir", "candidate")).name

    base_map = {t["task_name"]: t for t in base.get("trials", [])}
    cand_map = {t["task_name"]: t for t in cand.get("trials", [])}
    all_tasks = sorted(set(base_map) | set(cand_map))

    lines = [
        f"# So sánh Harbor Runs: `{base_name}` vs `{cand_name}`",
        "",
        "| Metric | Baseline | Candidate | Delta |",
        "| :--- | :---: | :---: | :---: |",
        f"| Pass rate | {base.get('passed', 0)}/{base.get('n_trials', 0)} | {cand.get('passed', 0)}/{cand.get('n_trials', 0)} | {cand.get('passed', 0) - base.get('passed', 0):+d} |",
        f"| Mean reward | {base.get('mean_reward', 0.0):.4f} | {cand.get('mean_reward', 0.0):.4f} | {cand.get('mean_reward', 0.0) - base.get('mean_reward', 0.0):+.4f} |",
        f"| Total tokens | {base.get('total_tokens', 0):,} | {cand.get('total_tokens', 0):,} | {cand.get('total_tokens', 0) - base.get('total_tokens', 0):+,} |",
        f"| Avg agent (s) | {base.get('avg_agent_duration_sec', 0.0):.1f} | {cand.get('avg_agent_duration_sec', 0.0):.1f} | {cand.get('avg_agent_duration_sec', 0.0) - base.get('avg_agent_duration_sec', 0.0):+.1f} |",
        "",
        "## Chi tiết từng task",
        "",
        "| Task | Base Reward | Cand Reward | Base Tok | Cand Tok | Base (s) | Cand (s) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for task in all_tasks:
        bt = base_map.get(task, {})
        ct = cand_map.get(task, {})
        br = f"{bt['reward']:.2f}" if isinstance(bt.get("reward"), (int, float)) else "-"
        cr = f"{ct['reward']:.2f}" if isinstance(ct.get("reward"), (int, float)) else "-"
        bd = f"{bt['agent_duration_sec']:.1f}" if isinstance(bt.get("agent_duration_sec"), (int, float)) else "-"
        cd = f"{ct['agent_duration_sec']:.1f}" if isinstance(ct.get("agent_duration_sec"), (int, float)) else "-"
        lines.append(
            f"| `{task}` | {br} | {cr} | {bt.get('total_tokens', 0):,} | {ct.get('total_tokens', 0):,} | {bd} | {cd} |"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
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

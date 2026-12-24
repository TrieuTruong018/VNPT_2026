"""Reusable Harbor / track2 job summarizer for VNPT AI Track 2.

Usage:
    python probes/summarize_job.py data/kit/jobs/baseline_terminus2 --out probes/results/terminus2_baseline
"""

from __future__ import annotations

import argparse
import json
import pathlib
from typing import Any


def read_json(path: pathlib.Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def extract_duration(res: dict[str, Any], key: str) -> float | None:
    # Harbor 0.27 stores started_at / finished_at ISO strings on top-level and sub-sections
    from datetime import datetime

    section = res if key == "total" else (res.get(key) or {})
    if not isinstance(section, dict):
        return None
    st = section.get("started_at")
    fi = section.get("finished_at")
    if st and fi:
        try:
            t0 = datetime.fromisoformat(str(st).replace("Z", "+00:00"))
            t1 = datetime.fromisoformat(str(fi).replace("Z", "+00:00"))
            return round((t1 - t0).total_seconds(), 2)
        except Exception:
            pass
    for field in ("duration_sec", "elapsed_sec"):
        if isinstance(section.get(field), (int, float)):
            return round(float(section[field]), 2)
    return None


def extract_reward(res: dict[str, Any]) -> float | None:
    vr = res.get("verifier_result") or {}
    rewards = vr.get("rewards") if isinstance(vr, dict) else None
    if isinstance(rewards, dict):
        for k in ("reward", "score"):
            if isinstance(rewards.get(k), (int, float)):
                return float(rewards[k])
        vals = [float(v) for v in rewards.values() if isinstance(v, (int, float))]
        if vals:
            return vals[0]
    return None


def extract_trajectory_metrics(trial_dir: pathlib.Path) -> dict[str, Any]:
    traj_path = trial_dir / "agent" / "trajectory.json"
    traj = read_json(traj_path)
    if not traj:
        return {"has_trajectory": False, "n_steps": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "model_name": None}

    agent_info = traj.get("agent") or {}
    model_name = agent_info.get("model_name")
    steps = traj.get("steps") or []
    fm = traj.get("final_metrics") or {}
    p_tok = int(fm.get("total_prompt_tokens") or 0)
    c_tok = int(fm.get("total_completion_tokens") or 0)
    if p_tok == 0 and c_tok == 0:
        for s in steps:
            m = s.get("metrics") or {}
            p_tok += int(m.get("prompt_tokens") or 0)
            c_tok += int(m.get("completion_tokens") or 0)
    return {
        "has_trajectory": True,
        "n_steps": len(steps),
        "prompt_tokens": p_tok,
        "completion_tokens": c_tok,
        "total_tokens": p_tok + c_tok,
        "model_name": model_name,
    }


def extract_verifier_summary(trial_dir: pathlib.Path) -> list[str]:
    vdir = trial_dir / "verifier"
    if not vdir.is_dir():
        return []
    lines: list[str] = []
    # Prefer structured report.json / result.json if BTC grader emits one
    for fname in ("report.json", "ctrf.json", "grade.json", "test-stdout.txt"):
        p = vdir / fname
        if not p.is_file():
            continue
        txt = p.read_text(encoding="utf-8", errors="replace").strip()
        if fname.endswith(".json"):
            try:
                obj = json.loads(txt)
                if isinstance(obj, dict) and "checks" in obj:
                    for chk in obj["checks"]:
                        if isinstance(chk, dict):
                            score = chk.get("score")
                            name = chk.get("name") or chk.get("id")
                            note = chk.get("note") or ""
                            if score not in (1, 1.0, True):
                                lines.append(f"FAIL `{name}` ({score}): {note}"[:160])
                    if not lines:
                        lines.append(f"ALL CHECKS OK ({len(obj['checks'])} checks)")
                    return lines[:12]
            except Exception:
                pass
        else:
            raw_lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
            interesting = [
                ln for ln in raw_lines
                if any(tok in ln.upper() for tok in ("FAIL", "ERROR", "SAI", "THIẾU", "WRONG", "PASS", "SCORE", "REWARD"))
            ]
            pick = interesting if interesting else raw_lines
            return [ln[:180] for ln in pick[-10:]]
    return lines


def summarize_job(job_dir: pathlib.Path) -> dict[str, Any]:
    trials: list[dict[str, Any]] = []
    for tdir in sorted(p for p in job_dir.iterdir() if p.is_dir()):
        res = read_json(tdir / "result.json")
        if not res:
            trials.append({"trial": tdir.name, "task_name": tdir.name.rpartition("__")[0], "error": "missing result.json"})
            continue
        exc = res.get("exception_info") or {}
        t_metrics = extract_trajectory_metrics(tdir)
        reward = extract_reward(res)
        agent_dur = extract_duration(res, "agent_execution")
        total_dur = extract_duration(res, "total")
        v_lines = extract_verifier_summary(tdir)
        trials.append(
            {
                "trial": tdir.name,
                "task_name": str(res.get("task_name") or tdir.name).split("/")[-1],
                "reward": reward,
                "agent_duration_sec": agent_dur,
                "total_duration_sec": total_dur,
                "exception_type": exc.get("exception_type") if isinstance(exc, dict) else None,
                "exception_message": (str(exc.get("exception_message") or "")[:240] if isinstance(exc, dict) else None),
                **t_metrics,
                "verifier_summary": v_lines,
            }
        )

    rewards = [t["reward"] for t in trials if isinstance(t.get("reward"), (int, float))]
    passed = sum(1 for r in rewards if r >= 0.999)
    durs = [t["agent_duration_sec"] for t in trials if isinstance(t.get("agent_duration_sec"), (int, float))]
    tot_tok = sum(int(t.get("total_tokens") or 0) for t in trials)
    return {
        "job_dir": str(job_dir),
        "n_trials": len(trials),
        "passed": passed,
        "mean_reward": round(sum(rewards) / len(rewards), 4) if rewards else 0.0,
        "total_tokens": tot_tok,
        "avg_agent_duration_sec": round(sum(durs) / len(durs), 2) if durs else 0.0,
        "max_agent_duration_sec": round(max(durs), 2) if durs else 0.0,
        "trials": trials,
    }


def render_md(summary: dict[str, Any]) -> str:
    lines = [
        f"# Harbor Job Summary — `{pathlib.Path(summary['job_dir']).name}`",
        "",
        f"- **Tasks passed (reward >= 1.0):** `{summary['passed']}/{summary['n_trials']}`",
        f"- **Mean reward:** `{summary['mean_reward']:.4f}`",
        f"- **Total tokens (from trajectories):** `{summary['total_tokens']:,}`",
        f"- **Avg / Max agent duration:** `{summary['avg_agent_duration_sec']:.1f}s` / `{summary['max_agent_duration_sec']:.1f}s`",
        "",
        "| Task | Reward | Agent (s) | Steps | Prompt Tok | Comp Tok | Total Tok | Exception |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for t in summary["trials"]:
        r = f"{t['reward']:.2f}" if isinstance(t.get("reward"), (int, float)) else "-"
        ad = f"{t['agent_duration_sec']:.1f}" if isinstance(t.get("agent_duration_sec"), (int, float)) else "-"
        exc = f"`{t['exception_type']}`" if t.get("exception_type") else "-"
        lines.append(
            f"| `{t['task_name']}` | **{r}** | {ad} | {t.get('n_steps', 0)} | "
            f"{t.get('prompt_tokens', 0):,} | {t.get('completion_tokens', 0):,} | "
            f"{t.get('total_tokens', 0):,} | {exc} |"
        )
    lines += ["", "## Per-Task Verifier & Exception Details", ""]
    for t in summary["trials"]:
        lines.append(f"### `{t['task_name']}` (reward=`{t.get('reward')}`)")
        if t.get("exception_type"):
            lines.append(f"- **Exception:** `{t['exception_type']}` — {t.get('exception_message', '')}")
        if not t.get("has_trajectory"):
            lines.append("- **Trajectory:** missing `agent/trajectory.json`")
        if t.get("verifier_summary"):
            for ln in t["verifier_summary"]:
                lines.append(f"- {ln}")
        else:
            lines.append("- (no verifier summary lines found)")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("job_dir", type=pathlib.Path)
    ap.add_argument("--out", type=pathlib.Path, required=True, help="Output prefix (writes .json and .md)")
    args = ap.parse_args()

    summary = summarize_job(args.job_dir)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    md = render_md(summary)
    args.out.with_suffix(".md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

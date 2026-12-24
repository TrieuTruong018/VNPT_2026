"""Starter unit tests for eval/compare_runs.py and scripts/pre_pack_audit.py (Cẩm Tú)."""

from __future__ import annotations

import json
import pathlib

from eval.compare_runs import compare_summaries
from scripts.pre_pack_audit import audit_job_dir


def test_compare_summaries_table():
    base = {
        "job_dir": "jobs/terminus2",
        "n_trials": 2,
        "passed": 1,
        "mean_reward": 0.5,
        "total_tokens": 200000,
        "avg_agent_duration_sec": 120.0,
        "trials": [
            {"task_name": "d1", "reward": 0.0, "total_tokens": 150000, "agent_duration_sec": 180.0},
            {"task_name": "d2", "reward": 1.0, "total_tokens": 50000, "agent_duration_sec": 60.0},
        ],
    }
    cand = {
        "job_dir": "jobs/vnpt_v1",
        "n_trials": 2,
        "passed": 2,
        "mean_reward": 1.0,
        "total_tokens": 80000,
        "avg_agent_duration_sec": 70.0,
        "trials": [
            {"task_name": "d1", "reward": 1.0, "total_tokens": 50000, "agent_duration_sec": 90.0},
            {"task_name": "d2", "reward": 1.0, "total_tokens": 30000, "agent_duration_sec": 50.0},
        ],
    }
    md = compare_summaries(base, cand)
    assert "terminus2" in md and "vnpt_v1" in md
    assert "+1" in md
    assert "-120,000" in md


def test_pre_pack_audit_detects_clean_and_leaked_jobs(tmp_path: pathlib.Path):
    job = tmp_path / "b0001"
    trial = job / "d1__abc" / "agent"
    trial.mkdir(parents=True)
    (job / "d1__abc" / "result.json").write_text('{"task_name":"d1"}', encoding="utf-8")
    (trial / "trajectory.json").write_text(json.dumps({"steps": []}), encoding="utf-8")

    ok = audit_job_dir(job)
    assert ok["ok"] is True
    assert ok["warnings"] == []

    # Inject synthetic API key pattern
    (trial / "leak.log").write_text("token=sk-ABCDEFGHIJKLMNOPQRSTUVWXYZ1234", encoding="utf-8")
    bad = audit_job_dir(job)
    assert bad["ok"] is False
    assert any("POTENTIAL_API_KEY_LEAK" in e for e in bad["errors"])

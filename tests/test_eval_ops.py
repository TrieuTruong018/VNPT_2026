"""Unit tests for eval/compare_runs.py and scripts/pre_pack_audit.py (Cẩm Tú)."""

from __future__ import annotations

import json
import pathlib
import sys
import types
from types import SimpleNamespace

import pytest

from eval.compare_runs import (
    categorize_error,
    classify_task_delta,
    compare_summaries,
    extract_domain,
    is_gui_trial,
)
from scripts.pre_pack_audit import audit_job_dir


def _make_trial(
    job: pathlib.Path,
    trial_dir_name: str,
    *,
    task_name: str,
    job_id: str | None = None,
    nested_job_id: bool = False,
    trajectory_obj: dict | str | None = None,
) -> pathlib.Path:
    td = job / trial_dir_name
    agent_dir = td / "agent"
    agent_dir.mkdir(parents=True, exist_ok=True)
    result_payload: dict = {"task_name": task_name}
    if job_id is not None:
        if nested_job_id:
            result_payload["config"] = {"job_id": job_id}
        else:
            result_payload["job_id"] = job_id
    (td / "result.json").write_text(json.dumps(result_payload), encoding="utf-8")

    if trajectory_obj is None:
        trajectory_obj = {"schema_version": "ATIF-v1.8", "steps": []}
    if isinstance(trajectory_obj, str):
        (agent_dir / "trajectory.json").write_text(trajectory_obj, encoding="utf-8")
    else:
        (agent_dir / "trajectory.json").write_text(
            json.dumps(trajectory_obj), encoding="utf-8"
        )
    return td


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
    assert "+60.0%" in md
    assert "-41.7%" in md
    assert "REG+" in md


def test_compare_summaries_domain_breakdown_and_regressions():
    base = {
        "job_dir": "jobs/terminus2_6dom",
        "n_trials": 6,
        "passed": 3,
        "mean_reward": 0.5,
        "total_tokens": 600000,
        "avg_agent_duration_sec": 100.0,
        "trials": [
            {
                "task_name": "d1.tra-cuu-doanh-so.s0001",
                "reward": None,
                "total_tokens": 200000,
                "agent_duration_sec": 200.0,
                "exception_type": "RuntimeError",
            },
            {"task_name": "d2.tra-nhieu-ma.s0004", "reward": 1.0, "total_tokens": 80000, "agent_duration_sec": 80.0},
            {"task_name": "d3.chuyen-du-lieu-cu.s0004", "reward": 1.0, "total_tokens": 120000, "agent_duration_sec": 120.0},
            {"task_name": "d4.tong-tien-hoa-don.s0008", "reward": 0.0, "total_tokens": 50000, "agent_duration_sec": 50.0},
            {"task_name": "d5.xep-lich-phong-van.s0001", "reward": 1.0, "total_tokens": 100000, "agent_duration_sec": 100.0},
            {"task_name": "d6.huy-doi-don.s0002", "reward": 0.0, "total_tokens": 50000, "agent_duration_sec": 50.0},
        ],
    }
    cand = {
        "job_dir": "jobs/vnpt_agent_6dom",
        "n_trials": 6,
        "passed": 4,
        "mean_reward": 0.6667,
        "total_tokens": 300000,
        "avg_agent_duration_sec": 75.0,
        "trials": [
            {"task_name": "d1.tra-cuu-doanh-so.s0001", "reward": 1.0, "total_tokens": 60000, "agent_duration_sec": 80.0},
            {"task_name": "d2.tra-nhieu-ma.s0004", "reward": 1.0, "total_tokens": 50000, "agent_duration_sec": 60.0},
            {"task_name": "d3.chuyen-du-lieu-cu.s0004", "reward": 0.0, "total_tokens": 70000, "agent_duration_sec": 90.0},
            {"task_name": "d4.tong-tien-hoa-don.s0008", "reward": 1.0, "total_tokens": 40000, "agent_duration_sec": 70.0},
            {"task_name": "d5.xep-lich-phong-van.s0001", "reward": 1.0, "total_tokens": 50000, "agent_duration_sec": 80.0},
            {"task_name": "d6.huy-doi-don.s0002", "reward": 0.0, "total_tokens": 30000, "agent_duration_sec": 70.0},
        ],
    }

    assert extract_domain("d1.tra-cuu-doanh-so.s0001") == "d1"
    assert extract_domain("d6.huy-doi-don.s0002") == "d6"
    assert extract_domain("misc_task") == "other"
    assert classify_task_delta({"reward": None}, {"reward": 1.0}) == "REG+"
    assert classify_task_delta({"reward": 1.0}, {"reward": 0.0}) == "REG-"
    assert classify_task_delta({"reward": 1.0}, {"reward": 1.0}) == "SAME"

    md = compare_summaries(base, cand)
    assert md.count("`d1`") >= 1
    for dom in ("`d1`", "`d2`", "`d3`", "`d4`", "`d5`", "`d6`"):
        assert dom in md
    assert "+1 (+16.7pp)" in md
    assert "0.40%" in md and "0.20%" in md
    assert "-300,000 (tiết kiệm +50.0%" in md
    assert "-25.0 (-25.0%)" in md
    assert "P95 agent (s)" in md
    assert "**REG+ (Cải thiện): 2**" in md
    assert "**REG- (Tụt điểm): 1**" in md
    assert "`RuntimeError`" in md


def test_compare_summaries_gui_split_and_error_categories():
    base = {
        "job_dir": "jobs/b0001",
        "n_trials": 5,
        "passed": 1,
        "mean_reward": 0.2,
        "total_tokens": 1_500_000,
        "avg_agent_duration_sec": 240.0,
        "trials": [
            {
                "task_name": "d1.duyet-phieu-chi-gui.s0001",
                "reward": 0.0,
                "total_tokens": 300_000,
                "agent_duration_sec": 600.0,
                "exception_type": "AgentTimeoutError",
                "exception_message": "Agent timed out after 600s",
                "is_gui": True,
            },
            {
                "task_name": "d2.x11-so-quy.s0002",
                "reward": 0.0,
                "total_tokens": 300_000,
                "agent_duration_sec": 180.0,
                "verifier_summary": ["FAIL gui_diff: screen unchanged after click loop"],
                "protocol": "x11",
            },
            {
                "task_name": "d3.format-csv.s0003",
                "reward": 0.0,
                "total_tokens": 300_000,
                "agent_duration_sec": 90.0,
                "verifier_summary": ["FAIL output_json: sai định dạng JSON column header"],
            },
            {
                "task_name": "d5.mail-workflow.s0004",
                "reward": 0.0,
                "total_tokens": 300_000,
                "agent_duration_sec": 150.0,
                "exception_type": "RateLimitError",
                "exception_message": "HTTP 429 rate limit exceeded on v-pro",
            },
            {
                "task_name": "d6.policy-check.s0005",
                "reward": 1.0,
                "total_tokens": 300_000,
                "agent_duration_sec": 180.0,
            },
        ],
    }
    cand = {
        "job_dir": "jobs/b0002",
        "n_trials": 5,
        "passed": 3,
        "mean_reward": 0.6,
        "total_tokens": 750_000,
        "avg_agent_duration_sec": 120.0,
        "trials": [
            {
                "task_name": "d1.duyet-phieu-chi-gui.s0001",
                "reward": 1.0,
                "total_tokens": 150_000,
                "agent_duration_sec": 110.0,
                "is_gui": True,
            },
            {
                "task_name": "d2.x11-so-quy.s0002",
                "reward": 0.0,
                "total_tokens": 150_000,
                "agent_duration_sec": 140.0,
                "verifier_summary": ["FAIL gui_diff: gui unchanged"],
                "protocol": "x11",
            },
            {
                "task_name": "d3.format-csv.s0003",
                "reward": 1.0,
                "total_tokens": 150_000,
                "agent_duration_sec": 70.0,
            },
            {
                "task_name": "d5.mail-workflow.s0004",
                "reward": 0.0,
                "total_tokens": 150_000,
                "agent_duration_sec": 160.0,
                "exception_type": "ServiceUnavailableError",
                "exception_message": "HTTP 503 upstream error",
            },
            {
                "task_name": "d6.policy-check.s0005",
                "reward": 1.0,
                "total_tokens": 150_000,
                "agent_duration_sec": 120.0,
            },
        ],
    }

    assert is_gui_trial(base["trials"][0]) is True
    assert is_gui_trial(base["trials"][1]) is True
    assert is_gui_trial(base["trials"][2]) is False
    assert categorize_error(base["trials"][0]) == "timeout_600s"
    assert categorize_error(base["trials"][1]) == "gui_loop_or_unchanged"
    assert categorize_error(base["trials"][2]) == "format_error"
    assert categorize_error(base["trials"][3]) == "api_error"
    assert categorize_error(base["trials"][4]) == "none"

    md = compare_summaries(base, cand)
    assert "## Phân nhóm GUI vs Non-GUI" in md
    assert "| `GUI` | 0/2 | 1/2 | +1 |" in md
    assert "| `Non-GUI` | 1/3 | 2/3 | +1 |" in md
    assert "## Phân loại nhóm lỗi chính" in md
    assert "`timeout_600s`" in md
    assert "`gui_loop_or_unchanged`" in md
    assert "`format_error`" in md
    assert "`api_error`" in md
    assert "1.00%" in md and "0.50%" in md


def test_pre_pack_audit_detects_clean_and_leaked_jobs(tmp_path: pathlib.Path):
    job = tmp_path / "b0001"
    trial = job / "d1__abc" / "agent"
    trial.mkdir(parents=True)
    (job / "d1__abc" / "result.json").write_text(
        '{"task_name":"d1","job_id":"job-clean"}', encoding="utf-8"
    )
    (trial / "trajectory.json").write_text(json.dumps({"steps": []}), encoding="utf-8")

    ok = audit_job_dir(job)
    assert ok["ok"] is True
    assert ok["warnings"] == []
    assert ok["estimated_zip_bytes"] > 0

    # Safe placeholder should NOT trigger false positive
    (trial / "safe.log").write_text("Authorization: Bearer <token>\nVNPTAI_API_KEY=<key-cua-doi>\n", encoding="utf-8")
    still_ok = audit_job_dir(job)
    assert still_ok["ok"] is True

    # Inject synthetic API key pattern
    (trial / "leak.log").write_text("token=sk-ABCDEFGHIJKLMNOPQRSTUVWXYZ1234", encoding="utf-8")
    bad = audit_job_dir(job)
    assert bad["ok"] is False
    assert any("POTENTIAL_API_KEY_LEAK" in e for e in bad["errors"])


def test_pre_pack_audit_detects_bearer_and_env_key_leaks(tmp_path: pathlib.Path):
    job_bearer = tmp_path / "b_bearer"
    td1 = _make_trial(job_bearer, "d1__a", task_name="d1", job_id="j1")
    (td1 / "agent" / "http.log").write_text(
        "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9_fake_secret_payload",
        encoding="utf-8",
    )
    res1 = audit_job_dir(job_bearer)
    assert res1["ok"] is False
    assert any("POTENTIAL_API_KEY_LEAK" in e for e in res1["errors"])

    job_env = tmp_path / "b_env"
    td2 = _make_trial(job_env, "d2__b", task_name="d2", job_id="j2")
    (td2 / "agent" / "env.log").write_text(
        "VNPTAI_API_KEY=vnpt_live_real_secret_token_9876543210",
        encoding="utf-8",
    )
    res2 = audit_job_dir(job_env)
    assert res2["ok"] is False
    assert any("POTENTIAL_API_KEY_LEAK" in e for e in res2["errors"])


def test_pre_pack_audit_detects_duplicate_trial(tmp_path: pathlib.Path):
    job = tmp_path / "b_dup"
    _make_trial(job, "d1.tra-cuu.s0001__runA", task_name="d1.tra-cuu.s0001", job_id="job-1")
    _make_trial(job, "d1.tra-cuu.s0001__runB", task_name="d1.tra-cuu.s0001", job_id="job-1")

    res = audit_job_dir(job)
    assert res["ok"] is False
    assert "d1.tra-cuu.s0001" in res["duplicate_tasks"]
    assert any("DUPLICATE_TASK_TRIAL" in e for e in res["errors"])


def test_pre_pack_audit_detects_inconsistent_job_id(tmp_path: pathlib.Path):
    job = tmp_path / "b_jobid"
    _make_trial(job, "d1__a", task_name="d1", job_id="job-alpha")
    _make_trial(job, "d2__b", task_name="d2", job_id="job-beta", nested_job_id=True)

    res = audit_job_dir(job)
    assert res["ok"] is False
    assert res["job_ids"] == ["job-alpha", "job-beta"]
    assert any("INCONSISTENT_JOB_ID" in e for e in res["errors"])

    # Fixing job_id to match across flat & nested config passes cleanly
    _make_trial(job, "d2__b", task_name="d2", job_id="job-alpha", nested_job_id=True)
    ok_res = audit_job_dir(job)
    assert ok_res["ok"] is True
    assert ok_res["job_ids"] == ["job-alpha"]


def test_pre_pack_audit_detects_corrupt_json_and_raw_base64(tmp_path: pathlib.Path):
    job = tmp_path / "b_traj"
    _make_trial(job, "d1__corrupt", task_name="d1", trajectory_obj="{not-valid-json")

    long_b64 = "data:image/png;base64," + ("A" * 200)
    _make_trial(
        job,
        "d2__b64",
        task_name="d2",
        trajectory_obj={
            "schema_version": "ATIF-v1.8",
            "steps": [{"step_id": 1, "observation": long_b64}],
        },
    )

    res = audit_job_dir(job)
    assert res["ok"] is False
    assert any("CORRUPT_TRAJECTORY_JSON" in e and "d1__corrupt" in e for e in res["errors"])
    assert any("RAW_BASE64_IMAGE_IN_TRAJECTORY" in w and "d2__b64" in w for w in res["warnings"])


def test_pre_pack_audit_blocks_over_200mb(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    job = tmp_path / "b_big"
    td = _make_trial(job, "d1__big", task_name="d1", job_id="job-big")
    big_blob = td / "huge.bin"
    big_blob.write_bytes(b"placeholder")

    real_stat = pathlib.Path.stat

    def fake_stat(self: pathlib.Path, *args, **kwargs):
        st = real_stat(self, *args, **kwargs)
        if self == big_blob:
            return SimpleNamespace(st_size=205 * 10**6, st_mode=st.st_mode)
        return st

    monkeypatch.setattr(pathlib.Path, "stat", fake_stat)
    res = audit_job_dir(job)
    assert res["ok"] is False
    assert res["total_bytes"] >= 205 * 10**6
    assert any("TOO_LARGE" in e for e in res["errors"])


def test_pre_pack_audit_integrates_harbor_trajectory_validator(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    job = tmp_path / "b_harbor"
    _make_trial(job, "d1__ok", task_name="d1", job_id="job-h")

    class FakeTrajectoryValidator:
        should_pass = True

        def __init__(self) -> None:
            self._errors: list[str] = []

        def validate(self, path: str) -> bool:
            assert path.endswith("trajectory.json")
            if self.should_pass:
                return True
            self._errors = ["steps[0]: missing required field 'source'"]
            return False

        def get_errors(self) -> list[str]:
            return list(self._errors)

    harbor_mod = types.ModuleType("harbor")
    utils_mod = types.ModuleType("harbor.utils")
    tv_mod = types.ModuleType("harbor.utils.trajectory_validator")
    tv_mod.TrajectoryValidator = FakeTrajectoryValidator  # type: ignore[attr-defined]
    harbor_mod.utils = utils_mod  # type: ignore[attr-defined]
    utils_mod.trajectory_validator = tv_mod  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "harbor", harbor_mod)
    monkeypatch.setitem(sys.modules, "harbor.utils", utils_mod)
    monkeypatch.setitem(sys.modules, "harbor.utils.trajectory_validator", tv_mod)

    ok_res = audit_job_dir(job)
    assert ok_res["ok"] is True
    assert ok_res["harbor_validator_available"] is True

    FakeTrajectoryValidator.should_pass = False
    bad_res = audit_job_dir(job)
    assert bad_res["ok"] is False
    assert bad_res["harbor_validator_available"] is True
    assert any("ATIF_VALIDATION_FAILED" in e for e in bad_res["errors"])


def test_pre_pack_audit_large_file_chunked_secret_scan(tmp_path: pathlib.Path):
    job = tmp_path / "b_large_secret"
    td = _make_trial(job, "d1__a", task_name="d1", job_id="job-large")
    log_path = td / "big.log"
    # >20 MB with secret straddling the 4 MiB chunk boundary
    chunk_boundary = 4 * 1024 * 1024
    secret = b"sk-CHUNKBOUNDARYSECRET1234567890"
    prefix = b"A" * (chunk_boundary - 11) + b" "
    payload = prefix + secret + b" " + b"B" * (21 * 10**6 - len(prefix) - len(secret) - 1)
    log_path.write_bytes(payload)

    res = audit_job_dir(job)
    assert res["ok"] is False
    assert any("POTENTIAL_API_KEY_LEAK" in e and "big.log" in e for e in res["errors"])
    assert res["estimated_zip_bytes"] < res["total_bytes"]


def test_pre_pack_audit_handles_unreadable_file_gracefully(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    job = tmp_path / "b_perm"
    td = _make_trial(job, "d1__a", task_name="d1", job_id="job-perm")
    bad_file = td / "unreadable.log"
    bad_file.write_text("x", encoding="utf-8")

    real_read_bytes = pathlib.Path.read_bytes

    def fake_read_bytes(self: pathlib.Path) -> bytes:
        if self == bad_file:
            raise PermissionError("access denied")
        return real_read_bytes(self)

    monkeypatch.setattr(pathlib.Path, "read_bytes", fake_read_bytes)
    res = audit_job_dir(job)
    assert res["ok"] is False
    assert any("UNREADABLE_FILE" in e and "unreadable.log" in e for e in res["errors"])


def test_pre_pack_audit_rejects_empty_and_missing_job_id_and_checks_top_result(
    tmp_path: pathlib.Path,
):
    empty_job = tmp_path / "b_empty"
    empty_job.mkdir()
    empty_res = audit_job_dir(empty_job)
    assert empty_res["ok"] is False
    assert any("NO_TRIALS" in e for e in empty_res["errors"])

    missing_jid = tmp_path / "b_no_jid"
    _make_trial(missing_jid, "d1__a", task_name="d1")
    miss_res = audit_job_dir(missing_jid)
    assert miss_res["ok"] is False
    assert any("MISSING_JOB_ID" in e for e in miss_res["errors"])

    # Fallback to trial/config.json["job_id"] + top-level job/result.json["id"] match/mismatch
    cfg_job = tmp_path / "b_cfg_jid"
    td = _make_trial(cfg_job, "d1__a", task_name="d1")
    (td / "config.json").write_text(json.dumps({"job_id": "job-real"}), encoding="utf-8")
    (cfg_job / "result.json").write_text(json.dumps({"id": "job-real"}), encoding="utf-8")
    ok_cfg = audit_job_dir(cfg_job)
    assert ok_cfg["ok"] is True
    assert ok_cfg["job_ids"] == ["job-real"]

    (cfg_job / "result.json").write_text(json.dumps({"id": "job-other"}), encoding="utf-8")
    bad_top = audit_job_dir(cfg_job)
    assert bad_top["ok"] is False
    assert any("INCONSISTENT_JOB_ID" in e for e in bad_top["errors"])


def test_compare_runs_http_status_context_bare_unchanged_and_ungraded():
    # Numeric values in verifier_summary must NOT trigger api_error
    assert (
        categorize_error(
            {
                "task_name": "d1.rows",
                "reward": 0.0,
                "verifier_summary": ["FAIL: processed 1429 rows, expected 1502000"],
            }
        )
        == "other_failure"
    )
    # Bare "unchanged" in non-GUI verifier summary must NOT trigger gui_loop_or_unchanged
    assert (
        categorize_error(
            {
                "task_name": "d4.ledger",
                "reward": 0.0,
                "verifier_summary": ["FAIL: account balance unchanged"],
            }
        )
        == "other_failure"
    )
    # Explicit HTTP status error in exception_message SHOULD trigger api_error
    assert (
        categorize_error(
            {
                "task_name": "d1.api",
                "reward": 0.0,
                "exception_type": "APIStatusError",
                "exception_message": "status=502 Bad Gateway",
            }
        )
        == "api_error"
    )
    assert (
        categorize_error(
            {
                "task_name": "d2.gui",
                "reward": 0.0,
                "verifier_summary": ["FAIL: screen unchanged after click"],
            }
        )
        == "gui_loop_or_unchanged"
    )

    assert classify_task_delta({"reward": None}, {"reward": None}) == "UNGRADED"
    assert classify_task_delta({"reward": 0.0}, {"reward": None}) == "UNGRADED"
    assert classify_task_delta({"reward": None}, {"reward": 0.0}) == "UNGRADED"
    assert classify_task_delta({"reward": None}, {"reward": 1.0}) == "REG+"
    assert classify_task_delta({"reward": 1.0}, {"reward": None}) == "REG-"

    base = {
        "job_dir": "jobs/b",
        "trials": [
            {"task_name": "t1", "reward": None, "total_tokens": 10},
            {"task_name": "t2", "reward": 0.0, "total_tokens": 10},
        ],
    }
    cand = {
        "job_dir": "jobs/c",
        "trials": [
            {"task_name": "t1", "reward": None, "total_tokens": 10},
            {"task_name": "t2", "reward": None, "total_tokens": 10},
        ],
    }
    md = compare_summaries(base, cand)
    assert "**UNGRADED (Thiếu điểm/lỗi): 2**" in md
    assert "| `t1` | `other` | UNGRADED |" in md

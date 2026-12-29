"""Unit tests for eval/compare_runs.py and scripts/pre_pack_audit.py (Cẩm Tú)."""

from __future__ import annotations

import json
import pathlib
import sys
import types
import zipfile
from types import SimpleNamespace

import pytest

from eval.compare_runs import (
    categorize_error,
    classify_task_delta,
    compare_summaries,
    extract_domain,
    is_gui_trial,
)
from eval.context_profiler import (
    BUCKET_ORDER,
    profile_job_dir,
    profile_summary_json,
    prompt_token_bucket,
    render_context_profile_markdown,
)
from eval.triage_job import render_triage_markdown, triage_job_dir, triage_trial
from scripts.pre_pack_audit import (
    STREAM_CHUNK_BYTES,
    audit_job_dir,
    audit_round2_artifacts,
    compute_sha256,
    scan_external_network_in_trajectory,
    validate_round2_models_order,
)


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
    assert classify_task_delta({"reward": 1.0}, {"reward": None}) == "REG-"
    assert classify_task_delta({"reward": 1.0}, {"reward": 0.0}) == "REG-"
    assert classify_task_delta({"reward": 1.0}, {"reward": 1.0}) == "SAME"
    assert classify_task_delta({"reward": 0.0}, {"reward": 0.0}) == "SAME"
    assert classify_task_delta({"reward": None}, {"reward": 0.0}) == "UNGRADED"
    assert classify_task_delta({"reward": 0.0}, {"reward": None}) == "UNGRADED"
    assert classify_task_delta({"reward": None}, {"reward": None}) == "UNGRADED"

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

    # Regression: bare numbers like 1429 / 1502000 / 504 in verifier_summary must NOT trigger api_error
    accounting_fail = {
        "task_name": "d2.bang-luong.s0010",
        "reward": 0.0,
        "verifier_summary": [
            "FAIL check_total: processed 1429 rows, expected 1502000 at row 504 (ref 5030)"
        ],
    }
    assert categorize_error(accounting_fail) == "other_failure"
    assert categorize_error({"reward": 0.0, "exception_message": "status=503 upstream failed"}) == "api_error"
    assert categorize_error({"reward": 0.0, "exception_message": "HTTP 429 too many requests"}) == "api_error"
    assert categorize_error({"reward": 0.0, "exception_message": "code: 502 bad gateway"}) == "api_error"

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
    (job / "d1__abc" / "result.json").write_text('{"task_name":"d1","job_id":"b0001"}', encoding="utf-8")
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
    _make_trial(job, "d1__corrupt", task_name="d1", job_id="b_traj", trajectory_obj="{not-valid-json")

    long_b64 = "data:image/png;base64," + ("A" * 200)
    _make_trial(
        job,
        "d2__b64",
        task_name="d2",
        job_id="b_traj",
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


def test_pre_pack_audit_scans_large_files_over_20mb_and_chunk_boundaries(tmp_path: pathlib.Path):
    job = tmp_path / "b_large_secret"
    td = _make_trial(job, "d1__large", task_name="d1", job_id="job-large")

    # 1. File > 20 MB with secret at the tail must still be scanned and rejected
    large_log = td / "agent" / "huge_21mb.log"
    with large_log.open("wb") as fh:
        fh.write(b"0" * (21 * 1024 * 1024))
        fh.write(b"\nleaked=sk-LARGEFILEAPIKEY1234567890\n")

    res = audit_job_dir(job)
    assert res["ok"] is False
    assert any("POTENTIAL_API_KEY_LEAK" in e and "huge_21mb.log" in e for e in res["errors"])
    assert res["estimated_zip_bytes"] < res["total_bytes"]

    # 2. Secret straddling the exact 4 MiB chunk boundary must be caught by overlap window
    large_log.unlink()
    boundary_log = td / "agent" / "boundary.log"
    with boundary_log.open("wb") as fh:
        fh.write(b"x" * (STREAM_CHUNK_BYTES - 9) + b" ")
        fh.write(b"sk-BOUNDARYSECRET1234567890")
        fh.write(b"\n" + b"y" * 1024)

    res_boundary = audit_job_dir(job)
    assert res_boundary["ok"] is False
    assert any("POTENTIAL_API_KEY_LEAK" in e and "boundary.log" in e for e in res_boundary["errors"])


def test_pre_pack_audit_rejects_no_trials_missing_job_id_and_root_config_mismatch(
    tmp_path: pathlib.Path,
):
    # Empty job dir -> NO_TRIALS
    empty_job = tmp_path / "b_empty"
    empty_job.mkdir()
    res_empty = audit_job_dir(empty_job)
    assert res_empty["ok"] is False
    assert any("NO_TRIALS" in e for e in res_empty["errors"])

    # All trials missing job_id -> MISSING_JOB_ID
    no_jid_job = tmp_path / "b_no_jid"
    _make_trial(no_jid_job, "d1__a", task_name="d1", job_id=None)
    res_no_jid = audit_job_dir(no_jid_job)
    assert res_no_jid["ok"] is False
    assert any("MISSING_JOB_ID" in e for e in res_no_jid["errors"])

    # job_id provided via trial/config.json matching job/result.json["id"] -> ok=True
    cfg_job = tmp_path / "b_cfg"
    td = _make_trial(cfg_job, "d1__cfg", task_name="d1", job_id=None)
    (td / "config.json").write_text(json.dumps({"job_id": "job-sync"}), encoding="utf-8")
    (cfg_job / "result.json").write_text(json.dumps({"id": "job-sync"}), encoding="utf-8")
    res_cfg_ok = audit_job_dir(cfg_job)
    assert res_cfg_ok["ok"] is True
    assert res_cfg_ok["job_ids"] == ["job-sync"]
    assert res_cfg_ok["root_job_id"] == "job-sync"

    # Mismatch between job/result.json["id"] and trial/config.json["job_id"] -> ok=False
    (cfg_job / "result.json").write_text(json.dumps({"id": "job-other"}), encoding="utf-8")
    res_root_mismatch = audit_job_dir(cfg_job)
    assert res_root_mismatch["ok"] is False
    assert any("INCONSISTENT_JOB_ID" in e for e in res_root_mismatch["errors"])

    # Mismatch between trial/result.json["job_id"] and trial/config.json["job_id"] -> ok=False
    (cfg_job / "result.json").write_text(json.dumps({"id": "job-sync"}), encoding="utf-8")
    (td / "result.json").write_text(
        json.dumps({"task_name": "d1", "job_id": "job-conflict"}), encoding="utf-8"
    )
    res_trial_mismatch = audit_job_dir(cfg_job)
    assert res_trial_mismatch["ok"] is False
    assert any("INCONSISTENT_JOB_ID" in e for e in res_trial_mismatch["errors"])

    # Corrupt root result.json & trial config.json -> CORRUPT_JOB_RESULT_JSON & CORRUPT_TRIAL_CONFIG_JSON
    (cfg_job / "result.json").write_text("{bad-root-json", encoding="utf-8")
    (td / "config.json").write_text("{bad-cfg-json", encoding="utf-8")
    res_corrupt = audit_job_dir(cfg_job)
    assert res_corrupt["ok"] is False
    assert any("CORRUPT_JOB_RESULT_JSON" in e for e in res_corrupt["errors"])
    assert any("CORRUPT_TRIAL_CONFIG_JSON" in e for e in res_corrupt["errors"])


def test_pre_pack_audit_handles_unreadable_file_gracefully(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    job = tmp_path / "b_unreadable"
    td = _make_trial(job, "d1__perm", task_name="d1", job_id="job-perm")
    locked = td / "agent" / "locked.log"
    locked.write_text("normal log", encoding="utf-8")

    real_open = pathlib.Path.open

    def fake_open(self: pathlib.Path, *args, **kwargs):
        if self == locked:
            raise PermissionError("access denied")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "open", fake_open)
    res = audit_job_dir(job)
    assert res["ok"] is False
    assert any("UNREADABLE_FILE" in e and "locked.log" in e for e in res["errors"])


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
    # Substring like "information" or "notification" must NOT trigger format_error (word-boundary regex)
    assert (
        categorize_error(
            {
                "task_name": "d5.notify",
                "reward": 0.0,
                "verifier_summary": ["FAIL: wrong customer information in notification body"],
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


def _write_forensic_trial(
    job: pathlib.Path,
    trial_name: str,
    *,
    task_name: str,
    gui_mode: str = "none",
    instruction: str = "Hoàn thành yêu cầu nghiệp vụ.",
    bootstrap_extra: str = "session_cookie=False | reachable_services=[]",
    steps: list[dict],
    final_extra: dict | None = None,
    duration_sec: float = 120.0,
    exception_type: str | None = None,
    exception_message: str = "",
    reward: float | None = None,
    prompt_tokens: int = 20_000,
    completion_tokens: int = 1_500,
) -> pathlib.Path:
    td = job / trial_name
    agent_dir = td / "agent"
    agent_dir.mkdir(parents=True, exist_ok=True)

    result_payload: dict = {
        "task_name": task_name,
        "job_id": job.name,
        "agent_execution": {"duration_sec": duration_sec},
    }
    if exception_type:
        result_payload["exception_info"] = {
            "exception_type": exception_type,
            "exception_message": exception_message,
        }
    if reward is not None:
        result_payload["verifier_result"] = {"rewards": {"reward": reward}}
    (td / "result.json").write_text(json.dumps(result_payload, ensure_ascii=False), encoding="utf-8")

    user_msg = (
        f"=== NHIỆM VỤ ===\n{instruction}\n\n"
        f"=== ẢNH CHỤP MÔI TRƯỜNG (TURN 0) ===\n"
        f"cwd=/app | gui_mode={gui_mode} | {bootstrap_extra}\n"
    )
    full_steps = [
        {"step_id": 1, "timestamp": "2026-12-25T00:00:00+00:00", "source": "system", "message": "sys"},
        {"step_id": 2, "timestamp": "2026-12-25T00:00:01+00:00", "source": "user", "message": user_msg},
    ]
    for idx, st in enumerate(steps, start=3):
        entry = dict(st)
        entry.setdefault("step_id", idx)
        entry.setdefault("source", "agent")
        entry.setdefault("model_name", "vnptai-hackathon-2026/v-swift")
        full_steps.append(entry)

    traj_payload = {
        "schema_version": "ATIF-v1.8",
        "session_id": f"sess-{trial_name}",
        "agent": {"name": "vnpt-track2-harness", "version": "0.1.0", "model_name": "v-swift"},
        "steps": full_steps,
        "final_metrics": {
            "total_prompt_tokens": prompt_tokens,
            "total_completion_tokens": completion_tokens,
            "total_cached_tokens": 0,
            "total_steps": len(full_steps),
            "extra": final_extra or {},
        },
    }
    (agent_dir / "trajectory.json").write_text(
        json.dumps(traj_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return td


def test_triage_job_detects_all_group_a_and_group_b_flags(tmp_path: pathlib.Path):
    job = tmp_path / "b0002_sim"

    # 1. d2.tach-thanh-dong.s0100: audit_false + output_files_zero + DUPLICATE OUTPUT + compaction
    _write_forensic_trial(
        job,
        "d2.tach-thanh-dong.s0100__t1",
        task_name="d2.tach-thanh-dong.s0100",
        gui_mode="none",
        instruction="Tách các dòng trong file Excel và lưu vào /app/output/ket_qua.xlsx",
        steps=[
            {
                "timestamp": "2026-12-25T00:00:10+00:00",
                "metrics": {"prompt_tokens": 22000, "completion_tokens": 300},
                "tool_calls": [{"tool_call_id": "c1", "function_name": "run_shell", "arguments": {"command": "ls /app/files"}}],
                "observation": {"results": [{"source_call_id": "c1", "content": "a.xlsx"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:20+00:00",
                "metrics": {"prompt_tokens": 10000, "completion_tokens": 250},
                "tool_calls": [{"tool_call_id": "c2", "function_name": "run_shell", "arguments": {"command": "ls /app/files"}}],
                "observation": {"results": [{"source_call_id": "c2", "content": "[DUPLICATE OUTPUT: identical to call #1 (6 chars)]"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:30+00:00",
                "metrics": {"prompt_tokens": 11000, "completion_tokens": 200},
                "tool_calls": [{"tool_call_id": "c3", "function_name": "finish_task", "arguments": {"summary": "done"}}],
                "observation": {"results": [{"source_call_id": "c3", "content": "OUTPUT_FILES=0\nVERIFY_OK"}]},
            },
        ],
        final_extra={
            "finished": True,
            "stop_reason": "finished",
            "pre_finish_audit_used": False,
            "model_tier_counts": {"flash": 1, "swift": 3, "pro": 0},
        },
        duration_sec=95.0,
    )

    # 2. d5.don-hang-b2b.s0101: double finish_task + spike gap >= 45s + suspected duplicate POST
    _write_forensic_trial(
        job,
        "d5.don-hang-b2b.s0101__t2",
        task_name="d5.don-hang-b2b.s0101",
        gui_mode="none",
        instruction="Xác nhận đơn hàng B2B trên shop.local và gửi email",
        bootstrap_extra="session_cookie=True | reachable_services=['shop.local:80', 'mail.local:80']",
        steps=[
            {
                "timestamp": "2026-12-25T00:00:10+00:00",
                "tool_calls": [
                    {
                        "tool_call_id": "c1",
                        "function_name": "run_shell",
                        "arguments": {"command": "curl -s -X POST http://shop.local/api/orders/101/confirm -d '{\"ok\":true}'"},
                    }
                ],
                "observation": {"results": [{"source_call_id": "c1", "content": "{\"status\":\"ok\"}"}]},
            },
            {
                "timestamp": "2026-12-25T00:01:12+00:00",  # +62s spike gap >= 45s
                "model_name": "vnptai-hackathon-2026/v-pro",
                "tool_calls": [
                    {
                        "tool_call_id": "c2",
                        "function_name": "run_shell",
                        "arguments": {"command": "curl -s -X POST http://shop.local/api/orders/101/confirm -d '{\"ok\":true}'"},
                    }
                ],
                "observation": {"results": [{"source_call_id": "c2", "content": "{\"status\":\"ok\"}"}]},
            },
            {
                "timestamp": "2026-12-25T00:01:25+00:00",
                "tool_calls": [
                    {"tool_call_id": "c3", "function_name": "finish_task", "arguments": {"summary": "done 1"}},
                    {"tool_call_id": "c4", "function_name": "finish_task", "arguments": {"summary": "done 2"}},
                ],
                "observation": {
                    "results": [
                        {"source_call_id": "c3", "content": "OUTPUT_FILES=1\n[PRE-FINISH AUDIT]"},
                        {"source_call_id": "c4", "content": "OUTPUT_FILES=1\nVERIFY_OK"},
                    ]
                },
            },
        ],
        final_extra={
            "finished": True,
            "stop_reason": "finished",
            "pre_finish_audit_used": True,
            "model_tier_counts": {"flash": 0, "swift": 2, "pro": 1},
        },
        duration_sec=210.0,
    )

    # 3. d2.duyet-don-nghi-phep.s0106: x11 GUI + screen unchanged + oscillation loop + repeated tool loop
    _write_forensic_trial(
        job,
        "d2.duyet-don-nghi-phep.s0106__t3",
        task_name="d2.duyet-don-nghi-phep.s0106",
        gui_mode="x11",
        instruction="Duyệt đơn nghỉ phép trên ứng dụng desktop",
        steps=[
            {
                "timestamp": "2026-12-25T00:00:12+00:00",
                "model_name": "vnptai-hackathon-2026/v-pro",
                "tool_calls": [{"tool_call_id": "g1", "function_name": "gui_action", "arguments": {"action": "click", "x_norm": 500, "y_norm": 300}}],
                "observation": {"results": [{"source_call_id": "g1", "content": "click ok | WARN: screen unchanged x2 (0.10%)"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:24+00:00",
                "model_name": "vnptai-hackathon-2026/v-pro",
                "tool_calls": [{"tool_call_id": "g2", "function_name": "gui_action", "arguments": {"action": "click", "x_norm": 500, "y_norm": 300}}],
                "observation": {"results": [{"source_call_id": "g2", "content": "click ok | WARN: oscillation loop detected x2"}]},
            },
        ],
        final_extra={
            "finished": False,
            "stop_reason": "time_budget",
            "pre_finish_audit_used": False,
            "model_tier_counts": {"flash": 0, "swift": 0, "pro": 2},
        },
        duration_sec=541.0,
    )

    # 4. d6.ap-dung-ma-giam-gia.s0104: finished=True, 0 POST on shop.local mutation task + OUTPUT_FILES=0
    _write_forensic_trial(
        job,
        "d6.ap-dung-ma-giam-gia.s0104__t4",
        task_name="d6.ap-dung-ma-giam-gia.s0104",
        gui_mode="none",
        instruction="Kiểm tra quy chế và áp dụng mã giảm giá hợp lệ trên shop.local",
        bootstrap_extra="session_cookie=True | reachable_services=['shop.local:80']",
        steps=[
            {
                "timestamp": "2026-12-25T00:00:10+00:00",
                "tool_calls": [{"tool_call_id": "s1", "function_name": "run_shell", "arguments": {"command": "curl -s http://shop.local/api/coupons"}}],
                "observation": {"results": [{"source_call_id": "s1", "content": "[]"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:20+00:00",
                "tool_calls": [{"tool_call_id": "s2", "function_name": "finish_task", "arguments": {"summary": "done"}}],
                "observation": {"results": [{"source_call_id": "s2", "content": "OUTPUT_FILES=0\nVERIFY_OK"}]},
            },
        ],
        final_extra={
            "finished": True,
            "stop_reason": "finished",
            "pre_finish_audit_used": True,
            "model_tier_counts": {"flash": 0, "swift": 2, "pro": 0},
        },
        duration_sec=80.0,
    )

    # 5. d6.hoan-tien.s0101: curl: (52) + held PRE-COMMIT does not count, 2 executed POSTs -> duplicate POST
    _write_forensic_trial(
        job,
        "d6.hoan-tien.s0101__t5",
        task_name="d6.hoan-tien.s0101",
        gui_mode="none",
        instruction="Thực hiện hoàn tiền đơn hàng đủ điều kiện trên shop.local",
        bootstrap_extra="session_cookie=True | reachable_services=['shop.local:80']",
        steps=[
            {
                "timestamp": "2026-12-25T00:00:10+00:00",
                "tool_calls": [
                    {
                        "tool_call_id": "h0",
                        "function_name": "run_shell",
                        "arguments": {"command": "curl -s -X POST http://shop.local/api/refunds/1 -d '{\"approve\":true}'"},
                    }
                ],
                "observation": {"results": [{"source_call_id": "h0", "content": "[PRE-COMMIT HOLD] External state-changing request detected"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:20+00:00",
                "model_name": "vnptai-hackathon-2026/v-pro",
                "tool_calls": [
                    {
                        "tool_call_id": "h1",
                        "function_name": "run_shell",
                        "arguments": {"command": "curl -s -X POST http://shop.local/api/refunds/1 -d '{\"approve\":true}'"},
                    }
                ],
                "observation": {"results": [{"source_call_id": "h1", "content": "curl: (52) Empty reply from server"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:30+00:00",
                "model_name": "vnptai-hackathon-2026/v-pro",
                "tool_calls": [
                    {
                        "tool_call_id": "h2",
                        "function_name": "run_shell",
                        "arguments": {"command": "curl -s -X POST http://shop.local/api/refunds/1 -d '{\"approve\":true}'"},
                    }
                ],
                "observation": {"results": [{"source_call_id": "h2", "content": "{\"status\":\"refunded\"}"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:40+00:00",
                "model_name": "vnptai-hackathon-2026/v-pro",
                "tool_calls": [{"tool_call_id": "h3", "function_name": "finish_task", "arguments": {"summary": "done"}}],
                "observation": {"results": [{"source_call_id": "h3", "content": "OUTPUT_FILES=1\nVERIFY_OK"}]},
            },
        ],
        final_extra={
            "finished": True,
            "stop_reason": "finished",
            "pre_finish_audit_used": True,
            "model_tier_counts": {"flash": 0, "swift": 1, "pro": 3},
        },
        duration_sec=140.0,
    )

    # 6. d6.duyet-nghi-phep.s0102: http GUI + APITimeoutError >= 530s + HTTP 400 dy scroll
    _write_forensic_trial(
        job,
        "d6.duyet-nghi-phep.s0102__t6",
        task_name="d6.duyet-nghi-phep.s0102",
        gui_mode="http",
        instruction="Duyệt nghỉ phép qua HTTP Desktop GUI",
        steps=[
            {
                "timestamp": "2026-12-25T00:00:15+00:00",
                "model_name": "vnptai-hackathon-2026/v-pro",
                "tool_calls": [{"tool_call_id": "u1", "function_name": "gui_action", "arguments": {"action": "scroll", "direction": "down", "amount": 20}}],
                "observation": {"results": [{"source_call_id": "u1", "content": "HTTP 400 Bad Request: dy must be between -10 and 10"}]},
            }
        ],
        final_extra={
            "finished": False,
            "stop_reason": None,
            "pre_finish_audit_used": False,
            "model_tier_counts": {"flash": 0, "swift": 0, "pro": 1},
        },
        duration_sec=545.2,
        exception_type="APITimeoutError",
        exception_message="Request timed out.",
    )

    # 7. Clean control + read-only lookup (must NOT trigger Group A or Group B false positives)
    _write_forensic_trial(
        job,
        "d1.tra-cuu-doanh-so.s0001__t7",
        task_name="d1.tra-cuu-doanh-so.s0001",
        gui_mode="none",
        instruction="Tra cứu doanh số tháng 1 trên shop.local và xuất file /app/output/report.json",
        bootstrap_extra="session_cookie=True | reachable_services=['shop.local:80']",
        steps=[
            {
                "timestamp": "2026-12-25T00:00:10+00:00",
                "tool_calls": [{"tool_call_id": "r1", "function_name": "run_shell", "arguments": {"command": "curl -s http://shop.local/api/sales > /app/output/report.json"}}],
                "observation": {"results": [{"source_call_id": "r1", "content": "OK"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:25+00:00",
                "tool_calls": [{"tool_call_id": "r2", "function_name": "finish_task", "arguments": {"summary": "/app/output/report.json"}}],
                "observation": {"results": [{"source_call_id": "r2", "content": "OUTPUT_FILES=1\nVERIFY_OK"}]},
            },
        ],
        final_extra={
            "finished": True,
            "stop_reason": "finished",
            "pre_finish_audit_used": True,
            "model_tier_counts": {"flash": 0, "swift": 2, "pro": 0},
        },
        duration_sec=45.0,
    )

    report = triage_job_dir(job)
    assert report["ok"] is True
    assert report["overall"]["n_trials"] == 7
    assert report["overall"]["finished"] == 5
    assert report["overall"]["api_timeout_ge_530s"] == 1
    assert report["by_gui_mode"]["none"]["n_trials"] == 5
    assert report["by_gui_mode"]["x11"]["n_trials"] == 1
    assert report["by_gui_mode"]["http"]["n_trials"] == 1
    assert report["model_tier_totals"] == {"v-flash": 1, "v-swift": 10, "v-pro": 7}
    assert report["compaction_summary"]["total_compactions"] == 1

    by_task = {t["task_name"]: t for t in report["trials"]}

    # Verify all 6 representative cases + 1 clean control
    t1 = by_task["d2.tach-thanh-dong.s0100"]
    assert "duplicate_output" in t1["group_a_flags"]
    assert "audit_false" in t1["group_b_flags"]
    assert "output_files_zero" in t1["group_b_flags"]
    assert t1["compaction_count"] == 1

    t2 = by_task["d5.don-hang-b2b.s0101"]
    assert "step_spike_ge_45s" in t2["group_a_flags"]
    assert "double_finish_task" in t2["group_b_flags"]
    assert "suspected_duplicate_post" in t2["group_b_flags"]

    t3 = by_task["d2.duyet-don-nghi-phep.s0106"]
    assert t3["gui_mode"] == "x11"
    assert "screen_unchanged" in t3["group_a_flags"]
    assert "oscillation_loop" in t3["group_a_flags"]
    assert "repeated_tool_loop" in t3["group_a_flags"]
    assert "agent_timeout" in t3["group_a_flags"]
    assert "soft_timeout_ge_530s" not in t3["group_a_flags"]  # no double-flag with time_budget
    assert t3["group_b_flags"] == []  # finished=False -> no Group B flags

    t4 = by_task["d6.ap-dung-ma-giam-gia.s0104"]
    assert "zero_post_mutation" in t4["group_b_flags"]
    assert "output_files_zero" in t4["group_b_flags"]

    t5 = by_task["d6.hoan-tien.s0101"]
    assert "curl_52" in t5["group_a_flags"]
    assert t5["executed_mutation_calls"] == 2  # held PRE-COMMIT call excluded
    assert "suspected_duplicate_post" in t5["group_b_flags"]

    t6 = by_task["d6.duyet-nghi-phep.s0102"]
    assert t6["gui_mode"] == "http"
    assert "api_timeout_ge_530s" in t6["group_a_flags"]
    assert "http_400_dy" in t6["group_a_flags"]

    t7 = by_task["d1.tra-cuu-doanh-so.s0001"]
    assert t7["group_a_flags"] == []
    assert t7["group_b_flags"] == []

    md = render_triage_markdown(report)
    assert "Offline Forensic Triage Report" in md
    assert "## 2. Breakdown theo `gui_mode`" in md
    assert "## 5. Nhóm A" in md
    assert "## 6. Nhóm B" in md
    assert "`double_finish_task`" in md
    assert "`zero_post_mutation`" in md
    assert "`http_400_dy`" in md
    assert "`api_timeout_ge_530s`" in md


def test_triage_job_handles_missing_dir_and_corrupt_trial_files(tmp_path: pathlib.Path):
    missing_report = triage_job_dir(tmp_path / "does_not_exist")
    assert missing_report["ok"] is False

    job = tmp_path / "b_corrupt"
    td = job / "d3.broken.s0001__x"
    (td / "agent").mkdir(parents=True)
    (td / "result.json").write_text("{bad", encoding="utf-8")
    (td / "agent" / "trajectory.json").write_text("{bad", encoding="utf-8")

    tr = triage_trial(td)
    assert tr["task_name"] == "d3.broken.s0001"
    assert tr["result_error"] and "corrupt_json" in tr["result_error"]
    assert tr["trajectory_error"] and "corrupt_json" in tr["trajectory_error"]


def test_compare_summaries_reports_wave3_step_and_speed_metrics():
    base = {
        "job_dir": "jobs/b0002",
        "n_trials": 2,
        "passed": 1,
        "mean_reward": 0.5,
        "total_tokens": 500_000,
        "avg_agent_duration_sec": 350.0,
        "trials": [
            {
                "task_name": "d5.doi-chieu-ba-ben.s0100",
                "reward": None,
                "n_steps": 40,
                "prompt_tokens": 380_000,
                "total_tokens": 400_000,
                "agent_duration_sec": 545.0,
                "exception_type": "APITimeoutError",
            },
            {
                "task_name": "d3.clean.s0100",
                "reward": 1.0,
                "n_steps": 10,
                "prompt_tokens": 90_000,
                "total_tokens": 100_000,
                "agent_duration_sec": 155.0,
            },
        ],
    }
    cand = {
        "job_dir": "jobs/b0003",
        "n_trials": 2,
        "passed": 2,
        "mean_reward": 1.0,
        "total_tokens": 200_000,
        "avg_agent_duration_sec": 140.0,
        "trials": [
            {
                "task_name": "d5.doi-chieu-ba-ben.s0100",
                "reward": 1.0,
                "n_steps": 18,
                "prompt_tokens": 110_000,
                "total_tokens": 120_000,
                "agent_duration_sec": 180.0,
            },
            {
                "task_name": "d3.clean.s0100",
                "reward": 1.0,
                "n_steps": 10,
                "prompt_tokens": 70_000,
                "total_tokens": 80_000,
                "agent_duration_sec": 100.0,
            },
        ],
    }
    md = compare_summaries(base, cand)
    assert "Avg / P95 steps" in md
    assert "Sec / step" in md
    assert "Prompt tok / step" in md
    assert "Near/Soft timeout (>=530s)" in md
    assert "| Near/Soft timeout (>=530s) | 1 | 0 | -1 |" in md


def test_triage_job_pr17_bare_host_post_http_404_gui_freq_and_safe_int(tmp_path: pathlib.Path):
    job = tmp_path / "b_pr17_fixes"

    # 1. Bare host BASE = "http://shop.local:8080" with 3 DISTINCT POSTs must NOT false-positive
    _write_forensic_trial(
        job,
        "d6.ap-dung-ma-giam-gia.s0103__distinct",
        task_name="d6.ap-dung-ma-giam-gia.s0103",
        gui_mode="none",
        instruction="Áp dụng mã giảm giá cho các đơn hợp lệ trên shop.local",
        bootstrap_extra="session_cookie=True | reachable_services=['shop.local:8080']",
        steps=[
            {
                "timestamp": "2026-12-25T00:00:10+00:00",
                "tool_calls": [
                    {
                        "tool_call_id": "p1",
                        "function_name": "run_shell",
                        "arguments": {
                            "command": (
                                'python3 -c \'import urllib.request; BASE="http://shop.local:8080"; '
                                'req=urllib.request.Request(f"{BASE}/api/apply", data=b"DONLON30K&DH-57398", method="POST")\''
                            )
                        },
                    }
                ],
                "observation": {"results": [{"source_call_id": "p1", "content": "OK"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:20+00:00",
                "tool_calls": [
                    {
                        "tool_call_id": "p2",
                        "function_name": "run_shell",
                        "arguments": {
                            "command": (
                                'python3 -c \'import urllib.request; BASE="http://shop.local:8080"; '
                                'req=urllib.request.Request(f"{BASE}/api/apply", data=b"THANHVIEN15&DH-57678", method="POST")\''
                            )
                        },
                    }
                ],
                "observation": {"results": [{"source_call_id": "p2", "content": "OK"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:30+00:00",
                "tool_calls": [
                    {
                        "tool_call_id": "p3",
                        "function_name": "run_shell",
                        "arguments": {
                            "command": (
                                'python3 -c \'import urllib.request; BASE="http://shop.local:8080"; '
                                'req=urllib.request.Request(f"{BASE}/quan-ly/yeu-cau/close", data=b"id=9", method="POST")\''
                            )
                        },
                    }
                ],
                "observation": {"results": [{"source_call_id": "p3", "content": "HTTP Error 404: Not Found"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:40+00:00",
                "tool_calls": [{"tool_call_id": "p4", "function_name": "finish_task", "arguments": {"summary": "done"}}],
                "observation": {"results": [{"source_call_id": "p4", "content": "OUTPUT_FILES=1\nVERIFY_OK"}]},
            },
        ],
        final_extra={
            "finished": True,
            "stop_reason": "finished",
            "pre_finish_audit_used": True,
            "model_tier_counts": {"flash": 0, "swift": 4, "pro": 0},
        },
        duration_sec=60.0,
    )

    # 2. Bare host BASE with 2 IDENTICAL POST commands MUST still be caught as suspected_duplicate_post
    dup_cmd = (
        'python3 -c \'import urllib.request; BASE="http://shop.local:8080"; '
        'req=urllib.request.Request(f"{BASE}/api/apply", data=b"DONLON30K&DH-57398", method="POST")\''
    )
    _write_forensic_trial(
        job,
        "d6.ap-dung-ma-giam-gia.s0199__dup",
        task_name="d6.ap-dung-ma-giam-gia.s0199",
        gui_mode="none",
        instruction="Áp dụng mã giảm giá",
        bootstrap_extra="session_cookie=True | reachable_services=['shop.local:8080']",
        steps=[
            {
                "timestamp": "2026-12-25T00:00:10+00:00",
                "tool_calls": [{"tool_call_id": "d1", "function_name": "run_shell", "arguments": {"command": dup_cmd}}],
                "observation": {"results": [{"source_call_id": "d1", "content": "OK"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:20+00:00",
                "tool_calls": [{"tool_call_id": "d2", "function_name": "run_shell", "arguments": {"command": dup_cmd}}],
                "observation": {"results": [{"source_call_id": "d2", "content": "OK"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:30+00:00",
                "tool_calls": [{"tool_call_id": "d3", "function_name": "finish_task", "arguments": {"summary": "done"}}],
                "observation": {"results": [{"source_call_id": "d3", "content": "OUTPUT_FILES=1\nVERIFY_OK"}]},
            },
        ],
        final_extra={"finished": True, "stop_reason": "finished", "pre_finish_audit_used": True},
        duration_sec=50.0,
    )

    # 3. Non-consecutive GUI screenshot calls (x3) must NOT false-flag repeated_tool_loop,
    #    and non-numeric corrupt fields must not raise ValueError via _safe_int
    _write_forensic_trial(
        job,
        "d4.xem-bao-cao.s0105__gui_ok",
        task_name="d4.xem-bao-cao.s0105",
        gui_mode="x11",
        instruction="Xem báo cáo trên X11 GUI",
        steps=[
            {
                "step_id": "bad_step_id",
                "timestamp": "2026-12-25T00:00:10+00:00",
                "metrics": {"prompt_tokens": "not-an-int", "completion_tokens": "bad"},
                "tool_calls": [{"tool_call_id": "s1", "function_name": "gui_action", "arguments": {"action": "screenshot"}}],
                "observation": {"results": [{"source_call_id": "s1", "content": "ok"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:15+00:00",
                "tool_calls": [{"tool_call_id": "s2", "function_name": "gui_action", "arguments": {"action": "click", "x_norm": 100, "y_norm": 200}}],
                "observation": {"results": [{"source_call_id": "s2", "content": "ok"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:20+00:00",
                "tool_calls": [{"tool_call_id": "s3", "function_name": "gui_action", "arguments": {"action": "screenshot"}}],
                "observation": {"results": [{"source_call_id": "s3", "content": "ok"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:25+00:00",
                "tool_calls": [{"tool_call_id": "s4", "function_name": "gui_action", "arguments": {"action": "click", "x_norm": 300, "y_norm": 400}}],
                "observation": {"results": [{"source_call_id": "s4", "content": "ok"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:30+00:00",
                "tool_calls": [{"tool_call_id": "s5", "function_name": "gui_action", "arguments": {"action": "screenshot"}}],
                "observation": {"results": [{"source_call_id": "s5", "content": "ok"}]},
            },
            {
                "timestamp": "2026-12-25T00:00:35+00:00",
                "tool_calls": [{"tool_call_id": "s6", "function_name": "finish_task", "arguments": {"summary": "done"}}],
                "observation": {"results": [{"source_call_id": "s6", "content": "OUTPUT_FILES=1\nVERIFY_OK"}]},
            },
        ],
        final_extra={
            "finished": True,
            "stop_reason": "finished",
            "pre_finish_audit_used": True,
            "finish_rejections": "NaN",
            "model_tier_counts": {"flash": "bad", "swift": 6, "pro": 0},
        },
        duration_sec=55.0,
    )

    rep = triage_job_dir(job)
    by_task = {t["task_name"]: t for t in rep["trials"]}

    distinct_t = by_task["d6.ap-dung-ma-giam-gia.s0103"]
    assert "suspected_duplicate_post" not in distinct_t["group_b_flags"]
    assert distinct_t["duplicate_post_targets"] == []
    assert "http_404" in distinct_t["group_a_flags"]
    assert distinct_t["http_404_count"] == 1

    dup_t = by_task["d6.ap-dung-ma-giam-gia.s0199"]
    assert "suspected_duplicate_post" in dup_t["group_b_flags"]

    gui_t = by_task["d4.xem-bao-cao.s0105"]
    assert gui_t["max_tool_sig_count"] == 3
    assert "repeated_tool_loop" not in gui_t["group_a_flags"]
    assert gui_t["finish_rejections"] == 0


def test_context_profiler_buckets_tiers_cache_compactions_and_markdown(tmp_path: pathlib.Path):
    assert prompt_token_bucket(0) == "0-5K"
    assert prompt_token_bucket(4999) == "0-5K"
    assert prompt_token_bucket(5000) == "5-12K"
    assert prompt_token_bucket(12000) == "12-20K"
    assert prompt_token_bucket(20000) == "20-30K"
    assert prompt_token_bucket(30000) == "30K+"

    job = tmp_path / "wave3_smoke"
    td1 = job / "d5.sample.s0100__t1"
    (td1 / "agent").mkdir(parents=True)
    (td1 / "result.json").write_text(
        json.dumps({"task_name": "d5.sample.s0100", "job_id": "wave3_smoke"}), encoding="utf-8"
    )
    traj1 = {
        "schema_version": "ATIF-v1.8",
        "agent": {"name": "vnpt-track2-harness", "model_name": "v-swift"},
        "steps": [
            {"step_id": 1, "timestamp": "2026-12-25T00:00:00+00:00", "source": "system", "message": "sys"},
            {"step_id": 2, "timestamp": "2026-12-25T00:00:01+00:00", "source": "user", "message": "go"},
            {
                "step_id": 3,
                "timestamp": "2026-12-25T00:00:07+00:00",  # 6s
                "source": "agent",
                "model_name": "vnptai-hackathon-2026/v-swift",
                "metrics": {"prompt_tokens": 3000, "completion_tokens": 200, "cached_tokens": 1000},
            },
            {
                "step_id": 4,
                "timestamp": "2026-12-25T00:00:22+00:00",  # 15s
                "source": "agent",
                "model_name": "vnptai-hackathon-2026/v-swift",
                "metrics": {"prompt_tokens": 10000, "completion_tokens": 300, "cached_tokens": 4000},
            },
            {
                "step_id": 5,
                "timestamp": "2026-12-25T00:01:12+00:00",  # 50s spike!
                "source": "agent",
                "model_name": "vnptai-hackathon-2026/v-pro",
                "metrics": {"prompt_tokens": 24000, "completion_tokens": 500, "cached_tokens": 8000},
            },
            {
                "step_id": 6,
                "timestamp": "2026-12-25T00:02:12+00:00",  # 60s spike!
                "source": "agent",
                "model_name": "vnptai-hackathon-2026/v-pro",
                "metrics": {"prompt_tokens": 35000, "completion_tokens": 600, "cached_tokens": 12000},
            },
            {
                "step_id": 7,
                "timestamp": "2026-12-25T00:02:22+00:00",  # 10s after compaction drop 35K -> 14K
                "source": "agent",
                "model_name": "vnptai-hackathon-2026/v-swift",
                "metrics": {"prompt_tokens": 14000, "completion_tokens": 400, "cached_tokens": 5000},
            },
        ],
        "final_metrics": {
            "total_prompt_tokens": 86000,
            "total_completion_tokens": 2000,
            "total_cached_tokens": 30000,
            "extra": {"model_tier_counts": {"flash": 1, "swift": 3, "pro": 2}},
        },
    }
    (td1 / "agent" / "trajectory.json").write_text(json.dumps(traj1), encoding="utf-8")

    rep = profile_job_dir(job, spike_sec=45.0)
    assert rep["ok"] is True
    ov = rep["overall"]
    assert ov["n_trials"] == 1
    assert ov["n_turns"] == 5
    assert ov["n_cache_tokens"] == 30000
    assert ov["total_compactions"] == 1
    assert ov["spike_count"] == 2
    assert ov["spike_rate_pct"] == 40.0
    assert ov["avg_tokens_per_turn"] == 17600.0

    for bname in BUCKET_ORDER:
        assert rep["by_bucket"][bname]["n_turns"] == 1

    assert rep["by_tier"]["v-swift"]["overall"]["n_turns"] == 3
    assert rep["by_tier"]["v-swift"]["overall"]["spike_count"] == 0
    assert rep["by_tier"]["v-pro"]["overall"]["n_turns"] == 2
    assert rep["by_tier"]["v-pro"]["overall"]["spike_count"] == 2
    assert rep["by_tier"]["v-pro"]["by_bucket"]["20-30K"]["median_latency_sec"] == 50.0
    assert rep["by_tier"]["v-pro"]["by_bucket"]["30K+"]["median_latency_sec"] == 60.0

    md = render_context_profile_markdown(rep)
    assert "# Context & Latency Profile" in md
    assert "`0-5K`" in md and "`5-12K`" in md and "`12-20K`" in md and "`20-30K`" in md and "`30K+`" in md
    assert "`v-pro`" in md and "`v-swift`" in md and "n_cache_tokens" in md

    # Also verify summary JSON fallback mode works on real batch_b0002.json
    b2 = pathlib.Path("probes/results/batch_b0002.json")
    if b2.is_file():
        rep_b2 = profile_summary_json(b2)
        assert rep_b2["ok"] is True
        assert rep_b2["overall"]["n_trials"] == 100
        assert rep_b2["overall"]["total_tokens"] > 0


def test_pre_pack_audit_round2_models_network_429_checksum_and_artifacts(tmp_path: pathlib.Path):
    # 1. Model order validator
    ok_ord, tiers, _ = validate_round2_models_order(
        "vnptai-hackathon-2026/v-flash,vnptai-hackathon-2026/v-swift,vnptai-hackathon-2026/v-pro"
    )
    assert ok_ord is True and tiers == ["v-flash", "v-swift", "v-pro"]
    bad_ord, _, detail = validate_round2_models_order(
        "vnptai-hackathon-2026/v-swift,vnptai-hackathon-2026/v-flash,vnptai-hackathon-2026/v-pro"
    )
    assert bad_ord is False and "v-flash,v-swift,v-pro" in detail

    # 2. Job dir with wrong model order, external network call, unretried 429, and bad checksum
    job = tmp_path / "r2_job"
    td = _make_trial(
        job,
        "d1.ext.s0001__r1",
        task_name="d1.ext.s0001",
        job_id="r2_job",
        trajectory_obj={
            "schema_version": "ATIF-v1.8",
            "steps": [
                {
                    "step_id": 1,
                    "source": "agent",
                    "tool_calls": [
                        {
                            "tool_call_id": "c1",
                            "function_name": "run_shell",
                            "arguments": {"command": "curl -s http://shop.local:8080/api/items"},
                        },
                        {
                            "tool_call_id": "c2",
                            "function_name": "run_shell",
                            "arguments": {"command": "curl -s https://pypi.org/simple/openpyxl/ && pip install openpyxl"},
                        },
                    ],
                }
            ],
        },
    )
    (td / "result.json").write_text(
        json.dumps(
            {
                "task_name": "d1.ext.s0001",
                "job_id": "r2_job",
                "exception_info": {"exception_type": "RateLimitError", "exception_message": "HTTP 429"},
            }
        ),
        encoding="utf-8",
    )

    # Checksums test: valid first, then tampered
    traj_rel = "d1.ext.s0001__r1/agent/trajectory.json"
    real_sha = compute_sha256(td / "agent" / "trajectory.json")
    (job / "CHECKSUMS.json").write_text(json.dumps({traj_rel: real_sha}), encoding="utf-8")

    # Default mode: external network & 429 are warnings, model order mismatch explicitly passed is error
    res_warn = audit_job_dir(job)
    assert res_warn["ok"] is True
    assert any("EXTERNAL_NETWORK_CALL" in w for w in res_warn["warnings"])
    assert any("UNRETRIED_429_OR_TIMEOUT" in w for w in res_warn["warnings"])
    assert res_warn["round2_checks"]["checksums"]["checked"] == 1

    # Strict Round 2 mode promotes all 3 to errors
    res_r2 = audit_job_dir(
        job,
        round2=True,
        models_csv="vnptai-hackathon-2026/v-swift,vnptai-hackathon-2026/v-flash,vnptai-hackathon-2026/v-pro",
    )
    assert res_r2["ok"] is False
    assert any("ROUND2_MODEL_ORDER_MISMATCH" in e for e in res_r2["errors"])
    assert any("EXTERNAL_NETWORK_CALL" in e for e in res_r2["errors"])
    assert any("UNRETRIED_429_OR_TIMEOUT" in e for e in res_r2["errors"])

    # Tampered checksum -> CHECKSUM_MISMATCH error
    (job / "CHECKSUMS.json").write_text(json.dumps({traj_rel: "0" * 64}), encoding="utf-8")
    res_cs = audit_job_dir(job)
    assert res_cs["ok"] is False
    assert any("CHECKSUM_MISMATCH" in e for e in res_cs["errors"])

    # 3. Round 2 artifacts: code.zip & image.tar.gz
    code_zip = tmp_path / "code.zip"
    with zipfile.ZipFile(code_zip, "w") as zf:
        zf.writestr("submission.json", json.dumps({"agent_import_path": "track2_harness.agent:VNPTAgent"}))
        zf.writestr("track2_harness/__init__.py", "")
        zf.writestr("Dockerfile", "FROM python:3.12-slim\nWORKDIR /harness\n")
        zf.writestr("pyproject.toml", "harbor==0.27.0\n")
        zf.writestr("README.md", "# Build\n")
        zf.writestr("bao_cao_ky_thuat.pdf", b"%PDF-1.4\n")

    img_gz = tmp_path / "image.tar.gz"
    img_gz.write_bytes(b"\x1f\x8b\x08\x00dummy-gzip-content")

    art_ok = audit_round2_artifacts(
        code_zip=code_zip,
        image_tar_gz=img_gz,
        models_csv="vnptai-hackathon-2026/v-flash,vnptai-hackathon-2026/v-swift,vnptai-hackathon-2026/v-pro",
    )
    assert art_ok["ok"] is True
    assert len(art_ok["sha256"]["code.zip"]) == 64
    assert len(art_ok["sha256"]["image.tar.gz"]) == 64

    # Forbidden .env in code.zip + invalid gzip header -> ok=False
    bad_zip = tmp_path / "bad_code.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr(".env.team", "VNPTAI_API_KEY=sk-LEAKEDSECRETKEY1234567890")
    bad_img = tmp_path / "bad_image.tar.gz"
    bad_img.write_bytes(b"NOT_GZIP")
    art_bad = audit_round2_artifacts(code_zip=bad_zip, image_tar_gz=bad_img)
    assert art_bad["ok"] is False
    assert any("FORBIDDEN_FILE_IN_CODE_ZIP" in e for e in art_bad["errors"])
    assert any("MISSING_SUBMISSION_JSON" in e for e in art_bad["errors"])
    assert any("INVALID_IMAGE_GZIP" in e for e in art_bad["errors"])


def test_pre_pack_audit_ignores_docker_ip_xml_ns_and_shell_vars(tmp_path: pathlib.Path):
    # 1. Private Docker IPs, XML schema namespaces, regex-escaped localhost, and shell var URLs -> 0 findings
    safe_cmds = [
        "curl -s http://172.25.0.3:8080/api",
        "python3 -c \"ns = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'\"",
        r"grep -E 'http://127\.0\.0\.1:8090' /etc/app.conf",
        'curl -s http://$ip:8080/x',
        'for i in 2 3; do curl -s http://172.25.0.$i:8080/; done',
    ]
    safe_traj = {
        "schema_version": "ATIF-v1.8",
        "steps": [
            {
                "step_id": idx + 1,
                "source": "agent",
                "tool_calls": [
                    {
                        "tool_call_id": f"c{idx + 1}",
                        "function_name": "run_shell",
                        "arguments": {"command": cmd},
                    }
                ],
            }
            for idx, cmd in enumerate(safe_cmds)
        ],
    }
    assert scan_external_network_in_trajectory(safe_traj) == []

    job_safe = tmp_path / "r2_safe_net"
    _make_trial(
        job_safe,
        "d1.safe.s0001__r1",
        task_name="d1.safe.s0001",
        job_id="r2_safe_net",
        trajectory_obj=safe_traj,
    )
    res_safe = audit_job_dir(job_safe, round2=True)
    assert res_safe["ok"] is True
    assert res_safe["round2_checks"]["external_network_calls"] == {}
    assert not any("EXTERNAL_NETWORK_CALL" in e for e in res_safe["errors"])
    assert not any("EXTERNAL_NETWORK_CALL" in w for w in res_safe["warnings"])

    # 2. External PyPI URL & online pip install MUST still be caught strictly
    bad_traj = {
        "schema_version": "ATIF-v1.8",
        "steps": [
            {
                "step_id": 1,
                "source": "agent",
                "tool_calls": [
                    {
                        "tool_call_id": "c_ext",
                        "function_name": "run_shell",
                        "arguments": {"command": "curl -s https://pypi.org/simple/openpyxl/"},
                    },
                    {
                        "tool_call_id": "c_pip",
                        "function_name": "run_shell",
                        "arguments": {"command": "pip install openpyxl"},
                    },
                ],
            }
        ],
    }
    findings = scan_external_network_in_trajectory(bad_traj)
    assert any("pypi.org" in f for f in findings)
    assert any("online_pkg:pip install" in f for f in findings)

    job_bad = tmp_path / "r2_bad_net"
    _make_trial(
        job_bad,
        "d1.bad.s0001__r1",
        task_name="d1.bad.s0001",
        job_id="r2_bad_net",
        trajectory_obj=bad_traj,
    )
    res_bad = audit_job_dir(job_bad, round2=True)
    assert res_bad["ok"] is False
    assert any("EXTERNAL_NETWORK_CALL" in e for e in res_bad["errors"])
    assert "d1.bad.s0001__r1" in res_bad["round2_checks"]["external_network_calls"]


def test_triage_skips_output_files_zero_on_gui_form_only_tasks(tmp_path: pathlib.Path):
    job = tmp_path / "smoke6_gui_form"

    # 1. X11 form-only task (even with .pdf/.xlsx input files in Turn 0 tree) -> NO output_files_zero flag
    traj_x11_form = {
        "schema_version": "ATIF-v1.8",
        "steps": [
            {
                "step_id": 1,
                "source": "user",
                "message": (
                    "=== NHIỆM VỤ ===\n"
                    "Mở ứng dụng quản lý kho trên màn hình, đối chiếu phiếu nhập và bấm Xác nhận trên form "
                    "(lưu trong phần mềm; không cần ghi file nào vào `/app/output/`).\n\n"
                    "=== ẢNH CHỤP MÔI TRƯỜNG (TURN 0) ===\n"
                    "cwd=/app | gui_mode=x11 | session_cookie=False | reachable_services=[]\n"
                    "Cây thư mục /app:\n/app/ (2 files, 0 dirs)\n  phieu_nhap.pdf (12 KB)\n  kho.xlsx (8 KB)\n"
                ),
            },
            {
                "step_id": 2,
                "source": "agent",
                "model_name": "vnptai-hackathon-2026/v-pro",
                "tool_calls": [
                    {"tool_call_id": "g1", "function_name": "gui_action", "arguments": {"action": "click", "x_norm": 500, "y_norm": 500}},
                    {"tool_call_id": "f1", "function_name": "finish_task", "arguments": {"summary": "Đã bấm xác nhận trên form"}},
                ],
                "observation": {
                    "results": [
                        {"source_call_id": "g1", "content": "mode=x11 ok"},
                        {"source_call_id": "f1", "content": "[finish_verify ok=True]\nOUTPUT_FILES=0"},
                    ]
                },
            },
        ],
        "final_metrics": {"extra": {"finished": True, "stop_reason": "finished", "pre_finish_audit_used": True}},
    }
    _make_trial(
        job,
        "d4.doi-chieu-nhap-kho.s0100__t1",
        task_name="d4.doi-chieu-nhap-kho.s0100",
        job_id="smoke6",
        trajectory_obj=traj_x11_form,
    )

    # 2. HTTP GUI form-only task -> NO output_files_zero flag
    traj_http_form = {
        "schema_version": "ATIF-v1.8",
        "steps": [
            {
                "step_id": 1,
                "source": "user",
                "message": (
                    "=== NHIỆM VỤ ===\n"
                    "Duyệt đơn nghỉ phép hợp lệ trực tiếp trên cổng nhân sự trong trình duyệt "
                    "(việc ghi file ra đĩa (kể cả vào `/app/output/`) không được chấm, không cần ghi gì ở đó).\n\n"
                    "=== ẢNH CHỤP MÔI TRƯỜNG (TURN 0) ===\n"
                    "cwd=/app | gui_mode=http | reachable_services=['gui.local:8000']\n"
                ),
            },
            {
                "step_id": 2,
                "source": "agent",
                "model_name": "vnptai-hackathon-2026/v-pro",
                "tool_calls": [
                    {"tool_call_id": "f1", "function_name": "finish_task", "arguments": {"summary": "Approved on web UI"}},
                ],
                "observation": {
                    "results": [{"source_call_id": "f1", "content": "[finish_verify ok=True]\nOUTPUT_FILES=0"}]
                },
            },
        ],
        "final_metrics": {"extra": {"finished": True, "stop_reason": "finished", "pre_finish_audit_used": True}},
    }
    _make_trial(
        job,
        "d6.duyet-nghi-phep.s0102__t2",
        task_name="d6.duyet-nghi-phep.s0102",
        job_id="smoke6",
        trajectory_obj=traj_http_form,
    )

    # 3. X11 GUI task that EXPLICITLY asks to save /app/output/hoa_don.json -> MUST flag output_files_zero
    traj_x11_needs_file = {
        "schema_version": "ATIF-v1.8",
        "steps": [
            {
                "step_id": 1,
                "source": "user",
                "message": (
                    "=== NHIỆM VỤ ===\n"
                    "Tra cứu hóa đơn trên ứng dụng rồi lưu kết quả vào `/app/output/hoa_don.json`.\n\n"
                    "=== ẢNH CHỤP MÔI TRƯỜNG (TURN 0) ===\n"
                    "cwd=/app | gui_mode=x11 | reachable_services=[]\n"
                ),
            },
            {
                "step_id": 2,
                "source": "agent",
                "model_name": "vnptai-hackathon-2026/v-pro",
                "tool_calls": [
                    {"tool_call_id": "f1", "function_name": "finish_task", "arguments": {"summary": "done"}},
                ],
                "observation": {
                    "results": [{"source_call_id": "f1", "content": "[finish_verify ok=True]\nOUTPUT_FILES=0"}]
                },
            },
        ],
        "final_metrics": {"extra": {"finished": True, "stop_reason": "finished", "pre_finish_audit_used": True}},
    }
    _make_trial(
        job,
        "d4.xuat-hoa-don.s0199__t3",
        task_name="d4.xuat-hoa-don.s0199",
        job_id="smoke6",
        trajectory_obj=traj_x11_needs_file,
    )

    # 4. Non-GUI file-output task with OUTPUT_FILES=0 -> MUST flag output_files_zero
    traj_non_gui_file = {
        "schema_version": "ATIF-v1.8",
        "steps": [
            {
                "step_id": 1,
                "source": "user",
                "message": (
                    "=== NHIỆM VỤ ===\n"
                    "Tổng hợp báo cáo và xuất file `/app/output/summary.csv`.\n\n"
                    "=== ẢNH CHỤP MÔI TRƯỜNG (TURN 0) ===\n"
                    "cwd=/app | gui_mode=none | reachable_services=[]\n"
                ),
            },
            {
                "step_id": 2,
                "source": "agent",
                "model_name": "vnptai-hackathon-2026/v-swift",
                "tool_calls": [
                    {"tool_call_id": "f1", "function_name": "finish_task", "arguments": {"summary": "done"}},
                ],
                "observation": {
                    "results": [{"source_call_id": "f1", "content": "[finish_verify ok=True]\nOUTPUT_FILES=0"}]
                },
            },
        ],
        "final_metrics": {"extra": {"finished": True, "stop_reason": "finished", "pre_finish_audit_used": True}},
    }
    _make_trial(
        job,
        "d2.tong-hop.s0100__t4",
        task_name="d2.tong-hop.s0100",
        job_id="smoke6",
        trajectory_obj=traj_non_gui_file,
    )

    # 5. Non-GUI pure HTTP mutation task (no output file requested, POST executed) -> NO output_files_zero
    traj_http_only = {
        "schema_version": "ATIF-v1.8",
        "steps": [
            {
                "step_id": 1,
                "source": "user",
                "message": (
                    "=== NHIỆM VỤ ===\n"
                    "Hoàn tiền các đơn hợp lệ trên shop.local và gửi email thông báo.\n\n"
                    "=== ẢNH CHỤP MÔI TRƯỜNG (TURN 0) ===\n"
                    "cwd=/app | gui_mode=none | session_cookie=True | reachable_services=['shop.local:8080']\n"
                ),
            },
            {
                "step_id": 2,
                "source": "agent",
                "model_name": "vnptai-hackathon-2026/v-pro",
                "tool_calls": [
                    {"tool_call_id": "s1", "function_name": "run_shell", "arguments": {"command": "curl -X POST http://shop.local:8080/refund/1 -d 'ok=1'"}},
                    {"tool_call_id": "f1", "function_name": "finish_task", "arguments": {"summary": "refunded"}},
                ],
                "observation": {
                    "results": [
                        {"source_call_id": "s1", "content": "[exit_code=0]\n{\"ok\": true}"},
                        {"source_call_id": "f1", "content": "[finish_verify ok=True]\nOUTPUT_FILES=0"},
                    ]
                },
            },
        ],
        "final_metrics": {"extra": {"finished": True, "stop_reason": "finished", "pre_finish_audit_used": True}},
    }
    _make_trial(
        job,
        "d6.hoan-tien.s0100__t5",
        task_name="d6.hoan-tien.s0100",
        job_id="smoke6",
        trajectory_obj=traj_http_only,
    )

    rep = triage_job_dir(job)
    by_task = {t["task_name"]: t for t in rep["trials"]}
    assert "output_files_zero" not in by_task["d4.doi-chieu-nhap-kho.s0100"]["group_b_flags"]
    assert by_task["d4.doi-chieu-nhap-kho.s0100"]["expects_output_files"] is False
    assert "output_files_zero" not in by_task["d6.duyet-nghi-phep.s0102"]["group_b_flags"]
    assert "output_files_zero" in by_task["d4.xuat-hoa-don.s0199"]["group_b_flags"]
    assert by_task["d4.xuat-hoa-don.s0199"]["expects_output_files"] is True
    assert "output_files_zero" in by_task["d2.tong-hop.s0100"]["group_b_flags"]
    assert "output_files_zero" not in by_task["d6.hoan-tien.s0100"]["group_b_flags"]
    assert rep["group_b_summary"]["output_files_zero"]["count"] == 2


def test_pre_pack_audit_accepts_bundled_openpyxl_wheels_in_round2(tmp_path: pathlib.Path):
    from track2_harness.offline_packages import get_bundled_wheels

    wheels = get_bundled_wheels()
    assert len(wheels) == 2
    assert sum(w.stat().st_size for w in wheels) < 350_000

    # 1. Round 2 code.zip containing real bundled wheels passes cleanly with 0 errors/warnings
    code_zip = tmp_path / "code.zip"
    with zipfile.ZipFile(code_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("submission.json", json.dumps({"agent_import_path": "track2_harness.agent:VNPTAgent"}))
        zf.writestr("Dockerfile", "FROM python:3.12-slim\nWORKDIR /harness\n")
        zf.writestr("pyproject.toml", '[project]\nname = "track2-harness"\n')
        zf.writestr("README.md", "# Harness\n")
        zf.writestr("bao_cao_ky_thuat.pdf", "%PDF-1.4\n")
        zf.writestr("track2_harness/__init__.py", "")
        for whl in wheels:
            zf.write(whl, arcname=f"track2_harness/vendor/wheels/{whl.name}")

    art = audit_round2_artifacts(
        code_zip=code_zip,
        models_csv="vnptai-hackathon-2026/v-flash,vnptai-hackathon-2026/v-swift,vnptai-hackathon-2026/v-pro",
    )
    assert art["ok"] is True
    assert art["errors"] == []
    assert art["warnings"] == []

    # 2. Trajectory using offline openpyxl via /tmp/.vnpt_pylibs passes --round2 cleanly
    job = tmp_path / "r2_openpyxl_job"
    traj = {
        "schema_version": "ATIF-v1.8",
        "steps": [
            {
                "step_id": 1,
                "source": "agent",
                "tool_calls": [
                    {
                        "tool_call_id": "c1",
                        "function_name": "run_shell",
                        "arguments": {
                            "command": "python3 -c \"import openpyxl; wb = openpyxl.load_workbook('/app/data.xlsx'); print(wb.sheetnames)\""
                        },
                    }
                ],
            }
        ],
    }
    _make_trial(
        job,
        "d2.max-theo-nhom.s0100__r1",
        task_name="d2.max-theo-nhom.s0100",
        job_id="r2_openpyxl_job",
        trajectory_obj=traj,
    )
    res = audit_job_dir(
        job,
        round2=True,
        models_csv="vnptai-hackathon-2026/v-flash,vnptai-hackathon-2026/v-swift,vnptai-hackathon-2026/v-pro",
    )
    assert res["ok"] is True
    assert res["errors"] == []
    assert res["round2_checks"]["external_network_calls"] == {}


def test_eval_compaction_cases_15_benchmark_and_ab_comparison(tmp_path: pathlib.Path):
    from eval.eval_compaction_cases import (
        DEFAULT_15_CASES,
        MANDATORY_CASES,
        compare_compaction_candidates,
        evaluate_candidate_on_job,
        extract_anchor_facts,
        render_compaction_eval_markdown,
        score_summary_retention,
    )

    assert len(DEFAULT_15_CASES) == 15
    assert set(MANDATORY_CASES) == {"d3.sua-cau-hinh.s0101", "d5.ho-so-du-thau.s0100"}
    assert set(MANDATORY_CASES).issubset(DEFAULT_15_CASES)

    job = tmp_path / "b0002_mock"
    traj_d3 = {
        "schema_version": "ATIF-v1.8",
        "steps": [
            {
                "step_id": 1,
                "source": "user",
                "message": "=== NHIỆM VỤ ===\nCập nhật cấu hình cho các mã YC-100, YC-101, YC-102 và ghi /app/output/config.json.",
            },
            {
                "step_id": 2,
                "source": "agent",
                "metrics": {"prompt_tokens": 18_000, "completion_tokens": 200},
                "tool_calls": [
                    {
                        "tool_call_id": "c1",
                        "function_name": "run_shell",
                        "arguments": {"command": "pdftotext /app/docs/scan_empty.pdf -"},
                    }
                ],
                "observation": {
                    "results": [
                        {
                            "source_call_id": "c1",
                            "content": (
                                "[exit_code=0 | full output: /tmp/run_shell_1_ab12.txt]\n"
                                "/app/docs/scan_empty.pdf: 0 chars (empty scanned PDF)\n"
                                "Found endpoint http://erp.local:8080/api/config/update for YC-100, YC-101, YC-102"
                            ),
                        }
                    ]
                },
            },
            {
                "step_id": 3,
                "source": "agent",
                "metrics": {"prompt_tokens": 9_000, "completion_tokens": 150},
                "tool_calls": [
                    {"tool_call_id": "c2", "function_name": "finish_task", "arguments": {"summary": "done"}}
                ],
                "observation": {"results": [{"source_call_id": "c2", "content": "VERIFY_OK"}]},
            },
        ],
    }
    traj_d5 = {
        "schema_version": "ATIF-v1.8",
        "steps": [
            {
                "step_id": 1,
                "source": "user",
                "message": "=== NHIỆM VỤ ===\nKiểm tra hồ sơ dự thầu loại GPKD, HDTT, CCNL và lưu /app/output/ho_so.json.",
            },
            {
                "step_id": 2,
                "source": "agent",
                "metrics": {"prompt_tokens": 22_000, "completion_tokens": 200},
                "tool_calls": [
                    {
                        "tool_call_id": "c1",
                        "function_name": "run_shell",
                        "arguments": {"command": "curl -s http://mail.local:8080/inbox"},
                    }
                ],
                "observation": {
                    "results": [
                        {
                            "source_call_id": "c1",
                            "content": (
                                "[exit_code=0 | full output: /tmp/run_shell_2_cd34.txt]\n"
                                "POST /api/bid/submit | files: /app/hs/GPKD_01.pdf, /app/hs/HDTT_02.pdf, /app/hs/CCNL_03.pdf"
                            ),
                        }
                    ]
                },
            },
            {
                "step_id": 3,
                "source": "agent",
                "metrics": {"prompt_tokens": 10_000, "completion_tokens": 120},
                "tool_calls": [
                    {"tool_call_id": "c2", "function_name": "finish_task", "arguments": {"summary": "done"}}
                ],
                "observation": {"results": [{"source_call_id": "c2", "content": "VERIFY_OK"}]},
            },
        ],
    }
    _make_trial(job, "d3.sua-cau-hinh.s0101__t1", task_name="d3.sua-cau-hinh.s0101", job_id="b0002", trajectory_obj=traj_d3)
    _make_trial(job, "d5.ho-so-du-thau.s0100__t2", task_name="d5.ho-so-du-thau.s0100", job_id="b0002", trajectory_obj=traj_d5)

    anchors_d3 = extract_anchor_facts(traj_d3["steps"], cutoff_index=2)
    assert {"YC-100", "YC-101", "YC-102"}.issubset(set(anchors_d3["business_ids"]))
    assert "/app/output/config.json" in anchors_d3["app_paths"]
    assert "/tmp/run_shell_1_ab12.txt" in anchors_d3["tmp_paths"]
    assert "/app/docs/scan_empty.pdf" in anchors_d3["empty_or_failed_pdfs"]
    assert "http://erp.local:8080/api/config/update" in anchors_d3["http_endpoints"]

    summaries_tam = {
        "d3.sua-cau-hinh.s0101": (
            "PINNED: YC-100, YC-101, YC-102; /app/output/config.json; "
            "/app/docs/scan_empty.pdf empty; /tmp/run_shell_1_ab12.txt; "
            "http://erp.local:8080/api/config/update"
        ),
        "d5.ho-so-du-thau.s0100": (
            "PINNED: GPKD, HDTT, CCNL; /app/output/ho_so.json; "
            "/app/hs/GPKD_01.pdf /app/hs/HDTT_02.pdf /app/hs/CCNL_03.pdf; "
            "/tmp/run_shell_2_cd34.txt; http://mail.local:8080/inbox; /api/bid/submit"
        ),
    }
    summaries_lead = {
        "d3.sua-cau-hinh.s0101": "Checked some config files, need to write config.json",
        "d5.ho-so-du-thau.s0100": "Reviewed tl_100_01 and mail inbox, save /app/output/ho_so.json",
    }

    rep_a = evaluate_candidate_on_job(job, candidate_name="PR Tam", summaries_map=summaries_tam, cases=MANDATORY_CASES)
    rep_b = evaluate_candidate_on_job(job, candidate_name="PR #25 Lead", summaries_map=summaries_lead, cases=MANDATORY_CASES)
    assert rep_a["micro_retention_pct"] == 100.0
    assert rep_b["micro_retention_pct"] < 50.0

    # Also test pluggable callable mode (offline mock summarizer)
    rep_fn = evaluate_candidate_on_job(
        job,
        candidate_name="CallableMock",
        summarizer_fn=lambda task, msgs: summaries_tam[task],
        cases=MANDATORY_CASES,
    )
    assert rep_fn["micro_retention_pct"] == 100.0

    cmp = compare_compaction_candidates(rep_a, rep_b)
    assert cmp["summary"]["overall_winner"] == "PR Tam"
    assert cmp["summary"]["wins_a"] == 2
    assert cmp["summary"]["micro_delta_a_minus_b"] > 50.0
    md = render_compaction_eval_markdown(cmp)
    assert "PR Tam" in md and "PR #25 Lead" in md
    assert "d3.sua-cau-hinh.s0101" in md
    assert "d5.ho-so-du-thau.s0100" in md

    # Quick sanity on score_summary_retention edge case (0 facts -> 100%)
    empty_score = score_summary_retention({k: [] for k in anchors_d3}, "")
    assert empty_score["retention_pct"] == 100.0

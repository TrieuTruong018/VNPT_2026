"""Pre-pack audit script before running `track2 submit pack <batch_id>`.

Owner: Trần Cẩm Tú (@trancamtu3518) — branch: feat/eval-ops

Kiểm tra nhanh trước khi đóng gói zip nộp BTC:
1. Tổng dung lượng thô & ước lượng dung lượng nén zip (cảnh báo nếu > 180 MB, chặn cứng ở 200 MB).
2. Quét zero leak API key (`sk-...`, `VNPTAI_API_KEY=...`, `Bearer <token>` nhạy cảm).
3. Kiểm tra mỗi trial có đủ `agent/trajectory.json` và `result.json` hợp lệ.
4. Gọi `harbor.utils.trajectory_validator.TrajectoryValidator` khi có sẵn `harbor` (bọc `ImportError` để chạy được ngoài venv Harbor).
5. Kiểm tra rule BTC: không duplicate trial cùng 1 task, `job_id` đồng nhất giữa các trial, và cảnh báo chuỗi `data:image/...;base64,...` thô dài (>120 ký tự) trong `trajectory.json`.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
import zlib
from typing import Any

MAX_ZIP_BYTES = 200 * 10**6
WARN_BYTES = 180 * 10**6
SECRET_RE = re.compile(
    rb"(?:"
    rb"\bsk-[A-Za-z0-9_-]{16,}"
    rb"|VNPTAI_API_KEY\s*[:=]\s*['\"]?(?!<|YOUR_|REPLACE_|REDACTED|EXAMPLE)[A-Za-z0-9._-]{16,}"
    rb"|(?i:\bBearer\s+(?!<|YOUR_|REPLACE_|REDACTED|EXAMPLE|DUMMY|TEST_)[A-Za-z0-9._~+/=-]{24,})"
    rb")"
)
BASE64_IMAGE_RE = re.compile(r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]{120,}")
_ZIP_ENTRY_OVERHEAD = 128
_LARGE_FILE_BYTES = 20 * 10**6
_SCAN_CHUNK_BYTES = 4 * 1024 * 1024
_SCAN_OVERLAP_BYTES = 256


def _scan_and_estimate_zip_size(path: pathlib.Path, file_size: int) -> tuple[bool, int]:
    """Scan file for secrets and estimate compressed size without large RAM spikes."""
    if file_size <= _LARGE_FILE_BYTES:
        data = path.read_bytes()
        has_secret = bool(SECRET_RE.search(data))
        return has_secret, len(zlib.compress(data, level=1)) + _ZIP_ENTRY_OVERHEAD

    has_secret = False
    compressor = zlib.compressobj(level=1)
    comp_len = 0
    prev_tail = b""
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(_SCAN_CHUNK_BYTES)
            if not chunk:
                break
            if not has_secret:
                window = prev_tail + chunk
                if SECRET_RE.search(window):
                    has_secret = True
                prev_tail = window[-_SCAN_OVERLAP_BYTES:]
            comp_len += len(compressor.compress(chunk))
    comp_len += len(compressor.flush())
    return has_secret, comp_len + _ZIP_ENTRY_OVERHEAD


def validate_trajectory_with_harbor(trajectory_path: pathlib.Path) -> tuple[bool | None, list[str]]:
    """Validate an ATIF trajectory via Harbor's `TrajectoryValidator` if installed.

    Returns ``(None, [])`` when ``harbor`` is not installed in the current environment,
    ``(True, [])`` when valid, or ``(False, errors)`` when validation fails.
    """
    try:
        from harbor.utils.trajectory_validator import TrajectoryValidator
    except ImportError:
        return None, []

    try:
        validator = TrajectoryValidator()
        is_valid = bool(validator.validate(str(trajectory_path)))
        if is_valid:
            return True, []
        if hasattr(validator, "get_errors") and callable(validator.get_errors):
            raw_errors = validator.get_errors()
        else:
            raw_errors = getattr(validator, "errors", [])
        errs = [str(e) for e in (raw_errors or ["validation failed"])]
        return False, errs
    except Exception as exc:
        return False, [f"{type(exc).__name__}: {exc}"]


def _extract_task_name(trial_dir: pathlib.Path, res_obj: dict[str, Any] | None) -> str:
    if isinstance(res_obj, dict) and res_obj.get("task_name"):
        return str(res_obj["task_name"]).strip().split("/")[-1]
    prefix, sep, _ = trial_dir.name.rpartition("__")
    return prefix if (sep and prefix) else trial_dir.name


def _extract_job_id(
    res_obj: dict[str, Any] | None,
    trial_dir: pathlib.Path | None = None,
) -> str | None:
    if isinstance(res_obj, dict):
        val = res_obj.get("job_id")
        if not val and isinstance(res_obj.get("config"), dict):
            val = res_obj["config"].get("job_id")
        if val is not None:
            s = str(val).strip()
            if s:
                return s
    if trial_dir is not None:
        cfg_path = trial_dir / "config.json"
        if cfg_path.is_file():
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(cfg, dict) and cfg.get("job_id") is not None:
                    s = str(cfg["job_id"]).strip()
                    if s:
                        return s
            except (OSError, ValueError):
                pass
    return None


def audit_job_dir(
    job_dir: pathlib.Path,
    *,
    max_zip_bytes: int | None = None,
    warn_bytes: int | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    total_bytes = 0
    estimated_zip_bytes = 0
    leaks: list[str] = []

    effective_max = MAX_ZIP_BYTES if max_zip_bytes is None else max_zip_bytes
    effective_warn = WARN_BYTES if warn_bytes is None else warn_bytes

    if not job_dir.is_dir():
        return {
            "ok": False,
            "errors": [f"Job dir not found: {job_dir}"],
            "warnings": [],
            "total_bytes": 0,
            "total_mb": 0.0,
            "estimated_zip_bytes": 0,
            "estimated_zip_mb": 0.0,
            "n_trials": 0,
            "unique_tasks": 0,
            "duplicate_tasks": {},
            "job_ids": [],
            "harbor_validator_available": False,
        }

    for p in sorted(f for f in job_dir.rglob("*") if f.is_file()):
        try:
            sz = p.stat().st_size
            has_secret, est_bytes = _scan_and_estimate_zip_size(p, sz)
        except OSError as exc:
            errors.append(f"UNREADABLE_FILE: {p.relative_to(job_dir)}: {exc}")
            continue
        total_bytes += sz
        if has_secret:
            leaks.append(str(p.relative_to(job_dir)))
        estimated_zip_bytes += est_bytes

    if leaks:
        errors.append(f"POTENTIAL_API_KEY_LEAK: {leaks[:5]}")
    if total_bytes > effective_max or estimated_zip_bytes > effective_max:
        errors.append(
            f"TOO_LARGE: raw size {total_bytes / 1e6:.1f} MB "
            f"(est. zip {estimated_zip_bytes / 1e6:.1f} MB) > {effective_max / 1e6:.0f} MB limit"
        )
    elif total_bytes > effective_warn or estimated_zip_bytes > effective_warn:
        warnings.append(
            f"NEAR_LIMIT: raw size {total_bytes / 1e6:.1f} MB "
            f"(est. zip {estimated_zip_bytes / 1e6:.1f} MB) > {effective_warn / 1e6:.0f} MB"
        )

    trials = sorted(p for p in job_dir.iterdir() if p.is_dir() and not p.name.startswith("."))
    task_to_trials: dict[str, list[str]] = {}
    job_id_to_trials: dict[str, list[str]] = {}
    missing_job_id_trials: list[str] = []
    harbor_available = False

    for td in trials:
        res_path = td / "result.json"
        res_obj: dict[str, Any] | None = None
        if not res_path.is_file():
            warnings.append(f"MISSING_RESULT_JSON: {td.name}")
        else:
            try:
                parsed = json.loads(res_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    res_obj = parsed
                else:
                    errors.append(f"CORRUPT_RESULT_JSON: {td.name}")
            except Exception:
                errors.append(f"CORRUPT_RESULT_JSON: {td.name}")

        task_name = _extract_task_name(td, res_obj)
        task_to_trials.setdefault(task_name, []).append(td.name)

        job_id = _extract_job_id(res_obj, td)
        if job_id:
            job_id_to_trials.setdefault(job_id, []).append(td.name)
        elif res_obj is not None:
            missing_job_id_trials.append(td.name)

        tp = td / "agent" / "trajectory.json"
        if not tp.is_file():
            warnings.append(f"MISSING_TRAJECTORY: {td.name}")
        else:
            try:
                raw_text = tp.read_text(encoding="utf-8")
            except Exception:
                errors.append(f"CORRUPT_TRAJECTORY_JSON: {td.name}")
                continue

            b64_matches = BASE64_IMAGE_RE.findall(raw_text)
            if b64_matches:
                max_len = max(len(m) for m in b64_matches)
                warnings.append(
                    f"RAW_BASE64_IMAGE_IN_TRAJECTORY: {td.name} "
                    f"({len(b64_matches)} match(es), max {max_len} chars)"
                )

            try:
                obj = json.loads(raw_text)
            except Exception:
                errors.append(f"CORRUPT_TRAJECTORY_JSON: {td.name}")
                continue

            if not isinstance(obj, dict) or not isinstance(obj.get("steps"), list):
                errors.append(f"INVALID_TRAJECTORY_SHAPE: {td.name}")
                continue

            val_ok, val_errors = validate_trajectory_with_harbor(tp)
            if val_ok is not None:
                harbor_available = True
            if val_ok is False:
                detail = "; ".join(val_errors[:3])
                errors.append(f"ATIF_VALIDATION_FAILED: {td.name}: {detail}")

    duplicate_tasks = {
        task: tnames for task, tnames in sorted(task_to_trials.items()) if len(tnames) > 1
    }
    for task, tnames in duplicate_tasks.items():
        errors.append(
            f"DUPLICATE_TASK_TRIAL: {task} has {len(tnames)} trials ({', '.join(tnames)})"
        )

    if not trials:
        errors.append("NO_TRIALS: job directory contains no trial subdirectories")

    top_job_id: str | None = None
    top_res_path = job_dir / "result.json"
    if top_res_path.is_file():
        try:
            top_obj = json.loads(top_res_path.read_text(encoding="utf-8"))
            if isinstance(top_obj, dict) and top_obj.get("id") is not None:
                top_job_id = str(top_obj["id"]).strip() or None
        except (OSError, ValueError):
            warnings.append("UNREADABLE_JOB_RESULT_JSON: result.json")

    if top_job_id and job_id_to_trials and set(job_id_to_trials.keys()) != {top_job_id}:
        ids_summary = ", ".join(
            f"{jid} ({len(tnames)})" for jid, tnames in sorted(job_id_to_trials.items())
        )
        errors.append(
            f"INCONSISTENT_JOB_ID: job result.json id={top_job_id} does not match trial job_ids ({ids_summary})"
        )
    elif len(job_id_to_trials) > 1:
        ids_summary = ", ".join(
            f"{jid} ({len(tnames)})" for jid, tnames in sorted(job_id_to_trials.items())
        )
        errors.append(
            f"INCONSISTENT_JOB_ID: found {len(job_id_to_trials)} distinct job_ids ({ids_summary})"
        )
    elif trials and len(job_id_to_trials) == 0:
        errors.append("MISSING_JOB_ID: no trial contains a valid job_id")
    elif len(job_id_to_trials) == 1 and missing_job_id_trials:
        warnings.append(
            f"PARTIAL_MISSING_JOB_ID: {len(missing_job_id_trials)} trial(s) lack job_id "
            f"({', '.join(missing_job_id_trials[:5])})"
        )

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "total_bytes": total_bytes,
        "total_mb": round(total_bytes / 1e6, 2),
        "estimated_zip_bytes": estimated_zip_bytes,
        "estimated_zip_mb": round(estimated_zip_bytes / 1e6, 2),
        "n_trials": len(trials),
        "unique_tasks": len(task_to_trials),
        "duplicate_tasks": duplicate_tasks,
        "job_ids": sorted(job_id_to_trials),
        "harbor_validator_available": harbor_available,
    }


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("job_dir", type=pathlib.Path)
    args = ap.parse_args()
    res = audit_job_dir(args.job_dir)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

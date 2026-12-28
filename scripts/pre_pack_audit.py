"""Pre-pack audit script before running `track2 submit pack <batch_id>` and Round 2 submission.

Owner: Trần Cẩm Tú (@trancamtu3518) — branch: feat/eval-round2-profiler

Kiểm tra nhanh trước khi đóng gói zip nộp BTC (Vòng 1 & chuẩn Vòng 2 — PR #18):
1. Tổng dung lượng thô & ước lượng dung lượng nén zip (cảnh báo nếu > 180 MB, chặn cứng ở 200 MB).
2. Quét zero leak API key (`sk-...`, `VNPTAI_API_KEY=...`, `Bearer <token>` nhạy cảm) trên MỌI file (kể cả > 20 MB) bằng đọc stream chunk 4 MiB gối đầu 256 byte.
3. Kiểm tra mỗi trial có đủ `agent/trajectory.json`, `result.json` hợp lệ và có ít nhất 1 trial (`NO_TRIALS`).
4. Gọi `harbor.utils.trajectory_validator.TrajectoryValidator` khi có sẵn `harbor` (bọc `ImportError` để chạy được ngoài venv Harbor).
5. Kiểm tra rule BTC: không duplicate trial cùng 1 task, bắt buộc có `job_id` đồng nhất giữa các trial (đọc từ `result.json`, `trial/config.json` và đối chiếu `job/result.json["id"]`), và cảnh báo chuỗi `data:image/...;base64,...` thô dài (>120 ký tự) trong `trajectory.json`.
6. Gia cố chuẩn Round 2 (PR #18):
   - Kiểm thứ tự model `v-flash,v-swift,v-pro`.
   - Quét dấu hiệu URL / network ngoài (ngoài `*.local`, `localhost` & LLM gateway) và lệnh `pip install`/`apt-get` online.
   - Cảnh báo lỗi `429` / timeout không retry (Vòng 2 BTC không tự retry lỗi này).
   - Kiểm tra checksum `sha256` (`CHECKSUMS.json` và artifact `code.zip <= 1 GB` / `image.tar.gz <= 2 GB`).
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import pathlib
import re
import sys
import urllib.parse
import zipfile
import zlib
from typing import Any

MAX_ZIP_BYTES = 200 * 10**6
WARN_BYTES = 180 * 10**6
MAX_CODE_ZIP_BYTES = 1_000 * 10**6
MAX_IMAGE_TAR_GZ_BYTES = 2_000 * 10**6
ROUND2_MODEL_ORDER = ("v-flash", "v-swift", "v-pro")
STREAM_CHUNK_BYTES = 4 * 1024 * 1024  # 4 MiB chunks
STREAM_OVERLAP_BYTES = 256
SECRET_RE = re.compile(
    rb"(?:"
    rb"\bsk-[A-Za-z0-9_-]{16,}"
    rb"|VNPTAI_API_KEY\s*[:=]\s*['\"]?(?!<|YOUR_|REPLACE_|REDACTED|EXAMPLE)[A-Za-z0-9._-]{16,}"
    rb"|(?i:\bBearer\s+(?!<|YOUR_|REPLACE_|REDACTED|EXAMPLE|DUMMY|TEST_)[A-Za-z0-9._~+/=-]{24,})"
    rb")"
)
BASE64_IMAGE_RE = re.compile(r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]{120,}")
_SHELL_URL_RE = re.compile(r"https?://[^\s'\"`<>()]+", re.IGNORECASE)
_ONLINE_PKG_RE = re.compile(
    r"(?:\bpip3?\s+install\b(?![^\n]*--no-index)|\bapt-get\s+(?:update|install)\b|\bnpm\s+install\b)",
    re.IGNORECASE,
)
_UNRETRIED_429_TIMEOUT_EXC_TYPES = frozenset(
    {
        "ratelimiterror",
        "apitimeouterror",
        "agenttimeouterror",
        "timeouterror",
        "serviceunavailableerror",
        "apiconnectionerror",
    }
)
_HTTP_429_OR_TIMEOUT_MSG_RE = re.compile(
    r"(?:(?:http[/\s]*|status[=:\s]+|code[=:\s]+)429\b|rate\s*limit|timed\s*out|\btimeout\b)",
    re.IGNORECASE,
)
_ALLOWED_NET_HOSTS = frozenset(
    {
        "localhost",
        "127.0.0.1",
        "0.0.0.0",
        "::1",
        "host.docker.internal",
        "api.genai.vnpt.vn",
        "example.com",
        "example.org",
        "example.net",
    }
)
_ALLOWED_XML_SCHEMA_HOSTS = frozenset(
    {
        "schemas.openxmlformats.org",
        "schemas.microsoft.com",
        "www.w3.org",
        "purl.org",
    }
)
_FORBIDDEN_CODE_ZIP_PARTS = (".env", ".env.team", "api-keys.json", "api_keys.json")
_ZIP_ENTRY_OVERHEAD = 128


def compute_sha256(path: pathlib.Path, *, chunk_bytes: int = STREAM_CHUNK_BYTES) -> str:
    """Compute SHA-256 hex digest of a file using bounded-RAM chunked reads."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_bytes)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_model_tier(name: str) -> str:
    low = name.strip().lower()
    if "/" in low:
        low = low.rsplit("/", 1)[-1]
    if "flash" in low:
        return "v-flash"
    if "swift" in low:
        return "v-swift"
    if "pro" in low:
        return "v-pro"
    return low


def validate_round2_models_order(models_csv: str) -> tuple[bool, list[str], str]:
    """Verify `VNPTAI_MODELS` matches Round 2 order: `v-flash,v-swift,v-pro`."""
    raw_items = [item.strip() for item in str(models_csv or "").split(",") if item.strip()]
    tiers = [_normalize_model_tier(item) for item in raw_items]
    ok = tuple(tiers) == ROUND2_MODEL_ORDER
    if ok:
        return True, tiers, ""
    return (
        False,
        tiers,
        f"expected {','.join(ROUND2_MODEL_ORDER)}, got {','.join(tiers) or '(empty)'}",
    )


def _is_allowed_network_host(host: str) -> bool:
    h = host.strip().lower().strip("[]")
    if not h:
        return True
    if "$" in h:
        return True
    if "\\" in h:
        unescaped = h.replace("\\.", ".")
        if "\\" in unescaped:
            return True
        h = unescaped
    if (
        h in _ALLOWED_NET_HOSTS
        or h in _ALLOWED_XML_SCHEMA_HOSTS
        or h.endswith(".local")
        or h.endswith(".vnpt.vn")
    ):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local)


def scan_external_network_in_trajectory(traj_obj: dict[str, Any]) -> list[str]:
    """Scan `run_shell` commands in a trajectory for external URLs or online installs."""
    findings: list[str] = []
    seen: set[str] = set()
    for step in traj_obj.get("steps") or []:
        if not isinstance(step, dict):
            continue
        for tc in step.get("tool_calls") or []:
            if not isinstance(tc, dict) or tc.get("function_name") != "run_shell":
                continue
            args = tc.get("arguments")
            if not isinstance(args, dict):
                continue
            cmd = str(args.get("command") or "")
            if not cmd:
                continue
            for url in _SHELL_URL_RE.findall(cmd):
                cleaned = url.rstrip(".,;'\")}")
                scheme_idx = cleaned.find("://")
                if scheme_idx != -1:
                    after_scheme = cleaned[scheme_idx + 3 :]
                    authority = re.split(r"[/?#]", after_scheme, maxsplit=1)[0]
                    if "$" in authority:
                        continue
                try:
                    parsed = urllib.parse.urlsplit(cleaned)
                    host = (parsed.hostname or "").lower()
                except ValueError:
                    continue
                if host and not _is_allowed_network_host(host):
                    marker = f"url:{host}"
                    if marker not in seen:
                        seen.add(marker)
                        findings.append(cleaned[:140])
            pkg_match = _ONLINE_PKG_RE.search(cmd)
            if pkg_match:
                tok = pkg_match.group(0).strip()
                marker = f"pkg:{tok.lower()}"
                if marker not in seen:
                    seen.add(marker)
                    findings.append(f"online_pkg:{tok}")
    return findings


def _extract_models_csv_from_obj(obj: dict[str, Any] | None) -> str | None:
    if not isinstance(obj, dict):
        return None
    for key in ("VNPTAI_MODELS", "vnptai_models", "models"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, list) and val:
            return ",".join(str(x).strip() for x in val if str(x).strip())
    for nested_key in ("env", "extra", "agent", "config", "kwargs"):
        sub = obj.get(nested_key)
        if isinstance(sub, dict):
            found = _extract_models_csv_from_obj(sub)
            if found:
                return found
    return None


def _verify_checksums_file(job_dir: pathlib.Path, errors: list[str]) -> dict[str, Any]:
    """Verify `CHECKSUMS.json` inside `job_dir` when present."""
    cs_path = job_dir / "CHECKSUMS.json"
    if not cs_path.is_file():
        return {"checked": 0, "mismatches": []}
    try:
        raw = json.loads(cs_path.read_text(encoding="utf-8"))
    except Exception as exc:
        errors.append(f"CORRUPT_CHECKSUMS_JSON: {exc}")
        return {"checked": 0, "mismatches": ["CHECKSUMS.json"]}
    entries = raw.get("files") if isinstance(raw, dict) and isinstance(raw.get("files"), dict) else raw
    if not isinstance(entries, dict):
        errors.append("CORRUPT_CHECKSUMS_JSON: expected dict mapping path -> sha256")
        return {"checked": 0, "mismatches": ["CHECKSUMS.json"]}

    checked = 0
    mismatches: list[str] = []
    for rel_path, expected in sorted(entries.items()):
        if not isinstance(expected, str) or not expected.strip():
            continue
        target = (job_dir / str(rel_path)).resolve()
        try:
            target.relative_to(job_dir.resolve())
        except ValueError:
            errors.append(f"CHECKSUM_PATH_TRAVERSAL: {rel_path}")
            mismatches.append(str(rel_path))
            continue
        if not target.is_file():
            errors.append(f"CHECKSUM_MISSING_FILE: {rel_path}")
            mismatches.append(str(rel_path))
            continue
        checked += 1
        actual = compute_sha256(target)
        if actual.lower() != expected.strip().lower():
            errors.append(f"CHECKSUM_MISMATCH: {rel_path} (expected {expected[:12]}, got {actual[:12]})")
            mismatches.append(str(rel_path))
    return {"checked": checked, "mismatches": mismatches}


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


def _scan_and_estimate_file(
    path: pathlib.Path,
    *,
    chunk_bytes: int = STREAM_CHUNK_BYTES,
    overlap_bytes: int = STREAM_OVERLAP_BYTES,
) -> tuple[bool, int]:
    """Stream-read a file in chunks to detect secrets and estimate deflated zip size.

    Uses a sliding ``overlap_bytes`` tail across chunk boundaries so secrets spanning
    two chunks are never missed, while ``zlib.compressobj(level=1)`` bounds RAM usage.
    """
    has_secret = False
    compressed_len = 0
    compressor = zlib.compressobj(level=1)
    prev_tail = b""

    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_bytes)
            if not chunk:
                break
            if not has_secret:
                window = prev_tail + chunk
                if SECRET_RE.search(window):
                    has_secret = True
                prev_tail = window[-overlap_bytes:] if overlap_bytes > 0 else b""
            compressed_len += len(compressor.compress(chunk))

    compressed_len += len(compressor.flush())
    return has_secret, compressed_len + _ZIP_ENTRY_OVERHEAD


def _extract_task_name(trial_dir: pathlib.Path, res_obj: dict[str, Any] | None) -> str:
    if isinstance(res_obj, dict) and res_obj.get("task_name"):
        return str(res_obj["task_name"]).strip().split("/")[-1]
    prefix, sep, _ = trial_dir.name.rpartition("__")
    return prefix if (sep and prefix) else trial_dir.name


def _extract_job_id_from_result(res_obj: dict[str, Any] | None) -> str | None:
    if not isinstance(res_obj, dict):
        return None
    val = res_obj.get("job_id")
    if not val and isinstance(res_obj.get("config"), dict):
        val = res_obj["config"].get("job_id")
    if val is None:
        return None
    s = str(val).strip()
    return s or None


def _extract_job_id_from_config(cfg_obj: dict[str, Any] | None) -> str | None:
    if not isinstance(cfg_obj, dict):
        return None
    val = cfg_obj.get("job_id")
    if val is None:
        return None
    s = str(val).strip()
    return s or None


def _extract_root_job_id(root_obj: dict[str, Any] | None) -> str | None:
    if not isinstance(root_obj, dict):
        return None
    val = root_obj.get("id") or root_obj.get("job_id")
    if val is None:
        return None
    s = str(val).strip()
    return s or None


def audit_job_dir(
    job_dir: pathlib.Path,
    *,
    max_zip_bytes: int | None = None,
    warn_bytes: int | None = None,
    round2: bool = False,
    models_csv: str | None = None,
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
            "root_job_id": None,
            "harbor_validator_available": False,
            "round2_checks": {
                "models_order_ok": None,
                "external_network_calls": {},
                "unretried_429_or_timeout": [],
                "checksums": {"checked": 0, "mismatches": []},
            },
        }

    for p in sorted(f for f in job_dir.rglob("*") if f.is_file()):
        rel = str(p.relative_to(job_dir))
        try:
            sz = p.stat().st_size
            has_secret, est_zip = _scan_and_estimate_file(p)
        except OSError as exc:
            errors.append(f"UNREADABLE_FILE: {rel}: {exc}")
            continue
        total_bytes += sz
        estimated_zip_bytes += est_zip
        if has_secret:
            leaks.append(rel)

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

    checksums_info = _verify_checksums_file(job_dir, errors)

    root_job_id: str | None = None
    discovered_models_csv: str | None = models_csv
    root_result_path = job_dir / "result.json"
    if root_result_path.is_file():
        try:
            parsed_root = json.loads(root_result_path.read_text(encoding="utf-8"))
            if isinstance(parsed_root, dict):
                root_job_id = _extract_root_job_id(parsed_root)
                if not discovered_models_csv:
                    discovered_models_csv = _extract_models_csv_from_obj(parsed_root)
            else:
                errors.append("CORRUPT_JOB_RESULT_JSON: result.json")
        except Exception:
            errors.append("CORRUPT_JOB_RESULT_JSON: result.json")

    root_config_path = job_dir / "config.json"
    if root_config_path.is_file():
        try:
            parsed_rcfg = json.loads(root_config_path.read_text(encoding="utf-8"))
            if isinstance(parsed_rcfg, dict) and not discovered_models_csv:
                discovered_models_csv = _extract_models_csv_from_obj(parsed_rcfg)
        except Exception:
            warnings.append("CORRUPT_JOB_CONFIG_JSON: config.json")

    trials = sorted(p for p in job_dir.iterdir() if p.is_dir() and not p.name.startswith("."))
    task_to_trials: dict[str, list[str]] = {}
    job_id_to_trials: dict[str, list[str]] = {}
    missing_job_id_trials: list[str] = []
    harbor_available = False
    external_network_calls: dict[str, list[str]] = {}
    unretried_429_or_timeout: list[str] = []

    if not trials:
        errors.append(f"NO_TRIALS: no trial directories found in {job_dir}")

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

        cfg_path = td / "config.json"
        cfg_obj: dict[str, Any] | None = None
        if cfg_path.is_file():
            try:
                parsed_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(parsed_cfg, dict):
                    cfg_obj = parsed_cfg
                    if not discovered_models_csv:
                        discovered_models_csv = _extract_models_csv_from_obj(cfg_obj)
                else:
                    errors.append(f"CORRUPT_TRIAL_CONFIG_JSON: {td.name}")
            except Exception:
                errors.append(f"CORRUPT_TRIAL_CONFIG_JSON: {td.name}")

        task_name = _extract_task_name(td, res_obj)
        task_to_trials.setdefault(task_name, []).append(td.name)

        res_job_id = _extract_job_id_from_result(res_obj)
        cfg_job_id = _extract_job_id_from_config(cfg_obj)
        if res_job_id and cfg_job_id and res_job_id != cfg_job_id:
            errors.append(
                f"INCONSISTENT_JOB_ID: {td.name} result.json ({res_job_id}) != config.json ({cfg_job_id})"
            )
        trial_job_id = cfg_job_id or res_job_id
        if trial_job_id:
            job_id_to_trials.setdefault(trial_job_id, []).append(td.name)
        else:
            missing_job_id_trials.append(td.name)

        # Round 2 check: terminal 429 / timeout / 5xx exception without retry
        exc_info = (res_obj or {}).get("exception_info") if isinstance(res_obj, dict) else None
        if isinstance(exc_info, dict):
            exc_type = str(exc_info.get("exception_type") or "").strip()
            exc_msg = str(exc_info.get("exception_message") or "").strip()
            if (
                exc_type.lower() in _UNRETRIED_429_TIMEOUT_EXC_TYPES
                or _HTTP_429_OR_TIMEOUT_MSG_RE.search(exc_msg)
            ):
                label = f"{td.name} ({exc_type or 'timeout'})"
                unretried_429_or_timeout.append(label)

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

            if not discovered_models_csv:
                discovered_models_csv = _extract_models_csv_from_obj(obj)

            ext_net = scan_external_network_in_trajectory(obj)
            if ext_net:
                external_network_calls[td.name] = ext_net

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

    if len(job_id_to_trials) > 1:
        ids_summary = ", ".join(
            f"{jid} ({len(tnames)})" for jid, tnames in sorted(job_id_to_trials.items())
        )
        errors.append(
            f"INCONSISTENT_JOB_ID: found {len(job_id_to_trials)} distinct job_ids ({ids_summary})"
        )
    elif missing_job_id_trials:
        message = (
            f"{len(missing_job_id_trials)} trial(s) lack job_id "
            f"({', '.join(missing_job_id_trials[:5])})"
        )
        if job_id_to_trials:
            warnings.append(f"PARTIAL_MISSING_JOB_ID: {message}")
        else:
            errors.append(f"MISSING_JOB_ID: {message}")

    if root_job_id and job_id_to_trials:
        mismatched = sorted(jid for jid in job_id_to_trials if jid != root_job_id)
        if mismatched:
            errors.append(
                f"INCONSISTENT_JOB_ID: job result.json id ({root_job_id}) "
                f"!= trial job_ids ({', '.join(mismatched)})"
            )

    # Round 2 model order check (`v-flash,v-swift,v-pro`)
    models_order_ok: bool | None = None
    if discovered_models_csv:
        m_ok, _tiers, m_detail = validate_round2_models_order(discovered_models_csv)
        models_order_ok = m_ok
        if not m_ok:
            msg = f"ROUND2_MODEL_ORDER_MISMATCH: {m_detail}"
            if round2 or models_csv is not None:
                errors.append(msg)
            else:
                warnings.append(msg)

    if external_network_calls:
        sample_ext = ", ".join(
            f"{tname} ({items[0]})" for tname, items in list(sorted(external_network_calls.items()))[:5]
        )
        msg = f"EXTERNAL_NETWORK_CALL: {len(external_network_calls)} trial(s) call non-local URLs/installs ({sample_ext})"
        if round2:
            errors.append(msg)
        else:
            warnings.append(msg)

    if unretried_429_or_timeout:
        msg = (
            f"UNRETRIED_429_OR_TIMEOUT: {len(unretried_429_or_timeout)} trial(s) exited on 429/5xx/timeout "
            f"({', '.join(unretried_429_or_timeout[:5])}) — Round 2 BTC does NOT retry"
        )
        if round2:
            errors.append(msg)
        else:
            warnings.append(msg)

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
        "root_job_id": root_job_id,
        "harbor_validator_available": harbor_available,
        "round2_checks": {
            "models_order_ok": models_order_ok,
            "discovered_models_csv": discovered_models_csv,
            "external_network_calls": external_network_calls,
            "unretried_429_or_timeout": unretried_429_or_timeout,
            "checksums": checksums_info,
        },
    }


def audit_round2_artifacts(
    *,
    code_zip: pathlib.Path | None = None,
    image_tar_gz: pathlib.Path | None = None,
    models_csv: str | None = None,
) -> dict[str, Any]:
    """Audit Round 2 submission artifacts (`code.zip <= 1 GB`, `image.tar.gz <= 2 GB`, `sha256`)."""
    errors: list[str] = []
    warnings: list[str] = []
    sha256_map: dict[str, str] = {}

    if models_csv is not None:
        m_ok, _tiers, m_detail = validate_round2_models_order(models_csv)
        if not m_ok:
            errors.append(f"ROUND2_MODEL_ORDER_MISMATCH: {m_detail}")

    if code_zip is not None:
        if not code_zip.is_file():
            errors.append(f"MISSING_CODE_ZIP: {code_zip}")
        else:
            sz = code_zip.stat().st_size
            if sz > MAX_CODE_ZIP_BYTES:
                errors.append(f"CODE_ZIP_TOO_LARGE: {sz / 1e6:.1f} MB > 1000 MB limit")
            sha256_map["code.zip"] = compute_sha256(code_zip)
            try:
                with zipfile.ZipFile(code_zip, "r") as zf:
                    names = [n.replace("\\", "/") for n in zf.namelist()]
                    name_set = set(names)
                    if "submission.json" not in name_set:
                        errors.append("MISSING_SUBMISSION_JSON: root submission.json required in code.zip")
                    else:
                        try:
                            sub_obj = json.loads(zf.read("submission.json").decode("utf-8"))
                            imp = str(sub_obj.get("agent_import_path") or "") if isinstance(sub_obj, dict) else ""
                            if ":" not in imp:
                                errors.append("INVALID_SUBMISSION_JSON: agent_import_path must be 'module:Class'")
                        except Exception as exc:
                            errors.append(f"CORRUPT_SUBMISSION_JSON: {exc}")

                    if not any(n.startswith("track2_harness/") for n in names):
                        errors.append("MISSING_HARNESS_DIR: track2_harness/ required in code.zip")
                    if "Dockerfile" not in name_set:
                        errors.append("MISSING_DOCKERFILE: root Dockerfile required in code.zip")
                    if "pyproject.toml" not in name_set and "requirements.txt" not in name_set:
                        errors.append("MISSING_DEPS_FILE: pyproject.toml or requirements.txt required in code.zip")
                    if "README.md" not in name_set:
                        warnings.append("MISSING_README: README.md expected in code.zip")
                    if "bao_cao_ky_thuat.pdf" not in name_set:
                        warnings.append("MISSING_TECH_REPORT_PDF: bao_cao_ky_thuat.pdf expected at root of code.zip")

                    for member in names:
                        base = member.rsplit("/", 1)[-1].lower()
                        if base in _FORBIDDEN_CODE_ZIP_PARTS or member.startswith("data/kit/"):
                            errors.append(f"FORBIDDEN_FILE_IN_CODE_ZIP: {member}")
                            continue
                        info = zf.getinfo(member)
                        if not info.is_dir() and info.file_size <= 5 * 10**6:
                            if SECRET_RE.search(zf.read(member)):
                                errors.append(f"POTENTIAL_API_KEY_LEAK: code.zip:{member}")
            except zipfile.BadZipFile as exc:
                errors.append(f"CORRUPT_CODE_ZIP: {exc}")

    if image_tar_gz is not None:
        if not image_tar_gz.is_file():
            errors.append(f"MISSING_IMAGE_TAR_GZ: {image_tar_gz}")
        else:
            sz = image_tar_gz.stat().st_size
            if sz > MAX_IMAGE_TAR_GZ_BYTES:
                errors.append(f"IMAGE_TAR_GZ_TOO_LARGE: {sz / 1e6:.1f} MB > 2000 MB limit")
            with image_tar_gz.open("rb") as fh:
                magic = fh.read(2)
            if magic != b"\x1f\x8b":
                errors.append("INVALID_IMAGE_GZIP: image.tar.gz does not start with gzip magic bytes")
            sha256_map["image.tar.gz"] = compute_sha256(image_tar_gz)

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "sha256": sha256_map,
    }


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(
        description="Pre-pack audit for Track 2 Round 1 job dirs & Round 2 submission artifacts."
    )
    ap.add_argument("job_dir", type=pathlib.Path, nargs="?", default=None)
    ap.add_argument("--round2", action="store_true", help="Promote Round 2 checks (model order, external network, 429/timeout) to blocking errors")
    ap.add_argument("--models", type=str, default=None, help="Explicit VNPTAI_MODELS CSV to verify Round 2 order (v-flash,v-swift,v-pro)")
    ap.add_argument("--code-zip", type=pathlib.Path, default=None, help="Optional Round 2 code.zip path to validate & hash")
    ap.add_argument("--image-tar", type=pathlib.Path, default=None, help="Optional Round 2 image.tar.gz path to validate & hash")
    args = ap.parse_args()

    out: dict[str, Any] = {}
    ok = True
    if args.job_dir is not None:
        res = audit_job_dir(args.job_dir, round2=args.round2, models_csv=args.models)
        out = res
        ok = ok and bool(res["ok"])
    if args.code_zip is not None or args.image_tar is not None:
        art = audit_round2_artifacts(
            code_zip=args.code_zip,
            image_tar_gz=args.image_tar,
            models_csv=args.models if args.job_dir is None else None,
        )
        if args.job_dir is None:
            out = art
        else:
            out["round2_artifacts"] = art
            out["ok"] = bool(out["ok"] and art["ok"])
        ok = ok and bool(art["ok"])
    if not out:
        ap.error("Provide a job_dir or --code-zip / --image-tar")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

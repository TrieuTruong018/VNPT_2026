"""Pre-pack audit script before running `track2 submit pack <batch_id>`.

Owner: Trần Cẩm Tú (@trancamtu3518) — branch: feat/eval-ops

Kiểm tra nhanh trước khi đóng gói zip nộp BTC:
1. Tổng dung lượng thư mục job (cảnh báo nếu > 180 MB, chặn cứng ở 200 MB).
2. Quét zero leak API key (`sk-...` dài >= 16 ký tự).
3. Kiểm tra mỗi trial có đủ `agent/trajectory.json` và `result.json` hợp lệ.
4. TODO (Cẩm Tú): gọi thêm `harbor.utils.trajectory_validator.TrajectoryValidator` khi chạy trong venv kit.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
from typing import Any

MAX_ZIP_BYTES = 200 * 10**6
WARN_BYTES = 180 * 10**6
SECRET_RE = re.compile(rb"\bsk-[A-Za-z0-9_-]{16,}")


def audit_job_dir(job_dir: pathlib.Path) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    total_bytes = 0
    leaks: list[str] = []

    if not job_dir.is_dir():
        return {"ok": False, "errors": [f"Job dir not found: {job_dir}"], "warnings": [], "total_bytes": 0, "n_trials": 0}

    for p in sorted(f for f in job_dir.rglob("*") if f.is_file()):
        sz = p.stat().st_size
        total_bytes += sz
        if sz <= 20 * 10**6:
            data = p.read_bytes()
            if SECRET_RE.search(data):
                leaks.append(str(p.relative_to(job_dir)))

    if leaks:
        errors.append(f"POTENTIAL_API_KEY_LEAK: {leaks[:5]}")
    if total_bytes > MAX_ZIP_BYTES:
        errors.append(f"TOO_LARGE: raw size {total_bytes / 1e6:.1f} MB > 200 MB limit")
    elif total_bytes > WARN_BYTES:
        warnings.append(f"NEAR_LIMIT: raw size {total_bytes / 1e6:.1f} MB (> 180 MB)")

    trials = sorted(p for p in job_dir.iterdir() if p.is_dir())
    for td in trials:
        if not (td / "result.json").is_file():
            warnings.append(f"MISSING_RESULT_JSON: {td.name}")
        tp = td / "agent" / "trajectory.json"
        if not tp.is_file():
            warnings.append(f"MISSING_TRAJECTORY: {td.name}")
        else:
            try:
                obj = json.loads(tp.read_text(encoding="utf-8"))
                if not isinstance(obj, dict) or "steps" not in obj:
                    warnings.append(f"INVALID_TRAJECTORY_SHAPE: {td.name}")
            except Exception:
                warnings.append(f"CORRUPT_TRAJECTORY_JSON: {td.name}")

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "total_bytes": total_bytes,
        "n_trials": len(trials),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("job_dir", type=pathlib.Path)
    args = ap.parse_args()
    res = audit_job_dir(args.job_dir)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

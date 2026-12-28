# Skill: `policy_compliance_audit` — Kiểm Toán Quy Chế (`RubricRefine` / `Code-as-Auditor`)

Áp dụng cho mọi nhiệm vụ đối chiếu quy chế trước khi tính toán hoặc mutate dữ liệu.

1. **Gom đọc nguồn luật → hàm lọc Python:** Đọc quy chế PDF/TXT, email (`mail.local`), bảng tính trong **1 script**; mã hóa quy ước lọc thành hàm Python.
2. **Kiểm đủ trường từng bản ghi, chống trùng lịch & chấm `MET`/`NOT MET`:** Thiếu/mờ = `NOT MET` (không đổi `UNKNOWN` thành `PASS`); thiếu trường bắt buộc trả thẳng `KHONG_DU_DU_LIEU`:

```python
from typing import Any, Literal

Verdict = Literal["MET", "NOT MET"]

def require_fields(records: list[dict[str, Any]], fields: list[str]) -> tuple[bool, list[tuple[Any, list[str]]]]:
    if not records:
        return False, [("*", list(fields))]
    issues = []
    for i, r in enumerate(records):
        miss = [f for f in fields if f not in r or r[f] is None or str(r[f]).strip() == ""]
        if miss:
            issues.append((r.get("id", i), miss))
    return (len(issues) == 0), issues

def has_overlap(slots: list[tuple[str, str]]) -> bool:
    ordered = sorted(slots)
    return any(ordered[i][1] > ordered[i + 1][0] for i in range(len(ordered) - 1))

def evaluate_checks(checks: dict[str, Verdict]) -> tuple[bool, list[str]]:
    blockers = [f"{name}={v}" for name, v in checks.items() if v != "MET"]
    return (len(blockers) == 0), blockers

def assert_compliant(checks: dict[str, Verdict]) -> None:
    ok, blockers = evaluate_checks(checks)
    if not ok:
        raise ValueError(f"Blocked by NOT MET criteria: {', '.join(blockers)}")

def verify_write(fetch, expect: dict[str, Any]) -> list[str]:
    got = fetch()
    if not isinstance(got, dict):
        return list(expect.keys())
    return [k for k, v in expect.items() if k not in got or (got[k] is None) != (v is None) or str(got[k]) != str(v)]
```

3. **Idempotency & Xác minh sau ghi:** Chỉ `POST`/ghi khi mọi tiêu chí `MET`, không trùng lịch và đủ trường; cấm trùng `POST` (`g=0`); kiểm lại bằng `verify_write` (rỗng = đúng).
4. **Zero Side-Effects:** Kiểm đúng `recipient`/`in_reply_to` khi gửi mail; gọi `finish_task` kiểm `/app/output/`.

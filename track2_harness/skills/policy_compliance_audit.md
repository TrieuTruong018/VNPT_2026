# Skill: `policy_compliance_audit` — Kiểm Toán (`RubricRefine` / `Code-as-Auditor`)

Dùng **`PinnedFacts`/`FactCompactor`** làm trí nhớ chính (sổ phụ `/tmp/work_notes.json` cho bài lớn).

```python
from typing import Any, Literal

Verdict = Literal["MET", "NOT MET"]

def require_fields(records: list[dict[str, Any]], fields: list[str]) -> tuple[bool, list[tuple[Any, list[str]]]]:
    if not records: return False, [("*", list(fields))]
    bad = [(r.get("id", i), m) for i, r in enumerate(records) if (m := [f for f in fields if f not in r or r[f] is None or str(r[f]).strip() == ""])]
    return (not bad), bad

def has_overlap(slots: list[tuple[str, str]]) -> bool:
    o = sorted(slots)
    return any(o[i][1] > o[i + 1][0] for i in range(len(o) - 1))

def evaluate_checks(checks: dict[str, Verdict]) -> tuple[bool, list[str]]:
    b = [f"{k}={v}" for k, v in checks.items() if v != "MET"]
    return (not b), b

def assert_compliant(checks: dict[str, Verdict]) -> None:
    ok, b = evaluate_checks(checks)
    if not ok: raise ValueError(f"Blocked by NOT MET criteria: {', '.join(b)}")

def verify_write(fetch, expect: dict[str, Any]) -> list[str]:
    got = fetch()
    if not isinstance(got, dict): return list(expect.keys())
    return [k for k, v in expect.items() if k not in got or (got[k] is None) != (v is None) or str(got[k]) != str(v)]
```

1. Gom đọc luật → hàm Python; thiếu/mờ = `NOT MET` (không đổi `UNKNOWN`→`PASS`); thiếu trường trả `KHONG_DU_DU_LIEU`.
2. Chỉ ghi/`POST` khi `MET` & không trùng lịch (`g=0`); kiểm lại bằng `verify_write` + `recipient`/`in_reply_to`.

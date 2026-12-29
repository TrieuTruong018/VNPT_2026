# Skill: `policy_compliance_audit` — Kiểm Toán (`RubricRefine` / `Code-as-Auditor`)

Trí nhớ chính: **`PinnedFacts`/`FactCompactor`** (sổ phụ `/tmp/work_notes.json`).

```python
from datetime import date, datetime
from typing import Any, Literal

Verdict = Literal["MET", "NOT MET"]

def parse_date(val: Any) -> date | None:
    if isinstance(val, datetime): return val.date()
    if isinstance(val, date): return val
    s = str(val or "").strip()[:10]
    for f in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try: return datetime.strptime(s, f).date()
        except ValueError: pass
    return None

def is_after(a: Any, b: Any) -> bool:
    da, db = parse_date(a), parse_date(b)
    return da is not None and db is not None and da > db

def require_fields(recs: list[dict[str, Any]], fields: list[str]) -> tuple[bool, list[tuple[Any, list[str]]]]:
    if not recs: return False, [("*", list(fields))]
    bad = [(r.get("id", i), m) for i, r in enumerate(recs) if (m := [f for f in fields if f not in r or r[f] is None or str(r[f]).strip() == ""])]
    return (not bad), bad

def has_overlap(slots: list[tuple[str, str]]) -> bool:
    o = sorted(slots)
    return any(o[i][1] > o[i + 1][0] for i in range(len(o) - 1))

def evaluate_checks(checks: dict[str, Verdict]) -> tuple[bool, list[str]]:
    b = [f"{k}={v}" for k, v in checks.items() if v != "MET"]
    return (not b), b

def assert_compliant(checks: dict[str, Verdict]) -> None:
    ok, b = evaluate_checks(checks)
    if not ok: raise ValueError(f"Blocked by NOT MET: {', '.join(b)}")

def verify_write(fetch, expect: dict[str, Any]) -> list[str]:
    got = fetch()
    if not isinstance(got, dict): return list(expect.keys())
    return [k for k, v in expect.items() if k not in got or (got[k] is None) != (v is None) or str(got[k]) != str(v)]
```

1. Đọc luật → lập **1 bảng sự kiện** (`/tmp/facts.json`) rồi lọc 1 lần (không `grep` lặp/viết lại nhiều script); chuẩn hóa ngày qua `parse_date`/`is_after` (`date | None`). Thiếu/mờ=`NOT MET` (không đổi `UNKNOWN`→`PASS`); thiếu trường→`KHONG_DU_DU_LIEU`.
2. Chỉ ghi/`POST` khi `MET` & không trùng lịch (`g=0`); kiểm lại qua `verify_write` + `recipient`/`in_reply_to`. Gặp `SUSPICIOUSLY_EMPTY_JSON` khi đã có file đầu ra → đối chiếu lại schema đề & bằng chứng gốc (không ghi rỗng máy móc, không bịa).

# Skill: `policy_compliance_audit` — Kiểm Toán (`RubricRefine` / `Code-as-Auditor`)

Trí nhớ: **`PinnedFacts`** (sổ phụ `/tmp/work_notes.json`). Luôn dùng `vnparse` (fallback `doctext` đã cài sẵn trong container) cho `parse_date`, `parse_money`, `period_of`, `norm_vn`, `fold_vn`, `has_term`, `normalize_code`, `format_audit_table`.

```python
try:
    import vnparse
except ImportError:
    import doctext as vnparse  # tương thích sẵn trong container

def require_fields(recs: list[dict], fields: list[str]):
    if not recs: return False, [("*", list(fields))]
    bad = [(r.get("id", i), m) for i, r in enumerate(recs) if (m := [f for f in fields if f not in r or r[f] is None or str(r[f]).strip() == ""])]
    return (not bad), bad

def has_overlap(slots: list[tuple[str, str]]) -> bool:
    o = sorted(slots)
    return any(o[i][1] > o[i + 1][0] for i in range(len(o) - 1))

def evaluate_checks(c: dict[str, str]):
    b = [f"{k}={v}" for k, v in c.items() if v != "MET"]
    return (not b), b

def assert_compliant(c: dict[str, str]) -> None:
    ok, b = evaluate_checks(c)
    if not ok: raise ValueError(f"Blocked by NOT MET: {', '.join(b)}")

def verify_write(fetch, exp: dict) -> list[str]:
    g = fetch()
    if not isinstance(g, dict): return list(exp) or ["<fetch_failed>"]
    return [k for k, v in exp.items() if k not in g or (g[k] is None) != (v is None) or str(g[k]) != str(v)]
```

1. **Bảng kiểm & ưu tiên:** Đọc luật → `/tmp/facts.json`. Ghi chú tự do: in bảng **`ID → nhãn → lý do`** + dòng **bị loại/lỗi** (cấm lọc chỉ từ khóa; dùng `vnparse` xử lý phủ định `"không còn hiệu lực"`, `huỷ`/`hủy`, bỏ dấu, mã thiếu tiền tố). Mỗi hồ sơ: in **mọi điều kiện kèm 2 vế so sánh** (biên `>=`/`>`, ngày đầu?) rồi mới chọn mã theo **thứ tự ưu tiên** (cấm `continue` sớm). Thiếu/mờ=`NOT MET`; thiếu trường→`KHONG_DU_DU_LIEU`.
2. **Ghi an toàn:** Kiểm `outbox`/đơn cũ; `POST` khi `MET` & không trùng lịch (`g=0`); kiểm `verify_write` + `recipient`/`in_reply_to`; gặp `SUSPICIOUSLY_EMPTY_JSON` → đối chiếu nguồn gốc.

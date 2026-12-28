# Skill: `policy_compliance_audit` — Kiểm Toán Quy Chế (`RubricRefine` / `Code-as-Auditor`)

Áp dụng cho mọi nhiệm vụ đối chiếu quy chế trước khi tính toán hoặc mutate dữ liệu.

## Quy trình 4 bước `Code-as-Auditor`
1. **Đọc đủ nguồn luật → tách hàm lọc & ghi `/tmp/work_notes.json`:** Gom đọc quy chế PDF/TXT, email (`mail.local`), bảng tính vào **1 script Python**; chuyển quy ước lọc (trạng thái, mốc ngày, chiết khấu/hoàn hủy) thành hàm Python rõ ràng và đọc bằng chứng từ `/tmp/work_notes.json`.
2. **Kiểm đủ trường, chống trùng lịch & chấm nhị phân `MET`/`NOT MET`:** Bằng chứng thiếu/mờ = `NOT MET` (không đổi `UNKNOWN` thành `PASS`); thiếu trường bắt buộc trả thẳng `KHONG_DU_DU_LIEU`, tuyệt đối không bịa:

```python
from typing import Any, Literal

Verdict = Literal["MET", "NOT MET"]

def require_fields(records: list[dict[str, Any]], fields: list[str]) -> tuple[bool, list[str]]:
    if not records:
        return False, list(fields)
    missing = [f for f in fields if not any(f in r and str(r[f]).strip() != "" for r in records)]
    return (len(missing) == 0), missing

def has_overlap(slots: list[tuple[str, str]]) -> bool:
    """Kiểm trùng khoảng thời gian (start_iso, end_iso) — tránh xếp trùng lịch/phòng."""
    ordered = sorted(slots)
    return any(ordered[i][1] > ordered[i + 1][0] for i in range(len(ordered) - 1))

def evaluate_checks(checks: dict[str, Verdict]) -> tuple[bool, list[str]]:
    blockers = [f"{name}={v}" for name, v in checks.items() if v != "MET"]
    return (len(blockers) == 0), blockers

def assert_compliant(checks: dict[str, Verdict]) -> None:
    ok, blockers = evaluate_checks(checks)
    assert ok, f"Blocked by NOT MET criteria: {', '.join(blockers)}"

def verify_write(fetch, expect: dict[str, Any]) -> list[str]:
    """Sau POST/gửi mail: đọc lại bằng fetch() rồi so từng trường; trả danh sách trường sai."""
    got = fetch() or {}
    return [k for k, v in expect.items() if str(got.get(k)) != str(v)]
```

3. **Phân tách hành động & Idempotency:** Chỉ ghi/`POST` khi mọi tiêu chí `MET`, không trùng lịch và đủ trường; **cấm gửi trùng `POST`** (`g=0`) và luôn **xác nhận lại sau khi ghi** bằng `verify_write` (rỗng = đúng; sai thì sửa, không báo PASS).
4. **Zero Side-Effects:** Kiểm đúng `recipient`/`in_reply_to` khi gửi mail (`expect={"to":..., "in_reply_to":...}`); gọi `finish_task` kiểm `/app/output/`.

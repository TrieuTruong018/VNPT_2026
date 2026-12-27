# Skill: `policy_compliance_audit` — Kiểm Toán Quy Chế (`RubricRefine` / `Code-as-Auditor`)

Áp dụng cho mọi nhiệm vụ đối chiếu quy chế trước khi tính toán hoặc mutate dữ liệu.

## Quy trình 4 bước `Code-as-Auditor`
1. **Đọc đủ nguồn luật → tách hàm lọc riêng:** Gom đọc quy chế PDF/TXT, email (`mail.local`), bảng tính vào **1 script Python**; chuyển quy ước lọc (trạng thái đơn, mốc ngày, cách trừ chiết khấu/hoàn hủy) thành hàm Python rõ ràng rồi mới chạy trên dữ liệu đã kéo.
2. **Kiểm tồn tại trường & chấm nhị phân `MET` / `NOT MET` (`RubricRefine`):** Bằng chứng thiếu/mờ = `NOT MET`. Trước khi tính, gọi `require_fields` kiểm tra đủ trường bắt buộc — nếu thiếu trả thẳng `KHONG_DU_DU_LIEU`, TUYỆT ĐỐI không tự bịa số liệu:

```python
from typing import Any, Literal

Verdict = Literal["MET", "NOT MET"]

def require_fields(records: list[dict[str, Any]], fields: list[str]) -> tuple[bool, list[str]]:
    """Kiểm đủ trường bắt buộc trước khi tính; thiếu trường => trả KHONG_DU_DU_LIEU, không tự bịa."""
    if not records:
        return False, list(fields)
    missing = [f for f in fields if not any(f in r and str(r[f]).strip() != "" for r in records)]
    return (len(missing) == 0), missing

def evaluate_checks(checks: dict[str, Verdict]) -> tuple[bool, list[str]]:
    blockers = [f"{name}={v}" for name, v in checks.items() if v != "MET"]
    return (len(blockers) == 0), blockers

def assert_compliant(checks: dict[str, Verdict]) -> None:
    ok, blockers = evaluate_checks(checks)
    assert ok, f"Blocked by NOT MET criteria: {', '.join(blockers)}"
```

3. **Phân tách hành động:** Chỉ duyệt/ghi khi mọi tiêu chí `MET` (`assert_compliant` qua) và đủ trường dữ liệu; thiếu trường thì trả thẳng `KHONG_DU_DU_LIEU` (hoặc chuỗi quy định của đề).
4. **Zero Side-Effects:** Không tạo/sửa/xóa bản ghi ngoài phạm vi; mail giữ `in_reply_to`; gọi `finish_task` kiểm `/app/output/`.

# Skill: `policy_compliance_audit` — Kiểm Toán Quy Chế (`RubricRefine` / `Code-as-Auditor`)

Áp dụng cho mọi nhiệm vụ đối chiếu quy chế (hoàn tiền, mã giảm giá, công tác phí, nghỉ phép, công nợ, duyệt phiếu chi, xếp lịch) trước khi mutate bất kỳ bản ghi nào.

## Quy trình 4 bước `Code-as-Auditor`
1. **Đọc đủ nguồn luật & bằng chứng:** Gom đọc quy chế PDF/TXT, email (`mail.local`), bảng tính vào **1 script Python** và kiểm ảnh chứng từ/con dấu đỏ bằng `inspect_image` (tách riêng bước ghi/mutate).
2. **Tách tiêu chí nhị phân `MET` / `NOT MET` (`RubricRefine`):** Mọi bằng chứng thiếu, mờ hoặc chưa xác minh được **BẮT BUỘC** gán `NOT MET` (tuyệt đối không tự nâng thành `MET`). Luôn chạy `assert_compliant` bằng Python trước khi duyệt hoặc ghi output:

```python
from typing import Literal

Verdict = Literal["MET", "NOT MET"]

def evaluate_checks(checks: dict[str, Verdict]) -> tuple[bool, list[str]]:
    """Chỉ duyệt khi MỌI tiêu chí bắt buộc đều MET; bằng chứng thiếu/mờ/unknown = NOT MET."""
    blockers = [f"{name}={v}" for name, v in checks.items() if v != "MET"]
    return (len(blockers) == 0), blockers

def assert_compliant(checks: dict[str, Verdict]) -> None:
    """Bắt buộc assert trước khi thực hiện POST/PUT/DELETE, gửi mail hoặc ghi /app/output/."""
    ok, blockers = evaluate_checks(checks)
    assert ok, f"Blocked by NOT MET criteria: {', '.join(blockers)}"
```

3. **Phân tách hành động theo kết quả kiểm toán:**
   - **Tất cả `MET` (`assert_compliant` qua):** thực hiện đúng hành động đề yêu cầu (duyệt, hoàn tiền, gửi email xác nhận).
   - **Có bất kỳ `NOT MET`:** dừng duyệt ngay; nếu do bằng chứng mờ thì zoom ảnh/đọc lại mail để kiểm chứng, nếu vẫn `NOT MET` thì từ chối kèm danh sách `blockers`.
4. **Zero Side-Effects:** Không tạo/sửa/hủy/xóa bản ghi ngoài phạm vi; email trên `mail.local` kiểm đúng người nhận, `in_reply_to`, và gọi `finish_task` kiểm `/app/output/` trước khi kết thúc.

# Skill: `policy_compliance_audit` — Đối Chiếu Quy Chế Trước Khi Duyệt / Sửa Dữ Liệu

Áp dụng cho mọi nhiệm vụ cần kiểm toán tuân thủ quy chế (hoàn tiền, mã giảm giá, công tác phí, nghỉ phép, công nợ, duyệt phiếu chi, xếp lịch).

## Quy trình 4 bước trước khi mutate bất kỳ bản ghi nào
1. **Đọc đủ nguồn luật & bằng chứng:** Gom toàn bộ quy chế PDF/TXT, email (`mail.local`), bảng tính và ảnh chứng từ (kiểm chữ ký/con dấu đỏ bằng `inspect_image`).
2. **Trích điều kiện thực tế từ tài liệu → chấm từng tiêu chí thành `PASS` / `FAIL` / `UNKNOWN` bằng Python:**

```python
from typing import Literal

Status = Literal["PASS", "FAIL", "UNKNOWN"]

def evaluate_checks(checks: dict[str, Status]) -> tuple[bool, list[str]]:
    """Chỉ duyệt khi MỌI điều kiện bắt buộc đều PASS; UNKNOWN tuyệt đối không tự đổi thành PASS."""
    blockers = [f"{name}={status}" for name, status in checks.items() if status != "PASS"]
    return (len(blockers) == 0), blockers
```

3. **Phân tách rõ kết quả xử lý:**
   - **Tất cả điều kiện `PASS`:** thực hiện đúng hành động đề yêu cầu (duyệt, hoàn tiền, gửi email xác nhận).
   - **Có bất kỳ `FAIL` hoặc `UNKNOWN`:** không tự ý duyệt; kiểm tra lại bằng chứng nếu còn `UNKNOWN` (zoom ảnh/đọc kỹ mail) hoặc từ chối kèm lý do cụ thể trong `blockers`.
4. **Zero Side-Effects (chống sửa nhầm):**
   - Tuyệt đối **KHÔNG** tạo/sửa/hủy/xóa bản ghi ngoài phạm vi yêu cầu.
   - Khi trả lời email trên `mail.local`: kiểm tra đúng người nhận, `in_reply_to`, và số liệu đã kiểm chứng bằng Python.
   - Cuối cùng luôn gọi `finish_task` kiểm tra `/app/output/` và trạng thái cuối.

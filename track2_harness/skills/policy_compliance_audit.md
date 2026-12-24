# Skill: `policy_compliance_audit` — Đối Chiếu Quy Chế Trước Khi Duyệt / Sửa Dữ Liệu

Áp dụng cho nhóm bài tuân thủ quy chế (`d6`, `d1`, `d5`: hoàn tiền, mã giảm giá, công tác phí, nghỉ phép, công nợ, duyệt phiếu chi).

## Quy trình 4 bước trước khi mutate bất kỳ bản ghi nào
1. **Đọc đủ nguồn luật & bằng chứng:** Gom toàn bộ file PDF/TXT quy chế, email (`mail.local`), bảng Excel và ảnh chứng từ (kiểm chữ ký/con dấu đỏ bằng `inspect_image`).
2. **Lập bảng kiểm từng điều khoản bằng Python** (không phán đoán bằng mắt):

```python
def audit_request(req: dict, policy: dict) -> tuple[bool, list[str]]:
    reasons = []
    if req["date"] < policy["effective_from"]:
        reasons.append("Ngoài thời gian hiệu lực quy chế")
    if policy.get("allowed_depts") and req.get("dept") not in policy["allowed_depts"]:
        reasons.append(f"Phòng ban {req.get('dept')} không thuộc phạm vi")
    if req["amount"] > policy["max_amount"]:
        reasons.append(f"Vượt hạn mức ({req['amount']} > {policy['max_amount']})")
    if policy.get("require_red_stamp") and not req.get("has_red_stamp"):
        reasons.append("Thiếu con dấu đỏ")
    if policy.get("require_manager_sign") and not req.get("has_manager_sign"):
        reasons.append("Thiếu chữ ký phê duyệt")
    return (len(reasons) == 0), reasons
```

3. **Phân tách rõ 2 nhóm bản ghi:**
   - **Hợp lệ (`ok=True`):** thực hiện đúng hành động đề yêu cầu (duyệt/hoàn tiền/gửi mail xác nhận).
   - **Không hợp lệ (`ok=False`):** từ chối kèm lý do cụ thể trong `reasons` (hoặc bỏ qua nếu đề không yêu cầu thao tác).
4. **Zero Side-Effects:**
   - Tuyệt đối **KHÔNG** tạo/sửa/hủy/xóa bản ghi ngoài phạm vi yêu cầu.
   - Khi trả lời email trên `mail.local`: kiểm tra đúng người nhận, `in_reply_to`, và số liệu đã kiểm chứng.
   - Cuối cùng luôn gọi `finish_task` kiểm tra `/app/output/` và trạng thái cuối.

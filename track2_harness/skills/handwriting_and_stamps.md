# Skill: `handwriting_and_stamps` — Đọc Hóa Đơn, Chữ Viết Tay, Con Dấu Đỏ & Chữ Ký

**KHÔNG** cài `tesseract` hay `PIL` trong container. Luôn dùng `inspect_image` (chạy sẵn trên host, hỗ trợ PNG/JPG/PDF, phóng to `crop_box`, xoay `rotate_deg`, và tăng nét `enhance`).

```python
# Mẫu trình tự gọi inspect_image (tiết kiệm token, khớp vision.py):
# 1) Xem ảnh gốc trước (~1,000 token):
#    inspect_image(path="/app/files/hd.png")
# 2) Nếu ảnh bị nghiêng/ngược -> xoay trước (90 / 180 / 270):
#    inspect_image(path="/app/files/hd.png", rotate_deg=90, enhance="auto")
# 3) Soi kỹ chữ ký nhỏ hoặc con dấu đỏ -> zoom 2x vùng quan tâm:
#    inspect_image(path="/app/files/hd.png", crop_box=[600, 900, 1200, 1400], enhance="red_stamp")

def reconcile_invoice_total(items: list[tuple[int, int]], vat_rate: float = 0.0) -> int:
    subtotal = sum(qty * price for qty, price in items)
    return round(subtotal * (1.0 + vat_rate))
```

Quy tắc kiểm chứng chứng từ (bắt buộc kiểm tra):
1. **Số tiền bằng số vs bằng chữ không khớp:**
   - Đối chiếu quy chế và hướng dẫn cụ thể của đề bài trước tiên; áp dụng thứ tự ưu tiên nếu quy chế có ghi rõ.
   - Nếu không có căn cứ xác định, ghi nhận sai lệch thay vì tự ý đoán giá trị để duyệt/thanh toán.
2. **Ghi nhận đủ 3 trạng thái chữ ký & con dấu đỏ theo từng vai trò** (*Người lập*, *Kế toán trưởng*, *Giám đốc*):
   - **Có và đọc được** · **Không có (trống)** · **Có nhưng mờ/chưa xác định được** *(không đánh đồng "mờ" với "không có" — dùng `crop_box` + `enhance="red_stamp"` để kiểm lại)*.
3. **Kiểm tra chéo số học & Ghi sổ ra đĩa:** Luôn tính lại `reconcile_invoice_total` (không cộng nhẩm); sau mỗi đợt tối đa 4 ảnh, ghi ngay dữ liệu trích xuất vào `/tmp/work_notes.json` để không quên sau khi nén ngữ cảnh.
4. Tuyệt đối KHÔNG gọi `inspect_image` cho `.txt`/`.csv`/`.json`/`.docx`, KHÔNG dùng `pdftoppm` chuyển PDF sang PNG (gọi trực tiếp `inspect_image(path="...pdf", page=N)`), và KHÔNG gọi lại toàn trang chỉ để đổi `enhance="auto"`; với chữ viết tay dễ nhầm (`1`/`7`, `3`/`8`, `0`/`6`), dùng `crop_box` + `enhance="auto"` để xác nhận trước khi chốt số.

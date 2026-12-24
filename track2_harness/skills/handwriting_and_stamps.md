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

Quy tắc nghiệp vụ kế toán (bắt buộc kiểm tra):
1. **Số tiền bằng số vs bằng chữ:** Khi số tiền ghi bằng số lệch với số tiền viết bằng chữ, đọc kỹ quy chế đề — mặc định **ưu tiên số tiền viết bằng chữ** (hoặc từ chối chứng từ nếu quy chế yêu cầu).
2. **Con dấu đỏ & chữ ký theo vai trò:**
   - Dùng `enhance="red_stamp"` trên vùng ký/đóng dấu để tách rõ mực đỏ với chữ ký mực xanh.
   - Liệt kê rõ từng vai trò (*Người lập*, *Kế toán trưởng*, *Giám đốc*): đã ký hay còn trống, có đóng dấu đỏ hay không.
3. **Kiểm tra chéo số học bằng Python:** Luôn tính lại `reconcile_invoice_total` (không cộng nhẩm) và lưu bảng tổng hợp vào `/tmp/invoices.json`.
4. Với chữ viết tay khó nhìn (`1` vs `7`, `3` vs `8`, `0` vs `6`), dùng `crop_box` + `enhance="auto"` để xác nhận trước khi chốt số.

# Skill: `handwriting_and_stamps` — Hóa Đơn, Chữ Viết Tay & Dấu Đỏ

Ưu tiên bản chép từ **`PageReader`**; chỉ gọi `inspect_image` (tối đa 4 ảnh/lượt, tự render PDF — **cấm `pdftoppm`/`tesseract`**) cho vùng rủi ro cao: số tiền, chữ viết tay, dấu đỏ, chữ ký.

```python
# Xem gốc: inspect_image(path="/app/files/hd.pdf", page=1)
# Xoay: inspect_image(path="/app/files/hd.png", rotate_deg=90, enhance="auto")
# Soi dấu đỏ/số lệch: inspect_image(path="/app/files/hd.png", crop_box=[600,900,1200,1400], enhance="red_stamp")

def reconcile_invoice_total(items: list[tuple[int, int]], vat_rate: float = 0.0) -> int:
    return round(sum(q * p for q, p in items) * (1.0 + vat_rate))
```

1. **Chống mang lỗi đọc sai (*supersede*):** Ghi kèm `(tên ảnh, trang, toàn trang/crop_box)`; nếu lần sau ra số khác → ghi rõ **`SỬA THÀNH <mới> (HỦY <cũ>)`** và cập nhật đè `/tmp/work_notes.json` (cấm dùng lại số cũ); lệch giữa 2 lần → zoom `crop_box` để chốt + tính chéo `reconcile_invoice_total`.
2. **Chữ ký & dấu đỏ theo vai trò** (*Người lập*, *Kế toán trưởng*, *Giám đốc*): phân rõ **Có đọc được** · **Không có** · **Mờ/chưa xác định** (`crop_box` + `enhance="red_stamp"`).
3. **Số vs chữ:** Theo quy chế/đề; thiếu căn cứ thì ghi sai lệch, không đoán. Cấm `inspect_image` cho `.txt`/`.csv`/`.json`/`.docx` và cấm xem lại toàn trang chỉ để đổi `enhance="auto"`.

# Skill: `handwriting_and_stamps` — Hóa Đơn, Chữ Viết Tay & Dấu Đỏ

Ưu tiên bản chép từ **`PageReader`**; chỉ gọi `inspect_image` (tối đa 4 ảnh/lượt, tự render PDF — **cấm `pdftoppm`/`tesseract`**) cho vùng rủi ro cao: số tiền, chữ viết tay, dấu đỏ, chữ ký.

```python
from decimal import Decimal, ROUND_HALF_UP
# Xem gốc: inspect_image(path="/app/files/hd.pdf", page=1)
# Xoay: inspect_image(path="/app/files/hd.png", rotate_deg=90, enhance="auto")
# Soi ô lệch/dấu đỏ: inspect_image(path="/app/files/hd.png", crop_box=[600,900,1200,1400], enhance="red_stamp")

def reconcile_invoice_total(items: list[tuple[int, int]], vat_rate: str | float | Decimal = "0") -> int:
    sub = sum((Decimal(q) * Decimal(p) for q, p in items), Decimal(0))
    return int((sub * (Decimal(1) + Decimal(str(vat_rate)))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
```

1. **Đọc 2 lần độc lập (số vs chữ):** Ghi riêng `so_bang_so` và `so_bang_chu` thành **2 lần đọc độc lập** (không nhìn số để suy chữ hay ngược lại); nếu 2 lần lệch nhau hoặc lệch `reconcile_invoice_total` → phóng to **`crop_box` đúng ô lệch** để chốt lại, **không lặp quá giới hạn** đang có.
2. **Chống mang lỗi cũ (*supersede*):** Ghi kèm `(ảnh, trang, toàn trang/crop_box)`; nếu lần sau ra số khác → ghi **`SỬA THÀNH <mới> (HỦY <cũ>)`** và cập nhật đè `/tmp/work_notes.json` (cấm dùng lại số cũ).
3. **Chữ ký & dấu đỏ theo vai trò** (*Người lập*, *Kế toán trưởng*, *Giám đốc*): phân rõ **Có đọc được** · **Không có** · **Mờ/chưa xác định** (`crop_box` + `enhance="red_stamp"`). Cấm `inspect_image` cho `.txt`/`.csv`/`.json`/`.docx` và cấm xem lại toàn trang chỉ để đổi `enhance="auto"`.

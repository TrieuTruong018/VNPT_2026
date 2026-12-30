# Skill: `handwriting_and_stamps` — Hóa Đơn, Chữ Viết Tay & Dấu Đỏ (Draft R2)

Ưu tiên bản chép từ **`PageReader`**; chỉ gọi `inspect_image` (tối đa 4 ảnh/lượt, tự render PDF — **cấm `pdftoppm`/`tesseract`**) cho vùng rủi ro cao: số phiếu, số tiền, ngày/MST, chữ viết tay, dấu đỏ, chữ ký.

```python
# 1) Xem toàn trang gốc (hoặc xoay 90/180/270 nếu chụp ngang):
#    inspect_image(path="/app/files/hd.png", enhance="auto")
# 2) BẮT BUỘC zoom crop_box 2x vùng chữ số viết tay dễ nhầm (5↔8, 1↔7, 0↔6↔9, 3↔8):
#    inspect_image(path="/app/files/hd.png", crop_box=[280,100,760,260], enhance="auto")
# 3) Soi dấu đỏ/chữ ký mờ bị chữ đen chồng:
#    inspect_image(path="/app/files/hd.png", crop_box=[600,900,1200,1400], enhance="red_stamp")

def reconcile_invoice_total(items: list[tuple[int, int]], vat_rate: float = 0.0) -> int:
    return round(sum(q * p for q, p in items) * (1.0 + vat_rate))
```

1. **Bắt buộc `crop_box` chốt chữ số viết tay (phòng lỗi `5↔8`, `0↔6↔9`, `1↔7`):** Không chốt `so_phieu`/ngày/MST/số tiền chỉ từ 1 lượt xem toàn trang có viền nền lớn; khi có chữ số viết tay mờ hoặc nhiều phiếu liên tiếp (vd `0480` ngày 17 → `0481` ngày 18), luôn phóng to `crop_box` vùng đầu phiếu + vùng số tiền để đối chiếu chéo với chữ viết tay và thứ tự ngày.
2. **Chống mang lỗi đọc sai (*supersede*):** Ghi kèm `(tên ảnh, trang, toàn trang/crop_box)`; nếu đọc lại ra số khác → ghi rõ **`SỬA THÀNH <mới> (HỦY <cũ>)`** và cập nhật đè `/tmp/work_notes.json` (cấm dùng lại số cũ); tính chéo bằng `reconcile_invoice_total`.
3. **Chữ ký & dấu đỏ theo vai trò** (*Người lập*, *Kế toán trưởng*, *Giám đốc*): phân rõ **Có đọc được** · **Không có** · **Mờ/chưa xác định** (`crop_box` + `enhance="red_stamp"`).
4. **Số vs chữ & an toàn offline:** Khi số và chữ lệch nhau, tuân thủ đúng quy tắc đề/quy chế (không tự đoán). Cấm `inspect_image` cho `.txt`/`.csv`/`.json`/`.docx`, cấm xem lại toàn trang chỉ để đổi `enhance="auto"`, không cài `tesseract`/gọi mạng ngoài.

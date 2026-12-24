# Danh sách 6 Executable L3 Skills (`track2_harness/skills/`)

**Owner:** Trương Phú Triệu (`@TrieuTruong018`) — branch `feat/prompts-skills`

Quy tắc thiết kế (theo nghiên cứu **SkillsBench**):
- Mỗi file ngắn gọn, **nghiêm ngặt `< 2,600` ký tự (`< 600` token)** và `<= 60` dòng (kiểm tự động trong `tests/test_skills.py`).
- Luôn kèm **snippet Python/bash chạy được ngay** (ưu tiên Python stdlib vì `track2-env-base` không cài sẵn `requests`, `openpyxl`, `fitz`, `PIL`, `tesseract`).

## 6 skill đã hoàn thiện
1. **`web_cookie_erp.md`** — HTTP cookie `/app/.session` bằng stdlib `urllib.request`, xử lý phân trang, trả lời `mail.local` đúng `in_reply_to`, khóa chỉ-đọc.
2. **`excel_libreoffice.md`** — đọc `.xlsx` (hỗ trợ cả `inlineStr` và `sharedStrings`) không làm hỏng ô/sheet khác, tính lại & kiểm lỗi công thức bằng `libreoffice --headless`.
3. **`pdf_vietnamese_legacy.md`** — trích PDF bằng `pdftotext`, fallback `inspect_image` khi PDF scan/ảnh nhúng; chuyển mã `TCVN3` / `CP1258` / `UTF-8` (+ `hex_table` khi đề cấp bảng) về UTF-8 NFC.
4. **`handwriting_and_stamps.md`** — xem ảnh gốc trước, zoom 2× kèm `rotate_deg`/`enhance` (`auto`, `red_stamp`), tách 3 trạng thái chữ ký/con dấu và đối chiếu quy chế khi số lệch chữ.
5. **`gui_navigation.md`** — dùng trực tiếp `gui_action` thang `0..1000`, `crop_box` pixel, dán tiếng Việt có dấu, xử lý 3 cảnh báo kẹt (`screen unchanged`, `screen returned to state`, `oscillation loop`).
6. **`policy_compliance_audit.md`** — trích tiêu chí quy chế thực tế sang bảng `PASS` / `FAIL` / `UNKNOWN` bằng Python trước khi duyệt/sửa dữ liệu; cấm sửa bản ghi ngoài phạm vi.

# Danh sách 6 Executable L3 Skills (`track2_harness/skills/`)

**Owner:** Trương Phú Triệu (`@TrieuTruong018`) — branch `feat/prompts-skills`

Quy tắc thiết kế (theo nghiên cứu **SkillsBench**):
- Mỗi file ngắn gọn **35–55 dòng**, ước lượng **`< 600` token** (kiểm tự động trong `tests/test_skills.py`).
- Luôn kèm **snippet Python/bash chạy được ngay** (ưu tiên Python stdlib vì `track2-env-base` không cài sẵn `requests`, `openpyxl`, `fitz`, `PIL`, `tesseract`).

## 6 skill cần có
1. **`web_cookie_erp.md`** *(đã có mẫu chuẩn sẵn)* — HTTP cookie `/app/.session` bằng stdlib `urllib.request`, parse HTML gọn, tránh dump HTML thô gây tốn token.
2. **`excel_libreoffice.md`** *(TODO)* — đọc/ghi `.xlsx` giữ nguyên sheet/ô khác, kiểm tính lại công thức bằng `libreoffice --headless --convert-to`.
3. **`pdf_vietnamese_legacy.md`** *(TODO)* — trích PDF bằng `pdftotext`, fallback `inspect_image` khi PDF scan, chuyển mã TCVN3 / VNI-Windows / VISCII / CP1258.
4. **`handwriting_and_stamps.md`** *(TODO)* — đọc ảnh gốc trước, zoom 2× vùng chữ ký/con dấu đỏ/số tiền khi mờ; luật ưu tiên số tiền viết bằng chữ khi lệch số.
5. **`gui_navigation.md`** *(TODO)* — chiến thuật thao tác `gui_action` (`0..1000` native), lật trang, dán tiếng Việt có dấu, kiểm trạng thái sau click.
6. **`policy_compliance_audit.md`** *(TODO)* — đối chiếu từng điều kiện trong PDF quy chế trước khi mutate đơn hàng/phiếu chi; không đụng bản ghi ngoài phạm vi.

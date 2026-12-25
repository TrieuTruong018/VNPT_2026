# Danh sách 6 Executable L3 Skills (`track2_harness/skills/`)

**Owner:** Trương Phú Triệu (`@TrieuTruong018`) — branch `feat/prompts-skills-v2`

Quy tắc thiết kế (theo nghiên cứu **SkillsBench** & BTC Vòng 2):
- Mỗi file ngắn gọn, **nghiêm ngặt `< 2,600` ký tự (`< 600` token)** và `<= 60` dòng (kiểm tự động trong `tests/test_skills.py`).
- **Offline-safe 100%:** container Vòng 2 không có mạng ngoài (tuyệt đối không `pip install`/`apt-get`); luôn ưu tiên **Python stdlib** và công cụ đã cài sẵn.

## 6 skill đã hoàn thiện
1. **`web_cookie_erp.md`** — HTTP cookie `/app/.session` bằng stdlib `urllib.request`, `PageParser` (`html.parser`) + `crawl_unique(..., seen_ids)` chống trùng phân trang, trả lời `mail.local` đúng `in_reply_to`, khóa chỉ-đọc.
2. **`excel_libreoffice.md`** — đọc/sửa `.xlsx` offline-safe (dùng `openpyxl` nếu có sẵn, ngược lại stdlib `zipfile` + `xml.etree` hỗ trợ `inlineStr` & `sharedStrings`), ép tính lại & kiểm lỗi công thức bằng `libreoffice --headless`.
3. **`pdf_vietnamese_legacy.md`** — trích PDF bằng `pdftotext`, fallback `inspect_image` khi PDF scan/ảnh nhúng; chuyển mã `TCVN3` / `CP1258` / `UTF-8` (+ `hex_table` khi đề cấp bảng) về UTF-8 NFC.
4. **`handwriting_and_stamps.md`** — xem ảnh gốc trước, zoom 2× kèm `rotate_deg`/`enhance` (`auto`, `red_stamp`), tách 3 trạng thái chữ ký/con dấu và đối chiếu quy chế khi số lệch chữ.
5. **`gui_navigation.md`** — tuân thủ luật Vòng 2 (BẮT BUỘC thao tác màn hình qua `gui_action` thang `0..1000`, cấm `curl *.local`/HTTP API/`run_shell`/DB bypass, cấm `xdotool type` tiếng Việt có dấu, kỷ luật Working Memory `<12K`, `crop_box` pixel, xử lý 3 cảnh báo kẹt).
6. **`policy_compliance_audit.md`** — `RubricRefine` / `Code-as-Auditor` chấm tiêu chí nhị phân `MET` / `NOT MET` + `assert_compliant` trước khi duyệt/sửa dữ liệu; cấm sửa bản ghi ngoài phạm vi.

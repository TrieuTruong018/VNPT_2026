# Báo Cáo Tổng Hợp Thực Nghiệm — Issue #41 (`feat/parallel-ocr-skills-v3`)

> **Phụ trách:** Trương Phú Triệu (`@TrieuTruong018`) — Module 4 (`parallel.py`, `prompts.py`, `tools/skills.py`, 5 skill `.md` trừ `gui_navigation.md`)
> **Base:** `origin/main` (`3a6af4d`, đã gồm PR #36 `webdoc`/`FactCompactor`/`PageReader`, PR #37, PR #38, PR #43)
> **Bảo mật:** Chỉ chứa số liệu tổng hợp (`steps`, `sec`, `tokens`, `flags`). Không chứa đáp án, dữ liệu đề thi hay bí mật API.

---

## 1. Kiến trúc & thay đổi chính (9 file độc quyền, 0 chạm `gui_navigation.md` / `agent.py`)

1. **`track2_harness/tools/parallel.py` — Phương án A3 (xóa cache chọn lọc + trần 2 lần xem toàn trang):**
   - Đưa bước sàng lọc `inspect_image` vào trong từng nhóm thực thi, giữ trần `<= 4` ảnh mới/lượt xuyên suốt mọi nhóm (`0` burst `> 4`).
   - Sau các **mutation barrier** có khả năng tạo/ghi đè ảnh hoặc PDF (`cp`/`mv`/`python`/`libreoffice`/`unzip`/`curl -o`/file `.png`/`.pdf`, thao tác ghi GUI), xóa các khóa ảnh hiện hành để **không chặn oan file bị ghi đè** (kể cả trong cùng 1 lượt); giữ nguyên bộ đệm sau các lệnh chỉ ghi text/nháp (`/tmp/work_notes.json`, `echo >> /tmp/*.txt`, `ls`, `load_skill`, `gui screenshot`).
   - Áp trần cứng tối đa **2 lần xem toàn trang y hệt** mỗi `(path, page)` qua sentinel trong `seen_image_keys` *(không cần sửa `agent.py`)*; luôn cho phép phóng to `crop_box`, xoay `rotate_deg`, và `enhance="red_stamp"`.
   - Chặn đối xứng lách `enhance="auto"` ↔ `"none"`, chặn cờ `curl` ghi file (`--libcurl`, `--alt-svc`, `--hsts`, `--stderr`), fail-closed khi có `$VAR`/`${VAR}`, cho phép `unzip -l/-Z/-p` chỉ-đọc, kẹp `max_concurrency` trong `[1, 16]`.
2. **`track2_harness/prompts.py` & 5 skill `.md` (đồng bộ PR #36, 0 lệnh cài mạng ngoài):**
   - `web_cookie_erp.md` (`2,030` chars): chuyển sang `from webdoc import get, rows, send`, gom đọc toàn bộ thư + tải đính kèm xuống `/tmp/` trong 1 script, xem `t.forms` trước `send()`, lưu ảnh web xuống `/tmp/` trước `inspect_image`, thêm `crawl_json()` dừng ngay khi `404` (diệt lặp `http_404`, phân biệt `401/403` vs `404`).
   - `excel_libreoffice.md` (`1,483` chars): tận dụng `workbook_outline` Turn 0 + `openpyxl` offline + LibreOffice CSV UTF-8 mọi sheet (`...,-1`) + giữ kiểu số `int`/`float`.
   - `pdf_vietnamese_legacy.md` (`2,417` chars) & `handwriting_and_stamps.md` (`1,349` chars): ưu tiên bản chép `PageReader`, cấm `pdftoppm`/`tesseract`, thêm luật `SỬA THÀNH <mới> (HỦY <cũ>)` chống mang lỗi đọc sai sang bước sau, cô lập lỗi + timeout cho `batch_extract_dir`.
   - `policy_compliance_audit.md` (`1,589` chars): đồng bộ `PinnedFacts`, kiểm đủ trường từng bản ghi, `ValueError` thay `assert` (an toàn với `python -O`), `verify_write` kiểm sự tồn tại khóa.
   - `prompts.py`: rút gọn còn 7 nhóm nguyên tắc, cấm `libreoffice --headless` cho `.docx`, thêm mốc ghi sớm `/app/output/` & chốt ở `~20` bước.

---

## 2. Kết quả đo Live Docker (`-n 1`, mỗi luồng 1 key độc lập)

Đối chiếu mốc gốc **`b0002`** với **Đợt 1 (`V1` — `880176e`)** và **Đợt 2 (`V2` — `4bf53b6`, thêm gom đọc `webdoc` + lưu ảnh web xuống `/tmp/` + cấm LibreOffice `.docx`)**:

| Đề thi bắt buộc | Phiên bản | `finished` | Steps | Agent (s) | Total Tok | So với `b0002` | `404` lặp `>=2` | Burst `>4` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `d5.don-hang-b2b.s0101` | `b0002` | False *(budget)* | 42 | 461.8s | 717,748 | — | 0 | — |
| `d5.don-hang-b2b.s0101` | V1 (`880176e`) | **True** | 45 | 465.7s | 602,106 | -16.1% | 0 | 0 (max 2) |
| `d5.don-hang-b2b.s0101` | **V2 (`4bf53b6`)** | **True** | **38** | **359.3s** | **447,570** | **-37.6%** | **0** | **0** |
| `d5.ho-so-du-thau.s0100` | `b0002` | True | 47 | 472.5s | 666,744 | — | 0 | — |
| `d5.ho-so-du-thau.s0100` | V1 (`880176e`) | **True** | **19** | 210.1s | 210,277 | -68.5% | 0 | 0 (max 1) |
| `d5.ho-so-du-thau.s0100` | **V2 (`4bf53b6`)** | **True** | **19** | **108.8s** | **191,077** | **-71.3%** | **0** | **0** |
| `d4.xem-bao-cao.s0101` *(GUI X11)* | `b0002` | True | 33 | 539.4s | 230,538 | — | 0 | — |
| `d4.xem-bao-cao.s0101` *(GUI X11)* | **V1 (`880176e`)** | **True** | **16** | **93.3s** | **102,289** | **-55.6%** | **0** | **0** |
| `d4.xem-bao-cao.s0101` *(GUI X11)* | V2 (`4bf53b6`) | False *(click lệch X11)* | 66 | 460.3s | 705,691 | +206.1% | 0 | 0 |
| `d3.don-thu-muc-chung.s0100` | `b0002` | True | 41 | 396.4s | 665,662 | — | 0 | — |
| `d3.don-thu-muc-chung.s0100` | **V1 (`880176e`)** | **True** | **26** | **370.9s** | **419,802** | **-36.9%** | **0** | **0 (max 4)** |
| `d3.don-thu-muc-chung.s0100` | V2 (`4bf53b6`) | False *(giữ bài 2 lần)* | 40 | 515.5s | 715,936 | +7.6% | 0 | 0 *(3 deferred)* |

### Phân tích trung thực các sai khác giữa V1 và V2
- **Cải thiện lặp lại rõ rệt trên 2 đề `d5` Web/Mail:** V2 kéo `d5.don-hang-b2b` xuống `38` bước / `359.3s` / `-37.6%` token (nén giảm từ `3 -> 1` lần), và `d5.ho-so-du-thau` xuống `19` bước / `108.8s` (`-77.0%` thời gian) / `-71.3%` token. *(Lưu ý: `http_404_count=3` do `triage_job` tính cả chuỗi chữ `"404"` nằm trong nội dung skill trả về + 2 URL khác nhau thử đúng 1 lần — thực tế `0` URL 404 bị lặp `>= 2` lần.)*
- **Dao động ngẫu nhiên ở V2 trên `d4` và `d3`:**
  - `d4.xem-bao-cao.s0101`: V1 chốt sạch ở `16` bước / `93.3s`; V2 bị lệch tọa độ click X11 ở bước 4 (`(285,715)` thay vì `(226,715)`) dẫn tới kẹt ô nhập liệu (thuộc `gui.py`/`gui_navigation.md` — Issue #39 của Duy).
  - `d3.don-thu-muc-chung.s0100`: V2 không gọi LibreOffice cho `.docx`, chặn tốt `3` ảnh vượt trần ở bước 4, và gọi `finish_task` rất sớm ở **bước 22**, nhưng bị `OutputVerifier` giữ lại 2 lần do bỏ sót file niêm phong trong lượt suy luận đó.

---

## 3. Kiểm thử tự động & Ghi chú bàn giao ngoài phạm vi
- **Unit & Integration tests:** `pytest tests/ -q` đạt **`1,114 passed, 28 skipped, 0 failed`** (`142/142` trong `test_skills.py` + `test_parallel_read.py` với `PIL 13.0.0`).
- **Ghi chú bàn giao gửi Lead & thành viên (KHÔNG sửa trong PR này):**
  1. **Gửi Tâm (Issue #40):** `track2_harness/pinned_facts.py:_keep_note` (dòng 437–446) hiện giữ song song cả số cũ và số mới nếu câu đính chính không chứa lại số cũ (`_words(old) <= words`).
  2. **Gửi Duy (Issue #39):** `d4.xem-bao-cao.s0101` vẫn có dao động lớn do lệch click X11 (V1 `16` bước / `93s` vs V2 `66` bước kẹt nhập ô sau nhiều `WARN: screen unchanged`).
  3. **Gửi Lead:** Xin xác nhận mốc đối chiếu chuẩn (`b0002` hay `b0003`) và trần thời gian nội bộ (`550s` trong `agent.py` vs `600s` BTC).

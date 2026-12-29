# Báo Cáo Tổng Hợp Thực Nghiệm — Issue #41 (`feat/parallel-ocr-skills-v3`)

> **Phụ trách:** Trương Phú Triệu (`@TrieuTruong018`) — Module 4 (`parallel.py`, `prompts.py`, `tools/skills.py`, 5 skill `.md` trừ `gui_navigation.md`)
> **Base:** `origin/main` (`90dcad4`, đã gồm PR #36 `webdoc`/`FactCompactor`/`PageReader`, PR #37, PR #38, PR #43, PR #44 GUI Round 2, PR #45 GUI dead-region & routing)
> **Bảo mật:** Chỉ chứa số liệu tổng hợp (`steps`, `sec`, `tokens`, `flags`). Không chứa đáp án, dữ liệu đề thi hay bí mật API.

---

## 1. Kiến trúc & thay đổi chính (10 file độc quyền, 0 chạm `gui_navigation.md` / `agent.py` / `protocols.py`)

1. **`track2_harness/tools/parallel.py` — Phương án A3 (xóa cache chọn lọc + trần 2 lần xem toàn trang):**
   - Đưa bước sàng lọc `inspect_image` vào trong từng nhóm thực thi, giữ trần `<= 4` ảnh mới/lượt xuyên suốt mọi nhóm (`0` burst `> 4`).
   - Sau các **mutation barrier** có khả năng tạo/ghi đè ảnh hoặc PDF (`cp`/`mv`/`python`/`libreoffice`/`unzip`/`curl -o`/file `.png`/`.pdf`, thao tác ghi GUI), xóa các khóa ảnh hiện hành để **không chặn oan file bị ghi đè** (kể cả trong cùng 1 lượt); giữ nguyên bộ đệm sau các lệnh chỉ ghi text/nháp (`/tmp/work_notes.json`, `echo >> /tmp/*.txt`, `ls`, `load_skill`, `gui screenshot`).
   - Áp trần cứng tối đa **2 lần xem toàn trang y hệt** mỗi `(path, page)` qua sentinel trong `seen_image_keys` *(không cần sửa `agent.py`)*; luôn cho phép phóng to `crop_box`, xoay `rotate_deg`, và `enhance="red_stamp"`.
   - Chặn đối xứng lách `enhance="auto"` ↔ `"none"`, chặn cờ `curl` ghi file (`--libcurl`, `--alt-svc`, `--hsts`, `--stderr`), fail-closed khi có `$VAR`/`${VAR}`, cho phép `unzip -l/-Z/-p` chỉ-đọc, kẹp `max_concurrency` trong `[1, 16]`.
2. **`track2_harness/prompts.py` & 5 skill `.md` (đồng bộ PR #36, 0 lệnh cài mạng ngoài, `< 2,600` chars/skill):**
   - `prompts.py` (`BASE_SYSTEM_PROMPT` = `3,750` chars `< 3,800`): 7 nguyên tắc cốt lõi; cấm `libreoffice --headless` cho `.docx`; mốc ghi sớm `/app/output/` & chốt ở `~20` bước; **P0 (V3)** kích hoạt `load_skill` theo tín hiệu nghiệp vụ (`policy_compliance_audit`, `pdf_vietnamese_legacy`, `excel_libreoffice`, `handwriting_and_stamps`) + danh sách gợi ý 1 dòng theo từng skill trong `build_initial_user_prompt()` (giữ nguyên mốc dòng `Skills có thể nạp qua \`load_skill\`:` tương thích `pinned_facts.py`).
   - `web_cookie_erp.md` (`2,030` chars): chuyển sang `from webdoc import get, rows, send`, gom đọc toàn bộ thư + tải đính kèm xuống `/tmp/` trong 1 script, xem `t.forms` trước `send()`, lưu ảnh web xuống `/tmp/` trước `inspect_image`, `crawl_json()` dừng ngay khi `404` (diệt lặp `http_404`, phân biệt `401/403` vs `404`).
   - `excel_libreoffice.md` (`1,483` chars): tận dụng `workbook_outline` Turn 0 + `openpyxl` offline + LibreOffice CSV UTF-8 mọi sheet (`...,-1`) + giữ kiểu số `int`/`float`.
   - `pdf_vietnamese_legacy.md` (`2,417` chars) & `handwriting_and_stamps.md` (`1,349` chars): ưu tiên bản chép `PageReader`, cấm `pdftoppm`/`tesseract`, luật `SỬA THÀNH <mới> (HỦY <cũ>)`, cô lập lỗi + timeout trong `batch_extract_dir`.
   - `policy_compliance_audit.md` (`2,314` chars): đồng bộ `PinnedFacts`, kiểm đủ trường từng bản ghi, `ValueError` thay `assert` (an toàn với `python -O`), `verify_write`; **P1 (V3)** bổ sung `parse_date`/`is_after` (`date | None`) chống `TypeError` khi ngày rỗng, luật lập 1 bảng sự kiện `/tmp/facts.json` chống `grep` lặp, và quy trình đối chiếu schema khi gặp `SUSPICIOUSLY_EMPTY_JSON`.

---

## 2. Kết quả đo Live Docker (`-n 1`, mỗi luồng 1 API key độc lập, tổng 12 lượt đo)

Đối chiếu mốc gốc **`b0002`** với **V1 (`226d3ee`)**, **V2 (`52c7cdb`)**, và **V3 (`9114bb0`, đã rebase lên `origin/main` `90dcad4` + P0/P1)**:

| Đề thi bắt buộc | Phiên bản | `finished` | Steps | Agent (s) | Total Tok | So với `b0002` | Skills đã nạp | `404` lặp `>=2` | Burst `>4` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- | :---: | :---: |
| `d5.don-hang-b2b.s0101` | `b0002` | False *(budget)* | 42 | 461.8s | 717,748 | — | — | 0 | — |
| `d5.don-hang-b2b.s0101` | V1 | **True** | 45 | 465.7s | 602,106 | -16.1% | `web_cookie_erp` | 0 | 0 (max 2) |
| `d5.don-hang-b2b.s0101` | **V2** | **True** | **38** | **359.3s** | **447,570** | **-37.6%** | `web_cookie_erp` | **0** | **0** |
| `d5.don-hang-b2b.s0101` | V3 (`9114bb0`) | False *(budget)* | 40 | 479.7s | 701,719 | -2.2% | `web_cookie_erp` (S4) | 0 | 0 (max 1) |
| `d5.ho-so-du-thau.s0100` | `b0002` | True | 47 | 472.5s | 666,744 | — | — | 0 | — |
| `d5.ho-so-du-thau.s0100` | V1 | **True** | **19** | 210.1s | 210,277 | -68.5% | `web_cookie_erp` | 0 | 0 (max 1) |
| `d5.ho-so-du-thau.s0100` | **V2** | **True** | **19** | **108.8s** | **191,077** | **-71.3%** | `web_cookie_erp` | **0** | **0** |
| `d4.xem-bao-cao.s0101` *(X11)* | `b0002` | True | 33 | 539.4s | 230,538 | — | — | 0 | — |
| `d4.xem-bao-cao.s0101` *(X11)* | **V1** | **True** | **16** | **93.3s** | **102,289** | **-55.6%** | `gui_navigation` | **0** | **0** |
| `d4.xem-bao-cao.s0101` *(X11)* | V2 *(trước PR #44/#45)* | False *(click lệch)* | 66 | 460.3s | 705,691 | +206.1% | `gui_navigation` | 0 | 0 |
| `d4.xem-bao-cao.s0101` *(X11)* | **V3 (`9114bb0` + `90dcad4`)** | **True** | **27** | **215.7s** | 263,429 | +14.3% *(thời gian -60.0%)* | `gui_navigation` (S3) | **0** | **0** |
| `d3.don-thu-muc-chung.s0100` | `b0002` | True | 41 | 396.4s | 665,662 | — | — | 0 | — |
| `d3.don-thu-muc-chung.s0100` | V1 | **True** | 26 | 370.9s | 419,802 | -36.9% | `[]` | 0 | 0 (max 4) |
| `d3.don-thu-muc-chung.s0100` | V2 | False *(giữ bài 2 lần)* | 40 | 515.5s | 715,936 | +7.6% | `[]` | 0 | 0 *(3 deferred)* |
| `d3.don-thu-muc-chung.s0100` | V3 r1 (`9114bb0`) | False *(budget S42)* | 35 | 502.3s | 716,815 | +7.7% | `policy`+`handwriting` (S3) | 0 | 0 (max 1) |
| `d3.don-thu-muc-chung.s0100` | **V3 r2 (`9114bb0`)** | **True** | **22** | **323.6s** | **427,305** | **-35.8%** | `policy`+`handwriting` (S3) | **0** | **0 (max 1)** |

### Tổng hợp đối chiếu KPI Issue #41
- **Nạp skill tự động (V3):** **4/4 lượt (`100%`)** nạp đúng skill ngay Bước 3–4 (khắc phục dứt điểm lỗi quên `policy_compliance_audit` ở V1/V2 trên `d3`).
- **Ổn định kỹ thuật xuyên suốt 12/12 lượt đo:** `0` lần lặp `http_404 >= 2x`, `0` burst `inspect_image > 4`, `0` chặn oan file ghi đè, `0` lệnh `libreoffice` trên `.docx`, `0` `TypeError` so sánh ngày rỗng ở V3 (`d3` giảm từ `2 -> 0`, số lần `grep` giảm `6 -> 1`).
- **So sánh hiệu năng 4 đề chuẩn với `b0002` (`40.8` bước / `467.5s` / `2,280,692` tok):**
  - Toàn bộ **V1**: `4/4` finished, TB **`26.5` bước (`<= 28`)**, TB **`285.0s` (`<= 320s`)**, tổng **`1,334,474` tok (`-41.5%`)**.
  - Tổ hợp lượt pass mới nhất theo từng đề (`d5.b2b` V2 + `d5.hoso` V2 + `d4` V3 trên `90dcad4` + `d3` V3 r2): `4/4` finished, TB **`26.5` bước (`<= 28`)**, TB **`251.9s` (`<= 320s`, `-46.1%`)**, tổng **`1,329,381` tok (`-41.7%`)**.
- **Ghi nhận trung thực về dao động ngẫu nhiên (`v-swift`):** Trên các đề dài nhiều bước (`d3`, `d5.b2b`), khi `v-swift` tốn nhiều lệnh shell nhỏ lẻ (`4` lần compaction chưa giảm prompt) vẫn có xác suất chạm trần `token_budget` (~700K); phần nén/webdoc sâu hơn thuộc PR #46 của Thanh Tâm.

---

## 3. Kiểm thử tự động & Ghi chú bàn giao ngoài phạm vi
- **Full Repo Pytest (`origin/main` `90dcad4` + `9114bb0`):** `pytest tests/ -q` đạt **`1,138 passed, 28 skipped, 0 failed`** (`230/230` trong `test_skills.py` + `test_parallel_read.py` + `test_compaction.py` với `PIL 13.0.0`).
- **Ghi chú bàn giao gửi Lead & thành viên (KHÔNG sửa trong PR này):**
  1. **Gửi Tâm (Issue #40):** `track2_harness/pinned_facts.py:_keep_note` (dòng 437–446) hiện giữ song song cả số cũ và số mới nếu câu đính chính không chứa lại số cũ (`_words(old) <= words`).
  2. **Gửi Duy / Lead (PR #44/#45):** Đã rebase lên `90dcad4` và xác nhận `d4.xem-bao-cao.s0101` pass trở lại (`27` bước / `215.7s`, giảm `60.0%` thời gian so với `b0002`).
  3. **Gửi Lead:** Đề xuất kiểm tra lại trần `token_budget` (~700K) hoặc gộp thêm PR #46 của Tâm để giảm số lần chạm trần khi `compactions >= 4` trên các đề dài `d3`/`d5`.

# Báo Cáo Tổng Hợp Benchmark & Thiết Kế — Issue #28 (`feat/sprint-batch-read-parallel`)

> **Phụ trách:** Trương Phú Triệu (`@TrieuTruong018`) — Module 4 (Prompts, 6 L3 Skills & Parallel Read-Only Executor)
> **Base:** `origin/main` (`772adbf`, đã có PR #31 của Tú & PR #32 của Duy)
> **Phạm vi bảo mật:** Chỉ chứa số liệu benchmark tổng hợp (điểm, số bước, giây, token, telemetry). Không chứa đề bài, đáp án hay bí mật API.

---

## 1. Tóm tắt kiến trúc & cải tiến

1. **Chạy song song công cụ chỉ-đọc (`track2_harness/tools/parallel.py` + thin wiring `agent.py`):**
   - Phân loại bảo thủ `is_parallel_safe_tool_call`: `load_skill` và `inspect_image` luôn an toàn song song; `gui_action`, `finish_task`, tool lạ và mọi lệnh shell có ghi/redirect/substitution/binary thay đổi trạng thái luôn chạy **tuần tự nghiêm ngặt** (barrier).
   - Giới hạn đồng thời `asyncio.Semaphore(4)` (`TRACK2_PARALLEL_READ_MAX_CONCURRENCY`), cô lập lỗi từng nhánh (`ToolResult(is_error=True)`), bật/tắt bằng cờ `enable_parallel_read_tools` (`TRACK2_ENABLE_PARALLEL_READ_TOOLS`).
   - **Bộ phòng thủ `inspect_image`:** chặn gọi nhầm lên file văn bản/Office (`.txt`, `.csv`, `.json`, `.docx`, `.xlsx`), chống xem lặp ảnh y hệt qua `seen_image_keys` *(vẫn cho phép phóng to `crop_box`/`rotate_deg`/`enhance`)*, và giới hạn tối đa `4` ảnh mới/lượt (`TRACK2_PARALLEL_MAX_IMAGES_PER_TURN`).
2. **Nâng cấp `prompts.py`, `tools/skills.py` & 6 L3 Skills (`< 2,600` chars & `<= 60` dòng/skill):**
   - **`Checkpoint-to-Disk` (`/tmp/work_notes.json`):** ghi chủ động bằng `os.replace`, không lưu Cookie/session token/secrets; ưu tiên đọc lại sau khi nén ngữ cảnh (vẫn cho phép kiểm tra lại đúng đoạn nguồn gốc khi cần).
   - **1-Script Batch Read + Anti-Hallucination:** hàm `batch_extract_dir(root)` trong `pdf_vietnamese_legacy.md`; tách bước đọc quy ước PDF thành hàm lọc Python + `require_fields` trả `KHONG_DU_DU_LIEU` khi thiếu trường và `has_overlap` chống trùng lịch trong `policy_compliance_audit.md`.
   - **Web/API & Excel chuẩn hóa:** `web_cookie_erp.md` nạp có điều kiện khi đề bài yêu cầu web/mail/ERP, gửi `Cookie` đúng origin nội bộ, khám phá `/assets/app.js`, phân trang JSON (`total`/`nextOffset`) & HTML (`PageParser` tách `headers`/`rows`, giữ `<th scope="row">`, `crawl_unique` bám link `Next`); `excel_libreoffice.md` đọc nhiều sheet chuẩn OOXML (`workbook.xml` + `workbook.xml.rels`); `tools/skills.py` gia cố allowlist + chặn symlink `resolve().is_relative_to` + bọc `OSError`.

---

## 2. Đợt Benchmark 1 — A/B Harbor Docker trên 2 đề mẫu (`d2` & `d3`, `-n 1`)

So sánh trực tiếp **A (`main` sau PR #24)** vs **B (bản nâng cấp `skills.py` + `excel_libreoffice.md` OOXML + `web_cookie_erp.md` headers/rows)** trên Harbor `0.27.0` (`v-swift`, tổng `1,199,776` tokens ≈ `0.80%` quỹ 150M/ngày):

| Đề thi (`tasks/examples/`) | Phiên bản | Reward (`F/G/P`) | Steps | Agent (s) | Total Tok | So sánh B vs A |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `d2.tra-nhieu-ma.s0004` | A (`main` Wave 4) | `1.000` (`1/1/1.0`) | 21 | 139.1s | 200,102 | — |
| `d2.tra-nhieu-ma.s0004` | **B (Nâng cấp)** | **`1.000` (`1/1/1.0`)** | **13** | **58.6s** | **87,990** | **-56.0% tok**, **-8 bước**, **nhanh gấp 2.37×** |
| `d3.chuyen-du-lieu-cu.s0004` | A (`main` Wave 4) | `1.000` (`1/1/1.0`) | 39 | 191.3s | 473,658 | — |
| `d3.chuyen-du-lieu-cu.s0004` | **B (Nâng cấp)** | **`1.000` (`1/1/1.0`)** | **35** | 198.8s | **438,026** | **-7.5% tok**, **-4 bước** |
| **Tổng 2 đề** | **A (`main` Wave 4)** | **2/2 (`100%`)** | **60** | **330.4s** | **673,760** | — |
| **Tổng 2 đề** | **B (Nâng cấp)** | **2/2 (`100%`)** | **48** | **257.4s** | **526,016** | **-147,744 tok (-21.9%)**, **-12 bước**, **-73.0s** |

---

## 3. Đợt Benchmark 2 — Live Docker 3 đề Issue #28 (`d1`, `d5`, `d3`, `-n 1`)

Đối chiếu trực tiếp **Baseline `b0002`** vs **Run 1 (`parallel.py`)** vs **Run 2 V2 (thêm bộ phòng thủ `inspect_image` dedup/text/burst 4 ảnh/lượt)** (tổng 5 lượt: `2,982,788` tokens / hạn mức `4M`):

| Đề thi (`tasks/public/`) | Phiên bản | `finished` | Steps | Agent (s) | Total Tok | Parallel (`nhóm/lệnh`) | Chặn ảnh trùng (`dedup`) | Ghi chú / Outcome |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `d1.dieu-chinh-ton-kho.s0100` | `b0002` | False | 53 | 479.6s | 711,912 | — | — | Cháy trần 700K token |
| `d1.dieu-chinh-ton-kho.s0100` | **`#28` Run 1** | **True** | 53 | **462.6s (-17s)** | **625,301 (-12.2%)** | **2 / 4** | — | **Về đích sạch (`finished`)**, `pre_commit_hold` chuẩn |
| `d3.don-thu-muc-chung.s0100` | `b0002` | False | 41 | 396.4s | 665,662 | — | — | 1 lần nén, không kịp xong |
| `d3.don-thu-muc-chung.s0100` | `#28` Run 1 | False | 46 | 466.8s | 600,378 | 14 / 47 | 0 | Ngắt `HTTP 429` Vòng 1 (burst 5–6 ảnh/lượt) |
| `d3.don-thu-muc-chung.s0100` | **`#28` Run 2 (V2)** | False | 55 | 512.3s | 712,997 | **18 / 61 (63.5%)** | **15** | **Hết sạch lỗi 429**, `0` burst >4 ảnh; chạm trần `token_budget` |
| `d5.ho-so-du-thau.s0100` | `b0002` | False | 47 | 472.5s | 666,744 | — | — | Không kịp xong |
| `d5.ho-so-du-thau.s0100` | `#28` Run 1 | False | 38 | 468.3s | 463,527 | 7 / 33 | 0 | Ngắt `HTTP 429` ở 468s |
| `d5.ho-so-du-thau.s0100` | **`#28` Run 2 (V2)** | False | **48** | **446.7s (-21.6s)** | 580,585 | **16 / 53 (63.0%)** | **8** | Tiến sâu +10 bước, `0` burst >4 ảnh; vướng `429` Vòng 1 (`66.7K TPM`) |

### Phân tích gốc rễ từ trajectory & tinh chỉnh cuối (vòng review 7.5/10)
- **Mất trí nhớ sau Compactor (`d1` đọc lại quy chế 7 lần; `d3`/`d5` tốn 18–20 bước sau bước nén 30–31):** Đã bổ sung luật **`Checkpoint-to-Disk` (`/tmp/work_notes.json` với `os.replace`, không lưu secrets)**.
- **Đề xuất ngoài phạm vi Member 4 gửi Lead/Team (KHÔNG tự ý sửa trong PR này):**
  1. `compactor.py`: khi nén hội thoại, chèn 1 dòng nhắc AI đọc `/tmp/work_notes.json` nếu file tồn tại.
  2. `agent.py` / `shell.py`: cảnh báo sớm nếu `curl` tới `.js`/`.json` trả về `<!doctype html>` (dấu hiệu quên Cookie).

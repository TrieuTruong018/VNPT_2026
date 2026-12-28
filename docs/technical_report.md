# Báo cáo Kỹ thuật — VNPT AI Hackathon 2026 Track 2 (The Builder)

## 1. Bối cảnh Bài toán (2026)

Track 2 năm **2026** là **Enterprise Agentic Benchmark** chạy trên framework **Harbor (`harbor==0.27.0`)**:

| Hạng mục | Chi tiết 2026 (`data/kit`) |
| :--- | :--- |
| **Quy mô** | **100 task public** (`d1`–`d6`, không có bộ chấm) + **6 task ví dụ** (có `tests/` và `oracle`) |
| **Giới hạn thời gian** | `600s` (10 phút) mỗi task |
| **Ngân sách & Rate Limit (API v1.2 + Vòng 2)** | **Vòng 1:** **200K TPM / 20 RPM** chung 3 model (tỉ lệ **6:5:4**: `v-flash` 128K · 80K/phút · 60M/ngày, `v-swift` 64K · 66.7K/phút · 50M/ngày, `v-pro` 64K · 53.3K/phút · 40M/ngày = **150M/ngày**). **Vòng 2 (riêng mỗi task):** **30 RPM / 300K TPM / 5 concurrent**; `VNPTAI_MODELS` thứ tự `v-flash,v-swift,v-pro`; BTC không retry 429/5xx |
| **Cách chấm** | Trạng thái cuối cùng trong container (`/app/output/*`, `db_diff.jsonl`, `gui_diff.jsonl`, `action_log.jsonl`) + bắt buộc `agent/trajectory.json` chuẩn **ATIF v1.8** |
| **Đóng gói nộp bài** | **Vòng 1:** `track2 submit pack <batch_id>` → `batch_<id>.zip` (**≤ 200 MB**, **5 lần/ngày**). **Vòng 2 (31/12/2026 `00:00–23:59`, ≤ 3 lần, tính lần cuối):** `code.zip` (**≤ 1 GB**, kèm `submission.json` & `bao_cao_ky_thuat.pdf` ≤ 5 trang) + `image.tar.gz` (**≤ 2 GB**, `linux/amd64`, Python 3.12, `harbor==0.27.0`, `uid 65534`, `--read-only`, không mạng) qua Google Drive + `sha256` |

### Phân bố 100 task public

| Domain | Số lượng | Nội dung chính | Giao thức |
| :--- | :---: | :--- | :--- |
| `d1` | 17 | Quản trị bán hàng/ERP (giá, tồn kho, nhập kho, duyệt phiếu chi) | 14× HTTP (`shop.local`) + **3× HTTP Desktop GUI** (`gui.local:8000`) |
| `d2` | 17 | Excel/kế toán/bảng lương (verifier tính lại bằng LibreOffice) + sổ quỹ/nghỉ phép | 13× Shell/Python/XLSX + **4× X11 GUI** (`DISPLAY=:99`) |
| `d3` | 17 | Dọn thư mục, backup, log, PII, sửa config, chuyển mã Việt cũ (TCVN3/VNI/VISCII/CP1258) | 17× Pure Shell/Python |
| `d4` | 16 | OCR hóa đơn in & viết tay (luật số vs chữ), công văn, đối chiếu chứng từ | 8× Vision file + **8× X11 GUI Document Viewer** (`DISPLAY=:99`) |
| `d5` | 16 | Workflow đa kênh: email (`mail.local`) + đính kèm + PDF quy chế + dấu đỏ/chữ ký | 12× Mail/Shop/Files + **4× HTTP Desktop GUI** (`gui.local:8000`) |
| `d6` | 17 | Tuân thủ quy chế (hoàn tiền, mã giảm giá, công tác phí, nghỉ phép, công nợ) | 13× HTTP (`shop.local`/`erp.local`) + **4× HTTP Desktop GUI** (`gui.local:8000`) |

---

## 2. Cơ sở thực nghiệm chốt kiến trúc

Chi tiết đầy đủ nằm tại [docs/baseline_and_probe_report.md](baseline_and_probe_report.md). 4 phát hiện quyết định:

1. **Đột phá GUI `0..1000` normalized:** Khi yêu cầu pixel `1280×800`, cả 3 model trượt `0/6` (`205–225 px`) vì mặc định xuất tọa độ chuẩn hóa **`0..1000`**. Khi quy đổi `0..1000 → 1280×800`: **`v-pro` trúng `6/6` (sai số trung bình `2.8 px`!)**, `zoom` `1/1` (`2.6 px`); **`v-swift` `5/6` (`26.9 px`)**; **`v-flash` `1/6` (`48.1 px`)**. Kẻ lưới tọa độ làm `v-pro` tệ đi (`5/6`, `39.7 px`).
2. **Quota & Rate Limit `v-pro`:** Burst đồng thời `Semaphore(3)` gây **HTTP 429** trên cả 4 lần gọi `v-pro`. Khi chạy tuần tự có nhịp nghỉ, **`v-pro (reasoning_effort="medium")`** đạt `3/3` trong **`7.02s` (`1,047` reasoning tokens)** — nhanh gấp 3× và ít token hơn 5× so với `v-swift (think_on)`.
3. **Bùng nổ token ở `terminus-2` (`d1`):** `v-swift` (thinking OFF) đạt ngay **`1.00`** trên `d2` (Excel, `38.8K` tok) và `d3` (TCVN3/VNI, `181.6K` tok), nhưng **`d1` đốt `496,762` tokens trong 19 bước** do không có Observation Masking & bị dump HTML thô liên tục. Ngoài ra `d4` thất bại vì `terminus-2` không có tool xem ảnh nên đi cài `tesseract`.
4. **Thư viện trong `track2-env-base` rất gọn:** Không cài sẵn `requests`, `openpyxl`, `fitz`, `PIL`, `tesseract`, `hexdump`. Do đó Bootstrap Turn 0 cần liệt kê rõ công cụ có sẵn và Skill ưu tiên Python stdlib (`urllib.request`, `html.parser`, `re`, `json`).

---

## 3. Chiến lược Reuse-First (OSS Stack)

| Thành phần | OSS Repo / Library tái sử dụng | Vai trò trong `track2_harness/` |
| :--- | :--- | :--- |
| **Harbor Runner & ATIF** | `harbor==0.27.0` (`BaseAgent`, `Terminus2.MODEL_CONNECTION`, `harbor.models.trajectories`, `TrajectoryValidator`) | Tích hợp trực tiếp, validate ATIF v1.8 trước khi nộp |
| **Native Tool Loop & QA Gate** | Pattern từ `krafton-ai/KIRA` (Apache-2.0) & `phuryn/mini-harness` | Bỏ text-parsing regex; native `tools`, cắt output 24 KB, xác nhận kép tại `finish_task` |
| **Turn 0 Bootstrap** | Pattern từ `stanford-iris-lab/meta-harness-tbench2-artifact` | Chạy 1 lệnh shell chụp `/app/files`, token, `DISPLAY`, gói cài sẵn trước Turn 1 |
| **Context Compaction** | Pattern từ `pydantic/pydantic-ai-harness` (`compaction`) | Observation Masking (giữ 3–4 output mới) + Image Window (2–3 ảnh) + `v-flash` tóm tắt >44K |
| **Model Routing** | Pattern từ `JevAgentHarness/JevAgentHarness` + `tenacity` | `v-swift` mặc định, `v-pro (medium)` qua `VProPacer`, `v-flash` (128K) compactor/fallback |
| **GUI Grounding** | Pattern từ `spencerkinney/opus-5-5-computer-use` (`xdotool`, `import`, Pillow) | 1 tool thống nhất cho HTTP Desktop + X11 Xvfb, hệ `0..1000` native + `zoom` + `xclip` |
| **On-Demand Skills** | Pattern từ `benchflow-ai/skillsbench` | 6 playbook Markdown L3 (`<600` tok + code mẫu chạy được) tự nạp qua `load_skill` |

---

## 4. Hợp đồng 5 module độc lập (`track2_harness/protocols.py`)

Nguyên tắc: **không viết rule if-else theo tên task `d1`..`d6`**. Mọi module giao tiếp qua các dataclass/Protocol chuẩn trong [track2_harness/protocols.py](../track2_harness/protocols.py):

1. **Module 1 — Core Loop, Pacer & ATIF (`Lead` · `feat/core-loop`)**
   - `agent.py`, `llm_client.py`, `compactor.py`, `trajectory.py`, `protocols.py`.
   - Điều phối vòng lặp native tool calling, route `v-swift`/`v-pro`/`v-flash`, kiểm soát `VProPacer`, nén context, ghi `trajectory.json` (loại bỏ base64 ảnh gốc để zip `<200 MB`), để lỗi hạ tầng nổi lên cho Harbor retry.
2. **Module 2 — Bootstrap, Shell & Output Verifier (`Thanh Tâm` · `feat/shell-verifier`)**
   - `track2_harness/tools/bootstrap.py`, `shell.py`, `verifier.py`.
   - Chụp trạng thái môi trường trước Turn 1; chạy lệnh bash/Python có timeout + cắt thông minh head/tail ≤24 KB; kiểm tra toàn bộ `/app/output/*` (cú pháp JSON/CSV/XLSX, chạy thử LibreOffice recalc nếu có `.xlsx`, kiểm tra không mutate thư mục nguồn) trước khi kết thúc.
3. **Module 3 — Unified GUI (`0..1000`) & Vision (`Phạm Duy` · `feat/gui-vision`)**
   - `track2_harness/tools/gui.py`, `vision.py`.
   - `gui_action`: thống nhất HTTP API (`gui.local:8000`) và X11 (`DISPLAY=:99`), nhận tọa độ `0..1000`, tự quy đổi bằng `norm_to_screen_px()`, hỗ trợ `zoom` crop 2× và gõ tiếng Việt qua `xclip`.
   - `inspect_image`: đọc ảnh PNG/JPG hoặc render 1 trang PDF sang ảnh nén nhẹ + hỗ trợ `crop_box` phóng to 2× vùng con dấu đỏ/chữ ký/chữ viết tay.
4. **Module 4 — System Prompt & 6 L3 Skills (`Phú Triệu` · `feat/prompts-skills`)**
   - `track2_harness/prompts.py`, `track2_harness/tools/skills.py`, `track2_harness/skills/*.md`.
   - Prompt ngắn gọn khai thác khả năng tự lập kế hoạch & viết script Python của model; 6 skill `<600` tok/skill (`web_cookie_erp`, `excel_libreoffice`, `pdf_vietnamese_legacy`, `handwriting_and_stamps`, `gui_navigation`, `policy_compliance_audit`).
5. **Module 5 — Eval Suite & Pre-Pack Audit (`Cẩm Tú` · `feat/eval-ops`)**
   - `eval/compare_runs.py`, `scripts/pre_pack_audit.py`, `docs/runbook_track2.md`.
   - So sánh tự động giữa các lần chạy Harbor (`terminus-2` vs `VNPTAgent`), kiểm tra ATIF schema + quét lộ API key + ước lượng dung lượng `<200 MB` trước khi chạy `track2 submit pack`.

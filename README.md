# VNPT AI Hackathon 2026 — Track 2 (The Builder)

Repository xây dựng **Adaptive Agent Harness** điều khiển 3 mô hình VNPT AI (`v-swift`, `v-flash`, `v-pro`) giải quyết **100 task doanh nghiệp thực tế** chạy trong Docker container qua framework **Harbor (`harbor==0.27.0`)**.

> **Lưu ý quan trọng:** Codebase trắc nghiệm MCQ cũ của năm 2025 (`val.json`, `test.json`, `src/`, FAISS/BM25, `predict.py`) **không còn áp dụng** cho cuộc thi 2026 và đã được lưu trữ tại branch [`archive/mcq-v1`](https://github.com/CaoAnhNato/VNPT_2026_Track02/tree/archive/mcq-v1). Nhánh `main` chỉ chứa duy nhất hệ thống Track 2 **2026**.

---

## 1. Tóm tắt bài toán Track 2 (2026)

- **Đầu vào:** 100 task public (`d1`–`d6`) + 6 task ví dụ có bộ chấm (`tasks/examples/`). Mỗi task là một môi trường Docker riêng biệt (tối đa `600s`/task), chấm điểm theo **trạng thái cuối cùng** (`/app/output/*`, `db_diff.jsonl`, `gui_diff.jsonl`, `action_log.jsonl`) và bắt buộc ghi `trajectory.json` chuẩn **ATIF v1.8**.
- **6 nhóm nghiệp vụ (`d1`–`d6`):**
  - `d1` (17 task): Quản trị bán hàng/ERP (`shop.local`) — cập nhật giá, tồn kho, nhập kho, 3 task duyệt phiếu chi qua HTTP Desktop GUI.
  - `d2` (17 task): Excel/Kế toán/Bảng lương (verifier mở lại bằng **LibreOffice**) + 4 task duyệt sổ quỹ/nghỉ phép qua X11 GUI.
  - `d3` (17 task): File/Log/Backup/PII/Config & chuyển bảng mã Việt cũ (TCVN3, VNI-Windows, VISCII, CP1258).
  - `d4` (16 task): OCR hóa đơn in & viết tay (luật số vs chữ) + 8 task xem chứng từ qua X11 GUI.
  - `d5` (16 task): Workflow đa kênh (email `mail.local` + đính kèm + PDF quy chế + kiểm tra con dấu đỏ/chữ ký + 4 task HTTP Desktop GUI).
  - `d6` (17 task): Tuân thủ quy chế (hoàn tiền, mã giảm giá, công tác phí, nghỉ phép, công nợ + 4 task HTTP Desktop GUI).
- **2 giao thức GUI (23/100 task):** 11 task HTTP Desktop API (`http://gui.local:8000`, `1280×720`) và 12 task Xvfb X11 (`DISPLAY=:99`, `1280×800`).
- **Quota & Đóng gói:** **150M token** dùng chung cho 3 model; gói nộp `batch_<id>.zip` tối đa **200 MB** (không được dump base64 ảnh gốc vào `trajectory.json`); tối đa **5 lần nộp/ngày**.

---

## 2. Quy tắc Git Branch & Pull Request (BẮT BUỘC)

- **TUYỆT ĐỐI KHÔNG push thẳng lên `main`.**
- Mỗi thành viên làm việc trên **branch riêng**, chỉ sửa file thuộc module của mình:
  ```bash
  git pull origin main
  git checkout -b feat/<ten-module>
  # ... code + tự test ...
  python -m pytest tests/ -v
  git add <file-thuoc-module-cua-ban>
  git commit -m "feat(<scope>): ..."
  git push -u origin feat/<ten-module>
  ```
- Mở **Pull Request** về `main` trên GitHub và kéo card Trello sang cột **PR Review**.
- **TUYỆT ĐỐI KHÔNG** commit `.env`, `.env.team`, `api-keys.json`, hoặc bất kỳ file nào trong `data/kit/`.

---

## 3. Phân công song song 5 thành viên (0 xung đột merge)

| Thành viên | Branch | File sở hữu chính | Module & Test tự chạy |
| :--- | :--- | :--- | :--- |
| **Lac Anh Doan Tran** (`@CaoAnhNato`) | `feat/core-loop` | `track2_harness/protocols.py`, `agent.py`, `llm_client.py`, `compactor.py`, `trajectory.py` | Core loop `VNPTAgent`, `VProPacer`, Observation Masking, ATIF writer — `pytest tests/test_protocols.py -v` |
| **Phan Thanh Tâm** (`@tampth-de`) | `feat/shell-verifier` | `track2_harness/tools/bootstrap.py`, `shell.py`, `verifier.py`, `tests/test_shell_verifier.py` | Turn 0 Bootstrap, `run_shell` (cắt output thông minh), `finish_task` Verifier — `pytest tests/test_shell_verifier.py -v` |
| **Nguyễn Phạm Duy** (`@npd20052405-rgb`) | `feat/gui-vision` | `track2_harness/tools/gui.py`, `vision.py`, `tests/test_gui_vision.py` | Unified `gui_action` (`0..1000` HTTP + X11) & `inspect_image` (PNG/PDF/crop 2×) — `pytest tests/test_gui_vision.py -v` |
| **Trương Phú Triệu** (`@TrieuTruong018`) | `feat/prompts-skills` | `track2_harness/prompts.py`, `track2_harness/tools/skills.py`, `track2_harness/skills/*.md`, `tests/test_skills.py` | System prompt tối giản + `load_skill` + 6 playbook L3 (`<600` tok/skill) — `pytest tests/test_skills.py -v` |
| **Trần Cẩm Tú** (`@trancamtu3518`) | `feat/eval-ops` | `eval/compare_runs.py`, `scripts/pre_pack_audit.py`, `docs/runbook_track2.md`, `tests/test_eval_ops.py` | So sánh `terminus-2` vs `VNPTAgent`, kiểm ATIF & zip `<200 MB`, quét leak key — `pytest tests/test_eval_ops.py -v` |

---

## 4. Cài đặt môi trường Dev nhanh (không cần Docker để code & test)

```bash
python -m pip install -e ".[dev]"
python -m pytest tests/ -v
```

Tất cả unit test dùng **`MockEnvironment`** trong [tests/conftest.py](tests/conftest.py) nên **mọi thành viên đều có thể code, tự test và mở PR song song mà không cần Docker hay tốn API token**.

---

## 5. Tài liệu bắt buộc đọc

- **Sơ đồ kiến trúc trực quan (mở bằng trình duyệt):** [docs/agent_harness_architecture.html](docs/agent_harness_architecture.html)
- **Đặc tả kỹ thuật đầy đủ & hợp đồng module:** [docs/technical_report.md](docs/technical_report.md)
- **Số liệu thực nghiệm (4-Axis Probe + `terminus-2` baseline):** [docs/baseline_and_probe_report.md](docs/baseline_and_probe_report.md)
- **Hướng dẫn chạy Docker / `track2` / đóng gói bài nộp:** [docs/runbook_track2.md](docs/runbook_track2.md)
- **Hợp đồng giao diện dùng chung (đọc trước khi code):** [track2_harness/protocols.py](track2_harness/protocols.py)
- **Quy tắc Reuse-First & an toàn:** [AGENTS.md](AGENTS.md)
- **Tài liệu API BTC 2026:** [VNPT-AI-Hackathon-2026_LLM-API-Integration_v1.0.pdf](VNPT-AI-Hackathon-2026_LLM-API-Integration_v1.0.pdf)
- **Trello Board:** https://trello.com/b/lvqWmHCa/vnpt-2026-track-02-the-builder

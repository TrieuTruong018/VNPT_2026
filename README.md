# VNPT AI Hackathon 2026 — Track 2 (The Builder)

Repository xây dựng **Adaptive Agent Harness** điều khiển 3 mô hình VNPT AI (`v-swift`, `v-flash`, `v-pro`) giải quyết **100 task doanh nghiệp thực tế** chạy trong Docker container qua framework **Harbor (`harbor==0.27.0`)**.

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
- **Quota & Đóng gói (theo API v1.2 ngày 24/12/2026 & thể lệ Vòng 2):**
  - **Vòng 1 (Public):** **200.000 token/phút & 20 yêu cầu/phút** dùng chung 3 model (tỉ lệ **6:5:4**: `v-flash` 80K/phút · 60M/ngày, `v-swift` 66.7K/phút · 50M/ngày, `v-pro` 53.3K/phút · 40M/ngày = **150M/ngày**); `batch_<id>.zip` tối đa **200 MB**, tối đa **5 lần nộp/ngày**.
  - **Vòng 2 (Private Test — duy nhất 31/12/2026, `00:00–23:59`, tối đa 3 lần, tính lần cuối):** nộp `code.zip` (**≤ 1 GB**, có `submission.json` & `bao_cao_ky_thuat.pdf` ≤ 5 trang) + `image.tar.gz` (**≤ 2 GB**, `linux/amd64`, Python 3.12, `harbor==0.27.0`, `--read-only`, `uid 65534`, 2 vCPU / 4 GB RAM, không mạng) qua **Google Drive + `sha256`**. `VNPTAI_MODELS` thứ tự **`v-flash,v-swift,v-pro`** (`model_id = v-flash`); hạn mức riêng từng task **30 RPM / 300K TPM / 5 concurrent**; **BTC không retry 429/5xx/mất kết nối**.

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
- **Tài liệu API BTC 2026 (v1.2, 24/12/2026):** [VNPT-AI-Hackathon-2026_LLM-API-Integration_v1.2.pdf](VNPT-AI-Hackathon-2026_LLM-API-Integration_v1.2.pdf)
- **Thể lệ & Hướng dẫn nộp bài Vòng 2 (Private Test):** [Tài_liệu_mô_tả_phương_thức_nộp_bài_Track_2_The_Builder_Vòng_2.pdf](Tài_liệu_mô_tả_phương_thức_nộp_bài_Track_2_The_Builder_Vòng_2.pdf)
- **Trello Board:** https://trello.com/b/lvqWmHCa/vnpt-2026-track-02-the-builder

---

## 6. Đóng gói & Tự kiểm Docker Vòng 2

Chi tiết đầy đủ và các trường hợp loại bài xem tại [docs/runbook_track2.md](docs/runbook_track2.md) §6. Các lệnh dưới đây dựng image chuẩn `linux/amd64` (Python 3.12, `harbor==0.27.0`, `WORKDIR /harness`, `TRACK2_ROUND2_SURVIVE_ERRORS=1`, kèm sẵn `track2_harness/skills/*.md` và wheel offline `openpyxl`/`et_xmlfile`), tự kiểm đúng ràng buộc sandbox Vòng 2 và xuất gói nộp:

```bash
# 1. Dựng image (nếu gặp lỗi token Docker Hub, chạy `docker logout` rồi thử lại)
docker build --platform linux/amd64 -t harness:v1 .

# 2. Tự kiểm offline, read-only, uid 65534, 2 vCPU, 4 GB RAM
docker run --rm --network none --read-only --user 65534:65534 \
  --tmpfs /tmp:size=1g --tmpfs /work:size=1g -e HOME=/work \
  --cap-drop ALL --security-opt no-new-privileges --memory 4g --cpus 2 \
  -e LITELLM_LOCAL_MODEL_COST_MAP=True --entrypoint python harness:v1 -c "
import importlib, importlib.metadata, platform
from harbor.agents.base import BaseAgent
m, c = 'track2_harness.agent:VNPTAgent'.split(':')
cls = getattr(importlib.import_module(m), c)
assert issubclass(cls, BaseAgent), 'VNPTAgent must subclass BaseAgent'
print('OK', platform.python_version(), 'harbor', importlib.metadata.version('harbor'))
"
docker image inspect -f '{{.Architecture}} {{.Config.WorkingDir}} {{.Size}}' harness:v1
# Kỳ vọng: OK 3.12.x harbor 0.27.0  và  amd64 /harness <bytes>

# 3. Xuất image.tar.gz (≤ 2 GB), code.zip (≤ 1 GB, gồm submission.json, track2_harness/,
#    Dockerfile, requirements.txt, README.md, bao_cao_ky_thuat.pdf) và tính sha256
docker save harness:v1 | gzip > image.tar.gz
zip -r code.zip submission.json track2_harness Dockerfile requirements.txt README.md bao_cao_ky_thuat.pdf \
  -x '*/__pycache__/*' '*.pyc'
sha256sum image.tar.gz code.zip
```

> Lưu ý: Không commit `image.tar.gz`, `code.zip`, `.env*`, `api-keys.json`, hay `data/kit/` vào repository. Kiểm định tự động trước khi tải lên Google Drive bằng `scripts/pre_pack_audit.py --round2` (xem [docs/runbook_track2.md](docs/runbook_track2.md) §6C).

# Runbook Vận hành `track2` — VNPT AI Hackathon 2026 Track 2

Sổ tay chạy thực chiến cho cả đội nhằm bảo vệ 100% điểm số nộp **Vòng 1 (Public)** và **Vòng 2 Docker (Private Test — duy nhất 31/12/2026, `00:00–23:59`)**: setup Windows `.venv-win` & WSL2 Ubuntu (Python 3.12), `docker logout`, `batch run/resume`, kiểm định trước khi đóng gói, so sánh kết quả và đóng gói nộp bài theo **API v1.2 (24/12/2026)** & **Submission Guideline Vòng 2 (12/2026)**.

---

## 1. Cài đặt để code & chạy unit test (không cần Docker)

```bash
git clone https://github.com/CaoAnhNato/VNPT_2026_Track02.git
cd VNPT_2026_Track02
python -m pip install -e ".[dev]"
python -m pytest tests/ -v
```

---

## 2. Cấu hình `data/kit` (chỉ khi chạy Docker/Harbor)

1. Giải nén starter kit BTC vào `data/kit/` (**thư mục này đã được `.gitignore`, tuyệt đối không commit**).
2. Tạo `data/kit/.env.team` (định dạng **UTF-8, LF, không BOM**) gồm đúng 3 dòng:
   ```env
   VNPTAI_API_KEY=<key-cua-doi>
   VNPTAI_BASE_URL=https://api.genai.vnpt.vn/llm/v1
   VNPTAI_MODELS=vnptai-hackathon-2026/v-swift,vnptai-hackathon-2026/v-flash,vnptai-hackathon-2026/v-pro
   ```
3. **Cách A — Chạy nhanh trên Windows (`.venv-win`, không cần WSL integration):**
   ```powershell
   $env:PYTHONUTF8 = "1"
   $env:PYTHONIOENCODING = "utf-8"
   cd data/kit
   python -m venv .venv-win
   .\.venv-win\Scripts\pip.exe install .
   .\.venv-win\Scripts\pip.exe install -e ..\..
   ```
4. **Cách B — Setup chuẩn WSL2 Ubuntu (Python 3.12) + Docker ổn định cho `-n 4` (khuyến nghị chạy batch 100 task):**
   - Trong **Docker Desktop → Settings → Resources → WSL Integration**: bật tích chọn **Ubuntu** → bấm *Apply & Restart*.
   - **Quan trọng về hiệu năng I/O:** đặt repo & `data/kit` trực tiếp trên filesystem Linux (`~/VNPT_2026_Track02`), **không** chạy trực tiếp trên `/mnt/d/...` vì mount 9P qua Windows rất chậm khi build/mount container.
   - Mở terminal Ubuntu WSL2 và cài `uv` + Python **3.12** chuẩn của Harbor:
     ```bash
     # 1. Cài uv & Python 3.12
     curl -LsSf https://astral.sh/uv/install.sh | sh
     export PATH="$HOME/.local/bin:$PATH"
     uv python install 3.12

     # 2. Kiểm tra Docker socket trong WSL2
     docker info >/dev/null && echo "Docker WSL2 OK"

     # 3. Tạo môi trường Python 3.12 cho starter kit & harness
     cd ~/VNPT_2026_Track02/data/kit
     uv venv --python 3.12 .venv
     source .venv/bin/activate
     uv pip install .
     uv pip install -e ../..

     # 4. Kiểm tra toàn bộ môi trường trước khi chạy batch
     track2 doctor
     ```
5. **Mẹo sửa lỗi `authentication required - personal access token is expired` khi kéo image:**
   ```powershell
   docker logout
   .\.venv-win\Scripts\track2.exe doctor
   ```

---

## 3. Các lệnh chạy chuẩn & đánh giá kết quả

```powershell
# 1. Kiểm tra máy, Docker, 5 image nền, gateway & 3 model
.\.venv-win\Scripts\track2.exe doctor

# 2. Kiểm chứng lời giải mẫu (phải ra 1.000)
.\.venv-win\Scripts\track2.exe run -p tasks/examples/d1.tra-cuu-doanh-so.s0001 -a oracle --job-name sanity_oracle

# 3. Chạy harness của đội trên 6 example tasks
.\.venv-win\Scripts\track2.exe run -p tasks/examples --agent-import-path track2_harness.agent:VNPTAgent -n 2 --job-name dev_examples

# 4. Tóm tắt & so sánh (pass rate, % ngân sách 150M token, avg/p95, steps, sec/step, d1..d6, GUI vs Non-GUI, REG+/REG-, nhóm lỗi)
python ..\..\probes\summarize_job.py jobs\dev_examples --out ..\..\probes\results\vnpt_dev_examples
python -m eval.compare_runs ..\..\probes\results\terminus2_baseline.json ..\..\probes\results\vnpt_dev_examples.json

# 5. Chạy batch chính thức trên 100 public tasks (mỗi batch-id dùng duy nhất 1 lần!)
.\.venv-win\Scripts\track2.exe batch run --batch-id b0003 --agent-import-path track2_harness.agent:VNPTAgent -n 4

# 6. Chạy tiếp batch bị đứt giữa chừng (giữ nguyên lượt đã xong, retry miễn phí lỗi hạ tầng)
.\.venv-win\Scripts\track2.exe batch resume b0003

# 7. OFFLINE FORENSIC TRIAGE & CONTEXT PROFILING (0 token / 0 Docker) — soi toàn bộ Nhóm A/B & tương quan prompt_tokens vs latency trước khi dùng 1/5 lượt nộp/ngày
#    (Đang ở thư mục data\kit\, đặt $env:PYTHONPATH = "..\.."; hoặc chạy từ thư mục gốc repo: `python -m eval.triage_job data/kit/jobs/b0003 --out probes/results/triage_b0003` và `python -m eval.context_profiler data/kit/jobs/b0003 --out probes/results/context_b0003`)
$env:PYTHONPATH = "..\.."
python -m eval.triage_job jobs\b0003 --out ..\..\probes\results\triage_b0003
python -m eval.context_profiler jobs\b0003 --out ..\..\probes\results\context_b0003

# 8. CỔNG KIỂM ĐỊNH BẮT BUỘC trước khi đóng gói (chạy bằng Python trong .venv-win / .venv để kích hoạt TrajectoryValidator)
.\.venv-win\Scripts\python.exe ..\..\scripts\pre_pack_audit.py jobs\b0003

# 9. Đóng gói batch_b0003.zip (< 200 MB)
.\.venv-win\Scripts\track2.exe submit pack b0003
```

### Offline Forensic Triage (`eval/triage_job.py`) — đọc nhanh trước khi nộp portal

Chạy từ thư mục gốc repo (thuần stdlib, không cần Docker/Harbor/API key):

```powershell
python -m eval.triage_job data/kit/jobs/b0002 --out probes/results/triage_b0002
```

Báo cáo sinh ra cả `.json` và `.md` gồm:
- **Breakdown theo `gui_mode` (`none` / `http` / `x11`) và miền (`d1..d6`):** thấy ngay điểm nghẽn GUI hay từng domain.
- **Thống kê `stop_reason` / `exception_type`, `APITimeoutError >= 530s`, step spike `>= 45s`, phân bố model tier (`v-flash`/`v-swift`/`v-pro`) & số lần compaction.**
- **Nhóm A (timeout / loop / ma sát):** `repeated_tool_loop`, `DUPLICATE OUTPUT`, `curl: (52)`, `http_404` (`HTTP 404 Not Found`), `HTTP 400 scroll dy`, `WARN: screen unchanged`, `oscillation loop`.
- **Nhóm B (cờ rủi ro trên task `finished=True` — soi tránh mất điểm ngầm):** `audit_false` (`pre_finish_audit_used=False`), `double_finish_task` (gọi ≥2 `finish_task` trong cùng 1 turn), `zero_post_mutation` (0 POST nghi sót mutation), `suspected_duplicate_post` (nghi trùng POST), `output_files_zero` (`OUTPUT_FILES=0`).

*(Tùy chọn: chỉnh ngưỡng bằng `--spike-sec 45 --timeout-sec 530`. Lưu ý tuyệt đối không commit dữ liệu trong `data/kit/`.)*

### Chạy probe / smoke test an toàn cho thành viên (tránh `429` chéo)

Theo **API v1.2 (200.000 TPM / 20 RPM chung toàn đội, tỉ lệ 6:5:4)**:
- Chỉ chạy **1–3 task đại diện** mỗi lần thử nghiệm ý tưởng mới, đặt **`-n 1`** (tối đa **`-n 2`** nếu chỉ 1 máy đang chạy).
- Giữ ngân sách thử nghiệm khoảng **`<= 2–5M` token/người** trước khi mở rộng sang batch lớn; ưu tiên chạy `context_profiler.py` & `triage_job.py` sau mỗi smoke test để đo khách quan trước/sau:
  ```powershell
  # Chạy từ thư mục gốc repo (hoặc đặt $env:PYTHONPATH = "..\.." khi đang ở data\kit\)
  python -m eval.triage_job data/kit/jobs/<job_name> --out probes/results/triage_<job_name>
  python -m eval.context_profiler data/kit/jobs/<job_name> --out probes/results/context_<job_name>
  ```

---

## 4. Checklist 10 giây trước khi bấm `track2 submit pack` (Vòng 1 — trước 30/12)

> Chạy kiểm tra nhanh này **mỗi lần** trước khi tạo `batch_<id>.zip` (sai 1 lỗi đóng gói có thể khiến BTC từ chối cả batch 100 task và tốn 1 trong **5 lượt nộp/ngày**):

- [ ] **Chạy `eval.triage_job` & `eval.context_profiler`:** rà soát cờ Nhóm A/B (`APITimeoutError >= 530s`, `http_404`, `double_finish_task`, `zero_post_mutation`, `suspected_duplicate_post`, `OUTPUT_FILES=0`) và tương quan bucket `prompt_tokens` (`0-5K`..`30K+`) vs P90 latency / spike `>= 45s` trước khi dùng 1/5 lượt nộp/ngày.
- [ ] **Chạy `pre_pack_audit.py` xanh tuyệt đối:** JSON trả `"ok": true`, `"errors": []` và exit code `0`.
- [ ] **Dung lượng an toàn `< 200 MB`:** kiểm tra cả `total_mb` và `estimated_zip_mb` đều `< 180` (chặn cứng ở `200 MB`).
- [ ] **Zero API key leak:** không có `POTENTIAL_API_KEY_LEAK` (`sk-...`, `VNPTAI_API_KEY=...`, `Bearer <token>` nhạy cảm) trong mọi file log/trajectory.
- [ ] **Chuẩn ATIF v1.8 & không dính base64 thô:** chạy `pre_pack_audit.py` trong `.venv-win` (hoặc `.venv` WSL2) để `"harbor_validator_available": true`, không có `CORRUPT_TRAJECTORY_JSON`, `ATIF_VALIDATION_FAILED`, hay cảnh báo `RAW_BASE64_IMAGE_IN_TRAJECTORY` (>120 ký tự).
- [ ] **Đúng số lượng & không trùng lặp:** `n_trials == unique_tasks` (`100/100` cho batch chính thức), `"duplicate_tasks": {}` (tuyệt đối không có task ≥ 2 trial).
- [ ] **`job_id` đồng nhất & không rỗng:** `n_trials > 0` (không dính `NO_TRIALS`), không có `MISSING_JOB_ID`, trường `"job_ids"` chỉ chứa đúng **1** `job_id` duy nhất khớp giữa `trial/result.json`, `trial/config.json` và `job/result.json["id"]`.
- [ ] **Kiểm soát ngân sách API v1.2 (Vòng 1):** **200.000 TPM / 20 RPM** dùng chung; phân bổ **6:5:4** (`v-flash` 80K/phút · 60M/ngày, `v-swift` 66.7K/phút · 50M/ngày, `v-pro` 53.3K/phút · 40M/ngày = **150M/ngày**). Chạy `eval/compare_runs.py` xem `% / 150M` token đã dùng và nhóm lỗi chính trước khi đốt lượt chạy mới.
- [ ] **Toàn vẹn thư mục & quota nộp bài:** không sửa tay `data/kit/jobs/<batch_id>/` hay `data/kit/tasks/`; còn lượt nộp trong ngày (**tối đa 5 lần/ngày**) và dùng `--batch-id` mới duy nhất.

---

## 5. Mẹo tránh Docker Desktop crash khi chạy song song `-n 4`

Trong đợt chạy baseline thực tế (`probes/results/terminus2_baseline.json`), Docker Desktop trên Windows đã tự ngắt giữa chừng với lỗi `open //./pipe/dockerDesktopLinuxEngine`. Áp dụng các mẹo sau để chạy ổn định toàn bộ 100 task:

1. **Giới hạn RAM & Swap cho WSL2 (`%USERPROFILE%\.wslconfig`):**
   Docker Desktop trên Windows chạy trên WSL2 nên nếu không đặt trần RAM, Windows có thể OOM-kill toàn bộ `dockerDesktopLinuxEngine`. Tạo/cập nhật `%USERPROFILE%\.wslconfig` rồi chạy `wsl --shutdown` và mở lại Docker Desktop:
   ```ini
   [wsl2]
   memory=12GB
   swap=8GB
   processors=6
   autoMemoryReclaim=gradual
   ```
2. **Chọn mức `-n` phù hợp với RAM & loại domain:**
   - Máy **16 GB RAM**: dùng **`-n 2`** (hoặc tối đa `-n 3`), **không ép `-n 4`** vì các task compose nhiều container (`d1` shop/ERP, `d5` mail+shop, `d6` policy+GUI) và Xvfb X11 (`d2`/`d4`) tiêu tốn 1.5–2.5 GB RAM mỗi task.
   - Máy **32 GB RAM trở lên (hoặc WSL2 Ubuntu Linux)**: chạy **`-n 4`** ổn định, luôn theo dõi `docker stats` 10 phút đầu.
3. **Tắt Sleep / Modern Standby khi chạy batch dài:**
   Cắm sạc và đặt chế độ màn hình/ngủ Windows thành `Never` khi chạy batch 100 task — máy vào Sleep sẽ làm đứt named pipe `dockerDesktopLinuxEngine`.
4. **Dọn rác Docker trước mỗi batch lớn:**
   Tránh đầy ổ đĩa ảo `ext4.vhdx` hoặc cạn dải IP subnet Docker khi chạy liên tiếp nhiều container:
   ```powershell
   docker container prune -f
   docker network prune -f
   docker volume prune -f
   ```
5. **Khôi phục an toàn bằng `track2 batch resume`:**
   Nếu Docker Desktop vẫn crash giữa chừng: mở lại Docker Desktop → chờ `docker ps` phản hồi bình thường → chạy lại đúng lệnh:
   ```powershell
   .\.venv-win\Scripts\track2.exe batch resume <batch_id>
   ```
   Các trial đã hoàn thành được giữ nguyên; các trial gặp lỗi hạ tầng (`ServiceUnavailableError`, `RateLimitError`, Docker pipe) sẽ tự chạy lại mà không tạo duplicate trial hay `batch_id` mới.

---

## 6. Quy chuẩn đóng gói & nộp bài Vòng 2 (Private Test — 31/12/2026)

Theo đúng `Tài_liệu_mô_tả_phương_thức_nộp_bài_Track_2_The_Builder_Vòng_2.pdf` (v1.0, 12/2026) & API v1.2 (24/12/2026):

- **Thời gian & số lần nộp:** Duy nhất **31/12/2026 (`00:00–23:59`)**, tối đa **3 lần nộp**, **chỉ lần nộp cuối được tính** (sau 23:59 không sửa/bổ sung).
- **Cách nộp (Google Drive + Portal):** Tải 2 file lên Google Drive, bật chia sẻ *"Bất kỳ ai có đường liên kết"* (quyền xem), điền **link từng file** (`https://drive.google.com/file/d/...`, **KHÔNG** điền link thư mục) và mã **`sha256`** của từng file trên portal. Cấm xóa/thay file trên Drive sau khi nộp.

### A. Thành phần bắt buộc trong `code.zip` (**tối đa 1 GB**)
- [ ] `submission.json` đặt ở **gốc ZIP**:
  ```json
  {"agent_import_path": "track2_harness.agent:VNPTAgent"}
  ```
- [ ] `track2_harness/` cạnh `submission.json` — **khớp từng file** với `/harness/track2_harness/` (`WORKDIR`) trong image.
- [ ] `Dockerfile` đã dùng để dựng image nộp (chỉ `COPY` đúng thư mục mã harness, **KHÔNG** `COPY` `data/kit/` hay `.env.team`).
- [ ] `requirements.txt` hoặc `pyproject.toml` (có dòng `harbor==0.27.0`).
- [ ] `README.md` hướng dẫn dựng image từ mã nguồn.
- [ ] `bao_cao_ky_thuat.pdf` ở **gốc ZIP** (**tối đa 5 trang**), đủ 5 mục bắt buộc:
  1. Thông tin đội (email đăng ký, tên đội, thành viên).
  2. Tổng quan harness (kiến trúc, luồng xử lý 1 task, cách dùng 3 model, cách tương tác môi trường).
  3. Thành phần bên ngoài (OSS/framework đã dùng/mở rộng: tên, phiên bản, giấy phép, phần đội tự phát triển).
  4. Kết quả vòng 1 (điểm vòng public).
  5. Cam kết (chỉ dùng 3 model BTC qua gateway, không dịch vụ AI khác, không ghi sẵn đáp án).
- [ ] Zero secret (`.env`, `.env.team`, `api-keys.json`, API key).

### B. Yêu cầu `image.tar.gz` (**tối đa 2 GB**) & Môi trường chạy Vòng 2
- [ ] Đúng **1 image**, kiến trúc **`linux/amd64`**, **Python 3.12**, **`harbor==0.27.0`** cài sẵn.
- [ ] Mã harness nằm trong **`WORKDIR`** (bắt buộc đặt `WORKDIR`), đọc được bởi **`uid 65534`**, không dùng `VOLUME` (bỏ qua `ENTRYPOINT`/`CMD`).
- [ ] Tên image không bắt đầu bằng `btc-` hay `doi/`, không trùng tên image nền như `python` hay `ubuntu` (vd: `harness:v1`).
- [ ] **Môi trường harness:** không mạng ngoài; FS chỉ đọc trừ `/tmp` (1 GB), `/work` (1 GB, `HOME`) và `self.logs_dir`; `uid 65534`; **2 vCPU / 4 GB RAM** (dữ liệu `/tmp` + `/work` tính vào 4 GB RAM); vẫn ghi `trajectory.json` chuẩn ATIF v1.8.
- [ ] **Môi trường task:** không mạng ngoài (kể cả PyPI & Debian); công cụ phụ phải đóng sẵn trong image harness rồi `upload_file`/`upload_dir`. **Task GUI bắt buộc làm qua màn hình** (chụp màn hình & chuột/bàn phím).
- [ ] **Thứ tự `VNPTAI_MODELS` Vòng 2:** **`vnptai-hackathon-2026/v-flash,vnptai-hackathon-2026/v-swift,vnptai-hackathon-2026/v-pro`** (`model_connection.model_id` = **`v-flash`** — kiểm kỹ hàm chọn model không bị fallback sai sang `v-flash`!). Chỉ nhận `POST /v1/chat/completions` và `GET /v1/models`.
- [ ] **Hạn mức RIÊNG mỗi task ở Vòng 2:** **30 RPM / 300.000 TPM / 5 request đồng thời** (chung 3 model). **BTC KHÔNG chạy lại khi gặp `429`, `5xx`, mất kết nối hay hết giờ** (harness dừng vì lỗi = **0 điểm**); token tính hiệu quả chỉ lấy từ phản hồi thành công.

### C. Lệnh đóng gói & tự kiểm (CHẠY TRONG WSL UBUNTU, KHÔNG chạy PowerShell/CMD)
```bash
# 1. Dựng image
docker build --platform linux/amd64 -t harness:v1 .

# 2. Tự kiểm với đúng ràng buộc Vòng 2 (no network, read-only, uid 65534, 2 vCPU, 4 GB RAM)
docker run --rm --network none --read-only --user 65534:65534 \
  --tmpfs /tmp:size=1g --tmpfs /work:size=1g -e HOME=/work \
  --cap-drop ALL --security-opt no-new-privileges --memory 4g --cpus 2 \
  -e LITELLM_LOCAL_MODEL_COST_MAP=True --entrypoint python harness:v1 -c "
import importlib, importlib.metadata, platform
from harbor.agents.base import BaseAgent
m, c = 'track2_harness.agent:VNPTAgent'.split(':')
cls = getattr(importlib.import_module(m), c)
assert issubclass(cls, BaseAgent), 'lớp agent phải là lớp con BaseAgent'
print('OK', platform.python_version(), 'harbor',
      importlib.metadata.version('harbor'))
"
docker image inspect -f '{{.Architecture}} {{.Config.WorkingDir}}' harness:v1
# Kỳ vọng: OK 3.12.x harbor 0.27.0  và  amd64 /harness

# 3. Xuất image và tính sha256 (điền lên portal cùng link Google Drive)
docker save harness:v1 | gzip > image.tar.gz
sha256sum image.tar.gz code.zip

# 4. Kiểm định tự động chuẩn Round 2 (thứ tự v-flash,v-swift,v-pro, 0 network ngoài, 0 lỗi 429/timeout chưa retry, sha256 & cấu trúc code.zip / image.tar.gz)
python scripts/pre_pack_audit.py data/kit/jobs/<smoke_job> --round2 \
  --models "vnptai-hackathon-2026/v-flash,vnptai-hackathon-2026/v-swift,vnptai-hackathon-2026/v-pro" \
  --code-zip code.zip --image-tar image.tar.gz
```

### D. Các trường hợp bài Vòng 2 KHÔNG được chấm
- Không tải được file từ link Google Drive (chưa mở chia sẻ hoặc đã xóa).
- Mã `sha256` không khớp file trên Drive.
- Thiếu `submission.json` hoặc không import được lớp khai báo trong image.
- Image sai yêu cầu mục B hoặc mã nguồn trong `code.zip` không khớp mã trong image.
- Vi phạm thể lệ: dùng model/dịch vụ AI khác, ghi sẵn đáp án, hoặc làm task GUI không qua màn hình.

---

## 7. Troubleshooting nhanh

| Triệu chứng / Thông báo lỗi | Nguyên nhân | Cách xử lý |
| :--- | :--- | :--- |
| `authentication required - personal access token is expired` | Token Docker Hub cũ lưu trong credential store | Chạy `docker logout` rồi chạy lại `track2 doctor` |
| `UnicodeEncodeError: 'charmap' codec can't encode...` | Console Windows mặc định dùng mã `cp1252` | Đặt `$env:PYTHONUTF8 = "1"` và `$env:PYTHONIOENCODING = "utf-8"` trước khi chạy |
| `open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified` | Docker Desktop bị tắt/crash OOM hoặc máy vừa Sleep | Mở lại Docker Desktop, chỉnh `.wslconfig` / hạ `-n 2`, chạy `track2 batch resume <batch_id>` |
| `HTTP 429 Too Many Requests` | Vòng 1 (API v1.2): vượt **200K TPM / 20 RPM** chung (tỉ lệ 6:5:4); Vòng 2: vượt **30 RPM / 300K TPM / 5 conc** riêng mỗi task | Vòng 1: đi qua `VProPacer`/pacer chung, hạ `-n`, **chờ sang phút kế tiếp** (retry vài giây dễ vẫn dính 429). Vòng 2: **BTC không retry 429**, harness phải tự chờ & retry/fallback |
| `TOO_LARGE` (`> 200 MB`) hoặc `RAW_BASE64_IMAGE_IN_TRAJECTORY` | Ảnh chụp màn hình base64 chưa được rút gọn trong `trajectory.json` | Kiểm tra `sanitize_for_trajectory()` trong `track2_harness/trajectory.py`, không ghi raw base64 vào log, chạy lại `pre_pack_audit.py` |
| `DUPLICATE_TASK_TRIAL` hoặc `INCONSISTENT_JOB_ID` / `MISSING_JOB_ID` / `NO_TRIALS` | Copy gộp nhầm thư mục trial từ 2 lần chạy khác nhau, thiếu `job_id` trong `config.json`/`result.json`, hoặc thư mục job rỗng | Không gộp tay `jobs/<batch_id>/`; kiểm tra `job/result.json["id"]` khớp `trial/config.json["job_id"]` và luôn dùng `track2 batch resume <batch_id>` chính chủ |
| `UNREADABLE_FILE` | File log/artifact bị khóa quyền đọc hoặc tiến trình khác đang giữ file khi chạy `pre_pack_audit.py` | Đảm bảo batch đã dừng hẳn trước khi chạy audit và kiểm tra quyền đọc file được báo lỗi |
| `harbor_validator_available: false` khi chạy `pre_pack_audit.py` | Đang dùng Python ngoài `.venv-win` / `.venv` chưa cài `harbor` | Chạy bằng `.\.venv-win\Scripts\python.exe ..\..\scripts\pre_pack_audit.py jobs\<batch_id>` để bật `TrajectoryValidator` |

---

## 8. Lưu ý an toàn & chống mất điểm

- **Không bao giờ** sửa `data/kit/tasks/`, `track2.json`, `CHECKSUMS.json`, `IMAGES.txt`, `RELEASE`.
- **Không bao giờ** sửa thủ công thư mục `jobs/<batch_id>/` sau khi chạy.
- **Không bao giờ** commit `.env`, `.env.team`, `api-keys.json`, hoặc bất kỳ file nào trong `data/kit/`.

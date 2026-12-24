# Runbook Vận hành `track2` — VNPT AI Hackathon 2026 Track 2

Sổ tay chạy thực chiến cho cả đội nhằm bảo vệ 100% điểm số nộp **Vòng 1 (trước 30/12)** và **Vòng 2 Docker (chốt nộp sớm 31/12)**: setup Windows `.venv-win` & WSL2 Ubuntu (Python 3.12), `docker logout`, `batch run/resume`, kiểm định trước khi đóng gói, so sánh kết quả và xử lý sự cố Docker.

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

# 4. Tóm tắt & so sánh (pass rate, % ngân sách 150M token, avg/p95, d1..d6, GUI vs Non-GUI, REG+/REG-, nhóm lỗi)
python ..\..\probes\summarize_job.py jobs\dev_examples --out ..\..\probes\results\vnpt_dev_examples
python -m eval.compare_runs ..\..\probes\results\terminus2_baseline.json ..\..\probes\results\vnpt_dev_examples.json

# 5. Chạy batch chính thức trên 100 public tasks (mỗi batch-id dùng duy nhất 1 lần!)
.\.venv-win\Scripts\track2.exe batch run --batch-id b0001 --agent-import-path track2_harness.agent:VNPTAgent -n 4

# 6. Chạy tiếp batch bị đứt giữa chừng (giữ nguyên lượt đã xong, retry miễn phí lỗi hạ tầng)
.\.venv-win\Scripts\track2.exe batch resume b0001

# 7. CỔNG KIỂM ĐỊNH BẮT BUỘC trước khi đóng gói (chạy bằng Python trong .venv-win / .venv để kích hoạt TrajectoryValidator)
.\.venv-win\Scripts\python.exe ..\..\scripts\pre_pack_audit.py jobs\b0001

# 8. Đóng gói batch_b0001.zip (< 200 MB)
.\.venv-win\Scripts\track2.exe submit pack b0001
```

---

## 4. Checklist 10 giây trước khi bấm `track2 submit pack` (Vòng 1 — trước 30/12)

> Chạy kiểm tra nhanh này **mỗi lần** trước khi tạo `batch_<id>.zip` (sai 1 lỗi đóng gói có thể khiến BTC từ chối cả batch 100 task và tốn 1 trong **5 lượt nộp/ngày**):

- [ ] **Chạy `pre_pack_audit.py` xanh tuyệt đối:** JSON trả `"ok": true`, `"errors": []` và exit code `0`.
- [ ] **Dung lượng an toàn `< 200 MB`:** kiểm tra cả `total_mb` và `estimated_zip_mb` đều `< 180` (chặn cứng ở `200 MB`).
- [ ] **Zero API key leak:** không có `POTENTIAL_API_KEY_LEAK` (`sk-...`, `VNPTAI_API_KEY=...`, `Bearer <token>` nhạy cảm) trong mọi file log/trajectory.
- [ ] **Chuẩn ATIF v1.8 & không dính base64 thô:** chạy `pre_pack_audit.py` trong `.venv-win` (hoặc `.venv` WSL2) để `"harbor_validator_available": true`, không có `CORRUPT_TRAJECTORY_JSON`, `ATIF_VALIDATION_FAILED`, hay cảnh báo `RAW_BASE64_IMAGE_IN_TRAJECTORY` (>120 ký tự).
- [ ] **Đúng số lượng & không trùng lặp:** `n_trials == unique_tasks` (`100/100` cho batch chính thức), `"duplicate_tasks": {}` (tuyệt đối không có task ≥ 2 trial).
- [ ] **`job_id` đồng nhất:** trường `"job_ids"` chỉ chứa đúng **1** `job_id` duy nhất xuyên suốt mọi trial.
- [ ] **Kiểm soát ngân sách 150M token:** chạy `eval/compare_runs.py` xem `% / 150M` token đã dùng và nhóm lỗi chính trước khi đốt lượt chạy mới.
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

## 6. Checklist chốt nộp Docker Vòng 2 sớm ngày 31/12

> **Chiến lược tie-breaker:** Nếu hai đội bằng điểm, đội **nộp sớm hơn** sẽ xếp trên. Luôn chốt đóng gói & nộp bản **Docker Vòng 2 đạt chuẩn ngay đầu ngày 31/12** (tránh dồn sát giờ đóng cổng mới build/debug).

- [ ] **Đóng băng phiên bản trên `main`:** toàn bộ PR (`feat/core-loop`, `feat/shell-verifier`, `feat/gui-vision`, `feat/prompts-skills`, `feat/eval-ops`) đã merge vào `main` và `python -m pytest tests/ -v` pass 100%.
- [ ] **Build lại image sạch hoàn toàn (`--no-cache`):** bảo đảm image tái lập được từ đầu, đúng Python 3.12 và đúng phiên bản `harbor==0.27.0` / dependencies trong `pyproject.toml`.
- [ ] **Zero secret trong Docker image & git history:** tuyệt đối không `COPY .env`, `.env.team`, `api-keys.json` hay `data/kit/` vào image; kiểm tra bằng `docker history --no-trunc <image>` và quét không còn `sk-...` / `VNPTAI_API_KEY` cứng.
- [ ] **Kiểm tra inject biến môi trường lúc runtime:** chạy container nộp với `VNPTAI_API_KEY`, `VNPTAI_BASE_URL`, `VNPTAI_MODELS` truyền qua `-e` / `--env-file` và xác nhận `VNPTAgent` import sạch (`track2_harness.agent:VNPTAgent`).
- [ ] **Smoke test end-to-end trên 6 example tasks bằng chính image nộp:** chạy `track2 run -p tasks/examples` (không lỗi import, không leak base64 vào `trajectory.json`, `pre_pack_audit.py` trả `"ok": true`).
- [ ] **Ghi lại mã tag/digest & nộp sớm sáng 31/12:** xác nhận trạng thái nộp thành công trên cổng BTC trước trưa 31/12 để giữ ưu thế thời gian nếu bằng điểm; chỉ nộp bản vá nếu thực sự cải thiện điểm rõ rệt theo `eval/compare_runs.py` (`REG+ > REG-`).

---

## 7. Troubleshooting nhanh

| Triệu chứng / Thông báo lỗi | Nguyên nhân | Cách xử lý |
| :--- | :--- | :--- |
| `authentication required - personal access token is expired` | Token Docker Hub cũ lưu trong credential store | Chạy `docker logout` rồi chạy lại `track2 doctor` |
| `UnicodeEncodeError: 'charmap' codec can't encode...` | Console Windows mặc định dùng mã `cp1252` | Đặt `$env:PYTHONUTF8 = "1"` và `$env:PYTHONIOENCODING = "utf-8"` trước khi chạy |
| `open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified` | Docker Desktop bị tắt/crash OOM hoặc máy vừa Sleep | Mở lại Docker Desktop, chỉnh `.wslconfig` / hạ `-n 2`, chạy `track2 batch resume <batch_id>` |
| `HTTP 429 Too Many Requests` trên `v-pro` | Gọi burst song song nhiều request `v-pro` cùng lúc | Đảm bảo mọi lời gọi `v-pro` đi qua `VProPacer` và tránh tăng `-n` quá cao |
| `TOO_LARGE` (`> 200 MB`) hoặc `RAW_BASE64_IMAGE_IN_TRAJECTORY` | Ảnh chụp màn hình base64 chưa được rút gọn trong `trajectory.json` | Kiểm tra `sanitize_for_trajectory()` trong `track2_harness/trajectory.py`, không ghi raw base64 vào log, chạy lại `pre_pack_audit.py` |
| `DUPLICATE_TASK_TRIAL` hoặc `INCONSISTENT_JOB_ID` | Copy gộp nhầm thư mục trial từ 2 lần chạy khác nhau | Không gộp tay `jobs/<batch_id>/`; luôn dùng `track2 batch resume <batch_id>` chính chủ |
| `harbor_validator_available: false` khi chạy `pre_pack_audit.py` | Đang dùng Python ngoài `.venv-win` / `.venv` chưa cài `harbor` | Chạy bằng `.\.venv-win\Scripts\python.exe ..\..\scripts\pre_pack_audit.py jobs\<batch_id>` để bật `TrajectoryValidator` |

---

## 8. Lưu ý an toàn & chống mất điểm

- **Không bao giờ** sửa `data/kit/tasks/`, `track2.json`, `CHECKSUMS.json`, `IMAGES.txt`, `RELEASE`.
- **Không bao giờ** sửa thủ công thư mục `jobs/<batch_id>/` sau khi chạy.
- **Không bao giờ** commit `.env`, `.env.team`, `api-keys.json`, hoặc bất kỳ file nào trong `data/kit/`.

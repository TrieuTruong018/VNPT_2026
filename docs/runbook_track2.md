# Runbook Vận hành `track2` — VNPT AI Hackathon 2026 Track 2

*(Tài liệu khung — Cẩm Tú (`feat/eval-ops`) sẽ bổ sung thêm tip thực chiến & số liệu batch mới.)*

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
2. Tạo `data/kit/.env.team` (định dạng UTF-8, LF, không BOM) gồm đúng 3 dòng:
   ```env
   VNPTAI_API_KEY=<key-cua-doi>
   VNPTAI_BASE_URL=https://api.genai.vnpt.vn/llm/v1
   VNPTAI_MODELS=vnptai-hackathon-2026/v-swift,vnptai-hackathon-2026/v-flash,vnptai-hackathon-2026/v-pro
   ```
3. **Chạy trên Windows (nhanh nhất, không cần WSL integration):**
   ```powershell
   $env:PYTHONUTF8 = "1"
   $env:PYTHONIOENCODING = "utf-8"
   cd data/kit
   python -m venv .venv-win
   .\.venv-win\Scripts\pip.exe install .
   .\.venv-win\Scripts\pip.exe install -e ..\..
   ```
4. **Mẹo sửa lỗi `authentication required - personal access token is expired` khi kéo image:**
   ```powershell
   docker logout
   .\.venv-win\Scripts\track2.exe doctor
   ```

---

## 3. Các lệnh chạy chuẩn

```powershell
# Kiểm tra máy, Docker, 5 image nền, gateway & 3 model
.\.venv-win\Scripts\track2.exe doctor

# Kiểm chứng lời giải mẫu (phải ra 1.000)
.\.venv-win\Scripts\track2.exe run -p tasks/examples/d1.tra-cuu-doanh-so.s0001 -a oracle --job-name sanity_oracle

# Chạy harness của đội trên 6 example tasks
.\.venv-win\Scripts\track2.exe run -p tasks/examples --agent-import-path track2_harness.agent:VNPTAgent -n 2 --job-name dev_examples

# Chạy batch chính thức trên 100 public tasks (mỗi batch-id dùng duy nhất 1 lần!)
.\.venv-win\Scripts\track2.exe batch run --batch-id b0001 --agent-import-path track2_harness.agent:VNPTAgent -n 4

# Chạy tiếp batch bị đứt giữa chừng (giữ nguyên lượt đã xong)
.\.venv-win\Scripts\track2.exe batch resume b0001

# Kiểm định trước khi nộp (Cẩm Tú)
python ..\..\scripts\pre_pack_audit.py jobs\b0001

# Đóng gói batch_b0001.zip (< 200 MB)
.\.venv-win\Scripts\track2.exe submit pack b0001
```

---

## 4. Lưu ý an toàn & chống mất điểm

- **Không bao giờ** sửa `data/kit/tasks/`, `track2.json`, `CHECKSUMS.json`, `IMAGES.txt`, `RELEASE`.
- **Không bao giờ** sửa thư mục `jobs/<batch_id>/` sau khi chạy.
- Khi dùng **Windows + Docker Desktop**: luôn đặt `$env:PYTHONUTF8 = "1"` để tránh lỗi `cp1252`, và theo dõi RAM khi chạy `-n 4` với các task compose nhiều container (`d1`/`d5`/`d6`).
- Nếu cần chạy bản Linux theo khuyến nghị BTC: dùng WSL2 Ubuntu + `~/.local/bin/uv` + bật **Docker Desktop → Settings → Resources → WSL Integration → Ubuntu**.

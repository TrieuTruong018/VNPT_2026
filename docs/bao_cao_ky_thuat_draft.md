# Báo cáo Kỹ thuật — VNPT AI Hackathon 2026 Track 2 (The Builder)

*(Bản nháp chuẩn bị xuất `bao_cao_ky_thuat.pdf`, tối đa 5 trang theo thể lệ Vòng 2.)*

## 1. Thông tin đội

| Hạng mục | Thông tin |
| :--- | :--- |
| **Email đăng ký** | `[ĐIỀN EMAIL ĐĂNG KÝ]` |
| **Tên đội** | `[ĐIỀN TÊN ĐỘI]` |
| **Repository** | `VNPT_2026_Track02` (entrypoint `track2_harness.agent:VNPTAgent`) |

**Thành viên (5 người):**

1. **Lac Anh Doan Tran** (`@CaoAnhNato`) — Core Loop, LLM Client, Pacer, Compactor, ATIF Writer
2. **Phan Thanh Tâm** (`@tampth-de`) — Turn 0 Bootstrap, Shell Tool, Output Verifier
3. **Nguyễn Phạm Duy** (`@npd20052405-rgb`) — Unified GUI (`0..1000` HTTP/X11) & Vision Tool
4. **Trương Phú Triệu** (`@TrieuTruong018`) — System Prompt & 6 Executable L3 Skills
5. **Trần Cẩm Tú** (`@trancamtu3518`) — Eval Suite, Pre-Pack Audit, Conditional Critic Gate & Offline Wheels

---

## 2. Tổng quan harness (`VNPTAgent`)

### 2.1 Kiến trúc & Luồng xử lý 1 task

`VNPTAgent` kế thừa trực tiếp `harbor.agents.base.BaseAgent` (`harbor==0.27.0`), chạy hoàn toàn qua **native OpenAI tool-calling** (`openai.AsyncOpenAI`), không chứa rule `if/else` theo tên task (`d1`–`d6`).

1. **Turn 0 Bootstrap (`tools/bootstrap.py`):** Chụp nhanh cây thư mục `/app/files`, biến môi trường, địa chỉ dịch vụ `*.local`, `DISPLAY`, và công cụ/thư viện Python cài sẵn trước Turn 1.
2. **Offline Wheel Provisioning (`offline_packages.py`):** Đóng gói sẵn 2 wheel pure-Python (`openpyxl==3.1.5` + `et_xmlfile==2.0.0`, ~269 KB) trong `track2_harness/vendor/wheels/`. Khi task liên quan `.xlsx`/`.xlsm` mà container thiếu `openpyxl`, harness upload vào `/tmp/.vnpt_pylibs`, giải nén bằng `zipfile` stdlib (0 mạng, 0 `pip install`), và tự bật `PYTHONPATH=/tmp/.vnpt_pylibs` trong `run_shell`.
3. **Vòng lặp Native Tool-Calling (5 tool phổ quát + 6 L3 Skills):**
   - `run_shell`: thực thi lệnh bash/Python có timeout, cắt thông minh head/tail ≤ 24 KB, lưu bản đầy đủ vào `/tmp/run_shell_*`.
   - `inspect_image`: đọc PNG/JPG hoặc render trang PDF thành ảnh nén nhẹ + `crop_box` phóng to 2×, kèm **3 lớp bảo vệ** (`#33`: chặn ảnh trùng, giới hạn ảnh mỗi turn, kiểm soát chi phí context).
   - `gui_action`: thống nhất HTTP Desktop (`gui.local:8000`, `1280×720`) và Xvfb X11 (`DISPLAY=:99`, `1280×800`), dùng tọa độ chuẩn hóa **`0..1000`** quy đổi xác định qua `norm_to_screen_px()`, tự chụp screenshot + screen diff sau thao tác, hỗ trợ `zoom` 2× và gõ tiếng Việt qua `xclip`.
   - `load_skill`: nạp theo yêu cầu 6 playbook Markdown L3 (`< 600` token/skill, 100% offline/stdlib-first): `web_cookie_erp`, `excel_libreoffice`, `pdf_vietnamese_legacy`, `handwriting_and_stamps`, `gui_navigation`, `policy_compliance_audit`.
   - `finish_task`: chạy `OutputVerifier` (kiểm cú pháp JSON/CSV/XLSX, recalc LibreOffice nếu có `.xlsx`, phát hiện sót mutation) trước khi chốt kết quả.
4. **Parallel Read-Only Barrier Executor (`tools/parallel.py`, `#33`):** Các cụm `≥ 2` tool chỉ-đọc liên tiếp (`load_skill`, `inspect_image`, lệnh `run_shell` nằm trong allowlist an toàn không redirection/mutation) chạy song song giới hạn bởi `Semaphore(4)`; mọi lệnh ghi/GUI/`finish_task` đóng vai trò rào cản tuần tự tuyệt đối.
5. **Context Compaction & Chống ảo giác (`compactor.py`, `#25`):** Áp dụng Observation Masking (giữ 3 output mới nhất, tombstone các output cũ kèm đường dẫn `/tmp/run_shell_*`), Image Sliding Window (giữ 2 ảnh gần nhất), `PinnedFactTracker` lưu `[PINNED FACTS]` độc lập với `[WORKING SCRATCHPAD]`, **Delta-JSON compaction** (nén chỉ phần thay đổi theo schema gọn qua `v-flash`), retry rút gọn khi không thu nhỏ được, và **bộ lọc ảo giác 0-token** (kiểm chứng grounding trên ID/số liệu).
6. **Conditional Fresh Critic & OutputVerifier (`critic_gate.py`, `#31`):** Bỏ qua Critic trên các bài chạy sạch (`warnings` rỗng, verifier hoàn tất, chưa từng nén context) để tiết kiệm 15–60s/task; chỉ kích hoạt Critic ngữ cảnh tươi (timeout ≤ 30s, fail-open trên timeout) khi có tín hiệu rủi ro.
7. **ATIF v1.8 Trajectory Logging (`trajectory.py`):** Ghi nguyên tử `trajectory.json` chuẩn `ATIF-v1.8` của Harbor, tự động loại bỏ chuỗi base64 ảnh gốc và che secret để dung lượng gói luôn nhỏ gọn và an toàn.

### 2.2 Điều phối 3 mô hình & Chịu lỗi Vòng 2

- **Routing chọn lọc (không phụ thuộc thứ tự `VNPTAI_MODELS`):** Parse theo định danh từng model (`v-flash`, `v-swift`, `v-pro`), đảm bảo chạy đúng ngay cả khi Vòng 2 đặt `VNPTAI_MODELS=v-flash,v-swift,v-pro` (`model_id = v-flash`).
  - `v-swift`: mặc định cho vòng lặp tool-calling chính (`enable_thinking=False`), hỗ trợ gọi nhiều tool song song.
  - `v-pro` (`reasoning_effort="medium"`): định tuyến chọn lọc cho định vị click GUI chính xác (`6/6`, sai số TB `2.8 px` trong probe thực nghiệm), đối chiếu quy chế/Critic, và khi leo thang `zoom_loop_escalated` (`#32`).
  - `v-flash` (128K context): chuyên trách Delta-JSON compaction và fallback cuối chuỗi.
- **Nhịp điều tốc & Chịu lỗi:** Mọi lời gọi `v-pro` đi qua `VProPacer` (và `v-swift` có pacer riêng) để tránh burst 429. Ở **Vòng 2** (`TRACK2_ROUND2_SURVIVE_ERRORS=1` được bật mặc định trong `Dockerfile`), lỗi tạm thời (`429`, `5xx`, mất kết nối, timeout) được retry có giới hạn + chờ sang phút mới trong phạm vi deadline, sau đó tự fallback theo chuỗi **`v-pro → v-swift → v-flash`** để không bao giờ sập tiến trình gây 0 điểm. (Lỗi tham số sai HTTP 500 theo API v1.2 §3.7 không bị retry mù.)

### 2.3 Tương tác môi trường & Tuân thủ quy chế GUI

- **Offline hoàn toàn:** Image `harness:v1` (`linux/amd64`, Python 3.12, `--read-only`, `uid 65534`, 2 vCPU / 4 GB RAM, `HOME=/work`) không yêu cầu mạng ngoài; mọi skill và tool trong task container ưu tiên Python stdlib.
- **Cưỡng chế `GUI_ONLY` (`#32`):** Khi ở `gui_mode` (`http` hoặc `x11`), `tools/gui.py` chặn mọi nỗ lực bypass qua shell (`curl`/`wget`/`urllib`/`requests` tới `*.local` hoặc IP nội bộ RFC1918, `xdotool`/`scrot`/`xclip`, sửa `/etc/hosts`), buộc giải quyết task GUI strictly qua màn hình/chuột/bàn phím. Đồng thời hỗ trợ batch tối đa 8 thao tác liên tiếp và phát hiện sớm vòng lặp `zoom` chồng lấp để leo thang `v-pro (medium)` đổi chiến lược.

---

## 3. Thành phần bên ngoài

### 3.1 Thư viện mã nguồn mở cài đặt trong image (`requirements.txt`)

| Thư viện | Ràng buộc | Phiên bản cài thực tế | Giấy phép | Mục đích sử dụng |
| :--- | :--- | :---: | :---: | :--- |
| `harbor` | `==0.27.0` | `0.27.0` | Apache-2.0 | `BaseAgent`, `Terminus2.MODEL_CONNECTION`, schema ATIF v1.8 & `TrajectoryValidator` |
| `openai` | `>=1.60.0` | `3.76.1` | Apache-2.0 | `AsyncOpenAI` client gọi `POST /v1/chat/completions` native `tools` |
| `pillow` | `>=10.0.0` | `13.0.0` | MIT-CMU | Xử lý/nén ảnh, crop 2×, xoay/tăng tương phản, screen diff GUI |
| `tenacity` | `>=8.2.0` | `9.2.1` | Apache-2.0 | Retry backoff có jitter cho lỗi API tạm thời |
| `pydantic` | `>=2.7.0` | `2.14.4` | MIT | Validate schema/dataclass nội bộ & phụ thuộc Harbor |
| `pypdf` | `>=4.0.0` | `7.4.2` | BSD-3-Clause | Trích xuất nội dung/trang tài liệu PDF offline |
| `openpyxl` *(wheel offline)* | `==3.1.5` | `3.1.5` | MIT | Đọc/ghi `.xlsx` trong task container không mạng |
| `et_xmlfile` *(wheel offline)* | `==2.0.0` | `2.0.0` | MIT | Phụ thuộc XML pure-Python của `openpyxl` |

### 3.2 Mẫu thiết kế OSS tham khảo & Phần đội tự phát triển

- **Mẫu thiết kế tham khảo (không nhúng framework nặng):** `krafton-ai/KIRA` & `phuryn/mini-harness` (native tool loop & QA gate), `stanford-iris-lab/meta-harness-tbench2-artifact` (Turn 0 Bootstrap), `pydantic/pydantic-ai-harness` (context compaction), `benchflow-ai/skillsbench` (Playbook Markdown L3 `< 600` token), `spencerkinney/opus-5-5-computer-use` (GUI X11/Pillow grounding).
- **Phần đội tự phát triển hoàn toàn (`track2_harness/`):** `VNPTAgent` orchestrator, `VNPTModelRegistry` & `VProPacer` & cơ chế sống sót lỗi Vòng 2 (`llm_client.py`), Delta-JSON compactor + `PinnedFactTracker` + 0-token hallucination filter (`compactor.py`), `Conditional Fresh Critic` (`critic_gate.py`), offline wheel provisioner (`offline_packages.py`), unified HTTP+X11 `gui_action` + `GUI_ONLY` guard + zoom-loop escalation (`tools/gui.py`), parallel read-only barrier executor + 3-layer image guard (`tools/parallel.py`), `OutputVerifier` (`tools/verifier.py`), 6 L3 skills tiếng Việt/nghiệp vụ (`skills/*.md`), ATIF sanitizer (`trajectory.py`), và bộ eval/triage/audit (`eval/`, `scripts/pre_pack_audit.py`).

---

## 4. Kết quả Vòng 1 (Public)

| Lần chạy / Batch | Mô tả ngắn | Điểm Public | Tasks `finished` | Tổng Token (`% / 150M`) | Ghi chú |
| :--- | :--- | :---: | :---: | :---: | :--- |
| `terminus-2` baseline | `v-swift`, `-n 2`, trên `tasks/examples` (không mask/vision) | N/A *(examples)* | `2 / 4` chạy | `722,407` *(4 task)* | `d2`=`1.00`, `d3`=`1.00`; `d1` phình `496,762` tok; `d4` thiếu vision |
| `b0001` | `[ĐIỀN MÔ TẢ NGẮN b0001]` | **`[ĐIỀN ĐIỂM b0001]`** | `[ĐIỀN]` | `[ĐIỀN]` | `[ĐIỀN GHI CHÚ]` |
| `b0002` | `VNPTAgent` (`51349ad`, `-n 2`, pacer `1.8s`/`3.0s`) | **`47.7 / 100`** | `59 / 100` | `41,268,622` (`27.51%`) | TB `378.8s`; nút thắt chính: 17 `APITimeoutError` & GUI (`5/23` xong) |
| `b0003` | Phiên bản sau M1–M2 (`#31` Critic, `#32` GUI, `#33` Parallel, `#25` Delta-JSON, `#34` R2 Resilience) | **`[ĐIỀN ĐIỂM b0003]`** | `[ĐIỀN]` | `[ĐIỀN]` | `[ĐIỀN GHI CHÚ & LINK PRE-PACK AUDIT]` |

---

## 5. Cam kết

Đội chúng tôi cam kết:

1. **Chỉ sử dụng duy nhất 3 mô hình của BTC** (`v-flash`, `v-swift`, `v-pro`) thông qua gateway do BTC cung cấp; tuyệt đối không gọi bất kỳ mô hình AI, API, hay dịch vụ bên ngoài nào.
2. **Không nhúng sẵn đáp án** và không viết pipeline cố định theo ID/tên task; mọi quyết định được tạo động từ tool-calling của mô hình và kiểm chứng trong sandbox.
3. **Tuân thủ tuyệt đối quy chế GUI Vòng 2:** mọi task GUI được giải quyết strictly thông qua chụp màn hình và thao tác chuột/bàn phím (`gui_action`), không bypass qua HTTP API/shell/DB.
4. **Bảo mật & toàn vẹn mã nguồn:** mã nguồn trong `code.zip` khớp hoàn toàn với `/harness/track2_harness/` trong `image.tar.gz`, không chứa API key, `.env`, hay dữ liệu starter kit BTC.

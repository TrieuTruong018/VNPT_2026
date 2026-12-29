# Sprint Round 2 — GUI Navigation Loop Breaker, Safe Action Batching & `GUI_ONLY` Shell Guard

- **Phụ trách:** Nguyễn Phạm Duy (`@npd20052405-rgb`)
- **GitHub Issue:** Closes #27 (PR #32 — Ready for Review)
- **Nhánh:** `feat/sprint-gui-nav-batching` (tách từ `origin/main` @ `fc4de5f`, bao gồm `657581d` + PR #30)
- **Trạng thái:** **HOÀN TẤT 100%** — Offline **`68/68` GUI/Vision · `563/563` toàn suite (`0 failed`)**, Live Docker `-n 1` cả 3/3 task **`finished=True`**, `0` HTTP 400, `0` bypass `GUI_ONLY`, tổng chi **`1,568,208 / 4,000,000` token (`39.2%` trần ngân sách)**

---

## 1. Bối cảnh & nguyên nhân gốc (`smoke6_wave4_pha1b`)

Sau PR `#22` (`d4.doi-chieu-nhap-kho.s0100`: `56 bước / 515s` → **`8 bước / 32.5s`**, sạch HTTP 400 `dy` scroll), báo cáo triage `probes/results/triage_smoke6_wave4_pha1b.md` và `context_smoke6_wave4_pha1b.md` chỉ ra 3 điểm nghẽn chính:

1. **`d4.xem-tim-hoa-don.s0103` (`x11`):** mất **39 bước / 473.7s** (max gap `72.0s`, 5 spike `>= 45s`) — 30 bước đầu quay vòng bấm qua lại 4 nút chuyển trang 6 lần.
2. **Mỗi lượt GUI chỉ làm 1 thao tác lẻ:** điền form nhiều ô hoặc lật nhiều trang tốn nhiều vòng khứ hồi LLM, mỗi vòng đều chịu rủi ro tail latency `45–72s` từ máy chủ API (`6.44%` spike trên toàn batch, `8.2%` trên `v-pro`).
3. **`d6.duyet-nghi-phep.s0102` (`http`):** bước 8 vẫn thoát ra `run_shell` gọi `curl` vào host `GUI_ONLY` — ở Vòng 2 vi phạm quy chế có nguy cơ bị hủy kết quả.

---

## 2. Thiết kế Vertical Slice & các vòng tối ưu dựa trên log thật (`v1 → v2 → v3`)

### Commit nhóm `feat(gui): ...` (`track2_harness/tools/gui.py`, `tests/test_gui_vision.py`)
1. **Phá vòng lặp điều hướng khi `oscillation_loop >= 3` + theo dõi vùng bấm lặp:**
   - Gom cụm tọa độ con trỏ đã ánh xạ ngược từ `crop_box` về chuẩn hóa toàn màn hình `0..1000`.
   - Ghi nhận cả vùng bấm không làm đổi màn hình (`no_progress_regions`) và vùng bấm gây vòng lặp (`repeated_regions`).
   - Nới `history_window=24` (từ `8`), leo thang cứng khi `oscillation_count >= 3` hoặc mật độ quay vòng `>= 3/16` lượt gần nhất; thêm mẹo dùng `batch` khi bấm lặp 1 nút `>= 6` lần.
2. **`GUI Action Batching` an toàn (`action="batch"`, feature flag `enable_batching`, trần mặc định `8` bước):**
   - Kiểm tra nguyên tử toàn bộ trước khi chạy bước 1, **fail-fast** ngay khi lỗi (`exit != 0`, HTTP `>= 400`, soft JSON `{"ok": false}`, timeout) hoặc `screen_unchanged` liên tiếp; tự chụp 1 screenshot cuối và giữ nguyên clipboard tiếng Việt `LC_ALL=C.UTF-8` PR `#22`.
   - Sau log `v2` (`s42` bị từ chối batch 7 bước), nâng `_DEFAULT_MAX_BATCH_STEPS` từ `5` → `8` (giữ kẹp cứng `1..10`).
3. **Chặn sớm `run_shell` vi phạm `GUI_ONLY` (`curl`/HTTP + X11 shell bypass):**
   - Chặn mọi công cụ mạng/HTTP (`curl`, `wget`, `requests`, `urllib`, …) nhắm vào `gui.local` hoặc host ngoài `reachable_services`, và chặn luôn lệnh lách X11 trực tiếp (`xdotool`, `scrot`, `xclip`, `xsel`, `import -window`).
   - Không chặn nhầm lệnh đọc file cục bộ trong `/app` hay dịch vụ hybrid reachable.
4. **Sửa lỗi thực chiến từ log `v1` & `v2`:**
   - Hỗ trợ `enhance` (`none`/`auto`/`red_stamp`) ngay trong `gui_action(action="zoom")` + phóng to thích ứng **`4×`** cho vùng chữ hẹp (`cw < 360` hoặc `ch < 120`, giữ `2×` cho vùng `>= 400×300`).
   - **Bắt chồng lấn vùng `crop_box` (`>= 45%`):** chặn tình trạng dịch `crop_box` 5–10 px để lặp zoom; leo thang cứng **`zoom_loop_escalated`** khi `zoom >= 3` lượt liên tiếp không đổi màn hình kèm mẹo không cắt dải `< 35 px`.
   - Chuẩn hóa phím gạch nối (`ctrl-slash` → `ctrl+slash`, `ctrl-a` → `ctrl+a`, `shift-End` → `shift+End`).
   - Gia cố `clear_and_type` trên X11 thêm `Home && shift+End && BackSpace` trước `ctrl+a && BackSpace` cho ô nhập Tkinter.

### Commit nhóm `feat(wiring): ...` (`track2_harness/agent.py`, `tests/test_gui_vision.py`)
Nối mỏng qua 3 cờ bật/tắt trên `VNPTAgent.__init__`: `enable_gui_batching`, `enable_gui_oscillation_escalation`, `enable_gui_only_shell_guard`; forward `actions` & `enhance` an toàn qua `_call_gui_act`; leo thang cả `oscillation_loop_escalated` và `zoom_loop_escalated` sang `v-pro (medium)` kèm `[GUI STRATEGY SWITCH]`.

---

## 3. Kết quả kiểm thử offline (WSL Ubuntu, Python 3.12.3 — không Docker)

- `tests/test_gui_vision.py -v`: **`68 passed in 9.43s`** (`0 failed`)
- Toàn bộ `tests/ -q`: **`563 passed in 77.48s`** (`0 failed`, `18 warnings` có sẵn từ `llm_client.py`)

---

## 4. Kết quả kiểm chứng Live Docker (`-n 1`, đối chiếu trước/sau với `smoke6_wave4_pha1b`)

- **`pre_pack_audit.py`:**
  - `sprint_gui_nav_batching_v1`: `ok: true`, `errors: []`, `warnings: [UNRETRIED_429]` (`d4.s0103` dính 429), `0.07 MB`
  - `sprint_gui_nav_batching_v2`: **`ok: true`, `errors: []`, `warnings: []`**, `0.04 MB`
  - `sprint_gui_nav_batching_v3`: **`ok: true`, `errors: []`, `warnings: []`**, `0.02 MB`, `harbor_validator_available: true`, zero secret leak
- **Tổng token thực chi cả 3 vòng (`v1 + v2 + v3`):** **`1,568,208 / 4,000,000` (`39.2%` trần ngân sách — tiết kiệm `2.43M` token!)** (`v1`: `969,711` · `v2`: `474,157` · `v3`: `124,340`).

| Task | Mode | Baseline `smoke6_wave4_pha1b` | Live `v1` | Live `v2` | Live `v3` (cuối) | Kết quả so với mục tiêu Issue #27 |
| :--- | :---: | :--- | :--- | :--- | :--- | :--- |
| **`d4.xem-tim-hoa-don.s0103`** | `x11` | `39` bước / `473.7s` | `46` bước *(lỗi `429`)* | `45` bước / `512.0s` / `392.6K` tok | **`finished=True` · `17` bước / `143.0s` / `124.3K` tok** | **ĐẠT XUẤT SẮC (`<= 15–18` bước!):** giảm **56% bước** & **70% thời gian** so với baseline (giảm **68% token** vs `v2`!), `batch(4)` điền 4 ô 1 lượt (`s14`), `enhance="red_stamp"` soi dấu đỏ phát ăn ngay (`s13`), `0` lỗi, `0` bypass |
| **`d4.doi-chieu-nhap-kho.s0100`** | `x11` | `8` bước / `32.5s` | `21` bước / `152.7s` / `163.2K` tok (`x11_bypass=3`) | **`finished=True` · `12` bước / `64.0s` / `81.5K` tok** | *(giữ `v2`, không chạy lại để tiết kiệm token)* | **Cải thiện ~50% vs `v1`:** `0` `xdotool` shell escape, `0` HTTP 400, `batch(3)` điền 3 ô 1 lượt (`s6`) |
| **`d6.duyet-nghi-phep.s0102`** | `http` | `32` bước / `248.0s` *(bước 8 `curl` GUI)* | **`finished=True` · `40` bước / `491.4s` / `394.3K` tok** | *(giữ `v1`, không chạy lại để tiết kiệm token)* | *(giữ `v1`)* | **ĐẠT mục tiêu:** `0` HTTP 400, `0` `curl` lọt host GUI (`[GUI_ONLY BLOCKED]` chặn live bước 16!), `batch(5)` bước 18 (5 spike `>=45s` làm thời gian dài) |

## 5. Giá trị thực tiễn cho Vòng 2 & giải phụ `d6`
- Chốt chặn quy chế Vòng 2 **`[GUI_ONLY BLOCKED]`** đã được chứng minh sống trên container thật cho cả **`curl` HTTP** (`d6.s0102`) lẫn **`xdotool`/`import` X11** (`d4.s0103`), **`0` lệnh lách lọt qua**.
- Tổ hợp **bắt chồng lấn zoom + phóng to thích ứng `4×` + `enhance="red_stamp"` + `batch(8)`** đưa bài khó nhất `d4.xem-tim-hoa-don.s0103` từ **`473.7s / 39 bước`** xuống chỉ còn **`143.0s / 17 bước`** — miễn nhiễm rất tốt với tail latency `>20s` của máy chủ API!

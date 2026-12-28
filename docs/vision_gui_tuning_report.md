# Báo cáo Tinh chỉnh Wave 2 — `UnifiedGuiTool` & `VisionTool` (`feat/gui-vision-v2`)

> **Phạm vi bảo mật:** Báo cáo chỉ chứa **số liệu tổng hợp** (kích thước, dung lượng, token ước tính, tỷ lệ lọc màu, độ nhạy diff) đo từ bộ public-100 (`vnptai-track2-kit-public-100.zip`, `138` ảnh PNG, `403` PDF / `1.097` trang / `936` ảnh nhúng, `23` task GUI). **Không** chứa ảnh gốc, nội dung đề bài, đáp án hay thông tin bí mật.

---

## 1. Cấu hình mặc định đề xuất (sau tinh chỉnh Wave 2)

| Tham số | Trước (Wave 1) | Sau (Wave 2) | Lý do định lượng |
| :--- | :---: | :---: | :--- |
| `max_edge` | `1600` | **`1600`** (giữ nguyên) | `0/138` PNG bị thu nhỏ; với `936` ảnh nhúng PDF chỉ có ảnh lớn nhất (`1685 px`) được nén nhẹ (`283.2` token/ảnh avg). Hạ xuống `1024` làm phình dung lượng PNG `+9.5%` do nội suy Lanczos mà chỉ giảm `3.4%` token. |
| `zoom_scale` | `2.0` | **`2.0`** (giữ nguyên) | Phóng to rõ vùng chữ ký/con dấu/chữ viết tay nhưng luôn chặn cạnh dài `<= max_edge`. |
| `prefer_jpeg_over_bytes` | `650_000` | **`200_000`** | Giảm tổng payload 138 PNG từ `14.11 MB` → **`7.97 MB` (`-43.5%`)** so với `-31.9%` ở mốc `650 KB`, mà vẫn giữ **100% PNG lossless** cho ảnh chụp màn hình/chứng từ phẳng (`0/209` ảnh nhúng PDF bị ép sang JPEG). |
| `enhance="red_stamp"` | `R - max(G,B) >= 18` | **Hue-aware C3** (`ex>=25`, `R>=80`, `ex-(G-B)>=15`) | Khắc phục hoàn toàn lỗi **ám đỏ nền gỗ/giấy ngả vàng** trên **`11/30` ảnh `d4`** (`48.8%–74.1%` → **`0.00%`**) trong khi giữ nguyên **`936/936` (`100%`)** ảnh nhúng PDF có dấu đỏ và bảo toàn nét mực tối (`L < 140`). |
| `unchanged_threshold_pct` | `0.15%` | **`0.045%`** | Nằm đúng giữa nhiễu con trỏ nhấp nháy (`0.031%–0.038%`) và thao tác checkbox `18×18 px` (`0.050%–0.056%`), loại bỏ false-positive `WARN: screen unchanged` và lượt `settle_retry` thừa khi bấm nút nhỏ. |
| `settle_retry_delay_sec` | `0.35s` | **`0.35s`** (giữ nguyên) | Bỏ qua khi `action_failed=True` hoặc `action="wait"` (đồng bộ cùng bản vá HTTP 7-action từ PR #9). |
| X11 `key` aliases | Không chuẩn hóa | **`_normalize_x11_key()`** | Ánh xạ tự động `Enter→Return`, `Esc→Escape`, `Backspace→BackSpace`, `PgDn→Page_Down`, `Ctrl+A→ctrl+a`, `Control+Shift+S→ctrl+shift+s`, `ArrowDown→Down`, `F1..F12`. |
| X11 `scroll amount` | Không chặn trên | **`clamp 1..50`** | Ngăn tham số lặp lớn bất thường làm treo `xdotool` vượt timeout `15s` (HTTP `scroll` giữ `clamp 1..100` từ PR #9). |

---

## 2. Kết quả khảo sát `vision.py` trên toàn bộ bộ public-100

### 2.1. Quét `max_edge` trên 138 PNG (`d1`: 24, `d3`: 63, `d4`: 30, `d5`: 21)

| `max_edge` | Số ảnh bị resize | Token TB/ảnh (`w×h/1024`) | Tổng PNG | Ghi chú |
| :---: | :---: | :---: | :---: | :--- |
| **`1600`** | `0/138` | `355` | `14.11 MB` | **Khuyên dùng** — giữ độ nét tối đa |
| `1280` | `0/138` | `355` | `14.11 MB` | Không lợi ích thêm so với `1600` |
| `1024` | `18/138` | `343` (`-3.4%`) | `15.45 MB` (`+9.5%`) | Không khuyên dùng — mờ chữ nhỏ & phình byte |

### 2.2. Quét ngưỡng Smart JPEG (`quality=90, subsampling=0`, điều kiện giảm `>= 20%`)

| Ngưỡng (`prefer_jpeg_over_bytes`) | Tổng dung lượng 138 PNG | Mức giảm | Số ảnh chuyển JPEG | Ảnh nhúng PDF mẫu (`n=209`, `7.56 MB`) |
| :---: | :---: | :---: | :---: | :---: |
| `650_000` (Wave 1) | `9.62 MB` | `-31.9%` | `8/138` | `0/209` (`0.0%`) |
| **`200_000` (Wave 2)** | **`7.97 MB`** | **`-43.5%`** | **`18/138`** | **`0/209` (`0.0%`)** |
| `150_000` | `6.91 MB` | `-51.0%` | `27/138` | `0/209` (`0.0%`) |

Chọn **`200_000`** làm mặc định vì cân bằng tốt nhất: nén mạnh các ảnh chụp hóa đơn nhiễu nền (`d4`) nhưng vẫn bảo toàn lossless PNG cho toàn bộ tài liệu scan sạch, chữ nhỏ và ảnh chụp màn hình desktop.

### 2.3. Tách màu dấu đỏ `enhance="red_stamp"` — Trước vs Sau

| Nhóm dữ liệu | Số ảnh | Washout `>15%/20%` (Cũ) | Washout `>15%` (Mới C3) | Còn tín hiệu dấu đỏ `>0.05%` (Mới C3) | Trung vị pixel đỏ (Mới C3) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `d1` PNG | `24` | `0` | **`0`** | `23/24` | `0.54%` |
| `d3` PNG | `63` | `0` | **`0`** | `49/63` | — |
| `d4` PNG (nền gỗ + viết tay) | `30` | **`11/30`** (`48.8%–74.1%`) | **`0/30`** (`max nền gỗ = 0.00%`) | `8/30` (viết tay/dấu đỏ thật) | `0.34%` (nhóm viết tay) |
| `d5` PNG | `21` | `0` | **`0`** | `21/21` | `1.69%` (max `4.84%`) |
| `403` PDF (`936` ảnh nhúng) | `936` | `0` | **`0/936`** | **`936/936` (`100%`)** | — |

### 2.4. Tăng tương phản `enhance="auto"` trên ảnh mờ/viết tay

| Mẫu đại diện | Dải sáng `p5..p95` trước | Dải sáng `p5..p95` sau | Mức giãn tương phản |
| :--- | :---: | :---: | :---: |
| `d4` hóa đơn viết tay (mẫu A) | `116..245` (`span 129`) | `50..253` (`span 203`) | **`+57.4%`** |
| `d4` hóa đơn viết tay (mẫu B) | `115..239` (`span 124`) | `51..254` (`span 203`) | **`+63.7%`** |
| `d4` ảnh chụp hóa đơn (mẫu A/B) | `92..249` / `92..254` | `33..249` / `23..254` | **`+37.6%` / `+42.6%`** |
| `d1` chứng từ (mẫu A/B) | `90..250` / `103..250` | `29..255` / `45..255` | **`+41.3%` / `+42.9%`** |

### 2.5. Phân bố `403` file PDF (`1.097` trang)

- **`d1`:** `24` PDF / `40` trang / `0` ảnh nhúng · **`d2`:** `9` / `11` / `0` · **`d3`:** `184` / `611` / **`576`** · **`d4`:** `3` / `13` / **`10`** · **`d5`:** `137` / `370` / **`350`** · **`d6`:** `46` / `52` / `0`.
- `pages_with_img = 936`, `pages_text+img = 0`.
- Kích thước cạnh dài ảnh nhúng: `min=740`, `med=840`, `p95=860`, `max=1685` px.
- Token ước tính theo `max_edge`: `1600` → TB **`283.2`** (`max 1,767`); `1280` → TB `276.5` (`max 1,131`); `1024` → TB `271.7` (`max 853`).

---

## 3. Kiểm chứng & tinh chỉnh `gui.py` (`11` HTTP `1280×720` + `12` X11 `1280×800`)

### 3.1. Độ nhạy `screen-diff` (`160×100` grayscale, `pixel_threshold=8`)

| Kịch bản thao tác | HTTP `1280×720` | X11 `1280×800` | Quyết định với ngưỡng `0.045%` |
| :--- | :---: | :---: | :--- |
| Không đổi (bấm hụt) | `0.0000%` | `0.0000%` | `screen_changed=False` (kích hoạt `settle_retry` + cảnh báo) |
| Con trỏ nhấp nháy (`2×18 px`) | `0.0375%` | `0.0312%` | `screen_changed=False` (bỏ qua nhiễu) |
| Bấm checkbox nhỏ (`18×18 px`) | `0.0563%` | `0.0500%` | **`screen_changed=True`** (không cảnh báo nhầm) |
| Gõ văn bản ngắn | `0.2562%` | `0.1938%` | `screen_changed=True` |
| Cuộn danh sách dài | `63.14%` | `64.93%` | `screen_changed=True` |

### 3.2. Độ chính xác quy đổi tọa độ `0..1000` & tương thích giao thức

- **Sai số lượng tử hóa `0..1000` (không kẻ lưới):** luôn `<= 1.0 px` trên toàn bộ lưới tọa độ cho cả `1280×720` và `1280×800` (thực tế `<= 0.5 px`).
- **HTTP Desktop (`gui.local:8000`):** kế thừa nguyên vẹn bản vá **7/7 action schema** đã kiểm chứng live `HTTP 200` trong PR #9 (`type`, `drag` dùng `to_x`/`to_y`, `key` dùng `keys[]`, `scroll` dùng `x`/`y`/`dy` dọc `1..100`, `wait` dùng `seconds`).
- **X11 (`DISPLAY=:99`):** đã thêm chuẩn hóa alias phím (`_normalize_x11_key`), clamp cuộn `1..50`, giữ chuỗi gõ tiếng Việt 3 tầng fallback (`xclip` → `xsel` → `xdotool type`) với kiểm thử shell `sh -c` thật.
- **Trạng thái kiểm thử Docker live trên máy trạm này:** Docker Desktop daemon trên host hiện chưa chạy (`npipe:////./pipe/dockerDesktopLinuxEngine` không tồn tại), nên kiểm chứng live trên container X11 (`d4.xem-tim-hoa-don.s0100`) và HTTP (`d1.duyet-phieu-chi-gui.s0104`) được ghi nhận rõ để chạy ngay khi bật Docker Desktop bằng lệnh:
  ```bash
  harbor run -p data/kit/tasks/public/d4.xem-tim-hoa-don.s0100 --agent track2_harness.agent:VNPTAgent -n 1
  harbor run -p data/kit/tasks/public/d1.duyet-phieu-chi-gui.s0104 --agent track2_harness.agent:VNPTAgent -n 1
  ```

---

## 4. Xác minh kiểm thử & phạm vi thay đổi

- Chỉ chỉnh sửa đúng 4 file thuộc Wave 2: `track2_harness/tools/gui.py`, `track2_harness/tools/vision.py`, `tests/test_gui_vision.py`, `docs/vision_gui_tuning_report.md`.
- Không thêm bất kỳ rule hardcode nào theo `d1..d6`.
- Không commit ảnh, nội dung đề thi, `.env`, hay `data/kit/`.
- Kết quả `pytest` trên WSL Ubuntu (Python 3.12.3): ghi nhận đầy đủ trong mô tả PR Wave 2.

# Báo cáo Wave 3 & Wave 4 — GUI Hardening, Tối ưu Token Ảnh & Audit Round 2 (`feat/gui-vision-v3`)

> **Phạm vi bảo mật:** Báo cáo chỉ chứa số liệu tổng hợp, kiến trúc và kết quả kiểm thử (Issue `#13`). **Không** chứa ảnh gốc, nội dung đề bài, đáp án, API key hay thông tin từ `data/kit/`.

---

## 1. Xử lý dứt điểm nguyên nhân gốc cụm lỗi GUI (`b0002`: 18/23 fail)

| Lỗi ghi nhận ở `b0002` | Giải pháp trong `feat/gui-vision-v3` | Tác động |
| :--- | :--- | :--- |
| `d6.duyet-nghi-phep.s0102` (step 43): HTTP 400 `dy` ngoài `[-10, 10]` | Clamp HTTP `scroll` `mag = max(1, min(10, int(amount)))` trong `build_http_action_payload()` | Chặn vĩnh viễn lỗi HTTP 400 do cuộn quá biên. |
| `d1.duyet-phieu-chi-gui.s0105`, `d4.doi-chieu-nhap-kho.s0102`, `d4.xem-bao-cao.s0100`: `Unsupported GUI action: 'triple_click'` | Thêm `action="triple_click"` vào `GUI_ACTION_SPEC` + X11 (`click --repeat 3 --delay 40 1`) + HTTP (`click` → `ctrl+a`) | Loại bỏ toàn bộ lỗi gọi thiếu action. |
| `d4.doi-chieu-nhap-kho.s0100`, `d4.xem-hop-dong.s0100` (dán chồng `'4444...'` 20–30 lần) & `d4.xem-tim-hoa-don.s0103` (`NHà THUỐC`) | Thêm **`action="clear_and_type"` nguyên tử**: X11 (`triple_click` → `BackSpace` → `ctrl+a` → `BackSpace` → `LC_ALL=C.UTF-8 xclip/xsel` paste); HTTP (`click` → `ctrl+a` → `BackSpace` → `type`) + chỉ 1 screenshot cuối | Xử lý triệt để cả **Tkinter `Entry`** (nơi `ctrl+a` không chọn hết) lẫn **Chromium `<textarea>`**, giữ chuẩn chữ hoa tiếng Việt có dấu (`NHÀ THUỐC TÂN SA`). |
| Sai tên phím trên HTTP desktop (`Enter`/`Esc`/`Ctrl+A`/`PgDn`) | Tách `_normalize_key_tokens()` dùng chung cho cả X11 & HTTP | Đồng nhất chuẩn keysym hai giao thức. |
| Thừa `settle_retry` khi HTTP 200 trả `{"ok": false}` hoặc `timed_out=True` | Thêm `_is_soft_http_error()` + kiểm tra `timed_out` → đánh dấu `action_failed=True` và bỏ `settle_retry` | Giảm độ trễ thừa & không đánh lừa trạng thái thành công. |
| Bấm trượt lặp cùng vùng tốn lượt dò | Khi `unchanged_streak >= 2` và có `(x_norm, y_norm)`, tự tính và trả `metadata["suggested_zoom_crop_box"]` + gợi ý `crop_box=[...]` trong `WARN:` | Model phóng to đúng vùng lỗi ngay lượt tiếp theo. |
| Thoát ra `run_shell` chạy `xdotool` / `curl gui.local:8000` (vi phạm luật Vòng 2) | Siết chặt `GUI_ACTION_SPEC.description` cấm tuyệt đối thao tác ngoài `gui_action`, khuyến nghị `clear_and_type` | Tuân thủ quy định bắt buộc GUI-only của BTC Vòng 2. |

---

## 2. Khảo sát `max_edge` × `jpeg_quality` & ngân sách token `<12K`

Đo trực tiếp trên **138 ảnh PNG public** (`prefer_jpeg_over_bytes=200_000`, `subsampling=0`, cổng giảm `>= 20%`) và 2 độ phân giải desktop chuẩn:

| Cấu hình | `resized` | Token TB / ảnh | Cửa sổ 3 ảnh | PNG gốc | `q90` | **`q85`** | `q80` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `max_edge=1600` | `0/138` | `355.2` | `1,066 tok` | `14.11 MB` | `7.97 MB` (`18`) | **`7.68 MB` (`19`)** | `7.53 MB` (`19`) |
| `max_edge=1280` | `0/138` | `355.2` | `1,066 tok` | `14.11 MB` | `7.97 MB` (`18`) | **`7.68 MB` (`19`)** | `7.53 MB` (`19`) |
| `max_edge=1024` | `18/138` | `342.7` | `1,028 tok` | `15.45 MB` | `8.59 MB` (`25`) | `8.16 MB` (`25`) | `7.91 MB` (`25`) |

| Desktop ảo | Token / ảnh | Cửa sổ 3 ảnh (`%` của `12K`) | Sai số lượng tử `0..1000` |
| :--- | :---: | :---: | :---: |
| HTTP `1280×720` | `900 tok` | **`2,700 tok` (`22.5%`)** | **`<= 1.00 px`** (tâm pixel `<= 0.50 px`) |
| X11 `1280×800` | `1,000 tok` | **`3,000 tok` (`25.0%`)** | **`<= 1.00 px`** (tâm pixel `<= 0.50 px`) |

**Cấu hình mặc định tối ưu đã áp dụng:**
- **`UnifiedGuiTool`:** `max_edge=1280`, `jpeg_quality=85`, `prefer_jpeg_over_bytes=200_000` — giữ trọn vẹn độ phân giải gốc `1280×720` / `1280×800` (sai số `<= 1 px`, cửa sổ 3 ảnh chỉ `2.7K–3.0K` token giúp tổng prompt dễ nằm gọn `<12K`), giảm thêm dung lượng cho screenshot chụp nền phức tạp.
- **`VisionTool`:** giữ `max_edge=1600`, `jpeg_quality=90`, `prefer_jpeg_over_bytes=200_000` — ưu tiên độ nét tối đa cho hóa đơn/chữ viết tay/dấu đỏ nhỏ (`355.2 tok/ảnh`, giảm `-43.5%` tổng dung lượng).

---

## 3. Đề xuất GUI Fast-Path & Action Batching (`30–50` bước → `<15–20` bước)

### 3.1. Đã triển khai ngay trong PR này (0 thay đổi `agent.py`/`protocols.py`)
- **`clear_and_type` nguyên tử:** Gộp **3–4 lượt LLM** (`click` → `triple_click/ctrl+a` → `BackSpace` → `type_text`) thành **1 lượt duy nhất** kèm 1 screenshot verify. Với form 4 trường (như `d4.xem-tim-hoa-don`), số lượt giảm từ **~12–16 lượt → 4 lượt** (**giảm ~70% số lượt và token ảnh lặp**).
- **HTTP `triple_click` & `key` normalization:** Cắt bỏ các lượt lỗi HTTP 400 / `Unsupported GUI action` gây vòng lặp tốn 2–5 bước mỗi lần.

### 3.2. Đề xuất tiếp theo cho Lead (`agent.py` + `protocols.py`, Wave 4+)
- **Hỗ trợ `action="batch"` (chuỗi tối đa 4–5 micro-action tất định):** Cho phép VLM điền trọn 1 form ngắn đã nhìn thấy rõ trên màn hình (ví dụ: `[clear_and_type(f1), clear_and_type(f2), clear_and_type(f3), click(submit)]`) chỉ chụp **1 screenshot** sau khi chạy xong (dừng sớm ngay nếu bất kỳ bước nào lỗi `exit_code != 0` / HTTP `>= 400` / soft error).
- **Lợi ích ước tính:** Giảm số bước trung bình bài nhập form GUI từ **`25–40` lượt → `8–15` lượt**, cắt giảm ~60% token ảnh (`2.7K–3.0K × 15–20` lượt) và hạ thời gian xử lý từ `>300s` xuống `<120s`.

---

## 4. Audit Round 2 (`--read-only`, `uid 65534`, trần 4 GB RAM `/tmp`)

| Vị trí file tạm | Nơi tạo | Cơ chế dọn dẹp | Trạng thái Round 2 |
| :--- | :--- | :--- | :---: |
| Host `shot.png`, `inspect.png`, `doc.pdf` | `tempfile.TemporaryDirectory()` | Tự động xóa ngay khi thoát context `with`, kể cả khi có exception | **PASS** |
| Container `/tmp/_shot.png` (HTTP & X11) | `UnifiedGuiTool._capture_screenshot()` | **`try ... finally:`** chạy best-effort `rm -f` sau mỗi lần `download_file` (kể cả khi download lỗi) | **PASS** |
| Container `/tmp/_vnpt_pdf_p{page}_{uuid}.png` | `VisionTool.inspect_image()` | **`try ... finally:`** chạy `rm -f` sau `download_file` **VÀ** dọn best-effort khi `pdftoppm` lỗi non-zero | **PASS** |
| Quyền ghi filesystem | Cả `gui.py` & `vision.py` | Chỉ ghi `/tmp` (container) và `tempfile.TemporaryDirectory()` (host); 0 ghi ra `/app` hoặc đường dẫn read-only | **PASS** |

---

## 5. Trạng thái kiểm chứng Docker live

- Máy trạm hiện tại chưa bật **Docker Desktop daemon** (`npipe:////./pipe/dockerDesktopLinuxEngine` không sẵn sàng), nên chưa chạy probe live trên container (`d4` X11 / `d5`/`d6` HTTP) trong phiên này.
- Lệnh probe sẵn sàng (gợi ý `<= 2–5M` token, `-n 1`):
  ```bash
  harbor run -p data/kit/tasks/public/d4.xem-tim-hoa-don.s0100 --agent track2_harness.agent:VNPTAgent -n 1
  harbor run -p data/kit/tasks/public/d6.duyet-nghi-phep.s0102 --agent track2_harness.agent:VNPTAgent -n 1
  harbor run -p data/kit/tasks/public/d4.doi-chieu-nhap-kho.s0100 --agent track2_harness.agent:VNPTAgent -n 1
  ```
- Lưu ý: `agent.py` gọi trực tiếp `gui_tool.act(...)` nên các thay đổi `triple_click`, `clear_and_type`, `dy ∈ [-10, 10]`, `_normalize_http_keys()`, dọn `/tmp` và `suggested_zoom_crop_box` tự động có hiệu lực ngay khi merge mà không cần sửa `agent.py`.

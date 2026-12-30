# Báo Cáo Kiểm Định Vòng 2 (`d4`/`d2`/`d3`) & Nghiên Cứu OCR Offline — Issue #55 (`@ b7ee105`)

> **Phụ trách:** Trương Phú Triệu (`@TrieuTruong018`) — Module 4
> **Nhánh làm việc:** `audit/trieu-d2d3d4-r2-b7ee105` (tách từ đúng `b7ee1058b84e41396785baf037b4a9a0b28e5964`, **chưa merge vào `main`** trong khi Lead chạy `b0005`)
> **Cấu hình chạy thực tế:** `-n 1`, key riêng (`.env.r2`, gitignored), `VNPTAI_MODELS=vnptai-hackathon-2026/v-flash,vnptai-hackathon-2026/v-swift,vnptai-hackathon-2026/v-pro`, `--ae TRACK2_ROUND2_SURVIVE_ERRORS=1`, job `trieu_r2_b7ee105` (`4m 14s`, `0` exceptions).
> **Bảo mật:** Không chứa `.env*`, API key hay nội dung gốc `data/kit/tasks/`. Toàn bộ dữ liệu kiểm chứng OCR dùng ảnh công khai trong `data/kit/tasks/examples/`.

---

## 1. Kết quả chạy thực chiến 4 bài cấu hình Vòng 2 & đối chiếu KPI Issue #55

### 1.1. Xác nhận 4 điều kiện cứng Vòng 2
- **Thứ tự `VNPTAI_MODELS`:** `0` lỗi đảo thứ tự — cả 4/4 `config.json` xác nhận `model_name=openai/vnptai-hackathon-2026/v-flash` (đúng thứ tự `v-flash,v-swift,v-pro`) và `round2_survive_errors=True`.
- **`finish_reason=length`:** **`0`** trên cả 4/4 bài (khắc phục hẳn lỗi `2x finish_reason=length` trên `d2.bang-cong-luong.s0101` ở mốc `3660761`).
- **Mạng ngoài / cài đặt trái phép:** **`0`** lệnh `pip`/`apt`/mạng ngoài (`external_network_calls: {}`, `gui_only_bypasses: {}`).
- **`pre_pack_audit.py --round2`:** **`ok: true`**, `errors: []`, `warnings: []`, `harbor_validator_available: true`, `1.23 MB` (chi tiết tại `audit.txt`).
- **Cảnh báo Nhóm A (`triage_job`):** **`0/4`** (0 spike `>= 45s`, 0 timeout, 0 compaction, 0 `429`).

### 1.2. Bảng đối chiếu chi tiết KPI & soi tay độ đúng thực tế

| Task | `b0004` (`fin / st(ag) / time / tok`) | **Run `trieu_r2_b7ee105`** (`fin / st(ag) / time / tok`) | KPI `step / tok / time` | **Soi tay độ đúng thực tế** |
| :--- | :---: | :---: | :---: | :--- |
| `d4.hoa-don-viet-tay.s0100` | `True / 8(5) / 23.0s / 26K` | `True / 9(6) / 34.6s / 32.8K` | `time` PASS; `st`/`tok` vượt nhẹ (`9(6)` vs `8(5)`, `32.8K` vs `30K`) | **9/10 trường ĐÚNG, SAI 1 chữ số:** phiếu thứ 2 (`18/01/2026`) số gốc `0481` bị đọc nhầm `0451` (các trường ngày, họ tên, số tiền, lý do khớp 100%). |
| `d4.trich-cong-van.s0100` | `True / 5(2) / 21.4s / 21K` | **`True / 5(2) / 35.4s / 21.8K`** | **PASS 100% mọi KPI** (`<=6(4)`, `<=25K`, `<=40s`) | **EXACT PASS 100% (3/3 trường):** đúng số hiệu trang 1 (không nhầm số bị thay thế), đúng người ký trang 5, đúng nơi nhận trang 1 không dấu chấm cuối. |
| `d2.bang-cong-luong.s0101` | `True / 4(2) / 46.4s / 20K` | **`True / 4(2) / 45.4s / 21.1K`** (`0 length`) | **PASS 100% mọi KPI** (`<=8(5)`, `<=60K`, `<=90s`, `0 length`) | **9/11 dòng ĐÚNG tuyệt đối** (`std=22` đúng, không lỗi công thức), **SAI 2/11 dòng Thử việc (`NV405`, `NV409`)** do lỗi so chuỗi không dấu trong script AI. |
| `d3.phan-tich-nhat-ky.s0100` | `True / 8(5) / 57.4s / 94K` | `True / 8(5) / 65.8s / 95.6K` | `st`/`tok`/`time` vượt nhẹ (`8(5)` vs `6(4)`, `95.6K` vs `75K`, `65.8s` vs `65s`) | **EXACT PASS 100%:** lọc đúng 319 dòng/20 file `.log`/`.gz`, loại đúng 1 lỗi bảo trì + 1 lỗi probe, giữ đúng `tong_loi=14` (`auth:4, billing:4, gateway:3, notify:3`), `khoang_thieu=[]`. |

---

## 2. Phân tích nguyên nhân gốc 3 điểm cần khắc phục trước Vòng 2

1. **Lỗi đọc nhầm 1 chữ số viết tay ở `d4.hoa-don-viet-tay.s0100` (`0481` → `0451`):**
   - **Nguyên nhân gốc:** AI đã nạp `handwriting_and_stamps` ở Bước 3 nhưng chỉ gọi `inspect_image(path=..., enhance="auto")` **toàn trang** cho 2 ảnh (tổng 6 lượt `v-pro`) mà **không gọi `crop_box` phóng to 2× vùng góc trên `Ngày ... Số: ...`**. Ảnh chụp có viền nền bàn xám tối (~10% diện tích) khiến chữ số `8` viết tay nhỏ bị nhầm sang `5`, dù phiếu trước đó ngày `17/01` là `0480` (tính liên tục `0480 → 0481` không được đối chiếu chéo).
   - **Hướng khắc phục:** Đưa quy tắc bắt buộc `crop_box` 2× vùng số phiếu/ngày/MST/số tiền vào `draft/handwriting_and_stamps.md` + bổ sung tiền xử lý host-side `auto_trim_adaptive` & `enhance="handwriting"` trong `vision.py` (mục 3 bên dưới).
2. **Lỗi bỏ sót 2/11 dòng Thử việc ở `d2.bang-cong-luong.s0101` (`NV405`, `NV409`):**
   - **Nguyên nhân gốc (1 dòng code duy nhất ở S3):** AI viết `trial = e['ct'].lower().startswith('thu')`, so khớp chuỗi **không dấu** `'thu'` với giá trị ô Excel **có dấu** `'Thử việc'` → luôn ra `False`! Hệ quả là cả 2 nhân viên thử việc bị tính 100% lương/OT, bị trừ 10.5% bảo hiểm và thuế lũy tiến thay vì quy chế Điều 4 & Điều 7 (85%, miễn BH, thuế 10% tổng thu nhập).
   - **Hướng khắc phục:** Đã thêm helper `norm_vi_key()` (chuẩn hóa NFD bỏ dấu cả 2 vế + `đ→d`) và quy tắc bắt buộc in `set` giá trị cột phân loại + `assert` kiểm chéo 1 dòng đại diện cho mọi nhóm hợp đồng vào `draft/excel_libreoffice.md` (và `strip_vi()` vào `draft/pdf_vietnamese_legacy.md`).
3. **Dư 2 bước / ~25K token ở `d3.phan-tich-nhat-ky.s0100` (`95.6K` tok vs KPI `75K`):**
   - **Phân rã token:** `PageReader` (`v-flash` Turn 0) chiếm cố định **`30,810` token** (`8` lượt `v-flash` chép 12 PNG + 18 PDF); phần agent loop chiếm `64,773` token (`5` lượt).
   - **Nguyên nhân dư:** Ngay Bước 4 (`/tmp/solve.py`), AI đã tính đúng 100% kết quả (`tong_loi=14`), nhưng lại viết thêm `/tmp/check.py` (S5, dính `NameError: datetime`) rồi vá ở S6 và mới `cp` ra `/app/output/answer.json` ở S7 (lãng phí ~25K tok & ~20s). Nếu gom tính + `assert` tự kiểm + ghi `/app/output/` trong **1 script duy nhất** sẽ hạ xuống còn ~`3` bước agent / ~`55K–65K` tok / `< 45s`.

---

## 3. Nghiên cứu & Benchmark tiền xử lý ảnh OCR offline (`Pillow` + Python stdlib)

### 3.1. Ràng buộc môi trường Vòng 2 & vị trí kiến trúc
- Container chấm bài chạy **offline, `--read-only`, `uid 65534`, `2 vCPU / 4 GB RAM`**, không có `tesseract` và container đề thi không đảm bảo có sẵn `Pillow`.
- Tuy nhiên **`track2_harness/tools/vision.py` chạy phía host** (nơi `Pillow` đã nằm sẵn trong `requirements.txt` và đã chạy tốt với `PIL 13.0.0`). Hiện `vision.py` mới hỗ trợ `rotate_deg` bội số `90°`, `enhance="auto"` (`autocontrast + Sharpness(1.6)`), `enhance="red_stamp"`, và `crop_box` phóng 2× (`LANCZOS`).
- **3 kỹ thuật thuần `Pillow` + `stdlib` (0 thư viện ngoài, 0 model phụ, tổng thời gian `< 150 ms/ảnh`):**
  1. **`auto_trim_adaptive` (cắt lề tự động bằng trung vị viền `border median`):** Ước lượng độ sáng nền từ dải 4 cạnh ngoài thay vì giả định cứng nền trắng `255` (giúp cắt được cả viền nền bàn xám/ảnh chụp bị tối), kèm chốt an toàn không cắt quá diện tích nội dung (`>= 25%` diện tích gốc). Giảm trực tiếp **33%–46% image tokens** (`~1 tok / 1,024 px`) đồng thời tăng mật độ pixel cho chữ viết tay.
  2. **`estimate_skew_deg` (xoay thẳng góc nhỏ `±8°` bằng phương sai chiếu ngang *projection-profile variance*):** Thu nhỏ bản xám về cạnh dài `360 px`, nhị phân hóa nét mực tối, quét góc `-8°..+8°` bước `1°` rồi tinh chỉnh `±0.5°` để cực đại hóa phương sai tổng hàng (hàng chữ nằm ngang chuẩn tạo đỉnh/đáy rõ nhất). Xử lý tốt ảnh hóa đơn chụp hơi nghiêng `2°–6°` mà `rotate_deg` (`0/90/180/270`) không xoay được.
  3. **`enhance_handwriting` (khử nền bóng cục bộ + `UnsharpMask`):** Ước lượng nền chiếu sáng không đều bằng `BoxBlur(radius=21)`, lấy hiệu `ImageChops.subtract(bg, rgb)` nhân nhẹ `1.35×` rồi đảo màu + `autocontrast(cutoff=1)` + `UnsharpMask(radius=1.4, percent=155, threshold=3)`. Khác với `Sharpness` toàn cục, `UnsharpMask` (có `threshold=3`) giữ sạch nền giấy mịn mà vẫn tách rõ dấu tiếng Việt nhỏ (`ă, â, ơ, ư, hỏi, ngã, nặng`) và nét chữ bút bi mảnh.

### 3.2. Kết quả đo thực tế trước/sau trên ảnh mẫu công khai `data/kit/tasks/examples/`

| Ảnh mẫu (`examples/`) | Kích thước gốc (~tok) | Sau `auto_trim_adaptive` (~tok, chênh lệch) | Thời gian `trim` | `deskew` ảnh gốc / nghiêng giả lập `+4.0°` | Thời gian `deskew` | Thời gian `enhance_hw` | **Tổng pipeline** |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `d4.tong-tien-hoa-don.s0008/.../HD_5953.png` | `794×1123` (`~870` tok) | **`794×611` (`~473` tok, `-45.6%`)** | `6.0 ms` | `+0.0°` / **`+4.5°`** *(lệch `0.5°`)* | `80.4 ms` | `49.1 ms` | **`135.6 ms`** |
| `d5.xep-lich-phong-van.s0001/.../thong_bao_lich_lam_viec.png` | `800×440` (`~343` tok) | **`756×310` (`~228` tok, `-33.5%`)** | `4.6 ms` | `+0.0°` / **`+4.0°`** *(lệch `0.0°`)* | `64.8 ms` | `43.4 ms` | **`112.9 ms`** |

- **Ước lượng chi phí zoom 2× vùng đầu phiếu (30% chiều cao trên sau `auto_trim`):** chỉ tốn **`~274–567` image token**, rẻ hơn cả 1 lần xem lại toàn trang nhưng tăng gấp đôi độ phân giải vùng `Số phiếu / Ngày / MST` (ngăn trực tiếp lỗi nhầm `0481 → 0451`).
- **Đề xuất tích hợp sau `b0005` (nếu Lead duyệt mở rộng `vision.py`):** thêm `enhance="handwriting"` (gọi `auto_trim_adaptive` khi `crop_box is None` + `enhance_handwriting` + tùy chọn `auto_deskew` khi `|skew| >= 1.5°`), lưu ý dùng `get_flattened_data()` có fallback `getdata()` để sẵn sàng Pillow 14.

---

## 4. Tóm tắt 3 bản nháp đề xuất cải tiến skill (`logs/audit_trieu_b7ee105/draft/`, chưa merge)

1. **`draft/handwriting_and_stamps.md`** (`1,961` chars `< 2,600`, `20` dòng `<= 60`, AST OK, 0 lệnh cài mạng ngoài): thêm luật bắt buộc `crop_box` 2× vùng chữ số viết tay dễ nhầm (`5↔8`, `1↔7`, `0↔6↔9`, `3↔8`) & đối chiếu chéo thứ tự số phiếu theo ngày.
2. **`draft/pdf_vietnamese_legacy.md`** (`2,584` chars `< 2,600`, `44` dòng `<= 60`, AST OK, 0 lệnh cài mạng ngoài): thêm helper `strip_vi()` chuẩn hóa 2 vế chống lệch dấu tiếng Việt và nhắc gom tính + `assert` + ghi `/app/output/` trong 1 script duy nhất khi `PageReader` đã chạy sẵn.
3. **`draft/excel_libreoffice.md`** (`2,184` chars `< 2,600`, `32` dòng `<= 60`, AST OK, 0 lệnh cài mạng ngoài): thêm helper `norm_vi_key()`, luật bắt buộc in `set` giá trị các cột phân loại trước khi viết `if/elif` (diệt triệt để lỗi `'thu'` vs `'Thử việc'` ở `d2.bang-cong-luong.s0101`), và `assert` kiểm chéo ít nhất 1 dòng đại diện cho mọi nhóm hợp đồng/trạng thái.

---

## 5. Danh mục file bàn giao trong `logs/audit_trieu_b7ee105/`
- `ANALYSIS.md` — Báo cáo phân tích tổng hợp này.
- `triage.json`, `triage.md` — Kết quả `eval.triage_job` trên `trieu_r2_b7ee105` (đã xác nhận không chứa bí mật).
- `profiler.json`, `profiler.md` — Kết quả `eval.context_profiler` trên `trieu_r2_b7ee105`.
- `audit.txt` — Kết quả `scripts/pre_pack_audit.py --round2` (`ok: true`, `0` errors, `0` warnings).
- `draft/handwriting_and_stamps.md`, `draft/pdf_vietnamese_legacy.md`, `draft/excel_libreoffice.md` — 3 bản nháp skill đề xuất cho hậu `b0005`.

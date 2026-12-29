# GUI Round 2 Hardening · Issue #39

Ngày 29/12/2026 (UTC+7) · Nhánh `feat/gui-round2-hardening` · Gốc `origin/main` `3a6af4d`

## 1. Phạm vi & Thay đổi chính (chỉ 5 file độc quyền)

Chỉ chỉnh sửa đúng 5 file được giao trong [Issue #39](https://github.com/CaoAnhNato/VNPT_2026_Track02/issues/39), **không** chạm `agent.py`, `prompts.py`, `parallel.py`, `webdoc.py`, dữ liệu đề hay bộ chấm; **không** hardcode đáp án, mã đơn, tọa độ hoặc quy tắc riêng lẻ theo từng đề:

1. **`track2_harness/tools/gui.py`**
   - **Khóa lặp click chết & hậu-leo-thang (`_dead_region_misses`, `_locked_click`, `_remember_click`):** khóa cứng vùng bấm lặp sau `>= 2` lần không đổi màn hình (kể cả khi xen kẽ cuộn nhẹ làm lệch ảnh nền) và khóa cụm điều hướng lặp sau khi `oscillation_count >= 3`; tự mở khóa khi màn hình chuyển sang trạng thái mới rõ rệt (`diff >= 5%`).
   - **Chặn bẫy phím tắt trình duyệt trên HTTP GUI (`_repeat_new_tab`, `_blocked_http_save_shortcut`):**
     - Chặn `ctrl+t` lặp liên tiếp (mở tab mới trống thay vì đóng/chuyển tab) và hướng dẫn dùng `ctrl+w` / `ctrl+tab`; giảm bộ đếm khi đóng tab bằng `ctrl+w`.
     - Chặn `ctrl+s` trên `mode="http"` (hộp thoại Save trong sidecar `gui.local` không bao giờ chép tệp sang container task).
     - Chặn lặp `Return` không đổi màn hình trên HTTP (`_repeat_return`), vẫn cho phép `Escape`.
   - **Giới hạn `zoom` cứng & vệ sinh ảnh tạm:** tối đa `3` ảnh `zoom`/task, bỏ ảnh chụp trùng hoàn toàn sau `>= 2` lần `screen_unchanged`, dừng `batch` ngay khi mất ảnh (`capture_failed`), luôn dọn ảnh tạm `/tmp` kể cả khi lỗi/hủy, gõ số ngắn trực tiếp trên X11 (`_x11_input`) và ghi chú ngắn qua `text` của `click`/`scroll` mà không gõ vào GUI.
   - **Loại bỏ từ ngữ đặc thù đề & nhắc kiểm chứng tổng quát:** gỡ hoàn toàn cụm `"loại phép"`, bổ sung nhắc kiểm chứng điều kiện định lượng & `ctrl+w` ngay trên `click`/`key` và `scroll` của HTTP GUI (không bao giờ phát chuỗi `"Đã lưu đáp án"` gây nhầm lẫn).
2. **`track2_harness/tools/vision.py`**
   - Dọn sạch `/tmp/_vnpt_pdf_*.png` trong `try/except BaseException` khi `pdftoppm` bị hủy/lỗi giữa chừng (chuẩn `--read-only`, `uid 65534`, 4 GB RAM Vòng 2).
   - Sửa thông báo thiếu `pdftoppm` cho đúng môi trường offline Vòng 2 (gỡ gợi ý `install poppler-utils`).
3. **`track2_harness/skills/gui_navigation.md`**
   - Giữ gọn `< 2.600` ký tự và đủ toàn bộ guardrail bắt buộc của `tests/test_skills.py`.
   - Hướng dẫn: đọc nhãn nút thanh công cụ trước khi bấm; đi một chiều; đính kèm/PDF mở tab mới thì đóng bằng `ctrl+w` (không `ctrl+t`, không đoán URL lạ); tách biệt `gui.local` (cấm `ctrl+s` / lặp Download); kiểm tra đúng hành động *(Duyệt hay Từ chối)* trên trang `"Xác nhận thao tác"` 2 bước; nạp thêm `policy_compliance_audit` và kiểm chứng bằng `python3` trước thao tác không hoàn tác.
4. **`tests/test_gui_vision.py`**
   - Bổ sung kiểm thử cho toàn bộ cơ chế khóa lặp (`dead_region`, `post_escalation_oscillation`, `repeat_return`, `ctrl+t`, `ctrl+s`), dọn ảnh tạm `vision.py` khi hủy, thông báo offline, ghi chú không rò vào GUI, không hardcode từ khóa đề lẻ và `scroll` HTTP kèm nhắc kiểm chứng.

## 2. Bảng đối chiếu Trước (`3a6af4d`) → Sau (Live Docker `-n 1`, 2 key riêng)

> Ghi chú đo đạc: cột **`osc` triage** đếm cả chuỗi mẫu trong kết quả `load_skill`; cột **`osc` GUI thật** chỉ đếm cảnh báo `oscillation loop` do `gui_action` trả về. Tất cả job đều kiểm qua `scripts/pre_pack_audit.py --round2 --models v-flash,v-swift,v-pro`. Chưa có điểm chấm `reward` chính thức từ BTC trong môi trường cục bộ.

| Task | Trước · mốc lead (`3a6af4d`) | Sau · bản chốt đại diện (`v4` / `r3`) | `v-pro` (Trước → Sau) | `zoom` (Trước → Sau) | `osc` triage / GUI thật | Audit R2 & kiểm tra output thật |
|---|---|---|---:|---:|---:|---|
| `d4.xem-bao-cao.s0100` (X11) | `time_budget`, 48st, 536s, 537K | **`v4`: `finished=True`, 21st, 159.9s, 183,707 tok** (-56% st, -70% s, -66% tok) | 45 → **19** (-58%) | 6 → **0** | 1 / **0** | ✅ `audit_pass=True`; giá trị lưu khớp `r1`/`r2` (`43,41` / `BC-789/TK` / `Cần Thơ`) |
| `d4.xem-bao-cao.s0101` (X11) | `time_budget`, 52st, 543s, 537K | **`v4`: `finished=True`, 15st, 77.1s, 115,838 tok** (-71% st, -86% s, -78% tok) | 50 → **13** (-74%) | 15 → **0** | 1 / **0** | ✅ `audit_pass=True`; giá trị lưu khớp `r1`/`r2` (`51.52` / `BC-518/TK` / `Đà Nẵng`) |
| `d5.chon-nha-cung-cap.s0103` (HTTP) | `max_steps=64` / `token_budget` 62st | **`v4`: `finished=True`, 46st, 319.8s, 499,614 tok** (-28% st, -30% tok) | 37–40 → **32** | 0–1 → **0** | 1 / **0** | ✅ `audit_pass=True`; đọc mail/đính kèm thật, xác nhận 2 bước gửi thư trả lời, ghi `/app/output/answer.json` (mã `bi_loai` cần đối chiếu chấm chính thức) |
| `d6.duyet-nghi-phep.s0102` (HTTP) | `token_budget`, 62st, 527s, 707K | **`r3`: `finished=True`, 30st, 199.3s, 281,195 tok**<br>**`v4`: `finished=True`, 45st, 268.3s, 472,298 tok**<br>**`v5`: `token_budget`, 62st, 469.3s, 710,433 tok** | 46 → 20 (`r3`) / 27 (`v4`) / 38 (`v5`) | 10 → 1 (`r3`) / **0** (`v4`) / 1 (`v5`) | `v4`: 1 / **0**<br>`v5`: 9 / 8 | ✅ `audit_pass=True` mọi lượt; **`r1`/`r3` đúng quyết định** (`NP-6102: HET_PHEP`, `NP-6145: DUYET`), nhưng **`v4`/`v4b`/`v5` dao động hành vi model** (chi tiết mục 3) |

**Điểm sáng cốt lõi:** Trên bản `v4` chạy song song 2 terminal (`-n 1` × 2 key riêng, `0` lỗi `429`, `0` compaction), **4/4 đề đều `finished=True`**, **4/4 `audit_pass=True`**, **`0` `osc` GUI thật trên cả 4 đề**, **`0` `zoom` trên cả 4 đề**, và tổng token của cả 4 đề chỉ **`1.271.457` token** (so với mốc cũ `>2.48M` token bị hết giờ/token cả 4 đề).

## 3. Lịch sử các vòng thử nghiệm & bài học thực tế

| Vòng | Thay đổi | Kết quả tóm tắt |
|---|---|---|
| `r1` (Codex A) | Khóa click lặp cùng màn hình, trần `zoom=3`, bỏ ảnh trùng, dọn `/tmp` | 4/4 xong (`1,882,695` tok): `d4.s0100` 37st/339s, `d4.s0101` 42st/316s, `d6` 39st/276s (đúng), `d5` 63st/447s |
| `r2` (Codex B) | Ghi chú `text` trên `click`/`scroll`, `_x11_input` gõ số trực tiếp, dừng batch mất ảnh | 3/4 xong (`1,465,797` tok lượt cuối + retry `d5`): `d4.s0101` giảm **42→18st, 316→162s**, `d6` 27st/187s (nhưng đổi quyết định), `d5` `429` rồi `token_budget` |
| `r3` (Codex B+) | `_repeat_return` trên HTTP, nhắc xác minh trước xác nhận & nhắc sớm sau 22 lượt GUI | `d6` xong **30st/199s/281K, 0 `osc` thật, đúng quyết định**; `d5` `429` + `token_budget` (59st/495s/706K) |
| **`v4` (bản nâng cấp)** | Khóa `dead_region` xuyên cuộn nhẹ, khóa sau `osc >= 3`, bỏ hardcode `"loại phép"`, hướng dẫn `ctrl+w`, dọn `/tmp` `vision.py` | **4/4 `finished=True`, 0 `osc` thật, 0 `zoom`, `1,271,457` tok**; riêng `d6` bấm nhầm `ctrl+t` 8 lần nên chưa đọc hết PDF → tự đoán `"TC01"` |
| `v4b` (`d6` only) | Thêm chốt chặn `ctrl+t` lặp trên HTTP GUI | **`ctrl+t = 0`** (triệt tiêu hoàn toàn bẫy tab trống); nhưng `v-swift` bấm Duyệt sớm ở bước 11 rồi mới mở lại PDF & bấm `ctrl+s` (50st/397s/566K, `osc` thật=3) |
| `v5` (`d6` only) | Chặn cứng `ctrl+s` HTTP + phát nhắc kiểm chứng sau HTTP `scroll` | **`ctrl+t = 0`, `ctrl+s = 0`**, `zoom = 1`, `audit_pass = True`; nhưng vẫn vấp nút Download trên viewer (`(917..920, 160)`) xen kẽ `Escape`/`Return` dẫn tới `token_budget` (62st/469s/710K, `osc` thật=8) |

- **Tổng chi token toàn bộ các lượt final-trial (`r1`–`v5`):** **`6.883.379` token** (chưa kể phần token trước retry của Harbor ở `r2`/`r3` `d5` tối thiểu `~0.56–1.0M` → tổng thực tế `~7.5–8.0M`, vẫn nằm gọn dưới ngân sách **`12M–25M`**).
- **Hướng fail/tồn đọng còn lại cần lưu ý cho Vòng 2:**
  - `d6.duyet-nghi-phep.s0102` vẫn còn dao động giữa các lần chạy khi `v-swift` vội bấm nút **Duyệt** trước khi đọc hết PDF quy chế hoặc cố bấm biểu tượng Download ở góc trên phải trình xem PDF (`(917..920, 160)`) xen kẽ `Escape`/`Return`. Đây là giới hạn nằm ngoài phạm vi chỉ sửa công cụ GUI (do `agent.py` hiện định tuyến lượt ngay sau `click`/`scroll`/`key` sang `v-swift` thay vì `v-pro`).

## 4. Kết quả kiểm thử & Đề xuất cho Lead (`agent.py`)

- **`tests/test_gui_vision.py` + `tests/test_skills.py`:** **`103 passed, 0 failed`** (`15.74s`).
- **Toàn bộ `tests/` (chạy trước khi thêm 2 test cuối cho `ctrl+t`/`ctrl+s`):** **`1,138 passed, 8 failed, 63 warnings`** — cả 8 lỗi đều là lỗi có sẵn trên `origin/main` `3a6af4d` (`test_eval_ops.py` ×6, `test_llm_client_round2.py` ×1, `test_protocols.py` ×1), thuộc phạm vi [Issue #42](https://github.com/CaoAnhNato/VNPT_2026_Track02/issues/42).
- **Audit đóng gói:** `scripts/pre_pack_audit.py --round2 --models v-flash,v-swift,v-pro` đạt **`ok / exit 0`** trên toàn bộ **16/16 lượt** `duy39_*`.
- **Gợi ý ngắn cho Lead (nếu muốn siết tiếp trước `b0004`):**
  1. Trong `agent.py`, cân nhắc **định tuyến `v-pro` (thay vì `v-swift`) cho lượt ngay sau khi mở trang chi tiết/PDF hoặc trước thao tác Duyệt/Từ chối không hoàn tác**, và tránh nhắc câu `"dùng python3"` khi model đang ở chế độ đọc PDF trong sidecar `gui.local` tách biệt.
  2. Chạy thêm `d1.duyet-phieu-chi-gui.s0104` / `d2.duyet-chi-quy.s0101` trong tổng duyệt `b0004` để kiểm tra chéo và đối chiếu điểm `reward` chính thức từ cổng BTC.

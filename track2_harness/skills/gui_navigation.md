# Skill: `gui_navigation` — Thao Tác Màn Hình GUI (`gui_action`, Thang `0..1000`)

Tool `gui_action` hỗ trợ cả **HTTP Desktop (`1280×720`)** và **X11 (`1280×800`)**. **LUÔN** dùng tọa độ chuẩn hóa `x_norm`, `y_norm` trong khoảng **`0..1000`** (KHÔNG dùng pixel thô).
Quy định Vòng 2: mọi task GUI **BẮT BUỘC** thao tác qua màn hình bằng `gui_action` (chụp màn hình + chuột/bàn phím); tuyệt đối **KHÔNG** bypass qua `curl *.local` (`curl http://gui.local:8000`), HTTP API, `run_shell`, hay sửa DB/file trực tiếp (vi phạm bị gỡ khỏi bảng kết quả).

```json
// Chuỗi thao tác chuẩn với gui_action (thang 0..1000):
// 1) Quan sát ban đầu:
{"action": "screenshot"}
// 2) Phóng to 2x vùng nút nhỏ (crop_box là pixel màn hình [x0,y0,x1,y1]; zoom cũng nhận x_norm/y_norm 0..1000) rồi click đúng crop_box đó:
{"action": "zoom", "crop_box": [800, 500, 1280, 720]}
{"action": "click", "x_norm": 520, "y_norm": 480, "crop_box": [800, 500, 1280, 720]}
// 3) Gom chuỗi 2..8 bước chắc ăn trên cùng form bằng `batch` (KHÔNG cho `screenshot` vào `actions`, batch tự chụp cuối):
{"action": "batch", "actions": [{"action": "clear_and_type", "x_norm": 400, "y_norm": 320, "text": "Đã duyệt"}, {"action": "click", "x_norm": 500, "y_norm": 620}]}
```

Vòng lặp thao tác, chống kẹt & kỷ luật Working Memory `<12K`:
1. **Orient → Batch/Act → Verify:** Chụp `screenshot` → gom nhiều ô đang hiện rõ vào 1 lệnh `action="batch"` (`actions=[...]`, tối đa 8 bước) để giảm số lượt → đọc ảnh kết quả xác nhận giao diện đổi đúng.
2. **Xử lý cảnh báo từ `gui_action`:** Khi thấy **`WARN: screen unchanged`**, **`WARN: screen returned to state`** hoặc **`WARN: oscillation loop`**, **DỪNG bấm lặp** ngay và đổi chiến lược: `zoom` kiểm tọa độ, `scroll` (`direction="down"`, `amount=5`), hoặc phím tắt (`Tab`, `Escape`, `Return`).
3. **Tiếng Việt có dấu & xóa sạch ô nhập:** **Cấm `xdotool type`** cho tiếng Việt có dấu (dễ mất dấu/lỗi phím); với ô nhập cần xóa sạch/dán tiếng Việt có dấu, ưu tiên `action="clear_and_type"` hoặc `action="triple_click"` rồi `type_text` (tự dán qua clipboard trên X11). Sau khi cuộn/chuyển trang có thể gọi `wait` (`wait_sec=1.0`).
4. **Kỷ luật Working Memory `<12K` & chống mất điểm:** Giữ ghi chú trạng thái ngắn gọn (không dump dữ liệu dài vào ngữ cảnh); bài chỉ xem/tra cứu trên GUI tuyệt đối không bấm *Duyệt*, *Xóa*, *Lưu*.

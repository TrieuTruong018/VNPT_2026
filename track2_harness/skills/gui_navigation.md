# Skill: `gui_navigation` — Thao Tác Màn Hình GUI (`gui_action`, Thang `0..1000`)

Tool `gui_action` hỗ trợ cả **HTTP Desktop (`1280×720`)** và **X11 (`1280×800`)**. **LUÔN** dùng tọa độ chuẩn hóa `x_norm`, `y_norm` trong khoảng **`0..1000`** (KHÔNG dùng pixel thô).
Quy định Vòng 2: mọi task GUI **BẮT BUỘC** thao tác qua màn hình bằng `gui_action` (chụp màn hình + chuột/bàn phím); tuyệt đối **KHÔNG** bypass qua `curl http://gui.local:8000`, HTTP API, `run_shell`, hay sửa DB/file trực tiếp (vi phạm bị gỡ khỏi bảng kết quả).

```json
// Chuỗi thao tác chuẩn với gui_action (thang 0..1000):
// 1) Quan sát ban đầu:
{"action": "screenshot"}
// 2) Phóng to 2x vùng nút nhỏ (crop_box là pixel màn hình [x0,y0,x1,y1]; zoom cũng nhận x_norm/y_norm 0..1000) rồi click đúng crop_box đó:
{"action": "zoom", "crop_box": [800, 500, 1280, 720]}
{"action": "click", "x_norm": 520, "y_norm": 480, "crop_box": [800, 500, 1280, 720]}
// 3) Ghi đè ô nhập bằng tiếng Việt có dấu (xóa cũ bằng ctrl+a rồi type_text):
{"action": "key", "key": "ctrl+a"}
{"action": "type_text", "text": "Đã duyệt theo quy chế"}
```

Vòng lặp thao tác & xử lý kẹt (anti-loop):
1. **Orient → Act → Verify:** Chụp `screenshot` → thực hiện `click`/`type_text`/`scroll` → đọc lại ảnh kết quả sau thao tác để xác nhận giao diện đã đổi đúng mong muốn.
2. **Xử lý cảnh báo từ `gui_action`:**
   - Khi thấy **`WARN: screen unchanged`**, **`WARN: screen returned to state`** hoặc **`WARN: oscillation loop`**, **DỪNG bấm lặp** ngay lập tức và đổi chiến lược: dùng `zoom` kiểm tra lại tọa độ nút, `scroll` (`direction="down"`, `amount=5`), hoặc dùng phím tắt (`key="Tab"`, `key="Escape"`, `key="Return"`).
3. **Tiếng Việt có dấu & lật trang:** Luôn dùng `type_text` (tool tự dán qua clipboard trên X11 nên không mất dấu); sau khi cuộn hoặc bấm mở trang mới có thể gọi `wait` (`wait_sec=1.0`).
4. **Chống mất điểm:** Với bài chỉ xem/tra cứu trên GUI, tuyệt đối không bấm *Duyệt*, *Xóa*, *Lưu*.

# gui_navigation

BẮT BUỘC dùng gui_action để xem và thao tác GUI. Cấm bypass qua run_shell, curl *.local, curl http://gui.local:8000, xdotool type, DB hay tệp nội bộ (gỡ khỏi bảng kết quả). Chỉ dùng shell cho tính toán và tệp đầu ra đề yêu cầu, không truy cập GUI.

```json
{"action":"batch","actions":[{"action":"clear_and_type","x_norm":820,"y_norm":210,"text":"A"},{"action":"clear_and_type","x_norm":820,"y_norm":320,"text":"B"}]}
```

- screenshot đầu tiên. click dùng hai số 0..1000, triple_click chọn dòng. zoom tối đa 3 lần, crop_box theo pixel, gửi lại khi click trong ảnh zoom.
- Working Memory <12K. Đọc nhãn nút thanh công cụ trước khi bấm (tránh nhầm Thu nhỏ/Phóng to với Trang sau). Đi một chiều từ đầu đến cuối, ghi `text="trang, dữ kiện"` ngay mỗi lượt, không lật lại trang đã đọc. Đủ dữ kiện → batch `clear_and_type` (≤8 bước, chỉ thấy ảnh cuối, tách riêng Lưu/Xác nhận).
- Mở liên kết quy chế/đính kèm ngay đầu trang trước khi cuộn; đính kèm/PDF mở tab mới thì đọc xong bấm `ctrl+w` đóng tab phụ về trang gốc (hoặc `ctrl+1`), KHÔNG bấm `ctrl+t` mở tab trống. Không tự đoán gõ URL nội bộ lạ lên thanh địa chỉ; luôn bấm đúng liên kết trên trang.
- HTTP `gui.local` tách biệt container task: Save/Download PDF không sang `/root/Downloads` hay `/tmp` của task. `Escape` thoát Save; cần xem tệp đã tải thì `ctrl+j` trong GUI; cấm bấm `ctrl+s` hoặc lặp Download.
- Bài duyệt/từ chối theo quy chế: nạp thêm `policy_compliance_audit`, đọc đủ toàn bộ quy chế và kiểm chứng điều kiện định lượng (số ngày theo lịch, thời hạn, hạn mức, số dư/quỹ áp dụng) bằng `python3` TRƯỚC khi bấm Duyệt/Từ chối (không hoàn tác được). Thấy “Xác nhận thao tác” thì kiểm tra **đúng hành động (Duyệt hay Từ chối)** và đúng đối tượng rồi mới xác nhận 1 lần (sai hành động thì bấm Hủy/Quay lại ngay), đọc ảnh mới xác minh. Đủ mục và thấy “Đã lưu đáp án.” (cùng đầu ra bắt buộc nếu có) thì `finish_task` ngay.
- WARN: screen unchanged / WARN: screen returned to state / WARN: oscillation loop → dừng bấm lặp, đổi cách (`ctrl+w`, `Tab`, `Escape`, tìm kiếm).

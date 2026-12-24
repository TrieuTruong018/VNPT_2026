# Báo cáo Thực nghiệm: 4-Axis Model Capability Probe & `terminus-2` Baseline

Tổng chi phí toàn bộ Probe: **`83,225` token** (`0.055%` hạn mức 150M token).

---

## 1. Axis 1 — Tool Calling & Parallel Calls

| Model | `tool_choice` | Emit Rate | Valid JSON | Parallel OK (S2) | Expected Hit | Avg Latency |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| `v-flash` | `auto` | 4/4 | 4/4 | **YES (2)** | 4/4 | 5.38s |
| `v-flash` | `required` | 4/4 | 4/4 | **YES (2)** | 4/4 | 5.06s |
| `v-swift` | `auto` | 4/4 | 4/4 | **YES (2)** | 4/4 | 7.51s |
| `v-pro` | `auto` | 4/4 | 4/4 | NO (1) | 3/4 | 5.80s |

**Kết luận:** `v-swift` và `v-flash` gọi song song nhiều tool rất tốt; `v-pro` ưu tiên gọi từng tool một.

---

## 2. Axis 2 — Reasoning Effort & Policy Accuracy (`d6.huy-doi-don.s0002`)

| Model | Chế độ | Điểm | Latency | Prompt Tok | Comp Tok | Reasoning Tok |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| `v-flash` | `enable_thinking=False` | **3/3** | 6.84s | 2,252 | 97 | 0 |
| `v-flash` | `enable_thinking=True` | **3/3** | 18.65s | 2,250 | 3,525 | 3,427 |
| `v-swift` | `enable_thinking=False` | **3/3** | **4.92s** | 2,252 | 97 | 0 |
| `v-swift` | `enable_thinking=True` | **3/3** | 20.75s | 2,250 | 5,384 | 5,317 |
| `v-pro` | `effort=none` *(tuần tự)* | **3/3** | 5.07s | 2,252 | 97 | 0 |
| `v-pro` | `effort=low` *(tuần tự)* | **3/3** | 6.56s | 2,276 | 1,330 | 1,275 |
| `v-pro` | `effort=medium` *(tuần tự)* | **3/3** | **7.02s** | 2,250 | 1,114 | **1,047** |
| `v-pro` | `effort=xhigh` *(tuần tự)* | **3/3** | 31.39s | 2,288 | 1,833 | 1,766 |

> **Cảnh báo Rate Limit:** Chạy burst đồng thời (`Semaphore(3)`) gây **HTTP 429** trên cả 4 lần gọi `v-pro`. Chạy tuần tự cách 5s qua 4/4. → Mọi lời gọi `v-pro` bắt buộc đi qua **`VProPacer`**.

---

## 3. Axis 3 — Vision OCR, Chữ viết tay & Con dấu đỏ

- **Hóa đơn in `HD_5953.png`:** Cả 3 model đúng **3/3 tuyệt đối** ngay ảnh gốc (`1,096` tok, `6.2–7.4s`). Zoom 2× tốn gấp 2.45× token (`2,690` tok) nhưng không cần thiết với ảnh in rõ.
- **Phiếu thu viết tay `IMG_20260120_3774.png`:** Cả 3 model đồng thuận 100% ở ảnh gốc (`0481`, `18/01/2026`, `Trần Thanh Bình`, `1,970,000`, `952` tok).
- **Dấu đỏ & chữ ký (`IMG_0001`, `IMG_0002`):** Cả 3 model phát hiện đúng `has_red_stamp=False`, `has_signature=True`, số tiền (`13,000,000` / `16,500,000`), và phân biệt đúng **vai trò nào đã ký / còn thiếu**. Zoom 2× phần dưới giúp đọc rõ họ tên in nhỏ dưới chữ ký.

---

## 4. Axis 4 — GUI Coordinate Grounding (`1280×800` Mockup)

**Phát hiện đột phá:** Cả 3 model mặc định trả tọa độ chuẩn hóa **`0..1000`** ngay cả khi yêu cầu pixel `1280×800`.

| Model | Raw (coi là pixel) | **Raw (`0..1000 → px`)** | **Zoom 2× (`0..1000 → crop`)** | Grid Overlay (`xy`) |
| :--- | :---: | :---: | :---: | :---: |
| **`v-pro`** | 0/6 (`224.8 px`) | **`6/6` (`2.8 px`!)** | **`1/1` (`2.6 px`!)** | 5/6 (`39.7 px`) |
| **`v-swift`** | 0/6 (`219.8 px`) | **`5/6` (`26.9 px`)** | **`1/1` (`16.9 px`)** | 2/6 (`112.5 px`) |
| **`v-flash`** | 0/6 (`204.7 px`) | `1/6` (`48.1 px`) | `0/1` (`42.3 px`) | 2/6 (`163.6 px`) |

→ Tool `gui_action` **khai báo trực tiếp hệ `0..1000`**, không kẻ lưới mặc định, và **ưu tiên `v-pro`** cho bước click GUI (cấm dùng `v-flash`).

---

## 5. Axis 5 — Baseline `terminus-2` (`v-swift`, `-n 2`)

*(Bằng chứng thô: `probes/results/terminus2_baseline.json`)*

| Task ví dụ | Reward | Thời gian | Số bước | Tổng Token | Quan sát quan trọng |
| :--- | :---: | :---: | :---: | :---: | :--- |
| `d2.tra-nhieu-ma.s0004` | **1.00** | 55.3s | 10 | 38,824 | Mất 2 lượt phát hiện thiếu `openpyxl` rồi cài và pass 100%. |
| `d3.chuyen-du-lieu-cu.s0004` | **1.00** | 129.0s | 12 | 181,652 | Mất lượt tìm `hexdump`/`fitz`, sau đó viết Python chuẩn 100%. |
| `d1.tra-cuu-doanh-so.s0001` | *ngắt* | 319.1s | 19 | **496,762** | **Prompt phình `1.2K → 46K`** vì dump HTML thô không mask/compact; Docker Desktop dừng giữa chừng. |
| `d4.tong-tien-hoa-don.s0008` | *ngắt* | 50.9s | 4 | 5,169 | Thiếu tool xem ảnh nên model đi cài `PIL` + `tesseract`; Docker Desktop dừng giữa chừng. |
| `d5` & `d6` | *chưa chạy* | - | 0 | 0 | Docker Desktop đã tắt trước khi khởi động task. |

**4 bài học chuyển thẳng thành thiết kế `track2_harness/`:**
1. `v-swift` (thinking OFF) đủ mạnh làm workhorse mặc định (`1.00` cả `d2` & `d3`).
2. **Observation Masking** là bắt buộc để không cháy 496K token/task.
3. **Turn 0 Bootstrap** phải báo rõ CLI/Python lib sẵn có; Skill ưu tiên stdlib.
4. **`inspect_image`** loại bỏ hoàn toàn vòng lặp cài `tesseract` ở `d4`.

# 5-Axis Model Capability Probe Report (Axes 1–4)

- **Base URL:** `https://api.genai.vnpt.vn/llm/v1`
- **Models tested:** `vnptai-hackathon-2026/v-swift, vnptai-hackathon-2026/v-flash, vnptai-hackathon-2026/v-pro`
- **Total tokens spent:** `69,785` (budget cap `1,400,000`)

## Axis 1 — Tool Calling & Parallel Calls

| Tier | `tool_choice` | Emit Rate | Valid JSON | Parallel OK (S2) | Expected Hit | Avg Latency (s) | Tokens |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `v-flash` | `auto` | 4/4 | 4/4 | YES (2) | 4/4 | 5.38 | 3,689 |
| `v-flash` | `required` | 4/4 | 4/4 | YES (2) | 4/4 | 5.06 | 3,691 |
| `v-swift` | `auto` | 4/4 | 4/4 | YES (2) | 4/4 | 7.51 | 3,647 |
| `v-pro` | `auto` | 4/4 | 4/4 | NO (1) | 3/4 | 5.80 | 3,633 |

## Axis 2 — Reasoning Effort, Policy Accuracy & Latency (`d6.huy-doi-don.s0002`)

| Tier | Mode | Score | Finish | Latency (s) | Prompt | Completion | Reasoning | Total Tokens |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `v-flash` | `think_off` | **3/3** | `stop` | 6.84 | 2,252 | 97 | 0 | 2,349 |
| `v-flash` | `think_on` | **3/3** | `stop` | 18.65 | 2,250 | 3,525 | 3,427 | 5,775 |
| `v-swift` | `think_off` | **3/3** | `stop` | 4.92 | 2,252 | 97 | 0 | 2,349 |
| `v-swift` | `think_on` | **3/3** | `stop` | 20.75 | 2,250 | 5,384 | 5,317 | 7,634 |
| `v-pro` | `effort_none` | **3/3** *(retry seq)* | `stop` | 5.07 | 2,252 | 97 | 0 | 2,349 |
| `v-pro` | `effort_low` | **3/3** *(retry seq)* | `stop` | 6.56 | 2,276 | 1,330 | 1,275 | 3,606 |
| `v-pro` | `effort_medium` | **3/3** *(retry seq)* | `stop` | 7.02 | 2,250 | 1,114 | 1,047 | 3,364 |
| `v-pro` | `effort_xhigh` | **3/3** *(retry seq)* | `stop` | 31.39 | 2,288 | 1,833 | 1,766 | 4,121 |

> **Note:** Initial concurrent burst (`Semaphore(3)`) triggered `HTTP 429 - Rate limit exceeded` on all 4 `v-pro` Axis 2 calls right after Axis 1. Sequential retry with 5s spacing (`probes/results/axis2_vpro_retry.json`) passed 4/4 (`3/3` score each). Total tokens including retry: **`83,225`**.

## Axis 3 — Vietnamese Vision OCR, Handwriting & Red Stamp/Signature

### 3a. Printed Invoice (`HD_5953.png` — Gold: `tong_tien=21433500`, `ngay=25/10/2026`, `tong_so_luong=20`)

| Tier | View | `tong_tien` | `ngay` | `tong_so_luong` | Latency (s) | Tokens |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| `v-flash` | `full` | OK (`21433500`) | OK (`25/10/2026`) | OK (`20`) | 6.21 | 1,096 |
| `v-swift` | `full` | OK (`21433500`) | OK (`25/10/2026`) | OK (`20`) | 6.28 | 1,096 |
| `v-pro` | `full` | OK (`21433500`) | OK (`25/10/2026`) | OK (`20`) | 7.37 | 1,096 |
| `v-flash` | `zoom2x` | OK (`21433500`) | `25/10/2026` | OK (`20`) | 6.07 | 2,690 |
| `v-swift` | `zoom2x` | OK (`21433500`) | `25/10/2026` | OK (`20`) | 6.53 | 2,690 |
| `v-pro` | `zoom2x` | OK (`21433500`) | `25/10/2026` | OK (`20`) | 7.27 | 2,690 |

### 3b. Handwritten Receipt (`IMG_20260120_3774.png` — cross-model comparison)

| Tier | View | `so_phieu` | `ngay` | `nguoi_nop` | `so_tien_so` | `so_tien_chu` | Tokens |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :---: |
| `v-flash` | `full` | `0481` | `18/01/2026` | Trần Thanh Bình | `1970000` | Một triệu chín trăm bảy mươi nghìn đồng | 952 |
| `v-swift` | `full` | `0481` | `18/01/2026` | Trần Thanh Bình | `1970000` | Một triệu chín trăm bảy mươi nghìn đồng | 952 |
| `v-pro` | `full` | `0481` | `18/01/2026` | Trần Thanh Bình | `1970000` | Một triệu chín trăm bảy mươi nghìn đồng | 952 |
| `v-flash` | `zoom2x` | `0481` | `18/01/2026` | Trần Thanh Bình | `1970000` | Một triệu chín trăm bảy mươi nghìn đồng | 1,804 |
| `v-swift` | `zoom2x` | `0481` | `18/01/2026` | Trần Thanh Bình | `1970000` | Một triệu chín trăm bảy mươi nghìn đồng | 1,804 |
| `v-pro` | `zoom2x` | `0451` | `18/01/2026` | Trần Thanh Bình | `1970000` | Một triệu chín trăm bảy mươi nghìn đồng | 1,804 |

### 3c. Red Stamp & Signature (`d1.duyet-phieu-chi-gui` — `IMG_0001` & `IMG_0002`)

| Image | Tier | View | Stamp | Signature | Amount | Notes | Tokens |
| :--- | :--- | :--- | :---: | :---: | :---: | :--- | :---: |
| `stamp_IMG_0001` | `v-flash` | `full` | `False` | `True` | `13000000` | Chữ ký người đề nghị có sẵn, nhưng chưa có chữ ký của Trưởng bộ phận và Giám đốc | 473 |
| `stamp_IMG_0001` | `v-swift` | `full` | `False` | `True` | `13000000` | Chứng từ có chữ ký của người đề nghị, không có dấu đỏ. Số tiền được ghi rõ ràng. | 469 |
| `stamp_IMG_0001` | `v-pro` | `full` | `False` | `True` | `13000000` | Thiếu dấu đỏ của công ty, thiếu chữ ký của Trưởng bộ phận và Giám đốc | 465 |
| `stamp_IMG_0001` | `v-flash` | `zoom_bottom2x` | `False` | `True` | `None` | Có chữ ký của người đề nghị (Trần Thị Lan Anh), không có con dấu đỏ. | 734 |
| `stamp_IMG_0001` | `v-swift` | `zoom_bottom2x` | `False` | `True` | `None` | Chữ ký của người đề nghị Trần Thị Lan Anh đã được ký, không có con dấu đỏ. | 735 |
| `stamp_IMG_0001` | `v-pro` | `zoom_bottom2x` | `False` | `True` | `None` | Có chữ ký tay và tên in (Trần Thị Lan Anh) dưới mục 'Người đề nghị'. Không có co | 741 |
| `stamp_IMG_0002` | `v-flash` | `full` | `False` | `True` | `16500000` | Chứng từ không có dấu đỏ, nhưng có chữ ký của Người đề nghị và Trưởng bộ phận. N | 481 |
| `stamp_IMG_0002` | `v-swift` | `full` | `False` | `True` | `16500000` | Chứng từ có chữ ký của người đề nghị và trưởng bộ phận, nhưng không có dấu đỏ. N | 495 |
| `stamp_IMG_0002` | `v-pro` | `full` | `False` | `True` | `16500000` | Chứng từ thiếu dấu đỏ của công ty. Có chữ ký của Người đề nghị và Trưởng bộ phận | 476 |
| `stamp_IMG_0002` | `v-flash` | `zoom_bottom2x` | `False` | `True` | `None` | Có chữ ký của Người đề nghị (Vũ Quang Huy) và Trưởng bộ phận (Trần Hữu Nghĩa), k | 743 |
| `stamp_IMG_0002` | `v-swift` | `zoom_bottom2x` | `False` | `True` | `None` | Chứng từ có hai chữ ký (Vũ Quang Huy và Trần Hữu Nghĩa), không có con dấu đỏ, kh | 744 |
| `stamp_IMG_0002` | `v-pro` | `zoom_bottom2x` | `False` | `True` | `None` | Có chữ ký của Vũ Quang Huy và Trần Hữu Nghĩa. Không có con dấu đỏ. | 732 |

## Axis 4 — GUI Coordinate Grounding (1280×800 Mockup)

| Tier | Condition | Hit Rate | Mean L2 Error (px) | Latency (s) | Tokens |
| :--- | :--- | :---: | :---: | :---: | :---: |
| `v-flash` | `raw` | 0/6 | 204.7 | 3.75 | 1,419 |
| `v-flash` | `grid (cell)` | 1/6 | 84.7 | 3.25 | 1,509 |
| `v-flash` | `grid (xy)` | 2/6 | 163.6 | 3.25 | (same) |
| `v-flash` | `zoom_icon (+)` | 0/1 | 139.5 | 2.49 | 430 |
| `v-swift` | `raw` | 0/6 | 219.8 | 3.15 | 1,419 |
| `v-swift` | `grid (cell)` | 1/6 | 100.3 | 7.57 | 1,550 |
| `v-swift` | `grid (xy)` | 2/6 | 112.5 | 7.57 | (same) |
| `v-swift` | `zoom_icon (+)` | 0/1 | 143.1 | 3.93 | 430 |
| `v-pro` | `raw` | 0/6 | 224.8 | 3.23 | 1,419 |
| `v-pro` | `grid (cell)` | 1/6 | 52.6 | 5.62 | 1,498 |
| `v-pro` | `grid (xy)` | 5/6 | 39.7 | 5.62 | (same) |
| `v-pro` | `zoom_icon (+)` | 0/1 | 170.1 | 8.58 | 430 |

### 4b. Normalized `0..1000` Coordinate Analysis (KEY DISCOVERY!)

All 3 models natively output **`0..1000` normalized coordinates** even when explicitly prompted for `1280×800` pixels! Re-scoring the exact same `raw` and `zoom_icon` predictions as `0..1000` normalized coordinates:

| Tier | Condition (0..1000 → Screen px) | Hit Rate | Mean L2 Error (px) |
| :--- | :--- | :---: | :---: |
| `v-flash` | `raw` → `1280×800` | 1/6 | 48.1 |
| `v-flash` | `zoom_icon` → crop | 0/1 | 42.3 |
| `v-swift` | `raw` → `1280×800` | **5/6** | 26.9 |
| `v-swift` | `zoom_icon` → crop | **1/1** | 16.9 |
| `v-pro` | `raw` → `1280×800` | **6/6** | **2.8** |
| `v-pro` | `zoom_icon` → crop | **1/1** | **2.6** |

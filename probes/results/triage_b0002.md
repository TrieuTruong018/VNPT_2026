# Offline Forensic Triage Report — `b0002`

## 1. Tổng quan Job

- **Tổng số trial:** `100` (`finished=True`: `59`, chưa hoàn thành: `41`)
- **APITimeoutError >= 530s:** `17`
- **Tổng token:** `41,268,622` (**27.51%** quỹ 150M; prompt `39,697,883`, completion `1,570,739`, TB `12,382` prompt tok/step)
- **Thời gian & Bước:** Avg `378.8s` / P95 `545.1s` | Avg `32.1` steps (`11.8s/step`)
- **Model tiers:** `v-swift`: `2373` (73.8%), `v-pro`: `833` (25.9%), `v-flash`: `11` (0.3%)
- **Compaction:** `16` lần trên `15/100` trial (`v-flash` summarizer: `11`, prompt drop >=30%: `16`)
- **Cảnh báo:** Nhóm A (timeout/loop/ma sát): **`84`** trial | Nhóm B (rủi ro trên `finished=True`): **`21`** trial

## 2. Breakdown theo `gui_mode` (`none` / `http` / `x11`)

| `gui_mode` | N | Finished | Incomplete | APITimeout>=530s | Avg / P95 (s) | Avg Steps | Nhóm A | Nhóm B |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `none` | 77 | 54 | 23 | 9 | 334.9 / 545.1 | 29.3 | 61 | 17 |
| `http` | 11 | 1 | 10 | 4 | 541.8 / 545.2 | 41.4 | 11 | 1 |
| `x11` | 12 | 4 | 8 | 4 | 511.4 / 549.6 | 41.3 | 12 | 3 |

## 3. Breakdown theo miền (`d1`..`d6`)

| Domain | N | Finished | Incomplete | APITimeout>=530s | Avg / P95 (s) | Avg Steps | Total Tok | Nhóm A | Nhóm B |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `d1` | 17 | 10 | 7 | 4 | 433.7 / 545.1 | 35.3 | 7,634,571 | 14 | 4 |
| `d2` | 17 | 11 | 6 | 2 | 389.1 / 545.0 | 31.8 | 8,393,103 | 13 | 3 |
| `d3` | 17 | 13 | 4 | 2 | 288.7 / 545.1 | 24.9 | 6,816,982 | 11 | 3 |
| `d4` | 16 | 10 | 6 | 2 | 368.4 / 547.6 | 26.9 | 3,741,208 | 15 | 3 |
| `d5` | 16 | 6 | 10 | 5 | 442.3 / 545.3 | 37.1 | 7,328,135 | 15 | 3 |
| `d6` | 17 | 9 | 8 | 2 | 353.9 / 545.0 | 36.4 | 7,354,623 | 16 | 5 |

## 4. Thống kê `stop_reason` & `exception_type`

- **`stop_reason`:** `finished`: 59, `APITimeoutError`: 17, `token_budget`: 11, `time_budget`: 8, `max_steps`: 4, `AgentTimeoutError`: 1
- **`exception_type`:** `APITimeoutError`: 17, `AgentTimeoutError`: 1

## 5. Nhóm A — Timeout, Spike >= 45s, Loop & Ma sát

| Cờ Nhóm A | Mô tả | Số trial | Danh sách task (tối đa 8) |
| :--- | :--- | :---: | :--- |
| `api_timeout_ge_530s` | APITimeoutError >= 530s | **17** | `d1.cap-nhat-gia-hang-loat.s0101`, `d1.dieu-chinh-ton-kho.s0101`, `d1.duyet-phieu-chi-gui.s0116`, `d1.nhap-kho-theo-giao-hang.s0112`, `d2.duyet-chi-quy.s0100`, `d2.duyet-chi-quy.s0101`, `d3.khoi-phuc-sao-luu.s0100`, `d3.ra-soat-du-lieu-ca-nhan.s0105` (+9) |
| `agent_timeout` | AgentTimeout / time_budget | **9** | `d1.duyet-phieu-chi-gui.s0104`, `d4.tong-theo-cua-hang.s0104`, `d4.xem-bao-cao.s0100`, `d4.xem-hop-dong.s0100`, `d5.cap-nhat-thong-tin-khach.s0102`, `d5.cap-nhat-thong-tin-khach.s0100`, `d5.chon-nha-cung-cap.s0101`, `d6.duyet-nghi-phep.s0102` (+1) |
| `step_spike_ge_45s` | Step gap spike >= 45s | **81** | `d1.cap-nhat-gia-hang-loat.s0101`, `d1.cap-nhat-gia-hang-loat.s0103`, `d1.dieu-chinh-ton-kho.s0100`, `d1.dieu-chinh-ton-kho.s0101`, `d1.dieu-chinh-ton-kho.s0103`, `d1.dieu-chinh-ton-kho.s0105`, `d1.dieu-chinh-ton-kho.s0106`, `d1.duyet-phieu-chi-gui.s0104` (+73) |
| `repeated_tool_loop` | Lặp turn / tool signature | **9** | `d1.dieu-chinh-ton-kho.s0101`, `d1.duyet-phieu-chi-gui.s0105`, `d2.duyet-thanh-toan-ncc.s0100`, `d3.sua-cau-hinh.s0101`, `d4.xem-bao-cao.s0100`, `d4.xem-bao-cao.s0101`, `d4.xem-tim-hoa-don.s0100`, `d4.xem-tim-hoa-don.s0103` (+1) |
| `duplicate_output` | DUPLICATE OUTPUT | **16** | `d1.cap-nhat-gia-hang-loat.s0101`, `d1.dieu-chinh-ton-kho.s0100`, `d1.dieu-chinh-ton-kho.s0101`, `d1.dieu-chinh-ton-kho.s0103`, `d1.dieu-chinh-ton-kho.s0106`, `d1.nhap-kho-theo-giao-hang.s0106`, `d2.bang-cong-luong.s0100`, `d2.duyet-thanh-toan-ncc.s0100` (+8) |
| `curl_52` | curl: (52) empty reply | **12** | `d1.duyet-phieu-chi-gui.s0104`, `d1.duyet-phieu-chi-gui.s0105`, `d1.duyet-phieu-chi-gui.s0116`, `d5.cap-nhat-thong-tin-khach.s0102`, `d5.cap-nhat-thong-tin-khach.s0100`, `d5.chon-nha-cung-cap.s0101`, `d5.chon-nha-cung-cap.s0103`, `d5.don-hang-b2b.s0104` (+4) |
| `http_404` | HTTP 404 Not Found (endpoint chết / sai URL) | **14** | `d1.cap-nhat-gia-hang-loat.s0101`, `d1.dieu-chinh-ton-kho.s0100`, `d1.dieu-chinh-ton-kho.s0101`, `d1.dieu-chinh-ton-kho.s0103`, `d1.dieu-chinh-ton-kho.s0105`, `d1.nhap-kho-theo-giao-hang.s0105`, `d5.chon-nha-cung-cap.s0103`, `d5.doi-chieu-ba-ben.s0101` (+6) |
| `http_400_dy` | HTTP 400 scroll dy | **2** | `d1.duyet-phieu-chi-gui.s0104`, `d6.duyet-nghi-phep.s0102` |
| `screen_unchanged` | WARN: screen unchanged | **23** | `d1.duyet-phieu-chi-gui.s0104`, `d1.duyet-phieu-chi-gui.s0105`, `d1.duyet-phieu-chi-gui.s0116`, `d2.duyet-chi-quy.s0100`, `d2.duyet-chi-quy.s0101`, `d2.duyet-don-nghi-phep.s0100`, `d2.duyet-don-nghi-phep.s0106`, `d4.doi-chieu-nhap-kho.s0100` (+15) |
| `oscillation_loop` | WARN: oscillation loop | **21** | `d1.duyet-phieu-chi-gui.s0104`, `d1.duyet-phieu-chi-gui.s0105`, `d1.duyet-phieu-chi-gui.s0116`, `d2.duyet-chi-quy.s0100`, `d2.duyet-chi-quy.s0101`, `d2.duyet-don-nghi-phep.s0100`, `d2.duyet-don-nghi-phep.s0106`, `d4.doi-chieu-nhap-kho.s0100` (+13) |

## 6. Nhóm B — Cờ rủi ro trên task `finished=True` (ưu tiên soi trước khi nộp portal)

| Cờ Nhóm B | Mô tả | Số trial | Danh sách task (tối đa 8) |
| :--- | :--- | :---: | :--- |
| `audit_false` | finished=True nhưng pre_finish_audit_used=False | **13** | `d1.dieu-chinh-ton-kho.s0105`, `d1.duyet-phieu-chi-gui.s0105`, `d2.duyet-thanh-toan-ncc.s0100`, `d2.duyet-thanh-toan-ncc.s0102`, `d3.khoi-phuc-sao-luu.s0105`, `d3.phan-tich-nhat-ky.s0100`, `d3.sua-cau-hinh.s0101`, `d4.xem-bao-cao.s0101` (+5) |
| `double_finish_task` | Gọi >= 2 finish_task trong cùng 1 turn | **1** | `d2.tach-thanh-dong.s0100` |
| `zero_post_mutation` | 0 POST thực thi (nghi sót HTTP mutation) | **4** | `d5.ho-so-du-thau.s0100`, `d6.ap-dung-ma-giam-gia.s0104`, `d6.hoan-tien.s0100`, `d6.hoan-tien.s0115` |
| `suspected_duplicate_post` | Nghi trùng HTTP POST/mutation cùng đích | **4** | `d1.cap-nhat-gia-hang-loat.s0103`, `d1.nhap-kho-theo-giao-hang.s0106`, `d5.don-hang-b2b.s0104`, `d6.hoan-tien.s0101` |
| `output_files_zero` | OUTPUT_FILES=0 khi chốt finish_task | **3** | `d4.xem-bao-cao.s0101`, `d4.xem-hop-dong.s0101`, `d4.xem-tim-hoa-don.s0103` |

## 7. Danh sách Trial cần kiểm tra (84/100)

| Task | Mode | Fin | Stop/Exc | Dur (s) | Steps | MaxGap | Tiers (F/S/P) | Comp | Group A | Group B |
| :--- | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :--- | :--- |
| `d4.xem-bao-cao.s0101` | `x11` | Y | `finished` | 539.4 | 31 | 145.3s | 0/2/29 | 0 | `step_spike_ge_45s`, `repeated_tool_loop`, `screen_unchanged`, `oscillation_loop` | `audit_false`, `output_files_zero` |
| `d4.xem-tim-hoa-don.s0103` | `x11` | Y | `finished` | 524.1 | 42 | 117.5s | 0/24/18 | 0 | `step_spike_ge_45s`, `repeated_tool_loop`, `screen_unchanged`, `oscillation_loop` | `audit_false`, `output_files_zero` |
| `d6.ap-dung-ma-giam-gia.s0104` | `none` | Y | `finished` | 339.0 | 40 | 50.6s | 1/39/1 | 1 | `step_spike_ge_45s`, `duplicate_output` | `audit_false`, `zero_post_mutation` |
| `d5.ho-so-du-thau.s0100` | `none` | Y | `finished` | 472.5 | 45 | 117.7s | 0/42/3 | 0 | `step_spike_ge_45s` | `audit_false`, `zero_post_mutation` |
| `d1.duyet-phieu-chi-gui.s0105` | `http` | Y | `finished` | 524.8 | 30 | 85.4s | 0/11/19 | 0 | `step_spike_ge_45s`, `repeated_tool_loop`, `curl_52`, `screen_unchanged`, `oscillation_loop` | `audit_false` |
| `d4.xem-hop-dong.s0101` | `x11` | Y | `finished` | 494.7 | 33 | 85.3s | 0/7/26 | 0 | `step_spike_ge_45s`, `screen_unchanged`, `oscillation_loop` | `output_files_zero` |
| `d3.sua-cau-hinh.s0101` | `none` | Y | `finished` | 386.6 | 43 | 57.7s | 0/42/1 | 0 | `step_spike_ge_45s`, `repeated_tool_loop`, `duplicate_output` | `audit_false` |
| `d1.dieu-chinh-ton-kho.s0105` | `none` | Y | `finished` | 455.5 | 46 | 81.4s | 0/43/3 | 0 | `step_spike_ge_45s`, `http_404` | `audit_false` |
| `d5.don-hang-b2b.s0100` | `none` | Y | `finished` | 414.4 | 41 | 62.4s | 0/38/3 | 0 | `step_spike_ge_45s`, `http_404` | `audit_false` |
| `d1.nhap-kho-theo-giao-hang.s0106` | `none` | Y | `finished` | 397.3 | 33 | 111.0s | 0/27/6 | 0 | `step_spike_ge_45s`, `duplicate_output` | `suspected_duplicate_post` |
| `d6.ap-dung-ma-giam-gia.s0103` | `none` | Y | `finished` | 324.4 | 39 | 51.0s | 0/36/3 | 0 | `step_spike_ge_45s`, `duplicate_output` | `audit_false` |
| `d2.duyet-thanh-toan-ncc.s0100` | `none` | Y | `finished` | 306.8 | 47 | 26.2s | 0/42/5 | 0 | `repeated_tool_loop`, `duplicate_output` | `audit_false` |
| `d5.don-hang-b2b.s0104` | `none` | Y | `finished` | 292.6 | 24 | 108.4s | 0/18/6 | 0 | `step_spike_ge_45s`, `curl_52` | `suspected_duplicate_post` |
| `d3.khoi-phuc-sao-luu.s0105` | `none` | Y | `finished` | 449.7 | 36 | 62.0s | 0/34/2 | 0 | `step_spike_ge_45s` | `audit_false` |
| `d2.duyet-thanh-toan-ncc.s0102` | `none` | Y | `finished` | 431.0 | 39 | 36.3s | 1/38/1 | 1 | `duplicate_output` | `audit_false` |
| `d3.phan-tich-nhat-ky.s0100` | `none` | Y | `finished` | 356.3 | 31 | 62.6s | 0/30/1 | 1 | `step_spike_ge_45s` | `audit_false` |
| `d1.cap-nhat-gia-hang-loat.s0103` | `none` | Y | `finished` | 285.9 | 21 | 54.7s | 0/15/6 | 0 | `step_spike_ge_45s` | `suspected_duplicate_post` |
| `d6.hoan-tien.s0100` | `none` | Y | `finished` | 234.0 | 42 | 61.4s | 0/38/4 | 0 | `step_spike_ge_45s` | `zero_post_mutation` |
| `d2.tach-thanh-dong.s0100` | `none` | Y | `finished` | 203.0 | 13 | 59.4s | 0/12/1 | 0 | `step_spike_ge_45s` | `double_finish_task` |
| `d6.hoan-tien.s0101` | `none` | Y | `finished` | 189.2 | 20 | 68.7s | 0/14/6 | 0 | `step_spike_ge_45s` | `suspected_duplicate_post` |
| `d6.hoan-tien.s0115` | `none` | Y | `finished` | 110.8 | 20 | 18.2s | 0/14/6 | 0 | `http_404` | `zero_post_mutation` |
| `d6.han-muc-cong-no.s0100` | `http` | N | `time_budget` | 544.8 | 47 | 70.3s | 0/22/25 | 0 | `agent_timeout`, `step_spike_ge_45s`, `curl_52`, `http_404`, `screen_unchanged`, `oscillation_loop` | - |
| `d1.duyet-phieu-chi-gui.s0104` | `http` | N | `time_budget` | 542.2 | 40 | 60.0s | 0/7/33 | 0 | `agent_timeout`, `step_spike_ge_45s`, `curl_52`, `http_400_dy`, `screen_unchanged`, `oscillation_loop` | - |
| `d6.duyet-nghi-phep.s0102` | `http` | N | `time_budget` | 540.7 | 41 | 79.1s | 0/19/22 | 0 | `agent_timeout`, `step_spike_ge_45s`, `curl_52`, `http_400_dy`, `screen_unchanged`, `oscillation_loop` | - |
| `d4.xem-bao-cao.s0100` | `x11` | N | `AgentTimeoutError` | 555.1 | 42 | 68.1s | 0/13/29 | 0 | `agent_timeout`, `step_spike_ge_45s`, `repeated_tool_loop`, `screen_unchanged`, `oscillation_loop` | - |
| `d5.chon-nha-cung-cap.s0103` | `http` | N | `APITimeoutError` | 545.2 | 51 | 68.6s | 0/26/25 | 0 | `api_timeout_ge_530s`, `step_spike_ge_45s`, `curl_52`, `http_404`, `screen_unchanged` | - |
| `d1.duyet-phieu-chi-gui.s0116` | `http` | N | `APITimeoutError` | 545.1 | 43 | 65.9s | 0/21/22 | 0 | `api_timeout_ge_530s`, `step_spike_ge_45s`, `curl_52`, `screen_unchanged`, `oscillation_loop` | - |
| `d1.dieu-chinh-ton-kho.s0101` | `none` | N | `APITimeoutError` | 545.1 | 39 | 82.6s | 0/36/3 | 0 | `api_timeout_ge_530s`, `step_spike_ge_45s`, `repeated_tool_loop`, `duplicate_output`, `http_404` | - |
| `d4.xem-tim-hoa-don.s0100` | `x11` | N | `APITimeoutError` | 545.0 | 36 | 86.8s | 0/15/21 | 0 | `api_timeout_ge_530s`, `step_spike_ge_45s`, `repeated_tool_loop`, `screen_unchanged`, `oscillation_loop` | - |
| `d6.han-muc-cong-no.s0113` | `http` | N | `APITimeoutError` | 545.0 | 38 | 78.8s | 0/7/31 | 0 | `api_timeout_ge_530s`, `step_spike_ge_45s`, `curl_52`, `screen_unchanged`, `oscillation_loop` | - |
| `d6.duyet-nghi-phep.s0100` | `http` | N | `APITimeoutError` | 545.0 | 39 | 83.9s | 0/15/24 | 0 | `api_timeout_ge_530s`, `step_spike_ge_45s`, `curl_52`, `screen_unchanged`, `oscillation_loop` | - |
| `d5.chon-nha-cung-cap.s0101` | `http` | N | `time_budget` | 543.6 | 51 | 62.7s | 0/19/32 | 0 | `agent_timeout`, `step_spike_ge_45s`, `curl_52`, `screen_unchanged`, `oscillation_loop` | - |
| `d5.cap-nhat-thong-tin-khach.s0102` | `http` | N | `time_budget` | 541.6 | 39 | 80.5s | 0/10/29 | 0 | `agent_timeout`, `step_spike_ge_45s`, `curl_52`, `screen_unchanged`, `oscillation_loop` | - |
| `d5.cap-nhat-thong-tin-khach.s0100` | `http` | N | `time_budget` | 541.4 | 36 | 87.7s | 0/6/30 | 0 | `agent_timeout`, `step_spike_ge_45s`, `curl_52`, `screen_unchanged`, `oscillation_loop` | - |
| `d4.doi-chieu-nhap-kho.s0102` | `x11` | N | `APITimeoutError` | 545.1 | 41 | 67.7s | 0/14/27 | 0 | `api_timeout_ge_530s`, `step_spike_ge_45s`, `screen_unchanged`, `oscillation_loop` | - |
| `d2.duyet-chi-quy.s0101` | `x11` | N | `APITimeoutError` | 545.0 | 40 | 64.3s | 0/12/28 | 0 | `api_timeout_ge_530s`, `step_spike_ge_45s`, `screen_unchanged`, `oscillation_loop` | - |
| `d2.duyet-chi-quy.s0100` | `x11` | N | `APITimeoutError` | 545.0 | 39 | 67.5s | 0/23/16 | 0 | `api_timeout_ge_530s`, `step_spike_ge_45s`, `screen_unchanged`, `oscillation_loop` | - |
| `d1.cap-nhat-gia-hang-loat.s0101` | `none` | N | `APITimeoutError` | 544.6 | 47 | 71.7s | 0/41/6 | 0 | `api_timeout_ge_530s`, `step_spike_ge_45s`, `duplicate_output`, `http_404` | - |
| `d5.doi-chieu-ba-ben.s0101` | `none` | N | `APITimeoutError` | 545.1 | 34 | 135.6s | 0/33/1 | 0 | `api_timeout_ge_530s`, `step_spike_ge_45s`, `http_404` | - |
| `d4.xem-hop-dong.s0100` | `x11` | N | `time_budget` | 542.3 | 55 | 75.2s | 0/43/12 | 0 | `agent_timeout`, `step_spike_ge_45s`, `screen_unchanged` | - |
| `d4.doi-chieu-nhap-kho.s0100` | `x11` | N | `max_steps` | 515.4 | 56 | 73.6s | 0/43/13 | 0 | `step_spike_ge_45s`, `screen_unchanged`, `oscillation_loop` | - |
| `d1.dieu-chinh-ton-kho.s0103` | `none` | Y | `finished` | 498.4 | 38 | 74.2s | 0/31/7 | 0 | `step_spike_ge_45s`, `duplicate_output`, `http_404` | - |
| `d1.dieu-chinh-ton-kho.s0100` | `none` | N | `token_budget` | 479.6 | 51 | 65.6s | 0/47/4 | 0 | `step_spike_ge_45s`, `duplicate_output`, `http_404` | - |
| `d5.don-hang-b2b.s0101` | `none` | N | `token_budget` | 461.8 | 40 | 71.7s | 0/38/2 | 0 | `step_spike_ge_45s`, `repeated_tool_loop`, `http_404` | - |
| `d2.duyet-don-nghi-phep.s0106` | `x11` | N | `max_steps` | 427.8 | 56 | 68.7s | 0/53/3 | 0 | `step_spike_ge_45s`, `screen_unchanged`, `oscillation_loop` | - |
| `d2.duyet-don-nghi-phep.s0100` | `x11` | Y | `finished` | 357.6 | 25 | 67.8s | 0/5/20 | 0 | `step_spike_ge_45s`, `screen_unchanged`, `oscillation_loop` | - |
| `d5.doi-chieu-ba-ben.s0100` | `none` | N | `APITimeoutError` | 545.5 | 23 | 75.4s | 0/20/3 | 0 | `api_timeout_ge_530s`, `step_spike_ge_45s` | - |
| `d3.khoi-phuc-sao-luu.s0100` | `none` | N | `APITimeoutError` | 545.1 | 33 | 78.1s | 0/29/4 | 1 | `api_timeout_ge_530s`, `step_spike_ge_45s` | - |
| `d1.nhap-kho-theo-giao-hang.s0112` | `none` | N | `APITimeoutError` | 545.1 | 33 | 91.3s | 0/27/6 | 0 | `api_timeout_ge_530s`, `step_spike_ge_45s` | - |
| `d5.doi-chieu-ba-ben.s0102` | `none` | N | `APITimeoutError` | 545.1 | 35 | 66.8s | 0/33/2 | 1 | `api_timeout_ge_530s`, `step_spike_ge_45s` | - |
| `d5.tra-cuu-bao-hanh.s0101` | `none` | N | `APITimeoutError` | 545.0 | 45 | 120.3s | 0/42/3 | 0 | `api_timeout_ge_530s`, `step_spike_ge_45s` | - |
| `d3.ra-soat-du-lieu-ca-nhan.s0105` | `none` | N | `APITimeoutError` | 545.0 | 17 | 89.9s | 0/14/3 | 0 | `api_timeout_ge_530s`, `step_spike_ge_45s` | - |
| `d4.tong-theo-cua-hang.s0104` | `none` | N | `time_budget` | 543.7 | 23 | 72.3s | 0/19/4 | 0 | `agent_timeout`, `step_spike_ge_45s` | - |
| `d6.cong-tac-phi.s0102` | `none` | N | `max_steps` | 529.2 | 56 | 64.5s | 0/53/3 | 0 | `step_spike_ge_45s`, `duplicate_output` | - |
| `d1.nhap-kho-theo-giao-hang.s0105` | `none` | Y | `finished` | 512.1 | 40 | 73.7s | 0/32/8 | 0 | `step_spike_ge_45s`, `http_404` | - |
| `d1.dieu-chinh-ton-kho.s0106` | `none` | N | `token_budget` | 478.8 | 48 | 67.7s | 0/45/3 | 0 | `step_spike_ge_45s`, `duplicate_output` | - |
| `d2.bang-cong-luong.s0100` | `none` | N | `token_budget` | 418.6 | 36 | 70.7s | 1/33/3 | 1 | `step_spike_ge_45s`, `duplicate_output` | - |
| `d3.khoi-phuc-sao-luu.s0101` | `none` | Y | `finished` | 386.6 | 32 | 67.8s | 1/27/5 | 1 | `step_spike_ge_45s`, `duplicate_output` | - |
| `d6.ap-dung-ma-giam-gia.s0105` | `none` | N | `token_budget` | 368.6 | 45 | 55.6s | 0/42/3 | 0 | `step_spike_ge_45s`, `http_404` | - |
| `d6.cong-tac-phi.s0101` | `none` | N | `token_budget` | 346.8 | 42 | 68.1s | 0/41/1 | 0 | `step_spike_ge_45s`, `duplicate_output` | - |
| `d3.don-thu-muc-chung.s0102` | `none` | Y | `finished` | 305.4 | 25 | 58.4s | 0/21/4 | 1 | `step_spike_ge_45s`, `duplicate_output` | - |
| `d6.hoan-tien.s0105` | `none` | Y | `finished` | 212.6 | 25 | 51.9s | 0/20/5 | 0 | `step_spike_ge_45s`, `http_404` | - |
| `d2.bang-cong-luong.s0101` | `none` | Y | `finished` | 486.6 | 33 | 63.5s | 0/29/4 | 0 | `step_spike_ge_45s` | - |
| `d2.max-theo-nhom.s0101` | `none` | N | `token_budget` | 471.3 | 33 | 56.6s | 1/29/4 | 1 | `step_spike_ge_45s` | - |
| `d3.ra-soat-du-lieu-ca-nhan.s0100` | `none` | N | `token_budget` | 469.6 | 42 | 78.5s | 1/40/2 | 1 | `step_spike_ge_45s` | - |
| `d2.cong-theo-thang.s0100` | `none` | Y | `finished` | 443.4 | 33 | 55.6s | 0/29/4 | 0 | `step_spike_ge_45s` | - |
| `d2.cong-theo-thang.s0101` | `none` | Y | `finished` | 440.5 | 31 | 50.0s | 1/27/4 | 1 | `step_spike_ge_45s` | - |
| `d5.ho-so-du-thau.s0101` | `none` | N | `max_steps` | 429.8 | 56 | 61.1s | 0/55/1 | 0 | `step_spike_ge_45s` | - |
| `d6.cong-tac-phi.s0103` | `none` | N | `token_budget` | 426.4 | 41 | 58.8s | 1/37/4 | 1 | `step_spike_ge_45s` | - |
| `d2.dien-gia-tri.s0100` | `none` | Y | `finished` | 421.7 | 27 | 60.6s | 0/23/4 | 0 | `step_spike_ge_45s` | - |
| `d1.nhap-kho-theo-giao-hang.s0125` | `none` | Y | `finished` | 341.9 | 20 | 94.0s | 0/14/6 | 0 | `step_spike_ge_45s` | - |
| `d3.ra-soat-du-lieu-ca-nhan.s0106` | `none` | N | `token_budget` | 315.7 | 38 | 49.7s | 0/37/1 | 0 | `step_spike_ge_45s` | - |
| `d5.tra-cuu-bao-hanh.s0102` | `none` | Y | `finished` | 310.8 | 31 | 62.3s | 0/25/6 | 0 | `step_spike_ge_45s` | - |
| `d6.ap-dung-ma-giam-gia.s0107` | `none` | Y | `finished` | 291.3 | 26 | 70.6s | 0/20/6 | 0 | `step_spike_ge_45s` | - |
| `d4.tim-hoa-don.s0100` | `none` | Y | `finished` | 283.0 | 16 | 67.7s | 0/12/4 | 0 | `step_spike_ge_45s` | - |
| `d6.cong-tac-phi.s0100` | `none` | Y | `finished` | 279.1 | 34 | 101.5s | 0/29/5 | 1 | `step_spike_ge_45s` | - |
| `d5.tra-cuu-bao-hanh.s0103` | `none` | Y | `finished` | 235.9 | 25 | 52.2s | 0/19/6 | 0 | `step_spike_ge_45s` | - |
| `d3.phan-tich-nhat-ky.s0102` | `none` | Y | `finished` | 208.7 | 18 | 66.3s | 0/14/4 | 0 | `step_spike_ge_45s` | - |
| `d4.hoa-don-viet-tay.s0102` | `none` | Y | `finished` | 183.2 | 10 | 76.1s | 0/6/4 | 0 | `step_spike_ge_45s` | - |
| `d4.hoa-don-viet-tay.s0104` | `none` | Y | `finished` | 169.1 | 10 | 65.6s | 0/6/4 | 0 | `step_spike_ge_45s` | - |
| `d4.trich-cong-van.s0101` | `none` | Y | `finished` | 144.9 | 10 | 90.6s | 0/7/3 | 0 | `step_spike_ge_45s` | - |
| `d4.trich-cong-van.s0100` | `none` | Y | `finished` | 126.6 | 9 | 75.9s | 0/5/4 | 0 | `step_spike_ge_45s` | - |
| `d3.phan-tich-nhat-ky.s0110` | `none` | Y | `finished` | 125.6 | 12 | 68.6s | 0/9/3 | 0 | `step_spike_ge_45s` | - |
| `d4.hoa-don-viet-tay.s0100` | `none` | Y | `finished` | 117.5 | 9 | 75.7s | 0/5/4 | 0 | `step_spike_ge_45s` | - |

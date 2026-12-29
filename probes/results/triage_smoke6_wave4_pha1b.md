# Offline Forensic Triage Report — `smoke6_wave4_pha1b`

## 1. Tổng quan Job

- **Tổng số trial:** `6` (`finished=True`: `6`, chưa hoàn thành: `0`)
- **APITimeoutError >= 530s:** `0`
- **Tổng token:** `2,185,228` (**1.46%** quỹ 150M; prompt `2,131,813`, completion `53,415`, TB `9,149` prompt tok/step)
- **Thời gian & Bước:** Avg `294.8s` / P95 `489.0s` | Avg `38.8` steps (`7.6s/step`)
- **Model tiers:** `v-swift`: `160` (67.8%), `v-pro`: `73` (30.9%), `v-flash`: `3` (1.3%)
- **Compaction:** `3` lần trên `2/6` trial (`v-flash` summarizer: `3`, prompt drop >=30%: `2`)
- **Cảnh báo:** Nhóm A (timeout/loop/ma sát): **`6`** trial | Nhóm B (rủi ro trên `finished=True`): **`4`** trial

## 2. Breakdown theo `gui_mode` (`none` / `http` / `x11`)

| `gui_mode` | N | Finished | Incomplete | APITimeout>=530s | Avg / P95 (s) | Avg Steps | Nhóm A | Nhóm B |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `none` | 3 | 3 | 0 | 0 | 338.1 / 481.4 | 51.3 | 3 | 2 |
| `http` | 1 | 1 | 0 | 0 | 248.0 / 248.0 | 32.0 | 1 | 0 |
| `x11` | 2 | 2 | 0 | 0 | 253.1 / 451.6 | 23.5 | 2 | 2 |

## 3. Breakdown theo miền (`d1`..`d6`)

| Domain | N | Finished | Incomplete | APITimeout>=530s | Avg / P95 (s) | Avg Steps | Total Tok | Nhóm A | Nhóm B |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `d3` | 1 | 1 | 0 | 0 | 494.1 / 494.1 | 62.0 | 696,839 | 1 | 1 |
| `d4` | 2 | 2 | 0 | 0 | 253.1 / 451.6 | 23.5 | 356,203 | 2 | 2 |
| `d5` | 2 | 2 | 0 | 0 | 260.1 / 356.5 | 46.0 | 898,172 | 2 | 1 |
| `d6` | 1 | 1 | 0 | 0 | 248.0 / 248.0 | 32.0 | 234,014 | 1 | 0 |

## 4. Thống kê `stop_reason` & `exception_type`

- **`stop_reason`:** `finished`: 6
- **`exception_type`:** không có

## 5. Nhóm A — Timeout, Spike >= 45s, Loop & Ma sát

| Cờ Nhóm A | Mô tả | Số trial | Danh sách task (tối đa 8) |
| :--- | :--- | :---: | :--- |
| `step_spike_ge_45s` | Step gap spike >= 45s | **4** | `d3.sua-cau-hinh.s0101`, `d4.xem-tim-hoa-don.s0103`, `d5.ho-so-du-thau.s0100`, `d6.duyet-nghi-phep.s0102` |
| `repeated_tool_loop` | Lặp turn / tool signature | **1** | `d4.xem-tim-hoa-don.s0103` |
| `duplicate_output` | DUPLICATE OUTPUT | **1** | `d5.ho-so-du-thau.s0104` |
| `screen_unchanged` | WARN: screen unchanged | **3** | `d4.doi-chieu-nhap-kho.s0100`, `d4.xem-tim-hoa-don.s0103`, `d6.duyet-nghi-phep.s0102` |
| `oscillation_loop` | WARN: oscillation loop | **3** | `d4.doi-chieu-nhap-kho.s0100`, `d4.xem-tim-hoa-don.s0103`, `d6.duyet-nghi-phep.s0102` |

## 6. Nhóm B — Cờ rủi ro trên task `finished=True` (ưu tiên soi trước khi nộp portal)

| Cờ Nhóm B | Mô tả | Số trial | Danh sách task (tối đa 8) |
| :--- | :--- | :---: | :--- |
| `audit_false` | finished=True nhưng pre_finish_audit_used=False | **4** | `d3.sua-cau-hinh.s0101`, `d4.doi-chieu-nhap-kho.s0100`, `d4.xem-tim-hoa-don.s0103`, `d5.ho-so-du-thau.s0100` |
| `output_files_zero` | OUTPUT_FILES=0 khi chốt finish_task | **2** | `d4.doi-chieu-nhap-kho.s0100`, `d4.xem-tim-hoa-don.s0103` |

## 7. Danh sách Trial cần kiểm tra (6/6)

| Task | Mode | Fin | Stop/Exc | Dur (s) | Steps | MaxGap | Tiers (F/S/P) | Comp | Group A | Group B |
| :--- | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :--- | :--- |
| `d4.xem-tim-hoa-don.s0103` | `x11` | Y | `finished` | 473.7 | 39 | 72.0s | 0/1/38 | 0 | `step_spike_ge_45s`, `repeated_tool_loop`, `screen_unchanged`, `oscillation_loop` | `audit_false`, `output_files_zero` |
| `d4.doi-chieu-nhap-kho.s0100` | `x11` | Y | `finished` | 32.5 | 8 | 5.3s | 0/1/7 | 0 | `screen_unchanged`, `oscillation_loop` | `audit_false`, `output_files_zero` |
| `d3.sua-cau-hinh.s0101` | `none` | Y | `finished` | 494.1 | 62 | 68.8s | 2/61/1 | 2 | `step_spike_ge_45s` | `audit_false` |
| `d5.ho-so-du-thau.s0100` | `none` | Y | `finished` | 367.2 | 60 | 52.0s | 1/57/3 | 1 | `step_spike_ge_45s` | `audit_false` |
| `d6.duyet-nghi-phep.s0102` | `http` | Y | `finished` | 248.0 | 32 | 63.3s | 0/13/19 | 0 | `step_spike_ge_45s`, `screen_unchanged`, `oscillation_loop` | - |
| `d5.ho-so-du-thau.s0104` | `none` | Y | `finished` | 152.9 | 32 | 20.4s | 0/27/5 | 0 | `duplicate_output` | - |

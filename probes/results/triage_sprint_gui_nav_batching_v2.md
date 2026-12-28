# Offline Forensic Triage Report — `sprint_gui_nav_batching_v2`

## 1. Tổng quan Job

- **Tổng số trial:** `2` (`finished=True`: `2`, chưa hoàn thành: `0`)
- **APITimeoutError >= 530s:** `0`
- **Tổng token:** `474,157` (**0.32%** quỹ 150M; prompt `468,266`, completion `5,891`, TB `8,215` prompt tok/step)
- **Thời gian & Bước:** Avg `288.0s` / P95 `489.6s` | Avg `28.5` steps (`10.1s/step`)
- **Model tiers:** `v-swift`: `5` (8.8%), `v-pro`: `52` (91.2%), `v-flash`: `0` (0.0%)
- **Compaction:** `0` lần trên `0/2` trial (`v-flash` summarizer: `0`, prompt drop >=30%: `0`)
- **Cảnh báo:** Nhóm A (timeout/loop/ma sát): **`2`** trial | Nhóm B (rủi ro trên `finished=True`): **`2`** trial

## 2. Breakdown theo `gui_mode` (`none` / `http` / `x11`)

| `gui_mode` | N | Finished | Incomplete | APITimeout>=530s | Avg / P95 (s) | Avg Steps | Nhóm A | Nhóm B |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `none` | 0 | 0 | 0 | 0 | 0.0 / 0.0 | 0.0 | 0 | 0 |
| `http` | 0 | 0 | 0 | 0 | 0.0 / 0.0 | 0.0 | 0 | 0 |
| `x11` | 2 | 2 | 0 | 0 | 288.0 / 489.6 | 28.5 | 2 | 2 |

## 3. Breakdown theo miền (`d1`..`d6`)

| Domain | N | Finished | Incomplete | APITimeout>=530s | Avg / P95 (s) | Avg Steps | Total Tok | Nhóm A | Nhóm B |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `d4` | 2 | 2 | 0 | 0 | 288.0 / 489.6 | 28.5 | 474,157 | 2 | 2 |

## 4. Thống kê `stop_reason` & `exception_type`

- **`stop_reason`:** `finished`: 2
- **`exception_type`:** không có

## 5. Nhóm A — Timeout, Spike >= 45s, Loop & Ma sát

| Cờ Nhóm A | Mô tả | Số trial | Danh sách task (tối đa 8) |
| :--- | :--- | :---: | :--- |
| `step_spike_ge_45s` | Step gap spike >= 45s | **1** | `d4.xem-tim-hoa-don.s0103` |
| `repeated_tool_loop` | Lặp turn / tool signature | **1** | `d4.xem-tim-hoa-don.s0103` |
| `screen_unchanged` | WARN: screen unchanged | **2** | `d4.doi-chieu-nhap-kho.s0100`, `d4.xem-tim-hoa-don.s0103` |
| `oscillation_loop` | WARN: oscillation loop | **2** | `d4.doi-chieu-nhap-kho.s0100`, `d4.xem-tim-hoa-don.s0103` |

## 6. Nhóm B — Cờ rủi ro trên task `finished=True` (ưu tiên soi trước khi nộp portal)

| Cờ Nhóm B | Mô tả | Số trial | Danh sách task (tối đa 8) |
| :--- | :--- | :---: | :--- |
| `audit_false` | finished=True nhưng pre_finish_audit_used=False | **2** | `d4.doi-chieu-nhap-kho.s0100`, `d4.xem-tim-hoa-don.s0103` |
| `output_files_zero` | OUTPUT_FILES=0 khi chốt finish_task | **2** | `d4.doi-chieu-nhap-kho.s0100`, `d4.xem-tim-hoa-don.s0103` |

## 7. Danh sách Trial cần kiểm tra (2/2)

| Task | Mode | Fin | Stop/Exc | Dur (s) | Steps | MaxGap | Tiers (F/S/P) | Comp | Group A | Group B |
| :--- | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :--- | :--- |
| `d4.xem-tim-hoa-don.s0103` | `x11` | Y | `finished` | 512.0 | 45 | 57.2s | 0/3/42 | 0 | `step_spike_ge_45s`, `repeated_tool_loop`, `screen_unchanged`, `oscillation_loop` | `audit_false`, `output_files_zero` |
| `d4.doi-chieu-nhap-kho.s0100` | `x11` | Y | `finished` | 64.0 | 12 | 20.7s | 0/2/10 | 0 | `screen_unchanged`, `oscillation_loop` | `audit_false`, `output_files_zero` |

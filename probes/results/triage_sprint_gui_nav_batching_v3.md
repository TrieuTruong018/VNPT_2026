# Offline Forensic Triage Report — `sprint_gui_nav_batching_v3`

## 1. Tổng quan Job

- **Tổng số trial:** `1` (`finished=True`: `1`, chưa hoàn thành: `0`)
- **APITimeoutError >= 530s:** `0`
- **Tổng token:** `124,340` (**0.08%** quỹ 150M; prompt `122,130`, completion `2,210`, TB `7,184` prompt tok/step)
- **Thời gian & Bước:** Avg `143.1s` / P95 `143.1s` | Avg `17.0` steps (`8.4s/step`)
- **Model tiers:** `v-swift`: `0` (0.0%), `v-pro`: `17` (100.0%), `v-flash`: `0` (0.0%)
- **Compaction:** `0` lần trên `0/1` trial (`v-flash` summarizer: `0`, prompt drop >=30%: `0`)
- **Cảnh báo:** Nhóm A (timeout/loop/ma sát): **`1`** trial | Nhóm B (rủi ro trên `finished=True`): **`1`** trial

## 2. Breakdown theo `gui_mode` (`none` / `http` / `x11`)

| `gui_mode` | N | Finished | Incomplete | APITimeout>=530s | Avg / P95 (s) | Avg Steps | Nhóm A | Nhóm B |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `none` | 0 | 0 | 0 | 0 | 0.0 / 0.0 | 0.0 | 0 | 0 |
| `http` | 0 | 0 | 0 | 0 | 0.0 / 0.0 | 0.0 | 0 | 0 |
| `x11` | 1 | 1 | 0 | 0 | 143.1 / 143.1 | 17.0 | 1 | 1 |

## 3. Breakdown theo miền (`d1`..`d6`)

| Domain | N | Finished | Incomplete | APITimeout>=530s | Avg / P95 (s) | Avg Steps | Total Tok | Nhóm A | Nhóm B |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `d4` | 1 | 1 | 0 | 0 | 143.1 / 143.1 | 17.0 | 124,340 | 1 | 1 |

## 4. Thống kê `stop_reason` & `exception_type`

- **`stop_reason`:** `finished`: 1
- **`exception_type`:** không có

## 5. Nhóm A — Timeout, Spike >= 45s, Loop & Ma sát

| Cờ Nhóm A | Mô tả | Số trial | Danh sách task (tối đa 8) |
| :--- | :--- | :---: | :--- |
| `step_spike_ge_45s` | Step gap spike >= 45s | **1** | `d4.xem-tim-hoa-don.s0103` |
| `repeated_tool_loop` | Lặp turn / tool signature | **1** | `d4.xem-tim-hoa-don.s0103` |
| `screen_unchanged` | WARN: screen unchanged | **1** | `d4.xem-tim-hoa-don.s0103` |
| `oscillation_loop` | WARN: oscillation loop | **1** | `d4.xem-tim-hoa-don.s0103` |

## 6. Nhóm B — Cờ rủi ro trên task `finished=True` (ưu tiên soi trước khi nộp portal)

| Cờ Nhóm B | Mô tả | Số trial | Danh sách task (tối đa 8) |
| :--- | :--- | :---: | :--- |
| `audit_false` | finished=True nhưng pre_finish_audit_used=False | **1** | `d4.xem-tim-hoa-don.s0103` |
| `output_files_zero` | OUTPUT_FILES=0 khi chốt finish_task | **1** | `d4.xem-tim-hoa-don.s0103` |

## 7. Danh sách Trial cần kiểm tra (1/1)

| Task | Mode | Fin | Stop/Exc | Dur (s) | Steps | MaxGap | Tiers (F/S/P) | Comp | Group A | Group B |
| :--- | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :--- | :--- |
| `d4.xem-tim-hoa-don.s0103` | `x11` | Y | `finished` | 143.1 | 17 | 50.7s | 0/0/17 | 0 | `step_spike_ge_45s`, `repeated_tool_loop`, `screen_unchanged`, `oscillation_loop` | `audit_false`, `output_files_zero` |

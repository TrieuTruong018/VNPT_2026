# Offline Forensic Triage Report — `sprint_gui_nav_batching_v1`

## 1. Tổng quan Job

- **Tổng số trial:** `3` (`finished=True`: `2`, chưa hoàn thành: `1`)
- **APITimeoutError >= 530s:** `0`
- **Tổng token:** `969,711` (**0.65%** quỹ 150M; prompt `955,107`, completion `14,604`, TB `8,926` prompt tok/step)
- **Thời gian & Bước:** Avg `363.1s` / P95 `486.8s` | Avg `35.7` steps (`10.2s/step`)
- **Model tiers:** `v-swift`: `18` (16.8%), `v-pro`: `89` (83.2%), `v-flash`: `0` (0.0%)
- **Compaction:** `0` lần trên `0/3` trial (`v-flash` summarizer: `0`, prompt drop >=30%: `0`)
- **Cảnh báo:** Nhóm A (timeout/loop/ma sát): **`3`** trial | Nhóm B (rủi ro trên `finished=True`): **`2`** trial

## 2. Breakdown theo `gui_mode` (`none` / `http` / `x11`)

| `gui_mode` | N | Finished | Incomplete | APITimeout>=530s | Avg / P95 (s) | Avg Steps | Nhóm A | Nhóm B |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `none` | 0 | 0 | 0 | 0 | 0.0 / 0.0 | 0.0 | 0 | 0 |
| `http` | 1 | 1 | 0 | 0 | 491.4 / 491.4 | 40.0 | 1 | 1 |
| `x11` | 2 | 1 | 1 | 0 | 299.0 / 430.6 | 33.5 | 2 | 1 |

## 3. Breakdown theo miền (`d1`..`d6`)

| Domain | N | Finished | Incomplete | APITimeout>=530s | Avg / P95 (s) | Avg Steps | Total Tok | Nhóm A | Nhóm B |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `d4` | 2 | 1 | 1 | 0 | 299.0 / 430.6 | 33.5 | 575,402 | 2 | 1 |
| `d6` | 1 | 1 | 0 | 0 | 491.4 / 491.4 | 40.0 | 394,309 | 1 | 1 |

## 4. Thống kê `stop_reason` & `exception_type`

- **`stop_reason`:** `finished`: 2, `RateLimitError`: 1
- **`exception_type`:** `RateLimitError`: 1

## 5. Nhóm A — Timeout, Spike >= 45s, Loop & Ma sát

| Cờ Nhóm A | Mô tả | Số trial | Danh sách task (tối đa 8) |
| :--- | :--- | :---: | :--- |
| `step_spike_ge_45s` | Step gap spike >= 45s | **3** | `d4.doi-chieu-nhap-kho.s0100`, `d4.xem-tim-hoa-don.s0103`, `d6.duyet-nghi-phep.s0102` |
| `repeated_tool_loop` | Lặp turn / tool signature | **2** | `d4.xem-tim-hoa-don.s0103`, `d6.duyet-nghi-phep.s0102` |
| `screen_unchanged` | WARN: screen unchanged | **3** | `d4.doi-chieu-nhap-kho.s0100`, `d4.xem-tim-hoa-don.s0103`, `d6.duyet-nghi-phep.s0102` |
| `oscillation_loop` | WARN: oscillation loop | **3** | `d4.doi-chieu-nhap-kho.s0100`, `d4.xem-tim-hoa-don.s0103`, `d6.duyet-nghi-phep.s0102` |

## 6. Nhóm B — Cờ rủi ro trên task `finished=True` (ưu tiên soi trước khi nộp portal)

| Cờ Nhóm B | Mô tả | Số trial | Danh sách task (tối đa 8) |
| :--- | :--- | :---: | :--- |
| `audit_false` | finished=True nhưng pre_finish_audit_used=False | **2** | `d4.doi-chieu-nhap-kho.s0100`, `d6.duyet-nghi-phep.s0102` |
| `output_files_zero` | OUTPUT_FILES=0 khi chốt finish_task | **1** | `d4.doi-chieu-nhap-kho.s0100` |

## 7. Danh sách Trial cần kiểm tra (3/3)

| Task | Mode | Fin | Stop/Exc | Dur (s) | Steps | MaxGap | Tiers (F/S/P) | Comp | Group A | Group B |
| :--- | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :--- | :--- |
| `d4.doi-chieu-nhap-kho.s0100` | `x11` | Y | `finished` | 152.7 | 21 | 49.2s | 0/4/17 | 0 | `step_spike_ge_45s`, `screen_unchanged`, `oscillation_loop` | `audit_false`, `output_files_zero` |
| `d6.duyet-nghi-phep.s0102` | `http` | Y | `finished` | 491.4 | 40 | 91.8s | 0/13/27 | 0 | `step_spike_ge_45s`, `repeated_tool_loop`, `screen_unchanged`, `oscillation_loop` | `audit_false` |
| `d4.xem-tim-hoa-don.s0103` | `x11` | N | `RateLimitError` | 445.2 | 46 | 54.2s | 0/1/45 | 0 | `step_spike_ge_45s`, `repeated_tool_loop`, `screen_unchanged`, `oscillation_loop` | - |

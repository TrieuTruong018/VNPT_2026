# Offline Forensic Triage Report — `trieu_r2_b7ee105`

## 1. Tổng quan Job

- **Tổng số trial:** `4` (`finished=True`: `4`, chưa hoàn thành: `0`)
- **APITimeoutError >= 530s:** `0`
- **Tổng token:** `171,380` (**0.11%** quỹ 150M; prompt `149,414`, completion `21,966`, TB `9,961` prompt tok/step)
- **Thời gian & Bước:** Avg `45.3s` / P95 `62.8s` | Avg `3.8` steps (`12.1s/step`)
- **Model tiers:** `v-swift`: `6` (24.0%), `v-pro`: `9` (36.0%), `v-flash`: `10` (40.0%)
- **Compaction:** `0` lần trên `0/4` trial (`v-flash` summarizer: `10`, prompt drop >=30%: `0`)
- **Cảnh báo:** Nhóm A (timeout/loop/ma sát): **`0`** trial | Nhóm B (rủi ro trên `finished=True`): **`4`** trial

## 2. Breakdown theo `gui_mode` (`none` / `http` / `x11`)

| `gui_mode` | N | Finished | Incomplete | APITimeout>=530s | Avg / P95 (s) | Avg Steps | Nhóm A | Nhóm B |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `none` | 4 | 4 | 0 | 0 | 45.3 / 62.8 | 3.8 | 0 | 4 |
| `http` | 0 | 0 | 0 | 0 | 0.0 / 0.0 | 0.0 | 0 | 0 |
| `x11` | 0 | 0 | 0 | 0 | 0.0 / 0.0 | 0.0 | 0 | 0 |

## 3. Breakdown theo miền (`d1`..`d6`)

| Domain | N | Finished | Incomplete | APITimeout>=530s | Avg / P95 (s) | Avg Steps | Total Tok | Nhóm A | Nhóm B |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `d2` | 1 | 1 | 0 | 0 | 45.4 / 45.4 | 2.0 | 21,142 | 0 | 1 |
| `d3` | 1 | 1 | 0 | 0 | 65.8 / 65.8 | 5.0 | 95,583 | 0 | 1 |
| `d4` | 2 | 2 | 0 | 0 | 35.0 / 35.4 | 4.0 | 54,655 | 0 | 2 |

## 4. Thống kê `stop_reason` & `exception_type`

- **`stop_reason`:** `finished`: 4
- **`exception_type`:** không có

## 5. Nhóm A — Timeout, Spike >= 45s, Loop & Ma sát

| Cờ Nhóm A | Mô tả | Số trial | Danh sách task (tối đa 8) |
| :--- | :--- | :---: | :--- |
| *(none)* | Không phát hiện cờ Nhóm A | 0 | - |

## 6. Nhóm B — Cờ rủi ro trên task `finished=True` (ưu tiên soi trước khi nộp portal)

| Cờ Nhóm B | Mô tả | Số trial | Danh sách task (tối đa 8) |
| :--- | :--- | :---: | :--- |
| `audit_false` | finished=True nhưng pre_finish_audit_used=False | **4** | `d2.bang-cong-luong.s0101`, `d3.phan-tich-nhat-ky.s0100`, `d4.hoa-don-viet-tay.s0100`, `d4.trich-cong-van.s0100` |

## 7. Danh sách Trial cần kiểm tra (4/4)

| Task | Mode | Fin | Stop/Exc | Dur (s) | Steps | MaxGap | Tiers (F/S/P) | Comp | Group A | Group B |
| :--- | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :--- | :--- |
| `d3.phan-tich-nhat-ky.s0100` | `none` | Y | `finished` | 65.8 | 5 | 26.2s | 8/4/1 | 0 | - | `audit_false` |
| `d2.bang-cong-luong.s0101` | `none` | Y | `finished` | 45.4 | 2 | 34.2s | 0/1/1 | 0 | - | `audit_false` |
| `d4.trich-cong-van.s0100` | `none` | Y | `finished` | 35.4 | 2 | 20.0s | 1/1/1 | 0 | - | `audit_false` |
| `d4.hoa-don-viet-tay.s0100` | `none` | Y | `finished` | 34.6 | 6 | 7.7s | 1/0/6 | 0 | - | `audit_false` |

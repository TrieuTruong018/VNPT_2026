# Báo cáo Live Docker 3 Đề — Issue #28 (`feat/sprint-batch-read-parallel`) — Lượt chạy 1

- **Ngày chạy:** 2026-12-27
- **Commits được test:** `325df32` (`feat(prompts,skills,parallel)`) + `2d55df5` (`feat(wiring)`) trên base `origin/main` (`fc4de5f`)
- **Môi trường:** Harbor `0.27.0` · Python `3.12.16` · Docker `29.7.2` · `-n 1`
- **Tổng token tiêu hao cả 3 đề:** `1,689,206` tokens (`42.2%` trên hạn mức `4M` Leader cấp)

## Bảng đối chiếu Trước (`b0002`) vs Sau (`#28` — Run 1)

| Đề thi (`tasks/public/`) | Phiên bản | `finished` | Steps | Agent (s) | Total Tok | Compactions | Parallel (`batches / calls`) | Ghi chú |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `d1.dieu-chinh-ton-kho.s0100` | `b0002` | False | 53 | 479.6s | 711,912 | 0 | — | Cháy trần 700K token |
| `d1.dieu-chinh-ton-kho.s0100` | `#28` Run 1 | **True** | 53 | **462.6s** (-17s) | **625,301** (-12.2%) | 0 | **2 / 4** | **Về đích sạch**, `pre_commit_hold` chuẩn |
| `d5.ho-so-du-thau.s0100` | `b0002` | False | 47 | 472.5s | 666,744 | 0 | — | Không kịp xong |
| `d5.ho-so-du-thau.s0100` | `#28` Run 1 | False | 38 | 468.3s | 463,527 | 0 | **7 / 33** | Bị `HTTP 429` lúc 468s (~60K tok trong 13s ở step 35–40) |
| `d3.don-thu-muc-chung.s0100` | `b0002` | False | 41 | 396.4s | 665,662 | 1 | — | Không kịp xong |
| `d3.don-thu-muc-chung.s0100` | `#28` Run 1 | False | 46 | 466.8s | 600,378 | **0** | **14 / 47** | Bị `HTTP 429` lúc 466s (~78.3K tok trong 45s ở step 43–48) |

## Nguyên nhân gốc rễ `HTTP 429` trên `d5` và `d3`
1. **Chạm trần TPM Vòng 1 (`66.7K token/phút` cho `v-swift`):**
   - `d5` step 35–40 (`19:47:57` → `19:48:10`, chỉ 13 giây): 3 `inspect_image` song song + 5 `run_shell` lẻ tẻ liên tiếp → ~60K token dồn trong 13 giây.
   - `d3` step 43–48 (`20:27:46` → `20:28:31`, chỉ 45 giây): 15 `inspect_image` song song (3 lượt × 5 ảnh) + 2 `run_shell` → 78.3K token dồn trong 45 giây, đồng thời prompt phình lên `18.8K` token/lượt.
2. **Không còn đủ quỹ thời gian retry ở phút thứ 8 (`466–468s` / `550s`):** chu kỳ chờ `15s + 30s + 45s = 90s` vượt mốc deadline nên `llm_client.py` dừng sớm với `RateLimitError`.

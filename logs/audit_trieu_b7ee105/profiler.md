# Context & Latency Profile — `trieu_r2_b7ee105`

*(Nguồn: `job_dir` | Ngưỡng spike: `>= 45s`)*

## 1. Tổng quan Context, Cache & Compaction

- **Trials / Agent turns:** `4` trials / `15` turns
- **Tổng token:** `171,380` (**0.11%** quỹ 150M; prompt `149,414`, completion `21,966`)
- **Cache (`n_cache_tokens`):** `0` (**0.00%** prompt tokens)
- **Token / turn:** TB `11,425.3` tok/turn | Prompt/turn: Avg `9,960.9`, Median `6,155.0`, P90 `12,820.2`
- **Peak prompt / trial:** Avg `8,822.0` | P90 `12,379.2`
- **Compaction:** `0` lần trên `0/4` trial
- **Latency & Spike `>= 45s`:** Median `5.28s` | P90 `15.08s` | Spike: `0` (**0.00%**)

## 2. Tương quan Prompt Token Bucket vs Latency & Spike (Toàn bộ model)

| Prompt Bucket | Turns | Share | Avg Prompt | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 2 | 13.3% | 3,386 | 0.0% | 4.15 | 5.21 | 0 | 0.0% |
| `5-12K` | 10 | 66.7% | 7,178 | 0.0% | 5.95 | 21.44 | 0 | 0.0% |
| `12-20K` | 3 | 20.0% | 13,050 | 0.0% | 3.61 | 4.95 | 0 | 0.0% |
| `20-30K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `30K+` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |

## 3. Phân rã theo từng Model Tier (`v-flash` / `v-swift` / `v-pro`)

| Tier | Turns | Avg Tok/Turn | Cache (`n_cache_tokens`) | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `v-flash` | 0 | 0.0 | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `v-swift` | 6 | 11,416.2 | 0 | 0.0% | 4.44 | 5.89 | 0 | 0.0% |
| `v-pro` | 9 | 6,759.6 | 0 | 0.0% | 5.47 | 22.86 | 0 | 0.0% |

### Bucket chi tiết — `v-swift`

| Prompt Bucket | Turns | Share | Avg Tok/Turn | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `5-12K` | 3 | 50.0% | 9,547 | 0.0% | 5.20 | 6.23 | 0 | 0.0% |
| `12-20K` | 3 | 50.0% | 13,285 | 0.0% | 3.61 | 4.95 | 0 | 0.0% |
| `20-30K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `30K+` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |

### Bucket chi tiết — `v-pro`

| Prompt Bucket | Turns | Share | Avg Tok/Turn | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 2 | 22.2% | 3,523 | 0.0% | 4.15 | 5.21 | 0 | 0.0% |
| `5-12K` | 7 | 77.8% | 7,684 | 0.0% | 7.32 | 25.70 | 0 | 0.0% |
| `12-20K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `20-30K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `30K+` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |

## 4. Top Trial phình Context nặng nhất

| Task | Turns | Peak Prompt | Avg Prompt/Turn | Cache Hit % | Compactions | P90 Lat (s) | Spikes |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `d3.phan-tich-nhat-ky.s0100` | 5 | 13,584 | 17,202 | 0.0% | 0 | 14.13 | 0 |
| `d2.bang-cong-luong.s0101` | 2 | 9,568 | 7,942 | 0.0% | 0 | 31.30 | 0 |
| `d4.hoa-don-viet-tay.s0100` | 6 | 6,155 | 5,080 | 0.0% | 0 | 7.49 | 0 |
| `d4.trich-cong-van.s0100` | 2 | 5,981 | 8,520 | 0.0% | 0 | 6.38 | 0 |

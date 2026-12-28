# Context & Latency Profile — `sprint_gui_nav_batching_v1`

*(Nguồn: `job_dir` | Ngưỡng spike: `>= 45s`)*

## 1. Tổng quan Context, Cache & Compaction

- **Trials / Agent turns:** `3` trials / `107` turns
- **Tổng token:** `969,711` (**0.65%** quỹ 150M; prompt `955,107`, completion `14,604`)
- **Cache (`n_cache_tokens`):** `0` (**0.00%** prompt tokens)
- **Token / turn:** TB `9,062.7` tok/turn | Prompt/turn: Avg `8,926.2`, Median `8,928.0`, P90 `11,565.4`
- **Peak prompt / trial:** Avg `11,392.3` | P90 `13,083.2`
- **Compaction:** `0` lần trên `0/3` trial
- **Latency & Spike `>= 45s`:** Median `3.66s` | P90 `27.11s` | Spike: `10` (**9.35%**)

## 2. Tương quan Prompt Token Bucket vs Latency & Spike (Toàn bộ model)

| Prompt Bucket | Turns | Share | Avg Prompt | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 3 | 2.8% | 3,434 | 0.0% | 2.91 | 3.28 | 0 | 0.0% |
| `5-12K` | 97 | 90.7% | 8,804 | 0.0% | 3.76 | 39.02 | 10 | 10.3% |
| `12-20K` | 7 | 6.5% | 12,968 | 0.0% | 4.26 | 14.10 | 0 | 0.0% |
| `20-30K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `30K+` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |

## 3. Phân rã theo từng Model Tier (`v-flash` / `v-swift` / `v-pro`)

| Tier | Turns | Avg Tok/Turn | Cache (`n_cache_tokens`) | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `v-flash` | 0 | 0.0 | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `v-swift` | 18 | 9,421.6 | 0 | 0.0% | 3.94 | 54.22 | 5 | 27.8% |
| `v-pro` | 89 | 8,990.1 | 0 | 0.0% | 3.66 | 14.36 | 5 | 5.6% |

### Bucket chi tiết — `v-swift`

| Prompt Bucket | Turns | Share | Avg Tok/Turn | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `5-12K` | 16 | 88.9% | 8,893 | 0.0% | 4.35 | 55.33 | 5 | 31.2% |
| `12-20K` | 2 | 11.1% | 13,651 | 0.0% | 3.57 | 4.12 | 0 | 0.0% |
| `20-30K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `30K+` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |

### Bucket chi tiết — `v-pro`

| Prompt Bucket | Turns | Share | Avg Tok/Turn | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 3 | 3.4% | 3,505 | 0.0% | 2.91 | 3.28 | 0 | 0.0% |
| `5-12K` | 81 | 91.0% | 8,950 | 0.0% | 3.76 | 13.22 | 5 | 6.2% |
| `12-20K` | 5 | 5.6% | 12,927 | 0.0% | 4.75 | 17.30 | 0 | 0.0% |
| `20-30K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `30K+` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |

## 4. Top Trial phình Context nặng nhất

| Task | Turns | Peak Prompt | Avg Prompt/Turn | Cache Hit % | Compactions | P90 Lat (s) | Spikes |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `d6.duyet-nghi-phep.s0102` | 40 | 13,559 | 9,704 | 0.0% | 0 | 51.36 | 5 |
| `d4.xem-tim-hoa-don.s0103` | 46 | 11,180 | 8,850 | 0.0% | 0 | 25.57 | 4 |
| `d4.doi-chieu-nhap-kho.s0100` | 21 | 9,438 | 7,614 | 0.0% | 0 | 12.09 | 1 |

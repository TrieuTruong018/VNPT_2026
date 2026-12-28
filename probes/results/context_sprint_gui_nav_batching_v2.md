# Context & Latency Profile — `sprint_gui_nav_batching_v2`

*(Nguồn: `job_dir` | Ngưỡng spike: `>= 45s`)*

## 1. Tổng quan Context, Cache & Compaction

- **Trials / Agent turns:** `2` trials / `57` turns
- **Tổng token:** `474,157` (**0.32%** quỹ 150M; prompt `468,266`, completion `5,891`)
- **Cache (`n_cache_tokens`):** `0` (**0.00%** prompt tokens)
- **Token / turn:** TB `8,318.5` tok/turn | Prompt/turn: Avg `8,215.2`, Median `7,652.0`, P90 `11,463.4`
- **Peak prompt / trial:** Avg `11,203.5` | P90 `13,668.7`
- **Compaction:** `0` lần trên `0/2` trial
- **Latency & Spike `>= 45s`:** Median `3.46s` | P90 `32.16s` | Spike: `6` (**10.53%**)

## 2. Tương quan Prompt Token Bucket vs Latency & Spike (Toàn bộ model)

| Prompt Bucket | Turns | Share | Avg Prompt | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 2 | 3.5% | 3,536 | 0.0% | 2.03 | 2.10 | 0 | 0.0% |
| `5-12K` | 50 | 87.7% | 7,944 | 0.0% | 3.33 | 23.58 | 5 | 10.0% |
| `12-20K` | 5 | 8.8% | 12,794 | 0.0% | 10.10 | 36.73 | 1 | 20.0% |
| `20-30K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `30K+` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |

## 3. Phân rã theo từng Model Tier (`v-flash` / `v-swift` / `v-pro`)

| Tier | Turns | Avg Tok/Turn | Cache (`n_cache_tokens`) | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `v-flash` | 0 | 0.0 | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `v-swift` | 5 | 8,532.2 | 0 | 0.0% | 20.70 | 49.72 | 2 | 40.0% |
| `v-pro` | 52 | 8,298.0 | 0 | 0.0% | 3.33 | 18.88 | 4 | 7.7% |

### Bucket chi tiết — `v-swift`

| Prompt Bucket | Turns | Share | Avg Tok/Turn | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `5-12K` | 4 | 80.0% | 7,620 | 0.0% | 35.01 | 49.79 | 2 | 50.0% |
| `12-20K` | 1 | 20.0% | 12,182 | 0.0% | 13.25 | 13.25 | 0 | 0.0% |
| `20-30K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `30K+` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |

### Bucket chi tiết — `v-pro`

| Prompt Bucket | Turns | Share | Avg Tok/Turn | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 2 | 3.9% | 3,610 | 0.0% | 2.03 | 2.10 | 0 | 0.0% |
| `5-12K` | 46 | 88.5% | 8,075 | 0.0% | 3.31 | 14.96 | 3 | 6.5% |
| `12-20K` | 4 | 7.7% | 13,204 | 0.0% | 8.66 | 39.70 | 1 | 25.0% |
| `20-30K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `30K+` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |

## 4. Top Trial phình Context nặng nhất

| Task | Turns | Peak Prompt | Avg Prompt/Turn | Cache Hit % | Compactions | P90 Lat (s) | Spikes |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `d4.xem-tim-hoa-don.s0103` | 45 | 14,285 | 8,633 | 0.0% | 0 | 49.72 | 6 |
| `d4.doi-chieu-nhap-kho.s0100` | 12 | 8,122 | 6,650 | 0.0% | 0 | 7.01 | 0 |

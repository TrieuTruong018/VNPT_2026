# Context & Latency Profile — `sprint_gui_nav_batching_v3`

*(Nguồn: `job_dir` | Ngưỡng spike: `>= 45s`)*

## 1. Tổng quan Context, Cache & Compaction

- **Trials / Agent turns:** `1` trials / `17` turns
- **Tổng token:** `124,340` (**0.08%** quỹ 150M; prompt `122,130`, completion `2,210`)
- **Cache (`n_cache_tokens`):** `0` (**0.00%** prompt tokens)
- **Token / turn:** TB `7,314.1` tok/turn | Prompt/turn: Avg `7,184.1`, Median `7,295.0`, P90 `8,470.6`
- **Peak prompt / trial:** Avg `9,060.0` | P90 `9,060.0`
- **Compaction:** `0` lần trên `0/1` trial
- **Latency & Spike `>= 45s`:** Median `3.82s` | P90 `15.26s` | Spike: `1` (**5.88%**)

## 2. Tương quan Prompt Token Bucket vs Latency & Spike (Toàn bộ model)

| Prompt Bucket | Turns | Share | Avg Prompt | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 1 | 5.9% | 3,686 | 0.0% | 10.52 | 10.52 | 0 | 0.0% |
| `5-12K` | 16 | 94.1% | 7,403 | 0.0% | 3.54 | 16.41 | 1 | 6.2% |
| `12-20K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `20-30K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `30K+` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |

## 3. Phân rã theo từng Model Tier (`v-flash` / `v-swift` / `v-pro`)

| Tier | Turns | Avg Tok/Turn | Cache (`n_cache_tokens`) | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `v-flash` | 0 | 0.0 | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `v-swift` | 0 | 0.0 | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `v-pro` | 17 | 7,314.1 | 0 | 0.0% | 3.82 | 15.26 | 1 | 5.9% |

### Bucket chi tiết — `v-pro`

| Prompt Bucket | Turns | Share | Avg Tok/Turn | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 1 | 5.9% | 3,842 | 0.0% | 10.52 | 10.52 | 0 | 0.0% |
| `5-12K` | 16 | 94.1% | 7,531 | 0.0% | 3.54 | 16.41 | 1 | 6.2% |
| `12-20K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `20-30K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `30K+` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |

## 4. Top Trial phình Context nặng nhất

| Task | Turns | Peak Prompt | Avg Prompt/Turn | Cache Hit % | Compactions | P90 Lat (s) | Spikes |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `d4.xem-tim-hoa-don.s0103` | 17 | 9,060 | 7,184 | 0.0% | 0 | 15.26 | 1 |

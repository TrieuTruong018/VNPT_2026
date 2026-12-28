# Context & Latency Profile — `b0002`

*(Nguồn: `job_dir` | Ngưỡng spike: `>= 45s`)*

## 1. Tổng quan Context, Cache & Compaction

- **Trials / Agent turns:** `100` trials / `3,206` turns
- **Tổng token:** `41,268,622` (**27.51%** quỹ 150M; prompt `39,697,883`, completion `1,570,739`)
- **Cache (`n_cache_tokens`):** `0` (**0.00%** prompt tokens)
- **Token / turn:** TB `12,872.3` tok/turn | Prompt/turn: Avg `12,382.4`, Median `10,325.5`, P90 `24,045.5`
- **Peak prompt / trial:** Avg `20,443.8` | P90 `34,313.4`
- **Compaction:** `16` lần trên `15/100` trial
- **Latency & Spike `>= 45s`:** Median `5.62s` | P90 `25.05s` | Spike: `195` (**6.08%**)

## 2. Tương quan Prompt Token Bucket vs Latency & Spike (Toàn bộ model)

| Prompt Bucket | Turns | Share | Avg Prompt | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 413 | 12.9% | 3,748 | 0.0% | 3.84 | 15.44 | 10 | 2.4% |
| `5-12K` | 1528 | 47.7% | 8,573 | 0.0% | 5.19 | 22.78 | 94 | 6.2% |
| `12-20K` | 746 | 23.3% | 15,339 | 0.0% | 6.21 | 26.89 | 46 | 6.2% |
| `20-30K` | 406 | 12.7% | 24,277 | 0.0% | 7.36 | 34.16 | 35 | 8.6% |
| `30K+` | 113 | 3.5% | 32,609 | 0.0% | 9.36 | 40.36 | 10 | 8.8% |

## 3. Phân rã theo từng Model Tier (`v-flash` / `v-swift` / `v-pro`)

| Tier | Turns | Avg Tok/Turn | Cache (`n_cache_tokens`) | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `v-flash` | 0 | 0.0 | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `v-swift` | 2373 | 13,662.1 | 0 | 0.0% | 4.66 | 18.88 | 115 | 4.8% |
| `v-pro` | 833 | 10,531.6 | 0 | 0.0% | 10.67 | 42.25 | 80 | 9.6% |

### Bucket chi tiết — `v-swift`

| Prompt Bucket | Turns | Share | Avg Tok/Turn | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 282 | 11.9% | 4,328 | 0.0% | 3.50 | 11.52 | 7 | 2.5% |
| `5-12K` | 1020 | 43.0% | 8,894 | 0.0% | 3.83 | 13.77 | 43 | 4.2% |
| `12-20K` | 609 | 25.7% | 16,040 | 0.0% | 5.30 | 20.36 | 32 | 5.2% |
| `20-30K` | 366 | 15.4% | 25,057 | 0.0% | 7.07 | 26.24 | 26 | 7.1% |
| `30K+` | 96 | 4.0% | 33,212 | 0.0% | 8.30 | 34.50 | 7 | 7.3% |

### Bucket chi tiết — `v-pro`

| Prompt Bucket | Turns | Share | Avg Tok/Turn | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 131 | 15.7% | 3,192 | 0.0% | 4.90 | 18.29 | 3 | 2.3% |
| `5-12K` | 508 | 61.0% | 9,070 | 0.0% | 10.76 | 42.15 | 51 | 10.0% |
| `12-20K` | 137 | 16.4% | 15,501 | 0.0% | 14.22 | 47.77 | 14 | 10.2% |
| `20-30K` | 40 | 4.8% | 25,408 | 0.0% | 19.68 | 59.18 | 9 | 22.5% |
| `30K+` | 17 | 2.0% | 35,713 | 0.0% | 23.07 | 54.76 | 3 | 17.6% |

## 4. Top Trial phình Context nặng nhất

| Task | Turns | Peak Prompt | Avg Prompt/Turn | Cache Hit % | Compactions | P90 Lat (s) | Spikes |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `d6.cong-tac-phi.s0103` | 41 | 36,684 | 16,499 | 0.0% | 1 | 22.52 | 2 |
| `d2.max-theo-nhom.s0100` | 34 | 35,908 | 19,307 | 0.0% | 2 | 28.64 | 0 |
| `d2.cong-theo-thang.s0101` | 31 | 35,636 | 19,567 | 0.0% | 1 | 31.60 | 2 |
| `d2.dien-gia-tri.s0101` | 25 | 35,100 | 20,127 | 0.0% | 0 | 22.93 | 0 |
| `d2.max-theo-nhom.s0101` | 33 | 35,075 | 20,072 | 0.0% | 1 | 23.60 | 1 |
| `d3.khoi-phuc-sao-luu.s0101` | 32 | 35,053 | 18,592 | 0.0% | 1 | 25.05 | 2 |
| `d2.duyet-thanh-toan-ncc.s0102` | 39 | 35,023 | 15,823 | 0.0% | 1 | 24.08 | 0 |
| `d3.ra-soat-du-lieu-ca-nhan.s0100` | 42 | 34,863 | 16,120 | 0.0% | 1 | 18.87 | 3 |
| `d3.ra-soat-du-lieu-ca-nhan.s0106` | 38 | 34,790 | 17,752 | 0.0% | 0 | 16.40 | 1 |
| `d2.bang-cong-luong.s0100` | 36 | 34,641 | 18,670 | 0.0% | 1 | 29.09 | 2 |

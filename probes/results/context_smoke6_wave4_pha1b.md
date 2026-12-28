# Context & Latency Profile — `smoke6_wave4_pha1b`

*(Nguồn: `job_dir` | Ngưỡng spike: `>= 45s`)*

## 1. Tổng quan Context, Cache & Compaction

- **Trials / Agent turns:** `6` trials / `233` turns
- **Tổng token:** `2,185,228` (**1.46%** quỹ 150M; prompt `2,131,813`, completion `53,415`)
- **Cache (`n_cache_tokens`):** `0` (**0.00%** prompt tokens)
- **Token / turn:** TB `9,378.7` tok/turn | Prompt/turn: Avg `9,149.4`, Median `9,127.0`, P90 `13,188.8`
- **Peak prompt / trial:** Avg `11,822.8` | P90 `15,624.5`
- **Compaction:** `3` lần trên `2/6` trial
- **Latency & Spike `>= 45s`:** Median `2.94s` | P90 `14.00s` | Spike: `15` (**6.44%**)

## 2. Tương quan Prompt Token Bucket vs Latency & Spike (Toàn bộ model)

| Prompt Bucket | Turns | Share | Avg Prompt | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 17 | 7.3% | 3,525 | 0.0% | 2.60 | 11.85 | 1 | 5.9% |
| `5-12K` | 171 | 73.4% | 8,453 | 0.0% | 3.27 | 14.46 | 12 | 7.0% |
| `12-20K` | 45 | 19.3% | 13,383 | 0.0% | 2.47 | 6.23 | 2 | 4.4% |
| `20-30K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `30K+` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |

## 3. Phân rã theo từng Model Tier (`v-flash` / `v-swift` / `v-pro`)

| Tier | Turns | Avg Tok/Turn | Cache (`n_cache_tokens`) | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `v-flash` | 0 | 0.0 | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `v-swift` | 160 | 10,107.7 | 0 | 0.0% | 2.58 | 7.71 | 9 | 5.6% |
| `v-pro` | 73 | 7,416.9 | 0 | 0.0% | 3.85 | 20.33 | 6 | 8.2% |

### Bucket chi tiết — `v-swift`

| Prompt Bucket | Turns | Share | Avg Tok/Turn | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 6 | 3.8% | 4,400 | 0.0% | 2.12 | 3.62 | 0 | 0.0% |
| `5-12K` | 109 | 68.1% | 8,989 | 0.0% | 2.68 | 8.98 | 7 | 6.4% |
| `12-20K` | 45 | 28.1% | 13,579 | 0.0% | 2.47 | 6.23 | 2 | 4.4% |
| `20-30K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `30K+` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |

### Bucket chi tiết — `v-pro`

| Prompt Bucket | Turns | Share | Avg Tok/Turn | Cache Hit % | Median (s) | P90 (s) | Spike >= 45s | Spike % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `0-5K` | 11 | 15.1% | 3,509 | 0.0% | 3.35 | 20.18 | 1 | 9.1% |
| `5-12K` | 62 | 84.9% | 8,110 | 0.0% | 4.33 | 20.16 | 5 | 8.1% |
| `12-20K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `20-30K` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |
| `30K+` | 0 | 0.0% | 0 | 0.0% | 0.00 | 0.00 | 0 | 0.0% |

## 4. Top Trial phình Context nặng nhất

| Task | Turns | Peak Prompt | Avg Prompt/Turn | Cache Hit % | Compactions | P90 Lat (s) | Spikes |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `d3.sua-cau-hinh.s0101` | 62 | 16,178 | 10,957 | 0.0% | 2 | 6.63 | 5 |
| `d5.ho-so-du-thau.s0100` | 60 | 15,071 | 10,402 | 0.0% | 1 | 8.90 | 3 |
| `d5.ho-so-du-thau.s0104` | 32 | 12,304 | 7,927 | 0.0% | 0 | 13.78 | 0 |
| `d4.xem-tim-hoa-don.s0103` | 39 | 10,660 | 7,706 | 0.0% | 0 | 48.66 | 5 |
| `d6.duyet-nghi-phep.s0102` | 32 | 10,161 | 7,166 | 0.0% | 0 | 7.66 | 2 |
| `d4.doi-chieu-nhap-kho.s0100` | 8 | 6,563 | 5,614 | 0.0% | 0 | 5.22 | 0 |

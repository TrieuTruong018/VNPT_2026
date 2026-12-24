# Harbor Job Summary — `draft_v1_examples`

- **Tasks passed (reward >= 1.0):** `4/6`
- **Mean reward:** `0.7083`
- **Total tokens (from trajectories):** `1,302,186`
- **Avg / Max agent duration:** `112.0s` / `190.7s`

| Task | Reward | Agent (s) | Steps | Prompt Tok | Comp Tok | Total Tok | Exception |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `d1.tra-cuu-doanh-so.s0001` | **0.25** | 149.1 | 28 | 307,133 | 12,847 | 319,980 | - |
| `d2.tra-nhieu-ma.s0004` | **1.00** | 43.6 | 8 | 22,504 | 1,256 | 23,760 | - |
| `d3.chuyen-du-lieu-cu.s0004` | **1.00** | 190.7 | 29 | 401,479 | 30,022 | 431,501 | - |
| `d4.tong-tien-hoa-don.s0008` | **1.00** | 27.2 | 6 | 13,642 | 492 | 14,134 | - |
| `d5.xep-lich-phong-van.s0001` | **0.00** | 141.2 | 38 | 365,298 | 4,841 | 370,139 | - |
| `d6.huy-doi-don.s0002` | **1.00** | 120.0 | 23 | 138,376 | 4,296 | 142,672 | - |

## Per-Task Verifier & Exception Details

### `d1.tra-cuu-doanh-so.s0001` (reward=`0.25`)
- reward.json {"reward": 0.25, "p": 0.5, "f": 0, "g": 1}

### `d2.tra-nhieu-ma.s0004` (reward=`1.0`)
- reward.json {"reward": 1.0, "p": 1.0, "f": 1, "g": 1}

### `d3.chuyen-du-lieu-cu.s0004` (reward=`1.0`)
- reward.json {"reward": 1.0, "p": 1.0, "f": 1, "g": 1}

### `d4.tong-tien-hoa-don.s0008` (reward=`1.0`)
- reward.json {"reward": 1.0, "p": 1.0, "f": 1, "g": 1}

### `d5.xep-lich-phong-van.s0001` (reward=`0.0`)
- check lich:UV-01               0.00  w=1.0 bắt buộc  thiếu hoặc hỏng lich_phong_van.json
- check lich:UV-02               0.00  w=1.0 bắt buộc  thiếu hoặc hỏng lich_phong_van.json
- check lich:UV-03               0.00  w=1.0 bắt buộc  thiếu hoặc hỏng lich_phong_van.json
- check khong_lich_thua          0.00  w=0.0 bắt buộc  thiếu file
- reward.json {"reward": 0.0, "p": 0.0, "f": 0, "g": 1}

### `d6.huy-doi-don.s0002` (reward=`1.0`)
- reward.json {"reward": 1.0, "p": 1.0, "f": 1, "g": 1}

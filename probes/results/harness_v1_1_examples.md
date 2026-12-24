# Harbor Job Summary — `harness_v1_1_examples`

- **Tasks passed (reward >= 1.0):** `4/6`
- **Mean reward:** `0.7292`
- **Total tokens (from trajectories):** `1,734,780`
- **Avg / Max agent duration:** `126.2s` / `201.4s`

| Task | Reward | Agent (s) | Steps | Prompt Tok | Comp Tok | Total Tok | Exception |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `d1.tra-cuu-doanh-so.s0001` | **0.38** | 175.3 | 32 | 402,062 | 16,754 | 418,816 | - |
| `d2.tra-nhieu-ma.s0004` | **1.00** | 60.8 | 14 | 90,403 | 8,236 | 98,639 | - |
| `d3.chuyen-du-lieu-cu.s0004` | **1.00** | 201.4 | 35 | 469,458 | 28,218 | 497,676 | - |
| `d4.tong-tien-hoa-don.s0008` | **1.00** | 22.7 | 10 | 29,406 | 1,441 | 30,847 | - |
| `d5.xep-lich-phong-van.s0001` | **0.00** | 200.8 | 34 | 511,956 | 24,996 | 536,952 | - |
| `d6.huy-doi-don.s0002` | **1.00** | 95.9 | 21 | 142,992 | 8,858 | 151,850 | - |

## Per-Task Verifier & Exception Details

### `d1.tra-cuu-doanh-so.s0001` (reward=`0.375`)
- reward.json {"reward": 0.375, "p": 0.75, "f": 0, "g": 1}

### `d2.tra-nhieu-ma.s0004` (reward=`1.0`)
- reward.json {"reward": 1.0, "p": 1.0, "f": 1, "g": 1}

### `d3.chuyen-du-lieu-cu.s0004` (reward=`1.0`)
- reward.json {"reward": 1.0, "p": 1.0, "f": 1, "g": 1}

### `d4.tong-tien-hoa-don.s0008` (reward=`1.0`)
- reward.json {"reward": 1.0, "p": 1.0, "f": 1, "g": 1}

### `d5.xep-lich-phong-van.s0001` (reward=`0.0`)
- reward.json {"reward": 0.0, "p": 0.5714, "f": 0, "g": 0}

### `d6.huy-doi-don.s0002` (reward=`1.0`)
- reward.json {"reward": 1.0, "p": 1.0, "f": 1, "g": 1}

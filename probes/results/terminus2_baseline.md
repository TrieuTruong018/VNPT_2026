# Harbor Job Summary — `baseline_terminus2`

- **Tasks passed (reward >= 1.0):** `2/6`
- **Mean reward:** `1.0000`
- **Total tokens (from trajectories):** `722,407`
- **Avg / Max agent duration:** `138.6s` / `319.1s`

| Task | Reward | Agent (s) | Steps | Prompt Tok | Comp Tok | Total Tok | Exception |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `d1.tra-cuu-doanh-so.s0001` | **-** | 319.1 | 19 | 486,605 | 10,157 | 496,762 | `RuntimeError` |
| `d2.tra-nhieu-ma.s0004` | **1.00** | 55.3 | 10 | 35,843 | 2,981 | 38,824 | - |
| `d3.chuyen-du-lieu-cu.s0004` | **1.00** | 129.0 | 12 | 165,845 | 15,807 | 181,652 | - |
| `d4.tong-tien-hoa-don.s0008` | **-** | 50.9 | 4 | 4,560 | 609 | 5,169 | `RuntimeError` |
| `d5.xep-lich-phong-van.s0001` | **-** | - | 0 | 0 | 0 | 0 | `RuntimeError` |
| `d6.huy-doi-don.s0002` | **-** | - | 0 | 0 | 0 | 0 | `RuntimeError` |

## Per-Task Verifier & Exception Details

### `d1.tra-cuu-doanh-so.s0001` (reward=`None`)
- **Exception:** `RuntimeError` — Failed to detect Docker platform: failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine; check if the path is correct and if the daemon is running: open //./pipe/dockerDesktopLinuxEngine: The system cannot find th
- (no verifier summary lines found)

### `d2.tra-nhieu-ma.s0004` (reward=`1.0`)
- reward.json {"reward": 1.0, "p": 1.0, "f": 1, "g": 1}

### `d3.chuyen-du-lieu-cu.s0004` (reward=`1.0`)
- reward.json {"reward": 1.0, "p": 1.0, "f": 1, "g": 1}

### `d4.tong-tien-hoa-don.s0008` (reward=`None`)
- **Exception:** `RuntimeError` — Failed to detect Docker platform: failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine; check if the path is correct and if the daemon is running: open //./pipe/dockerDesktopLinuxEngine: The system cannot find th
- (no verifier summary lines found)

### `d5.xep-lich-phong-van.s0001` (reward=`None`)
- **Exception:** `RuntimeError` — Failed to detect Docker platform: failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine; check if the path is correct and if the daemon is running: open //./pipe/dockerDesktopLinuxEngine: The system cannot find th
- **Trajectory:** missing `agent/trajectory.json`
- (no verifier summary lines found)

### `d6.huy-doi-don.s0002` (reward=`None`)
- **Exception:** `RuntimeError` — Failed to detect Docker platform: failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine; check if the path is correct and if the daemon is running: open //./pipe/dockerDesktopLinuxEngine: The system cannot find th
- **Trajectory:** missing `agent/trajectory.json`
- (no verifier summary lines found)

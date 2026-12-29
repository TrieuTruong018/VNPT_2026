---
description: Reuse-first engineering guardrail for VNPT AI Track 2 (2026 Harbor Agentic Benchmark) — prefer mature OSS SDKs/patterns, native model tool-calling, and clean parallel PR workflow.
---

# VNPT AI Track 2 (2026) — Engineering Rules

## 1. Mandatory Reuse-First Principle

Before proposing or implementing any module in `track2_harness/`:

1. **Reuse existing libraries & Harbor primitives first:**
   - Use **`harbor==0.27.0`** (`BaseAgent`, `Terminus2.MODEL_CONNECTION`, `harbor.models.trajectories`, `harbor.utils.trajectory_validator`) directly — never re-implement the runner or ATIF schema.
   - Use **`openai.AsyncOpenAI`** directly with native `tools` (pattern from `krafton-ai/KIRA` & `phuryn/mini-harness`) — avoid bloated frameworks (LangGraph, OpenHands server) and fragile text-regex command parsing.
   - Reuse proven lightweight libraries (`pydantic`, `tenacity`, `pillow`, `pypdf`, stdlib `urllib.request`/`html.parser`/`re`/`json`).
2. **Exploit model capabilities — NO hardcoded domain pipelines:**
   - **Never** write brittle `if task.startswith("d1"): ...` rule trees.
   - Keep **5 universal composable tools** (`run_shell`, `inspect_image`, `gui_action`, `load_skill`, `finish_task`) + **6 concise L3 executable skills** (`track2_harness/skills/*.md`, `<600` tokens each, SkillsBench style).
   - Ground every design choice in our empirical probe & baseline (`docs/baseline_and_probe_report.md`):
     - **GUI coordinates:** All 3 models natively output **`0..1000` normalized coordinates** (`v-pro`: 6/6 hits, 2.8 px error). Harness converts deterministically via `norm_to_screen_px()`.
     - **Quota, rate limit & runtime (API v1.2, 24/12/2026 + Round 2 spec):**
       - **Round 1 (Public):** **200K TPM / 20 RPM** shared across `v-flash`/`v-swift`/`v-pro` (6:5:4 split: `v-flash` 80K/m & 60M/day, `v-swift` 66.7K/m & 50M/day, `v-pro` 53.3K/m & 40M/day = **150M/day**). **`v-pro` hits HTTP 429 on concurrent bursts** — route through `VProPacer` and wait into the next minute on 429.
       - **Round 2 (Private Test — 31/12/2026, `00:00–23:59`, max 3 submits, last counts):** Per-task quota **30 RPM / 300K TPM / 5 concurrent** (shared across 3 models); **`VNPTAI_MODELS` order is `v-flash,v-swift,v-pro`** (`model_connection.model_id = v-flash`); harness container is **offline `--read-only`** (writable only `/tmp` 1 GB, `/work` 1 GB `HOME`, `self.logs_dir`), `uid 65534`, 2 vCPU / 4 GB RAM; task container has **no internet (no PyPI/Debian)**; **GUI tasks must be solved strictly via screen/mouse/keyboard**.
     - **Observation masking:** Keep only the last 3–4 tool outputs and last 2–3 images verbatim; compact older context (>44K) via `v-flash` (128K context) to avoid 496K-token explosions seen in `terminus-2`.
     - **Stdlib-first inside task containers:** `track2-env-base` lacks `requests`, `openpyxl`, `fitz`, `PIL`, `tesseract`, `hexdump`.

## 2. Safety, Integrity & Git Workflow

- **NEVER modify** anything inside `data/kit/tasks/`, `data/kit/track2.json`, `data/kit/CHECKSUMS.json`, `data/kit/IMAGES.txt`, or `data/kit/RELEASE`.
- **NEVER commit or print** `.env`, `.env.team`, `api-keys.json`, or any API key. Keep `data/kit/` gitignored.
- **API/infra error handling (Round 1 vs Round 2):**
  - **Round 1 (`track2 batch run/resume`):** Let Harbor infrastructure errors (`ServiceUnavailableError`, `InternalServerError`, `APIConnectionError`, `RateLimitError`) bubble when retries are exhausted so `track2 batch resume` retries them free of charge.
  - **Round 2 (Private Test — 31/12/2026):** **BTC does NOT retry `429`, `5xx`, disconnects, or timeouts** — a harness exiting on an API error scores **0**. Before freezing the Round 2 Docker image, ensure bounded retry / next-minute wait / fallback handles transient gateway errors safely within the task timeout.
- **Git Branch & PR Rule:** Branch off `main` (`feat/<module>`), **never push directly to `main`**. Run `python -m pytest tests/ -v` before pushing, open a PR to `main`, and move your Trello card to ** PR Review**.
- **Archive note:** The legacy 2025 MCQ codebase is preserved on branch `archive/mcq-v1`.

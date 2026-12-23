---
description: Reuse-first engineering guardrail for VNPT AI Track 2 — prefer mature GitHub OSS repos, SDKs, plugins, and installed skills before writing custom code.
---

# VNPT AI Track 2 — Reuse-First Engineering Rule

## Mandatory Reuse-First Principle

Before proposing an architecture or implementing any feature, module, or utility in this repository:

1. **Check existing capabilities first:**
   - Reuse installed **plugins, MCP tools, and skills** whenever they cover the workflow.
   - Search for mature, well-maintained **open-source GitHub repositories / Python SDKs / libraries** (MIT / Apache-2.0 preferred) that solve the problem out of the box.
2. **Avoid reinventing commodity components:**
   - Do **not** build custom engines from scratch for standard concerns (agent orchestration, structured output validation, hybrid BM25/vector search, reranking, rate limiting/retries, sandboxed math/code execution, evaluation harnesses) when a proven lightweight OSS package exists.
   - Write custom code **only** for thin glue/adapters (e.g., VNPT API auth headers & URL routing, competition-specific I/O format `submission.csv` / `submission_time.csv`, domain-specific heuristics).
3. **Always present OSS options when proposing features:**
   - For every proposed module or capability, name the recommended GitHub repo/SDK/package, why it fits Track 2 constraints (Python/Docker CUDA 12.2, strict API quota, low per-sample latency), and what thin custom glue (if any) is still needed.
   - Verify compatibility with competition constraints (offline Docker execution, custom OpenAI-compatible VNPT endpoints, no heavy runtime bloat) before adopting a dependency.

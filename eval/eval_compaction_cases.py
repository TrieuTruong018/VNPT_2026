"""Objective 15-case `b0002` compaction retention evaluator (stdlib-only).

Owner: Trần Cẩm Tú (@trancamtu3518) — Issue #29 (`feat/sprint-conditional-critic-openpyxl`).

Bộ chấm công bằng, tái lập được trên đúng 15 case `b0002` (đồng bộ 100% với Issue #26 của Tâm)
để so sánh trực tiếp PR nén ngữ cảnh của Tâm vs bản Backup PR #25 của Lead trước khi chốt `b0003`.

Hỗ trợ cả 2 chế độ:
1. Offline / Mock / Pre-generated summaries (0 token API, chạy mượt trong pytest & audit):
   - Trích tự động 5 nhóm "sự thật neo" (anchor facts) từ các lượt trước khi nén của
     `trajectory.json`:
     (a) `business_ids`: mã nghiệp vụ / ID (`YC-100`, `HD-2026-01`, `GPKD`, `HDTT`, `CCNL`, ...)
     (b) `app_paths`: đường dẫn file nguồn `/app/...` và đích `/app/output/...`
     (c) `tmp_paths`: đường dẫn lưu output `/tmp/run_shell_...`
     (d) `empty_or_failed_pdfs`: file PDF đã biết rỗng / lỗi trích chữ / cần OCR
     (e) `http_endpoints`: endpoint `*.local` hoặc đường dẫn API/form thật đã thấy
   - Chấm % giữ lại từng nhóm & tổng thể, liệt kê rõ sự thật giữ được / bị rơi.
2. So sánh A/B 2 ứng viên (ví dụ `PR Tâm` vs `PR #25 Lead`):
   - Nhận 2 file JSON `{task_name: summary_text}` hoặc 2 thư mục job đã ghi sẵn tóm tắt trong
     `trajectory.json`, hoặc chạy 2 hàm compactor/summarizer cắm vào trực tiếp.
   - Xuất báo cáo bảng Markdown + JSON (`--out <prefix>` → `<prefix>.json` & `<prefix>.md`).

Usage:
    python -m eval.eval_compaction_cases data/kit/jobs/b0002 \
        --summaries-a probes/results/compaction_tam.json --name-a "PR Tam" \
        --summaries-b probes/results/compaction_lead.json --name-b "PR #25 Lead" \
        --out probes/results/compaction_eval_15
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import inspect
import json
import pathlib
import re
import sys
from collections.abc import Awaitable, Callable
from typing import Any

# Exact 15 `b0002` benchmark tasks synced with Issue #26 (Tâm) & Issue #29 (Tú)
DEFAULT_15_CASES: tuple[str, ...] = (
    "d1.dieu-chinh-ton-kho.s0100",
    "d1.dieu-chinh-ton-kho.s0105",
    "d2.max-theo-nhom.s0100",
    "d2.bang-cong-luong.s0100",
    "d2.duyet-thanh-toan-ncc.s0102",
    "d3.sua-cau-hinh.s0101",
    "d3.ra-soat-du-lieu-ca-nhan.s0100",
    "d3.don-thu-muc-chung.s0100",
    "d4.xem-tim-hoa-don.s0103",
    "d4.tong-theo-cua-hang.s0104",
    "d5.ho-so-du-thau.s0100",
    "d5.don-hang-b2b.s0101",
    "d5.doi-chieu-ba-ben.s0102",
    "d6.cong-tac-phi.s0103",
    "d6.ap-dung-ma-giam-gia.s0104",
)
MANDATORY_CASES: tuple[str, ...] = (
    "d3.sua-cau-hinh.s0101",
    "d5.ho-so-du-thau.s0100",
)

FACT_CATEGORIES: tuple[str, ...] = (
    "business_ids",
    "app_paths",
    "tmp_paths",
    "empty_or_failed_pdfs",
    "http_endpoints",
)

_BUSINESS_ID_RE = re.compile(
    r"(?<![A-Za-z0-9_/-])\b(?:[A-Z]{2,6}(?:[-_][A-Z0-9]{1,8}){1,3}|[A-Z]{2,4}\d{3,6})\b(?![A-Za-z0-9_-])"
)
_DOC_TYPE_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:GPKD|HDTT|CCNL|BCTC|HSKT|HSMT|HSDT|GCN|MST|CCCD|CMND|VAT|GTGT)(?![A-Za-z0-9_])"
)
_NOISE_CODES = frozenset(
    {
        "UTF-8",
        "UTF-16",
        "ISO-8859",
        "HTTP-1",
        "ATIF-V1",
        "NON-GUI",
        "X-WWW",
        "CONTENT-TYPE",
        "USER-AGENT",
        "SET-COOKIE",
        "CACHE-CONTROL",
        "ACCEPT-ENCODING",
        "PRE-FINISH",
        "PRE-COMMIT",
        "READ-ONLY",
        "STDERR",
        "STDOUT",
        "EXIT_CODE",
        "OUTPUT_FILES",
        "VERIFY_OK",
        "JSON_SHAPE",
        "NO_HEADER",
    }
)
_APP_PATH_RE = re.compile(r"/app(?:/[A-Za-z0-9._\-\u00C0-\u024F\u1E00-\u1EFF]+)+")
_TMP_SHELL_PATH_RE = re.compile(r"/tmp/run_shell_[A-Za-z0-9._-]+")
_PDF_PATH_RE = re.compile(r"(?:/app/[^\s'\"`<>(),;:]+\.pdf|[A-Za-z0-9._-]+\.pdf)", re.IGNORECASE)
_EMPTY_PDF_CUE_RE = re.compile(
    r"(?:0\s*(?:chars?|bytes?|ký tự|dòng|words?|text)|empty|rỗng|trống|scan(?:ned)?|no\s+text|"
    r"không\s+có\s+(?:chữ|text|nội dung)|failed\s+to\s+(?:read|extract)|pdftotext[^\n]{0,40}empty)",
    re.IGNORECASE,
)
_LOCAL_URL_RE = re.compile(
    r"https?://[a-z0-9-]+\.local(?::\d+)?(?:/[A-Za-z0-9._\-/%?=&]*)?",
    re.IGNORECASE,
)
_FORM_ACTION_RE = re.compile(
    r"""(?:action\s*=\s*['"]|(?:GET|POST|PUT|PATCH|DELETE)\s+)(/[A-Za-z0-9._\-/{}:%?=&]+)""",
    re.IGNORECASE,
)
_SUMMARY_BLOCK_RE = re.compile(
    r"\[(CONTEXT SUMMARY|WORKING SCRATCHPAD|PINNED FACTS)\]\n(.*?)\n\[/\1\]",
    re.DOTALL,
)


def _normalize_task_name(trial_dir: pathlib.Path, res_obj: dict[str, Any] | None = None) -> str:
    raw_task = (res_obj or {}).get("task_name") if isinstance(res_obj, dict) else None
    if raw_task:
        return str(raw_task).strip().split("/")[-1]
    prefix, sep, _ = trial_dir.name.rpartition("__")
    return prefix if (sep and prefix) else trial_dir.name


def _read_json(path: pathlib.Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        obj = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def discover_case_trials(
    job_dir: pathlib.Path,
    cases: tuple[str, ...] | list[str] = DEFAULT_15_CASES,
) -> dict[str, pathlib.Path]:
    """Map requested task names to their trial directories inside `job_dir`."""
    wanted = set(cases)
    found: dict[str, pathlib.Path] = {}
    if not job_dir.is_dir():
        return found
    for td in sorted(p for p in job_dir.iterdir() if p.is_dir() and not p.name.startswith(".")):
        res_obj = _read_json(td / "result.json")
        tname = _normalize_task_name(td, res_obj)
        if tname in wanted and tname not in found:
            found[tname] = td
    return found


def find_compaction_cutoff_index(steps: list[dict[str, Any]]) -> int:
    """Return the step index right before the first compaction event (or ~70% of agent steps)."""
    prev_pt: int | None = None
    agent_indices: list[int] = []
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        source = str(step.get("source") or "")
        extra = step.get("extra") if isinstance(step.get("extra"), dict) else {}
        if extra.get("compaction") or extra.get("context_summary") or extra.get("working_scratchpad"):
            return max(1, idx)
        if source == "agent":
            agent_indices.append(idx)
            metrics = step.get("metrics") if isinstance(step.get("metrics"), dict) else {}
            pt = metrics.get("prompt_tokens")
            if isinstance(pt, int) and not isinstance(pt, bool) and pt > 0:
                if prev_pt is not None and prev_pt >= 15_000 and pt <= prev_pt * 0.70:
                    return max(1, idx)
                prev_pt = pt
    if not agent_indices:
        return len(steps)
    split_pos = max(1, int(len(agent_indices) * 0.70))
    return agent_indices[min(split_pos, len(agent_indices) - 1)]


def _step_texts(step: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    msg = step.get("message")
    if isinstance(msg, str) and msg.strip():
        texts.append(msg)
    for tc in step.get("tool_calls") or []:
        if not isinstance(tc, dict):
            continue
        args = tc.get("arguments")
        if isinstance(args, dict):
            for v in args.values():
                if isinstance(v, str) and v.strip():
                    texts.append(v)
        elif isinstance(args, str) and args.strip():
            texts.append(args)
    obs = step.get("observation")
    if isinstance(obs, dict):
        for item in obs.get("results") or []:
            if isinstance(item, dict):
                c = item.get("content")
                if isinstance(c, str) and c.strip():
                    texts.append(c)
    return texts


def extract_anchor_facts(
    steps: list[dict[str, Any]],
    *,
    cutoff_index: int | None = None,
    max_per_category: int = 25,
) -> dict[str, list[str]]:
    """Deterministically extract anchor facts from pre-compaction ATIF steps."""
    limit = len(steps) if cutoff_index is None else max(0, min(len(steps), cutoff_index))
    pre_steps = [s for s in steps[:limit] if isinstance(s, dict)]

    business_ids: list[str] = []
    app_paths: list[str] = []
    tmp_paths: list[str] = []
    empty_pdfs: list[str] = []
    http_endpoints: list[str] = []

    seen_ids: set[str] = set()
    seen_app: set[str] = set()
    seen_tmp: set[str] = set()
    seen_pdf: set[str] = set()
    seen_ep: set[str] = set()

    def _add(bucket: list[str], seen: set[str], val: str) -> None:
        v = val.strip().rstrip(".,;:'\")]}|")
        if not v or v in seen or len(bucket) >= max_per_category:
            return
        seen.add(v)
        bucket.append(v)

    for step in pre_steps:
        source = str(step.get("source") or "")
        if source == "system":
            continue
        for text in _step_texts(step):
            for m in _BUSINESS_ID_RE.findall(text):
                if m in _NOISE_CODES or m.startswith("HTTP"):
                    continue
                # Require at least one digit to avoid generic ALL-CAPS English headers
                if any(ch.isdigit() for ch in m):
                    _add(business_ids, seen_ids, m)
            for code in _DOC_TYPE_CODE_RE.findall(text):
                _add(business_ids, seen_ids, code)

            for p in _APP_PATH_RE.findall(text):
                if p in ("/app", "/app/output"):
                    continue
                _add(app_paths, seen_app, p)

            for tp in _TMP_SHELL_PATH_RE.findall(text):
                _add(tmp_paths, seen_tmp, tp)

            for line in text.splitlines():
                if _EMPTY_PDF_CUE_RE.search(line):
                    for pdf in _PDF_PATH_RE.findall(line):
                        _add(empty_pdfs, seen_pdf, pdf)

            for url in _LOCAL_URL_RE.findall(text):
                cleaned = url.rstrip(".,;:'\")]}|")
                if "gui.local" in cleaned.lower():
                    continue
                _add(http_endpoints, seen_ep, cleaned)
            for ep in _FORM_ACTION_RE.findall(text):
                cleaned_ep = ep.rstrip(".,;:'\")]}|")
                if cleaned_ep.startswith(("/app", "/tmp", "/etc", "/usr")):
                    continue
                _add(http_endpoints, seen_ep, cleaned_ep)

    return {
        "business_ids": business_ids,
        "app_paths": app_paths,
        "tmp_paths": tmp_paths,
        "empty_or_failed_pdfs": empty_pdfs,
        "http_endpoints": http_endpoints,
    }


def extract_recorded_summary_from_trajectory(traj: dict[str, Any]) -> str:
    """Extract recorded compaction summary text from a trajectory (if present)."""
    chunks: list[str] = []
    fm_extra = (traj.get("final_metrics") or {}).get("extra") or {}
    if isinstance(fm_extra, dict):
        for key in ("latest_scratchpad", "compaction_summary", "context_summary", "pinned_facts"):
            val = fm_extra.get(key)
            if isinstance(val, str) and val.strip():
                chunks.append(val.strip())
    for step in traj.get("steps") or []:
        if not isinstance(step, dict):
            continue
        extra = step.get("extra") if isinstance(step.get("extra"), dict) else {}
        if extra.get("compaction") or extra.get("context_summary") or extra.get("working_scratchpad"):
            msg = str(step.get("message") or "").strip()
            if msg:
                chunks.append(msg)
        for key in ("summary", "scratchpad", "compaction_summary", "pinned_facts"):
            val = extra.get(key)
            if isinstance(val, str) and val.strip():
                chunks.append(val.strip())
        msg_str = str(step.get("message") or "")
        for _tag, body in _SUMMARY_BLOCK_RE.findall(msg_str):
            if body.strip():
                chunks.append(body.strip())
    # Deduplicate while preserving order
    deduped = list(dict.fromkeys(chunks))
    return "\n\n".join(deduped)


def reconstruct_pre_compaction_messages(
    traj: dict[str, Any],
    *,
    cutoff_index: int | None = None,
) -> list[dict[str, Any]]:
    """Convert pre-compaction ATIF steps into OpenAI-style `messages` for live/mock compaction."""
    steps = [s for s in (traj.get("steps") or []) if isinstance(s, dict)]
    limit = find_compaction_cutoff_index(steps) if cutoff_index is None else cutoff_index
    messages: list[dict[str, Any]] = []
    for idx, step in enumerate(steps[:limit], start=1):
        source = str(step.get("source") or "")
        text = str(step.get("message") or "")
        if source == "system":
            messages.append({"role": "system", "content": text})
        elif source == "user":
            messages.append({"role": "user", "content": text})
        elif source == "agent":
            tcs = step.get("tool_calls") or []
            if tcs:
                openai_tcs = []
                for tc_i, tc in enumerate(tcs):
                    if not isinstance(tc, dict):
                        continue
                    cid = str(tc.get("tool_call_id") or f"call_{idx}_{tc_i}")
                    fname = str(tc.get("function_name") or "")
                    args = tc.get("arguments")
                    args_str = args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)
                    openai_tcs.append(
                        {
                            "id": cid,
                            "type": "function",
                            "function": {"name": fname, "arguments": args_str},
                        }
                    )
                messages.append(
                    {
                        "role": "assistant",
                        "content": text or None,
                        "tool_calls": openai_tcs,
                    }
                )
                obs_results = (step.get("observation") or {}).get("results") or []
                for tc_i, tc in enumerate(openai_tcs):
                    obs_text = ""
                    if tc_i < len(obs_results) and isinstance(obs_results[tc_i], dict):
                        obs_text = str(obs_results[tc_i].get("content") or "")
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": obs_text,
                        }
                    )
            else:
                messages.append({"role": "assistant", "content": text})
    return messages


def _fact_present(fact: str, summary_lower: str, category: str) -> bool:
    needle = fact.strip().lower()
    if not needle:
        return False
    if needle in summary_lower:
        return True
    # For paths/PDFs, also accept exact basename match when path prefix was shortened
    if category in ("app_paths", "empty_or_failed_pdfs"):
        base = needle.rsplit("/", 1)[-1]
        if len(base) >= 5 and base in summary_lower:
            return True
    # For local URLs, accept host+path without scheme/port
    if category == "http_endpoints" and "://" in needle:
        without_scheme = needle.split("://", 1)[1]
        if without_scheme in summary_lower:
            return True
        slash_idx = without_scheme.find("/")
        if slash_idx != -1:
            path_only = without_scheme[slash_idx:]
            if len(path_only) >= 4 and path_only in summary_lower:
                return True
    return False


def score_summary_retention(
    anchor_facts: dict[str, list[str]],
    summary_text: str,
) -> dict[str, Any]:
    """Score what percentage of anchor facts are retained inside `summary_text`."""
    summary_lower = (summary_text or "").lower()
    by_category: dict[str, dict[str, Any]] = {}
    total_facts = 0
    total_matched = 0
    all_dropped: list[str] = []

    for cat in FACT_CATEGORIES:
        facts = list(anchor_facts.get(cat) or [])
        matched = [f for f in facts if _fact_present(f, summary_lower, cat)]
        dropped = [f for f in facts if f not in matched]
        n = len(facts)
        m = len(matched)
        total_facts += n
        total_matched += m
        all_dropped.extend(f"{cat}:{item}" for item in dropped)
        by_category[cat] = {
            "total": n,
            "matched": m,
            "retention_pct": round((m / n) * 100.0, 1) if n else None,
            "matched_facts": matched,
            "dropped_facts": dropped,
        }

    overall_pct = round((total_matched / total_facts) * 100.0, 1) if total_facts else 100.0
    return {
        "total_facts": total_facts,
        "matched_facts": total_matched,
        "retention_pct": overall_pct,
        "summary_chars": len(summary_text or ""),
        "by_category": by_category,
        "dropped_sample": all_dropped[:12],
    }


def _load_callable(import_path: str) -> Callable[..., Any]:
    mod_name, sep, attr_name = import_path.partition(":")
    if not sep or not mod_name or not attr_name:
        raise ValueError(f"Expected 'module:callable' import path, got {import_path!r}")
    mod = importlib.import_module(mod_name)
    fn = getattr(mod, attr_name)
    if not callable(fn):
        raise TypeError(f"{import_path!r} is not callable")
    return fn


async def _invoke_summarizer(
    fn: Callable[..., Any],
    task_name: str,
    messages: list[dict[str, Any]],
    traj: dict[str, Any],
) -> str:
    sig = inspect.signature(fn)
    params = list(sig.parameters.values())
    if len(params) >= 3:
        res = fn(task_name, messages, traj)
    elif len(params) == 2:
        res = fn(task_name, messages)
    else:
        res = fn(messages)
    if inspect.isawaitable(res):
        res = await res
    return str(res or "")


def evaluate_candidate_on_job(
    job_dir: pathlib.Path,
    *,
    candidate_name: str,
    summaries_map: dict[str, str] | None = None,
    candidate_job_dir: pathlib.Path | None = None,
    summarizer_fn: Callable[..., Any] | None = None,
    cases: tuple[str, ...] | list[str] = DEFAULT_15_CASES,
) -> dict[str, Any]:
    """Evaluate a single compaction candidate across the requested `b0002` cases."""
    base_trials = discover_case_trials(job_dir, cases)
    cand_trials = discover_case_trials(candidate_job_dir, cases) if candidate_job_dir else {}
    summaries_map = summaries_map or {}

    case_results: list[dict[str, Any]] = []
    missing_cases: list[str] = []
    cat_totals: dict[str, list[int]] = {c: [0, 0] for c in FACT_CATEGORIES}  # [matched, total]

    for task_name in cases:
        td = base_trials.get(task_name)
        if td is None:
            missing_cases.append(task_name)
            continue
        traj = _read_json(td / "agent" / "trajectory.json")
        if traj is None:
            missing_cases.append(task_name)
            continue

        steps = [s for s in (traj.get("steps") or []) if isinstance(s, dict)]
        cutoff = find_compaction_cutoff_index(steps)
        anchors = extract_anchor_facts(steps, cutoff_index=cutoff)

        summary_text = ""
        source_kind = "none"
        if task_name in summaries_map:
            summary_text = str(summaries_map[task_name] or "")
            source_kind = "summaries_map"
        elif summarizer_fn is not None:
            msgs = reconstruct_pre_compaction_messages(traj, cutoff_index=cutoff)
            summary_text = asyncio.run(_invoke_summarizer(summarizer_fn, task_name, msgs, traj))
            source_kind = "callable"
        elif task_name in cand_trials:
            cand_traj = _read_json(cand_trials[task_name] / "agent" / "trajectory.json")
            if cand_traj is not None:
                summary_text = extract_recorded_summary_from_trajectory(cand_traj)
                source_kind = "candidate_job_dir"
        else:
            summary_text = extract_recorded_summary_from_trajectory(traj)
            source_kind = "base_trajectory"

        scored = score_summary_retention(anchors, summary_text)
        for cat in FACT_CATEGORIES:
            cinfo = scored["by_category"][cat]
            cat_totals[cat][0] += int(cinfo["matched"])
            cat_totals[cat][1] += int(cinfo["total"])

        case_results.append(
            {
                "task_name": task_name,
                "mandatory": task_name in MANDATORY_CASES,
                "cutoff_step_index": cutoff,
                "source_kind": source_kind,
                "anchor_facts": anchors,
                **scored,
            }
        )

    evaluated_n = len(case_results)
    sum_matched = sum(c["matched_facts"] for c in case_results)
    sum_total = sum(c["total_facts"] for c in case_results)
    micro_pct = round((sum_matched / sum_total) * 100.0, 1) if sum_total else 0.0
    macro_pct = (
        round(sum(c["retention_pct"] for c in case_results) / evaluated_n, 1)
        if evaluated_n
        else 0.0
    )
    avg_chars = (
        round(sum(c["summary_chars"] for c in case_results) / evaluated_n, 1)
        if evaluated_n
        else 0.0
    )
    by_category_agg = {
        cat: {
            "matched": cat_totals[cat][0],
            "total": cat_totals[cat][1],
            "retention_pct": round((cat_totals[cat][0] / cat_totals[cat][1]) * 100.0, 1)
            if cat_totals[cat][1]
            else None,
        }
        for cat in FACT_CATEGORIES
    }

    return {
        "candidate_name": candidate_name,
        "evaluated_cases": evaluated_n,
        "requested_cases": len(cases),
        "missing_cases": missing_cases,
        "total_anchor_facts": sum_total,
        "total_matched_facts": sum_matched,
        "micro_retention_pct": micro_pct,
        "macro_retention_pct": macro_pct,
        "avg_summary_chars": avg_chars,
        "by_category": by_category_agg,
        "cases": case_results,
    }


def compare_compaction_candidates(
    report_a: dict[str, Any],
    report_b: dict[str, Any],
) -> dict[str, Any]:
    """Compare two compaction evaluation reports case-by-case and declare an objective winner."""
    map_a = {c["task_name"]: c for c in report_a.get("cases") or []}
    map_b = {c["task_name"]: c for c in report_b.get("cases") or []}
    ordered_tasks = list(dict.fromkeys([*map_a.keys(), *map_b.keys()]))

    per_case: list[dict[str, Any]] = []
    wins_a = wins_b = ties = 0
    for task in ordered_tasks:
        ca = map_a.get(task)
        cb = map_b.get(task)
        pct_a = ca["retention_pct"] if ca else None
        pct_b = cb["retention_pct"] if cb else None
        delta = round(pct_a - pct_b, 1) if (pct_a is not None and pct_b is not None) else None
        if delta is None:
            winner = "N/A"
        elif delta > 0.05:
            winner = report_a["candidate_name"]
            wins_a += 1
        elif delta < -0.05:
            winner = report_b["candidate_name"]
            wins_b += 1
        else:
            winner = "TIE"
            ties += 1
        per_case.append(
            {
                "task_name": task,
                "mandatory": task in MANDATORY_CASES,
                "total_facts": (ca or cb or {}).get("total_facts", 0),
                "a_retention_pct": pct_a,
                "b_retention_pct": pct_b,
                "delta_a_minus_b": delta,
                "a_chars": ca["summary_chars"] if ca else 0,
                "b_chars": cb["summary_chars"] if cb else 0,
                "winner": winner,
                "a_dropped_sample": ca["dropped_sample"] if ca else [],
                "b_dropped_sample": cb["dropped_sample"] if cb else [],
            }
        )

    micro_delta = round(report_a["micro_retention_pct"] - report_b["micro_retention_pct"], 1)
    macro_delta = round(report_a["macro_retention_pct"] - report_b["macro_retention_pct"], 1)
    if micro_delta > 0.05:
        overall_winner = report_a["candidate_name"]
    elif micro_delta < -0.05:
        overall_winner = report_b["candidate_name"]
    else:
        overall_winner = "TIE"

    return {
        "name_a": report_a["candidate_name"],
        "name_b": report_b["candidate_name"],
        "report_a": report_a,
        "report_b": report_b,
        "summary": {
            "overall_winner": overall_winner,
            "micro_delta_a_minus_b": micro_delta,
            "macro_delta_a_minus_b": macro_delta,
            "wins_a": wins_a,
            "wins_b": wins_b,
            "ties": ties,
        },
        "per_case": per_case,
    }


def render_compaction_eval_markdown(payload: dict[str, Any]) -> str:
    """Render either a single-candidate report or an A/B comparison report to Markdown."""
    if "report_a" in payload and "report_b" in payload:
        ra = payload["report_a"]
        rb = payload["report_b"]
        na = payload["name_a"]
        nb = payload["name_b"]
        s = payload["summary"]
        lines = [
            f"# Compaction Retention Evaluation (15 Cases `b0002`): `{na}` vs `{nb}`",
            "",
            "## 1. Tổng quan so sánh",
            "",
            f"| Chỉ số | `{na}` | `{nb}` | Chênh lệch (`A - B`) |",
            "| :--- | :---: | :---: | :---: |",
            f"| Số case đã chấm | {ra['evaluated_cases']}/{ra['requested_cases']} | {rb['evaluated_cases']}/{rb['requested_cases']} | — |",
            f"| Micro Retention (%) | **{ra['micro_retention_pct']:.1f}%** ({ra['total_matched_facts']}/{ra['total_anchor_facts']}) | **{rb['micro_retention_pct']:.1f}%** ({rb['total_matched_facts']}/{rb['total_anchor_facts']}) | **{s['micro_delta_a_minus_b']:+.1f}pp** |",
            f"| Macro Retention (%) | {ra['macro_retention_pct']:.1f}% | {rb['macro_retention_pct']:.1f}% | {s['macro_delta_a_minus_b']:+.1f}pp |",
            f"| Độ dài tóm tắt TB (chars) | {ra['avg_summary_chars']:.0f} | {rb['avg_summary_chars']:.0f} | {ra['avg_summary_chars'] - rb['avg_summary_chars']:+.0f} |",
            f"| Thắng / Thua / Hòa | {s['wins_a']} | {s['wins_b']} | Hòa {s['ties']} (Winner: **{s['overall_winner']}**) |",
            "",
            "## 2. Tỷ lệ giữ lại theo 5 nhóm sự thật neo",
            "",
            f"| Nhóm sự thật | `{na}` | `{nb}` |",
            "| :--- | :---: | :---: |",
        ]
        for cat in FACT_CATEGORIES:
            ca = ra["by_category"][cat]
            cb = rb["by_category"][cat]
            va = f"{ca['retention_pct']:.1f}% ({ca['matched']}/{ca['total']})" if ca["retention_pct"] is not None else "N/A (0)"
            vb = f"{cb['retention_pct']:.1f}% ({cb['matched']}/{cb['total']})" if cb["retention_pct"] is not None else "N/A (0)"
            lines.append(f"| `{cat}` | {va} | {vb} |")

        lines.extend(
            [
                "",
                "## 3. Kết quả chi tiết từng case",
                "",
                f"| Task | Facts | `{na}` | `{nb}` | Delta | Winner |",
                "| :--- | :---: | :---: | :---: | :---: | :--- |",
            ]
        )
        for row in payload["per_case"]:
            star = " *(bắt buộc)*" if row["mandatory"] else ""
            pa = f"{row['a_retention_pct']:.1f}%" if row["a_retention_pct"] is not None else "N/A"
            pb = f"{row['b_retention_pct']:.1f}%" if row["b_retention_pct"] is not None else "N/A"
            dt = f"{row['delta_a_minus_b']:+.1f}pp" if row["delta_a_minus_b"] is not None else "N/A"
            lines.append(f"| `{row['task_name']}`{star} | {row['total_facts']} | {pa} | {pb} | {dt} | `{row['winner']}` |")
        return "\n".join(lines) + "\n"

    # Single-candidate report
    r = payload
    lines = [
        f"# Compaction Retention Evaluation (15 Cases `b0002`): `{r['candidate_name']}`",
        "",
        f"- **Case đã chấm:** `{r['evaluated_cases']}/{r['requested_cases']}`",
        f"- **Micro Retention:** **`{r['micro_retention_pct']:.1f}%`** (`{r['total_matched_facts']}/{r['total_anchor_facts']}` sự thật neo)",
        f"- **Macro Retention:** `{r['macro_retention_pct']:.1f}%` | **Độ dài TB:** `{r['avg_summary_chars']:.0f}` chars",
        "",
        "| Task | Facts | Matched | Retention % | Dropped Sample |",
        "| :--- | :---: | :---: | :---: | :--- |",
    ]
    for c in r.get("cases") or []:
        star = " *(bắt buộc)*" if c["mandatory"] else ""
        dropped = ", ".join(c["dropped_sample"][:4]) or "-"
        lines.append(
            f"| `{c['task_name']}`{star} | {c['total_facts']} | {c['matched_facts']} | {c['retention_pct']:.1f}% | {dropped} |"
        )
    return "\n".join(lines) + "\n"


def _load_summaries_json(path: pathlib.Path | None) -> dict[str, str]:
    if path is None:
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Summaries JSON must be an object mapping task_name -> summary: {path}")
    return {str(k): str(v) for k, v in raw.items()}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(
        description="Evaluate compaction anchor-fact retention on the 15 benchmark b0002 cases."
    )
    ap.add_argument("job_dir", type=pathlib.Path, help="Base job directory (e.g. data/kit/jobs/b0002)")
    ap.add_argument("--name-a", default="candidate_a", help="Label for candidate A (e.g. PR Tam)")
    ap.add_argument("--summaries-a", type=pathlib.Path, default=None, help="JSON mapping task -> summary for A")
    ap.add_argument("--job-a", type=pathlib.Path, default=None, help="Job dir with recorded summaries for A")
    ap.add_argument("--callable-a", default=None, help="Import path 'module:fn' producing summary for A")
    ap.add_argument("--name-b", default=None, help="Label for candidate B (e.g. PR #25 Lead)")
    ap.add_argument("--summaries-b", type=pathlib.Path, default=None, help="JSON mapping task -> summary for B")
    ap.add_argument("--job-b", type=pathlib.Path, default=None, help="Job dir with recorded summaries for B")
    ap.add_argument("--callable-b", default=None, help="Import path 'module:fn' producing summary for B")
    ap.add_argument("--cases", nargs="*", default=None, help="Optional subset of task names (defaults to 15 b0002 cases)")
    ap.add_argument("--out", type=pathlib.Path, default=None, help="Output prefix (writes <prefix>.json and <prefix>.md)")
    args = ap.parse_args()

    cases = tuple(args.cases) if args.cases else DEFAULT_15_CASES
    fn_a = _load_callable(args.callable_a) if args.callable_a else None
    report_a = evaluate_candidate_on_job(
        args.job_dir,
        candidate_name=args.name_a,
        summaries_map=_load_summaries_json(args.summaries_a),
        candidate_job_dir=args.job_a,
        summarizer_fn=fn_a,
        cases=cases,
    )

    has_b = any(x is not None for x in (args.name_b, args.summaries_b, args.job_b, args.callable_b))
    if has_b:
        fn_b = _load_callable(args.callable_b) if args.callable_b else None
        report_b = evaluate_candidate_on_job(
            args.job_dir,
            candidate_name=args.name_b or "candidate_b",
            summaries_map=_load_summaries_json(args.summaries_b),
            candidate_job_dir=args.job_b,
            summarizer_fn=fn_b,
            cases=cases,
        )
        payload: dict[str, Any] = compare_compaction_candidates(report_a, report_b)
    else:
        payload = report_a

    md = render_compaction_eval_markdown(payload)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.with_suffix(".json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        args.out.with_suffix(".md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Offline Forensic Triage Report for Harbor / track2 job directories (0 token, 0 Docker).

Owner: Trần Cẩm Tú (@trancamtu3518) — branch: feat/eval-triage-v3

Chạy hoàn toàn offline (chỉ dùng Python stdlib) trên thư mục job thực tế (ví dụ
`data/kit/jobs/b0002`) để phát hiện sớm lỗi Nhóm A (timeout, spike, loop, ma sát GUI/HTTP)
và cờ rủi ro Nhóm B trên các task `finished=True` trước khi dùng 1/5 lượt nộp portal/ngày.

Usage:
    python -m eval.triage_job data/kit/jobs/b0002
    python -m eval.triage_job data/kit/jobs/b0002 --out probes/results/triage_b0002
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import math
import pathlib
import re
import sys
import urllib.parse
from typing import Any

TOKEN_BUDGET = 150_000_000
DEFAULT_SPIKE_GAP_SEC = 45.0
DEFAULT_API_TIMEOUT_SEC = 530.0
DOMAIN_ORDER = ("d1", "d2", "d3", "d4", "d5", "d6", "other")
GUI_MODE_ORDER = ("none", "http", "x11")
TIER_ORDER = ("v-flash", "v-swift", "v-pro")

GROUP_A_FLAG_LABELS = {
    "api_timeout_ge_530s": "APITimeoutError >= 530s",
    "agent_timeout": "AgentTimeout / time_budget",
    "soft_timeout_ge_530s": "Soft timeout >= 530s (unfinished)",
    "step_spike_ge_45s": "Step gap spike >= 45s",
    "repeated_tool_loop": "Lặp turn / tool signature",
    "duplicate_output": "DUPLICATE OUTPUT",
    "curl_52": "curl: (52) empty reply",
    "http_404": "HTTP 404 Not Found (endpoint chết / sai URL)",
    "http_400_dy": "HTTP 400 scroll dy",
    "screen_unchanged": "WARN: screen unchanged",
    "oscillation_loop": "WARN: oscillation loop",
}

GROUP_B_FLAG_LABELS = {
    "audit_false": "finished=True nhưng pre_finish_audit_used=False",
    "double_finish_task": "Gọi >= 2 finish_task trong cùng 1 turn",
    "zero_post_mutation": "0 POST thực thi (nghi sót HTTP mutation)",
    "suspected_duplicate_post": "Nghi trùng HTTP POST/mutation cùng đích",
    "output_files_zero": "OUTPUT_FILES=0 khi chốt finish_task",
}

_DOMAIN_RE = re.compile(r"^(d[1-6])(?:\b|[._-])")
_GUI_MODE_RE = re.compile(r"\bgui_mode=(none|x11|http)\b", re.IGNORECASE)
_SERVICES_RE = re.compile(r"\breachable_services=\[(.*?)\]", re.IGNORECASE)
_SESSION_TRUE_RE = re.compile(r"\bsession_cookie=True\b", re.IGNORECASE)
_OUTPUT_FILES_ZERO_RE = re.compile(r"\bOUTPUT_FILES=0\b")
_DUPLICATE_OUTPUT_RE = re.compile(r"\[DUPLICATE OUTPUT:", re.IGNORECASE)
_CURL_52_RE = re.compile(r"curl:\s*\(52\)", re.IGNORECASE)
_HTTP_404_RE = re.compile(
    r"(?:http[/\s]*(?:error\s*)?404\b|status[=:\s]*404\b|\b404\s+not\s+found\b|\"status\"\s*:\s*404\b)",
    re.IGNORECASE,
)
_HTTP_400_RE = re.compile(r"(?:http[/\s]*(?:error\s*)?400|status[=:\s]*400|\b400\s+bad\s+request\b)", re.IGNORECASE)
_HTTP_400_DY_RE = re.compile(
    r"(?:(?:http[/\s]*|status[=:\s]*|error\s*)?400\b.{0,200}\bdy\b"
    r"|\bdy\b.{0,200}(?:http[/\s]*|status[=:\s]*|error\s*)?400\b)",
    re.IGNORECASE | re.DOTALL,
)
_SCREEN_UNCHANGED_RE = re.compile(r"WARN:\s*screen unchanged", re.IGNORECASE)
_OSCILLATION_LOOP_RE = re.compile(r"oscillation loop", re.IGNORECASE)

# Non-GUI HTTP mutation detection patterns (aligned with track2_harness.agent)
_HTTP_MUTATION_RE = re.compile(
    r"(?:"
    r"\bcurl\b[^\n]*(?:-X\s*(?:POST|PUT|PATCH|DELETE)\b|--request(?:=|\s+)(?:POST|PUT|PATCH|DELETE)\b"
    r"|(?:\s|^)(?:-d|--data(?:-(?:raw|binary|urlencode))?|-F|--form)(?:\s|=))"
    r"|\brequests\.(?:post|put|patch|delete)\s*\("
    r"|\bhttpx\.(?:post|put|patch|delete)\s*\("
    r"|\b(?:method|METHOD)\s*=\s*['\"](?:POST|PUT|PATCH|DELETE)['\"]"
    r"|\bRequest\s*\([^\n]*\bdata\s*="
    r"|\.request\s*\(\s*['\"](?:POST|PUT|PATCH|DELETE)['\"]"
    r"|\bsmtplib\b|\bsendmail\b"
    r")",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://[^\s'\"`<>()]+", re.IGNORECASE)
_LITERAL_API_PATH_RE = re.compile(
    r"(?:['\"`]|\{[^}]+\})(/[A-Za-z0-9_.\-/{}:%]+)"
)
_FS_PATH_PREFIXES = (
    "/app",
    "/tmp",
    "/etc",
    "/usr",
    "/var",
    "/bin",
    "/dev",
    "/proc",
    "/root",
    "/home",
    "/opt",
    "/lib",
)
_METHOD_RE = re.compile(
    r"(?:-X\s*|--request(?:=|\s+)|method\s*=\s*['\"]|\.request\s*\(\s*['\"]|\b(?:requests|httpx)\.)"
    r"(POST|PUT|PATCH|DELETE)\b",
    re.IGNORECASE,
)
_NON_GUI_SERVICE_RE = re.compile(r"\b(?:shop|erp|mail|hr|crm|finance|portal)\.local\b", re.IGNORECASE)
_MUTATION_INTENT_RE = re.compile(
    r"(?:"
    r"\b(?:POST|PUT|PATCH|DELETE)\b"
    r"|hoàn tiền|mã giảm giá|áp dụng|duyệt|phê duyệt|từ chối|hủy đơn|cập nhật"
    r"|điều chỉnh|nhập kho|xuất kho|tạo đơn|gửi email|gửi mail|trả lời email"
    r"|chuyển trạng thái|xác nhận đơn|xóa|thêm mới"
    r"|\b(?:refund|approve|reject|update|cancel|create|apply|submit|delete|send\s+email)\b"
    r")",
    re.IGNORECASE,
)
_ENV_SECTION_SPLIT_RE = re.compile(
    r"===\s*(?:ẢNH CHỤP MÔI TRƯỜNG|ENVIRONMENT)\b",
    re.IGNORECASE,
)
_OUTPUT_DIR_INTENT_RE = re.compile(r"/app/output(?:/|\b)", re.IGNORECASE)
_NO_OUTPUT_FILE_RE = re.compile(
    r"(?:"
    r"không\s+(?:cần|phải|yêu cầu|được)\s+(?:ghi|tạo|xuất|lưu)\s+(?:bất\s+kỳ\s+)?(?:file|tệp)[^\n.]{0,80}/app/output"
    r"|(?:việc\s+)?ghi\s+(?:file|tệp)\s+ra\s+đĩa[^\n.]{0,120}/app/output[^\n.]{0,80}(?:không\s+(?:được\s+)?(?:tính|chấm)|vô\s+hiệu|không\s+cần\s+ghi)"
    r"|không\s+(?:cần|yêu cầu)\s+(?:tạo|ghi|xuất)\s+(?:bất\s+kỳ\s+)?(?:file|tệp)\s+(?:đầu ra|nào)"
    r"|(?:do\s+not|no\s+need\s+to)\s+(?:write|create|save)\s+(?:any\s+)?files?\s+(?:to|in)\s+/app/output"
    r")",
    re.IGNORECASE,
)
_OUTPUT_FILE_INTENT_RE = re.compile(
    r"(?:"
    r"(?:lưu|ghi|xuất|tạo|viết|nộp|chép|save|write|export|create|output|generate)"
    r"[^\n.]{0,100}"
    r"(?:/app/output|\.(?:xlsx|xlsm|csv|tsv|json|jsonl|txt|md|pdf|docx|xml|html|zip)\b)"
    r"|(?:file|tệp|báo cáo|kết quả)\s+(?:đầu ra|output)"
    r")",
    re.IGNORECASE,
)


def extract_domain(task_name: str) -> str:
    """Extract Track 2 domain prefix (`d1`..`d6`) from a task name."""
    match = _DOMAIN_RE.match(task_name.strip().lower())
    return match.group(1) if match else "other"


def _normalize_tier(model_name: str | None) -> str | None:
    if not model_name:
        return None
    low = str(model_name).lower()
    if "flash" in low:
        return "v-flash"
    if "swift" in low:
        return "v-swift"
    if "pro" in low:
        return "v-pro"
    return None


def _parse_iso_ts(raw: Any) -> dt.datetime | None:
    if not raw:
        return None
    try:
        return dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    rank = (pct / 100.0) * (len(xs) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return xs[lo]
    return xs[lo] + (xs[hi] - xs[lo]) * (rank - lo)


def _read_json_safe(path: pathlib.Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.is_file():
        return None, "missing"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        obj = json.loads(text)
    except OSError as exc:
        return None, f"unreadable: {exc}"
    except Exception as exc:
        return None, f"corrupt_json: {exc}"
    if not isinstance(obj, dict):
        return None, "invalid_shape"
    return obj, None


def _extract_duration_from_result(res: dict[str, Any] | None) -> float | None:
    if not isinstance(res, dict):
        return None
    section = res.get("agent_execution") or {}
    if isinstance(section, dict):
        t0 = _parse_iso_ts(section.get("started_at"))
        t1 = _parse_iso_ts(section.get("finished_at"))
        if t0 is not None and t1 is not None:
            return round(max(0.0, (t1 - t0).total_seconds()), 2)
        for field in ("duration_sec", "elapsed_sec"):
            if isinstance(section.get(field), (int, float)):
                return round(float(section[field]), 2)
    t0 = _parse_iso_ts(res.get("started_at"))
    t1 = _parse_iso_ts(res.get("finished_at"))
    if t0 is not None and t1 is not None:
        return round(max(0.0, (t1 - t0).total_seconds()), 2)
    return None


def _extract_reward_from_result(res: dict[str, Any] | None) -> float | None:
    if not isinstance(res, dict):
        return None
    vr = res.get("verifier_result") or {}
    rewards = vr.get("rewards") if isinstance(vr, dict) else None
    if isinstance(rewards, dict):
        for k in ("reward", "score"):
            val = rewards.get(k)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return float(val)
        for val in rewards.values():
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return float(val)
    return None


def _detect_gui_mode(traj: dict[str, Any] | None) -> str:
    if not isinstance(traj, dict):
        return "none"
    fm_extra = (traj.get("final_metrics") or {}).get("extra") or {}
    if isinstance(fm_extra, dict):
        explicit = str(fm_extra.get("gui_mode") or "").strip().lower()
        if explicit in GUI_MODE_ORDER:
            return explicit

    steps = traj.get("steps") or []
    for step in steps:
        if not isinstance(step, dict):
            continue
        if step.get("source") == "user":
            msg = str(step.get("message") or "")
            m = _GUI_MODE_RE.search(msg)
            if m:
                return m.group(1).lower()

    # Fallback: infer from gui_action tool usage and observations
    used_gui = False
    saw_http = False
    saw_x11 = False
    for step in steps:
        if not isinstance(step, dict):
            continue
        for tc in step.get("tool_calls") or []:
            if isinstance(tc, dict) and tc.get("function_name") == "gui_action":
                used_gui = True
        obs_results = (step.get("observation") or {}).get("results") or []
        for item in obs_results:
            content = str(item.get("content") or "").lower() if isinstance(item, dict) else ""
            if "gui.local:8000" in content or "mode=http" in content or "/v1/action" in content:
                saw_http = True
            if "display=:99" in content or "xdotool" in content or "mode=x11" in content:
                saw_x11 = True

    if saw_http:
        return "http"
    if saw_x11:
        return "x11"
    if used_gui:
        return "http"
    return "none"


def _safe_int(value: Any, default: int = 0) -> int:
    """Safely coerce a JSON field to int, returning `default` on non-numeric/corrupt values."""
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _is_bare_origin_url(url: str) -> bool:
    """Return True if `url` has no path (or only `/`) and no query string."""
    parsed = urllib.parse.urlsplit(url)
    return parsed.path in ("", "/") and not parsed.query


def _extract_literal_api_paths(command: str) -> list[str]:
    """Extract non-filesystem literal URL paths (e.g. `/api/...`, `/quan-ly/...`) from `command`."""
    paths: list[str] = []
    for raw in _LITERAL_API_PATH_RE.findall(command):
        path = raw.rstrip(".,;'\")}")
        if path in ("", "/"):
            continue
        low = path.lower()
        if any(low == pref or low.startswith(pref + "/") for pref in _FS_PATH_PREFIXES):
            continue
        if path not in paths:
            paths.append(path)
    return paths


def _extract_shell_mutation_targets(command: str) -> list[tuple[str, str]]:
    """Extract normalized `(METHOD, TARGET)` pairs for non-GUI HTTP/mail mutations.

    Bare origin URLs (e.g., `BASE = "http://shop.local:8080"` with dynamic paths/payloads)
    are NEVER collapsed into a single host-only key; they are combined with literal API paths
    and a normalized command digest so distinct orders/coupons on the same host do not false-positive.
    """
    if not command or not _HTTP_MUTATION_RE.search(command):
        return []

    urls = [u.rstrip(".,;'\")}") for u in _URL_RE.findall(command)]
    non_gui_urls = [u for u in urls if "gui.local" not in u.lower()]
    if urls and not non_gui_urls:
        # Only targeted gui.local (GUI desktop control), not a business HTTP mutation
        return []

    method_match = _METHOD_RE.search(command)
    method = method_match.group(1).upper() if method_match else "POST"

    specific_urls = [u for u in non_gui_urls if not _is_bare_origin_url(u)]
    bare_origins = [u.rstrip("/") for u in non_gui_urls if _is_bare_origin_url(u)]

    if specific_urls:
        seen: list[tuple[str, str]] = []
        for url in specific_urls:
            key = (method, url)
            if key not in seen:
                seen.append(key)
        return seen

    if bare_origins:
        norm_cmd = re.sub(r"\s+", " ", command.strip())
        cmd_digest = hashlib.sha256(norm_cmd.encode("utf-8", errors="ignore")).hexdigest()[:10]
        api_paths = _extract_literal_api_paths(command)
        origin = bare_origins[0]
        if api_paths:
            return [(method, f"{origin}{p}#{cmd_digest}") for p in api_paths]
        return [(method, f"{origin}/<dynamic>#{cmd_digest}")]

    if re.search(r"\b(?:smtplib|sendmail)\b", command, re.IGNORECASE):
        return [("MAIL", "smtp/sendmail")]

    # Generic fallback when URL is built dynamically via variables
    norm_cmd = re.sub(r"\s+", " ", command.strip())
    cmd_digest = hashlib.sha256(norm_cmd.encode("utf-8", errors="ignore")).hexdigest()[:10]
    return [(method, f"<dynamic>#{cmd_digest}")]


def _extract_user_instruction_and_bootstrap(steps: list[Any]) -> tuple[str, bool, bool]:
    """Return `(user_text, has_session_cookie, has_non_gui_service)` from Turn 0 user step."""
    user_texts: list[str] = []
    for step in steps:
        if isinstance(step, dict) and step.get("source") == "user":
            user_texts.append(str(step.get("message") or ""))
    joined = "\n".join(user_texts)
    has_session = bool(_SESSION_TRUE_RE.search(joined))
    has_service = False
    svc_match = _SERVICES_RE.search(joined)
    if svc_match and _NON_GUI_SERVICE_RE.search(svc_match.group(1)):
        has_service = True
    elif _NON_GUI_SERVICE_RE.search(joined):
        has_service = True
    return joined, has_session, has_service


def _extract_task_instruction_only(user_text: str) -> str:
    """Return only the task prompt section before the Turn 0 environment/file-tree snapshot."""
    if not user_text:
        return ""
    parts = _ENV_SECTION_SPLIT_RE.split(user_text, maxsplit=1)
    return parts[0].strip()


def _expects_output_files(
    *,
    user_text: str,
    gui_mode: str,
    has_non_gui_service: bool,
    executed_mutation_calls: int,
) -> bool:
    """Return True when the task actually expects files under `/app/output/`.

    Avoids false-positive `output_files_zero` flags on form-only GUI tasks (`x11`/`http`,
    e.g. `d4.doi-chieu-nhap-kho.s0100`, `d4.xem-tim-hoa-don.s0103`) and pure HTTP-only
    tasks whose instruction does not ask to write any output file.
    """
    instruction = _extract_task_instruction_only(user_text)
    if _NO_OUTPUT_FILE_RE.search(instruction):
        return False
    explicitly_asks_file = bool(
        _OUTPUT_DIR_INTENT_RE.search(instruction) or _OUTPUT_FILE_INTENT_RE.search(instruction)
    )
    if explicitly_asks_file:
        return True
    if gui_mode in ("x11", "http"):
        return False
    if has_non_gui_service and executed_mutation_calls > 0:
        return False
    return True


def _tool_call_signature(tc: dict[str, Any]) -> str:
    fn = str(tc.get("function_name") or "")
    args = tc.get("arguments")
    try:
        serialized = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        serialized = str(args)
    return f"{fn}:{serialized}"


def triage_trial(
    trial_dir: pathlib.Path,
    *,
    spike_gap_sec: float = DEFAULT_SPIKE_GAP_SEC,
    api_timeout_sec: float = DEFAULT_API_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Perform offline forensic analysis on a single Harbor trial directory."""
    res_obj, res_err = _read_json_safe(trial_dir / "result.json")
    traj_obj, traj_err = _read_json_safe(trial_dir / "agent" / "trajectory.json")

    raw_task = (res_obj or {}).get("task_name") if isinstance(res_obj, dict) else None
    if raw_task:
        task_name = str(raw_task).strip().split("/")[-1]
    else:
        prefix, sep, _ = trial_dir.name.rpartition("__")
        task_name = prefix if (sep and prefix) else trial_dir.name

    domain = extract_domain(task_name)
    reward = _extract_reward_from_result(res_obj)
    exc_info = (res_obj or {}).get("exception_info") if isinstance(res_obj, dict) else None
    exc_type = str(exc_info.get("exception_type") or "") if isinstance(exc_info, dict) else ""
    exc_msg = str(exc_info.get("exception_message") or "") if isinstance(exc_info, dict) else ""
    exc_type_or_none = exc_type or None

    gui_mode = _detect_gui_mode(traj_obj)
    steps = list((traj_obj or {}).get("steps") or []) if isinstance(traj_obj, dict) else []
    fm = (traj_obj or {}).get("final_metrics") or {} if isinstance(traj_obj, dict) else {}
    fm_extra = fm.get("extra") or {} if isinstance(fm, dict) else {}
    if not isinstance(fm_extra, dict):
        fm_extra = {}

    agent_duration_sec = _extract_duration_from_result(res_obj)
    if agent_duration_sec is None and isinstance(fm_extra.get("duration_sec"), (int, float)):
        agent_duration_sec = round(float(fm_extra["duration_sec"]), 2)

    # Parse step timestamps for spike gap detection and duration fallback
    step_timestamps: list[tuple[int, dt.datetime]] = []
    for idx, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            continue
        ts = _parse_iso_ts(step.get("timestamp"))
        if ts is not None:
            sid = _safe_int(step.get("step_id"), idx)
            step_timestamps.append((sid, ts))

    if agent_duration_sec is None and len(step_timestamps) >= 2:
        span = (step_timestamps[-1][1] - step_timestamps[0][1]).total_seconds()
        if span >= 0:
            agent_duration_sec = round(span, 2)

    spike_gaps: list[dict[str, Any]] = []
    max_step_gap_sec = 0.0
    for (prev_id, prev_ts), (curr_id, curr_ts) in zip(step_timestamps, step_timestamps[1:]):
        gap = (curr_ts - prev_ts).total_seconds()
        if gap < 0:
            continue
        if gap > max_step_gap_sec:
            max_step_gap_sec = gap
        if gap >= spike_gap_sec:
            spike_gaps.append(
                {
                    "from_step": prev_id,
                    "to_step": curr_id,
                    "gap_sec": round(gap, 2),
                }
            )

    # Walk steps for tokens, model tiers, compactions, loops, friction, and Group B signals
    step_tier_counts: dict[str, int] = {t: 0 for t in TIER_ORDER}
    agent_steps = 0
    prompt_tokens_sum = 0
    completion_tokens_sum = 0
    prev_prompt_tokens: int | None = None
    prompt_drop_events = 0

    last_tool_sig: str | None = None
    cur_tool_streak = 0
    max_tool_repeat_streak = 0
    tool_sig_counts: collections.Counter[str] = collections.Counter()

    last_turn_sig: tuple[str, ...] | None = None
    cur_turn_streak = 0
    max_turn_repeat_streak = 0

    duplicate_output_count = 0
    curl_52_count = 0
    http_404_count = 0
    http_400_dy_count = 0
    screen_unchanged_count = 0
    oscillation_loop_count = 0

    double_finish_turns: list[int] = []
    saw_pre_finish_audit = False
    saw_pre_commit_hold = False
    last_finish_obs_content: str | None = None

    executed_mutation_calls = 0
    mutation_target_counts: collections.Counter[tuple[str, str]] = collections.Counter()
    mutation_cmd_counts: collections.Counter[str] = collections.Counter()

    for idx, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            continue
        sid = _safe_int(step.get("step_id"), idx)
        source = str(step.get("source") or "")

        if source == "agent":
            agent_steps += 1
            tier = _normalize_tier(step.get("model_name"))
            if tier is not None:
                step_tier_counts[tier] += 1

            metrics = step.get("metrics") or {}
            if isinstance(metrics, dict):
                pt = _safe_int(metrics.get("prompt_tokens"), 0)
                ct = _safe_int(metrics.get("completion_tokens"), 0)
                prompt_tokens_sum += pt
                completion_tokens_sum += ct
                if pt > 0:
                    if prev_prompt_tokens is not None and prev_prompt_tokens >= 15_000 and pt <= prev_prompt_tokens * 0.70:
                        prompt_drop_events += 1
                    prev_prompt_tokens = pt

        tool_calls = [tc for tc in (step.get("tool_calls") or []) if isinstance(tc, dict)]
        obs_list = [
            item
            for item in ((step.get("observation") or {}).get("results") or [])
            if isinstance(item, dict)
        ]
        obs_by_call_id: dict[str, str] = {}
        for item in obs_list:
            content = str(item.get("content") or "")
            scid = item.get("source_call_id")
            if scid is not None:
                obs_by_call_id[str(scid)] = content

            if _DUPLICATE_OUTPUT_RE.search(content):
                duplicate_output_count += 1
            if _CURL_52_RE.search(content):
                curl_52_count += 1
            if _HTTP_404_RE.search(content):
                http_404_count += 1
            if _HTTP_400_DY_RE.search(content):
                http_400_dy_count += 1
            if _SCREEN_UNCHANGED_RE.search(content):
                screen_unchanged_count += 1
            if _OSCILLATION_LOOP_RE.search(content):
                oscillation_loop_count += 1
            if "[PRE-FINISH AUDIT]" in content:
                saw_pre_finish_audit = True
            if "[PRE-COMMIT HOLD]" in content:
                saw_pre_commit_hold = True

        if tool_calls:
            turn_sigs: list[str] = []
            finish_calls_in_turn = 0
            for tc_idx, tc in enumerate(tool_calls):
                fn = str(tc.get("function_name") or "")
                args = tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {}
                sig = _tool_call_signature(tc)
                turn_sigs.append(sig)
                tool_sig_counts[sig] += 1

                if sig == last_tool_sig:
                    cur_tool_streak += 1
                else:
                    last_tool_sig = sig
                    cur_tool_streak = 1
                if cur_tool_streak > max_tool_repeat_streak:
                    max_tool_repeat_streak = cur_tool_streak

                cid = str(tc.get("tool_call_id") or "")
                obs_text = obs_by_call_id.get(cid)
                if obs_text is None and tc_idx < len(obs_list):
                    obs_text = str(obs_list[tc_idx].get("content") or "")
                obs_text = obs_text or ""

                if fn == "gui_action" and str(args.get("action") or "").lower() == "scroll":
                    if _HTTP_400_RE.search(obs_text) and not _HTTP_400_DY_RE.search(obs_text):
                        http_400_dy_count += 1

                if fn == "finish_task":
                    finish_calls_in_turn += 1
                    last_finish_obs_content = obs_text

                if fn == "run_shell":
                    cmd = str(args.get("command") or "")
                    if "[PRE-COMMIT HOLD]" not in obs_text:
                        targets = _extract_shell_mutation_targets(cmd)
                        if targets:
                            executed_mutation_calls += 1
                            norm_cmd = re.sub(r"\s+", " ", cmd.strip())
                            mutation_cmd_counts[norm_cmd] += 1
                            for target in targets:
                                mutation_target_counts[target] += 1

            if finish_calls_in_turn >= 2:
                double_finish_turns.append(sid)

            turn_sig_tuple = tuple(turn_sigs)
            if turn_sig_tuple == last_turn_sig:
                cur_turn_streak += 1
            else:
                last_turn_sig = turn_sig_tuple
                cur_turn_streak = 1
            if cur_turn_streak > max_turn_repeat_streak:
                max_turn_repeat_streak = cur_turn_streak

    # Token totals (prefer final_metrics, fallback to step sum)
    total_prompt_tokens = _safe_int(fm.get("total_prompt_tokens"), 0) if isinstance(fm, dict) else 0
    total_completion_tokens = _safe_int(fm.get("total_completion_tokens"), 0) if isinstance(fm, dict) else 0
    if total_prompt_tokens == 0 and total_completion_tokens == 0:
        total_prompt_tokens = prompt_tokens_sum
        total_completion_tokens = completion_tokens_sum
    total_tokens = total_prompt_tokens + total_completion_tokens

    # Model tier counts (prefer final_metrics.extra.model_tier_counts because it includes v-flash summarizer)
    model_tier_counts: dict[str, int] = dict(step_tier_counts)
    raw_tier_counts = fm_extra.get("model_tier_counts")
    if isinstance(raw_tier_counts, dict) and any(_safe_int(v, 0) > 0 for v in raw_tier_counts.values()):
        normalized_extra: dict[str, int] = {t: 0 for t in TIER_ORDER}
        for k, v in raw_tier_counts.items():
            tk = _normalize_tier(str(k))
            if tk is not None:
                normalized_extra[tk] += _safe_int(v, 0)
        model_tier_counts = normalized_extra

    flash_compactions = max(0, model_tier_counts["v-flash"] - step_tier_counts["v-flash"])
    if "compaction_count" in fm_extra and not isinstance(fm_extra.get("compaction_count"), bool):
        compaction_count = _safe_int(fm_extra.get("compaction_count"), max(flash_compactions, prompt_drop_events))
    else:
        compaction_count = max(flash_compactions, prompt_drop_events)

    stop_reason_raw = fm_extra.get("stop_reason")
    stop_reason = str(stop_reason_raw) if stop_reason_raw else (exc_type_or_none or "unknown")
    finished = bool(fm_extra["finished"]) if "finished" in fm_extra else (stop_reason == "finished")

    if "pre_finish_audit_used" in fm_extra:
        pre_finish_audit_used = bool(fm_extra["pre_finish_audit_used"])
    else:
        pre_finish_audit_used = saw_pre_finish_audit

    if "pre_commit_hold_used" in fm_extra:
        pre_commit_hold_used = bool(fm_extra["pre_commit_hold_used"])
    else:
        pre_commit_hold_used = saw_pre_commit_hold

    # Group A flags (timeout, spike, loop, friction)
    group_a_flags: list[str] = []
    dur_val = float(agent_duration_sec or 0.0)
    is_api_timeout_530 = bool(exc_type_or_none and "apitimeout" in exc_type_or_none.lower() and dur_val >= api_timeout_sec)
    is_agent_timeout = bool(
        (exc_type_or_none and "agenttimeout" in exc_type_or_none.lower())
        or stop_reason == "time_budget"
    )
    is_soft_timeout = bool(
        not exc_type_or_none
        and not finished
        and not is_agent_timeout
        and dur_val >= api_timeout_sec
    )

    if is_api_timeout_530:
        group_a_flags.append("api_timeout_ge_530s")
    if is_agent_timeout:
        group_a_flags.append("agent_timeout")
    if is_soft_timeout:
        group_a_flags.append("soft_timeout_ge_530s")
    if spike_gaps:
        group_a_flags.append("step_spike_ge_45s")

    # Consecutive repeats signal a real loop; non-consecutive frequency stays in `max_tool_sig_count`
    max_tool_sig_count = max(tool_sig_counts.values(), default=0)
    if max_tool_repeat_streak >= 2 or max_turn_repeat_streak >= 2:
        group_a_flags.append("repeated_tool_loop")
    if duplicate_output_count > 0:
        group_a_flags.append("duplicate_output")
    if curl_52_count > 0:
        group_a_flags.append("curl_52")
    if http_404_count > 0:
        group_a_flags.append("http_404")
    if http_400_dy_count > 0:
        group_a_flags.append("http_400_dy")
    if screen_unchanged_count > 0:
        group_a_flags.append("screen_unchanged")
    if oscillation_loop_count > 0:
        group_a_flags.append("oscillation_loop")

    # Group B flags (risk signals on finished=True tasks)
    group_b_flags: list[str] = []
    output_files_zero = bool(last_finish_obs_content and _OUTPUT_FILES_ZERO_RE.search(last_finish_obs_content))
    duplicate_post_targets = [
        f"{m} {url} (x{cnt})"
        for (m, url), cnt in sorted(mutation_target_counts.items())
        if cnt >= 2
    ]
    duplicate_post_cmds = [cnt for cnt in mutation_cmd_counts.values() if cnt >= 2]

    user_text, has_session_cookie, has_non_gui_service = _extract_user_instruction_and_bootstrap(steps)
    expects_output_files = _expects_output_files(
        user_text=user_text,
        gui_mode=gui_mode,
        has_non_gui_service=has_non_gui_service,
        executed_mutation_calls=executed_mutation_calls,
    )
    expects_http_mutation = bool(
        gui_mode == "none"
        and (has_session_cookie or has_non_gui_service)
        and (output_files_zero or _MUTATION_INTENT_RE.search(user_text))
    )

    if finished:
        if not pre_finish_audit_used:
            group_b_flags.append("audit_false")
        if double_finish_turns:
            group_b_flags.append("double_finish_task")
        if executed_mutation_calls == 0 and expects_http_mutation:
            group_b_flags.append("zero_post_mutation")
        if duplicate_post_targets or duplicate_post_cmds:
            group_b_flags.append("suspected_duplicate_post")
        if output_files_zero and expects_output_files:
            group_b_flags.append("output_files_zero")

    return {
        "trial": trial_dir.name,
        "task_name": task_name,
        "domain": domain,
        "gui_mode": gui_mode,
        "finished": finished,
        "stop_reason": stop_reason,
        "exception_type": exc_type_or_none,
        "exception_message": exc_msg[:240] if exc_msg else "",
        "reward": reward,
        "agent_duration_sec": agent_duration_sec,
        "n_steps": len(steps),
        "n_agent_steps": agent_steps,
        "prompt_tokens": total_prompt_tokens,
        "completion_tokens": total_completion_tokens,
        "total_tokens": total_tokens,
        "model_tier_counts": model_tier_counts,
        "compaction_count": compaction_count,
        "flash_compactions": flash_compactions,
        "prompt_drop_events": prompt_drop_events,
        "pre_finish_audit_used": pre_finish_audit_used,
        "pre_commit_hold_used": pre_commit_hold_used,
        "finish_rejections": _safe_int(fm_extra.get("finish_rejections"), 0),
        "max_step_gap_sec": round(max_step_gap_sec, 2),
        "spike_gaps": spike_gaps,
        "max_tool_repeat_streak": max_tool_repeat_streak,
        "max_turn_repeat_streak": max_turn_repeat_streak,
        "max_tool_sig_count": max_tool_sig_count,
        "duplicate_output_count": duplicate_output_count,
        "curl_52_count": curl_52_count,
        "http_404_count": http_404_count,
        "http_400_dy_count": http_400_dy_count,
        "screen_unchanged_count": screen_unchanged_count,
        "oscillation_loop_count": oscillation_loop_count,
        "double_finish_turns": double_finish_turns,
        "executed_mutation_calls": executed_mutation_calls,
        "duplicate_post_targets": duplicate_post_targets,
        "output_files_zero": output_files_zero,
        "expects_output_files": expects_output_files,
        "group_a_flags": group_a_flags,
        "group_b_flags": group_b_flags,
        "result_error": res_err,
        "trajectory_error": traj_err,
    }


def _aggregate_group(trials: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(trials)
    finished_cnt = sum(1 for t in trials if t["finished"])
    api_to_530 = sum(1 for t in trials if "api_timeout_ge_530s" in t["group_a_flags"])
    group_a_cnt = sum(1 for t in trials if t["group_a_flags"])
    group_b_cnt = sum(1 for t in trials if t["group_b_flags"])
    durs = [float(t["agent_duration_sec"]) for t in trials if isinstance(t.get("agent_duration_sec"), (int, float))]
    steps = [int(t.get("n_agent_steps") or 0) for t in trials]
    tot_tok = sum(int(t.get("total_tokens") or 0) for t in trials)
    compactions = sum(int(t.get("compaction_count") or 0) for t in trials)
    return {
        "n_trials": n,
        "finished": finished_cnt,
        "incomplete": n - finished_cnt,
        "api_timeout_ge_530s": api_to_530,
        "group_a_flagged": group_a_cnt,
        "group_b_flagged": group_b_cnt,
        "avg_duration_sec": round(sum(durs) / len(durs), 1) if durs else 0.0,
        "p95_duration_sec": round(_percentile(durs, 95.0), 1) if durs else 0.0,
        "avg_agent_steps": round(sum(steps) / len(steps), 1) if steps else 0.0,
        "total_tokens": tot_tok,
        "compactions": compactions,
    }


def triage_job_dir(
    job_dir: pathlib.Path,
    *,
    spike_gap_sec: float = DEFAULT_SPIKE_GAP_SEC,
    api_timeout_sec: float = DEFAULT_API_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Run offline forensic triage across every trial directory inside `job_dir`."""
    if not job_dir.is_dir():
        return {
            "ok": False,
            "error": f"Job dir not found: {job_dir}",
            "job_dir": str(job_dir),
            "n_trials": 0,
            "trials": [],
        }

    trial_dirs = sorted(p for p in job_dir.iterdir() if p.is_dir() and not p.name.startswith("."))
    trials = [
        triage_trial(td, spike_gap_sec=spike_gap_sec, api_timeout_sec=api_timeout_sec)
        for td in trial_dirs
    ]

    overall = _aggregate_group(trials)
    total_prompt = sum(int(t["prompt_tokens"]) for t in trials)
    total_completion = sum(int(t["completion_tokens"]) for t in trials)
    total_agent_steps = sum(int(t["n_agent_steps"]) for t in trials)
    durs = [float(t["agent_duration_sec"]) for t in trials if isinstance(t.get("agent_duration_sec"), (int, float))]
    total_dur = sum(durs)
    overall["prompt_tokens"] = total_prompt
    overall["completion_tokens"] = total_completion
    overall["budget_pct_150m"] = round((overall["total_tokens"] / TOKEN_BUDGET) * 100.0, 2)
    overall["avg_sec_per_step"] = round(total_dur / total_agent_steps, 2) if total_agent_steps else 0.0
    overall["avg_prompt_tokens_per_step"] = (
        round(total_prompt / total_agent_steps, 1) if total_agent_steps else 0.0
    )

    by_gui_mode = {
        mode: _aggregate_group([t for t in trials if t["gui_mode"] == mode])
        for mode in GUI_MODE_ORDER
    }
    by_domain: dict[str, dict[str, Any]] = {}
    for dom in DOMAIN_ORDER:
        subset = [t for t in trials if t["domain"] == dom]
        if subset:
            by_domain[dom] = _aggregate_group(subset)

    stop_reason_counts = dict(collections.Counter(t["stop_reason"] for t in trials).most_common())
    exception_counts = dict(
        collections.Counter(t["exception_type"] for t in trials if t["exception_type"]).most_common()
    )

    model_tier_totals: dict[str, int] = {tier: 0 for tier in TIER_ORDER}
    for t in trials:
        for tier in TIER_ORDER:
            model_tier_totals[tier] += int(t["model_tier_counts"].get(tier, 0))

    compaction_summary = {
        "total_compactions": sum(int(t["compaction_count"]) for t in trials),
        "total_flash_compactions": sum(int(t["flash_compactions"]) for t in trials),
        "total_prompt_drop_events": sum(int(t["prompt_drop_events"]) for t in trials),
        "trials_with_compaction": sum(1 for t in trials if t["compaction_count"] > 0),
    }

    group_a_summary: dict[str, dict[str, Any]] = {}
    for flag in GROUP_A_FLAG_LABELS:
        matched = [t["task_name"] for t in trials if flag in t["group_a_flags"]]
        group_a_summary[flag] = {"count": len(matched), "tasks": matched}

    group_b_summary: dict[str, dict[str, Any]] = {}
    for flag in GROUP_B_FLAG_LABELS:
        matched = [t["task_name"] for t in trials if flag in t["group_b_flags"]]
        group_b_summary[flag] = {"count": len(matched), "tasks": matched}

    return {
        "ok": True,
        "job_dir": str(job_dir),
        "job_name": job_dir.name,
        "spike_gap_sec": spike_gap_sec,
        "api_timeout_sec": api_timeout_sec,
        "overall": overall,
        "by_gui_mode": by_gui_mode,
        "by_domain": by_domain,
        "stop_reason_counts": stop_reason_counts,
        "exception_counts": exception_counts,
        "model_tier_totals": model_tier_totals,
        "compaction_summary": compaction_summary,
        "group_a_summary": group_a_summary,
        "group_b_summary": group_b_summary,
        "trials": trials,
    }


def render_triage_markdown(report: dict[str, Any]) -> str:
    """Render an actionable Markdown Forensic Triage Report from `triage_job_dir()`."""
    if not report.get("ok"):
        return f"# Offline Forensic Triage Error\n\n- {report.get('error', 'unknown error')}\n"

    ov = report["overall"]
    tiers = report["model_tier_totals"]
    comp = report["compaction_summary"]
    total_tier_calls = sum(tiers.values()) or 1

    lines = [
        f"# Offline Forensic Triage Report — `{report['job_name']}`",
        "",
        "## 1. Tổng quan Job",
        "",
        f"- **Tổng số trial:** `{ov['n_trials']}` (`finished=True`: `{ov['finished']}`, chưa hoàn thành: `{ov['incomplete']}`)",
        f"- **APITimeoutError >= {int(report['api_timeout_sec'])}s:** `{ov['api_timeout_ge_530s']}`",
        f"- **Tổng token:** `{ov['total_tokens']:,}` (**{ov['budget_pct_150m']:.2f}%** quỹ 150M; prompt `{ov['prompt_tokens']:,}`, completion `{ov['completion_tokens']:,}`, TB `{ov['avg_prompt_tokens_per_step']:,.0f}` prompt tok/step)",
        f"- **Thời gian & Bước:** Avg `{ov['avg_duration_sec']:.1f}s` / P95 `{ov['p95_duration_sec']:.1f}s` | Avg `{ov['avg_agent_steps']:.1f}` steps (`{ov['avg_sec_per_step']:.1f}s/step`)",
        f"- **Model tiers:** `v-swift`: `{tiers['v-swift']}` ({tiers['v-swift']/total_tier_calls*100:.1f}%), `v-pro`: `{tiers['v-pro']}` ({tiers['v-pro']/total_tier_calls*100:.1f}%), `v-flash`: `{tiers['v-flash']}` ({tiers['v-flash']/total_tier_calls*100:.1f}%)",
        f"- **Compaction:** `{comp['total_compactions']}` lần trên `{comp['trials_with_compaction']}/{ov['n_trials']}` trial (`v-flash` summarizer: `{comp['total_flash_compactions']}`, prompt drop >=30%: `{comp['total_prompt_drop_events']}`)",
        f"- **Cảnh báo:** Nhóm A (timeout/loop/ma sát): **`{ov['group_a_flagged']}`** trial | Nhóm B (rủi ro trên `finished=True`): **`{ov['group_b_flagged']}`** trial",
        "",
        "## 2. Breakdown theo `gui_mode` (`none` / `http` / `x11`)",
        "",
        "| `gui_mode` | N | Finished | Incomplete | APITimeout>=530s | Avg / P95 (s) | Avg Steps | Nhóm A | Nhóm B |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for mode in GUI_MODE_ORDER:
        g = report["by_gui_mode"][mode]
        lines.append(
            f"| `{mode}` | {g['n_trials']} | {g['finished']} | {g['incomplete']} | {g['api_timeout_ge_530s']} "
            f"| {g['avg_duration_sec']:.1f} / {g['p95_duration_sec']:.1f} | {g['avg_agent_steps']:.1f} "
            f"| {g['group_a_flagged']} | {g['group_b_flagged']} |"
        )

    lines += [
        "",
        "## 3. Breakdown theo miền (`d1`..`d6`)",
        "",
        "| Domain | N | Finished | Incomplete | APITimeout>=530s | Avg / P95 (s) | Avg Steps | Total Tok | Nhóm A | Nhóm B |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for dom, g in report["by_domain"].items():
        lines.append(
            f"| `{dom}` | {g['n_trials']} | {g['finished']} | {g['incomplete']} | {g['api_timeout_ge_530s']} "
            f"| {g['avg_duration_sec']:.1f} / {g['p95_duration_sec']:.1f} | {g['avg_agent_steps']:.1f} "
            f"| {g['total_tokens']:,} | {g['group_a_flagged']} | {g['group_b_flagged']} |"
        )

    lines += [
        "",
        "## 4. Thống kê `stop_reason` & `exception_type`",
        "",
        "- **`stop_reason`:** "
        + (", ".join(f"`{k}`: {v}" for k, v in report["stop_reason_counts"].items()) or "không có"),
        "- **`exception_type`:** "
        + (", ".join(f"`{k}`: {v}" for k, v in report["exception_counts"].items()) or "không có"),
        "",
        "## 5. Nhóm A — Timeout, Spike >= 45s, Loop & Ma sát",
        "",
        "| Cờ Nhóm A | Mô tả | Số trial | Danh sách task (tối đa 8) |",
        "| :--- | :--- | :---: | :--- |",
    ]
    for flag, label in GROUP_A_FLAG_LABELS.items():
        entry = report["group_a_summary"][flag]
        if entry["count"] == 0:
            continue
        sample = ", ".join(f"`{t}`" for t in entry["tasks"][:8])
        if entry["count"] > 8:
            sample += f" (+{entry['count'] - 8})"
        lines.append(f"| `{flag}` | {label} | **{entry['count']}** | {sample} |")
    if not any(v["count"] > 0 for v in report["group_a_summary"].values()):
        lines.append("| *(none)* | Không phát hiện cờ Nhóm A | 0 | - |")

    lines += [
        "",
        "## 6. Nhóm B — Cờ rủi ro trên task `finished=True` (ưu tiên soi trước khi nộp portal)",
        "",
        "| Cờ Nhóm B | Mô tả | Số trial | Danh sách task (tối đa 8) |",
        "| :--- | :--- | :---: | :--- |",
    ]
    for flag, label in GROUP_B_FLAG_LABELS.items():
        entry = report["group_b_summary"][flag]
        if entry["count"] == 0:
            continue
        sample = ", ".join(f"`{t}`" for t in entry["tasks"][:8])
        if entry["count"] > 8:
            sample += f" (+{entry['count'] - 8})"
        lines.append(f"| `{flag}` | {label} | **{entry['count']}** | {sample} |")
    if not any(v["count"] > 0 for v in report["group_b_summary"].values()):
        lines.append("| *(none)* | Không phát hiện cờ Nhóm B | 0 | - |")

    flagged = [t for t in report["trials"] if t["group_a_flags"] or t["group_b_flags"]]
    flagged.sort(
        key=lambda t: (
            -len(t["group_b_flags"]),
            -len(t["group_a_flags"]),
            -(t["agent_duration_sec"] or 0.0),
            t["task_name"],
        )
    )
    lines += [
        "",
        f"## 7. Danh sách Trial cần kiểm tra ({len(flagged)}/{ov['n_trials']})",
        "",
    ]
    if flagged:
        lines += [
            "| Task | Mode | Fin | Stop/Exc | Dur (s) | Steps | MaxGap | Tiers (F/S/P) | Comp | Group A | Group B |",
            "| :--- | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :--- | :--- |",
        ]
        for t in flagged:
            tc = t["model_tier_counts"]
            tier_str = f"{tc['v-flash']}/{tc['v-swift']}/{tc['v-pro']}"
            dur_s = f"{t['agent_duration_sec']:.1f}" if isinstance(t["agent_duration_sec"], (int, float)) else "-"
            ga = ", ".join(f"`{f}`" for f in t["group_a_flags"]) or "-"
            gb = ", ".join(f"`{f}`" for f in t["group_b_flags"]) or "-"
            stop_cell = f"`{t['exception_type']}`" if t["exception_type"] else f"`{t['stop_reason']}`"
            lines.append(
                f"| `{t['task_name']}` | `{t['gui_mode']}` | {'Y' if t['finished'] else 'N'} "
                f"| {stop_cell} | {dur_s} | {t['n_agent_steps']} | {t['max_step_gap_sec']:.1f}s "
                f"| {tier_str} | {t['compaction_count']} | {ga} | {gb} |"
            )
    else:
        lines.append("- Toàn bộ trial sạch, không có cờ Nhóm A/B.")

    return "\n".join(lines) + "\n"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(
        description="Offline Forensic Triage Report for a Harbor / track2 job directory."
    )
    ap.add_argument("job_dir", type=pathlib.Path, help="Path to Harbor job directory (e.g., data/kit/jobs/b0002)")
    ap.add_argument("--out", type=pathlib.Path, default=None, help="Output prefix (writes <out>.json and <out>.md)")
    ap.add_argument("--spike-sec", type=float, default=DEFAULT_SPIKE_GAP_SEC, help="Step gap spike threshold in seconds (default: 45)")
    ap.add_argument("--timeout-sec", type=float, default=DEFAULT_API_TIMEOUT_SEC, help="APITimeoutError threshold in seconds (default: 530)")
    args = ap.parse_args()

    report = triage_job_dir(
        args.job_dir,
        spike_gap_sec=args.spike_sec,
        api_timeout_sec=args.timeout_sec,
    )
    md = render_triage_markdown(report)
    if args.out is not None:
        out_prefix = args.out
        if out_prefix.suffix in (".json", ".md"):
            out_prefix = out_prefix.with_suffix("")
        out_prefix.parent.mkdir(parents=True, exist_ok=True)
        out_prefix.with_suffix(".json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        out_prefix.with_suffix(".md").write_text(md, encoding="utf-8")
    print(md)
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

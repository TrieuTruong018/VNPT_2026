"""Context compactor: Observation Masking + Image Sliding Window + v-flash summarization hook.

Owner: Lac Anh Doan Tran (Lead) — branch: feat/core-loop
Giải quyết trực tiếp bài toán `d1` đốt 496,762 token trong `terminus-2` (prompt phình 1.2K -> 46K):
- Chỉ giữ nguyên văn N tool output gần nhất (`keep_recent=3`).
- Output cũ dài hơn `max_old_chars` (mặc định `700`) được thay bằng 1 dòng tombstone ngắn gọn (giữ đường dẫn `/tmp/run_shell_...` nếu có, hỗ trợ cả str và list[dict]).
- Chỉ giữ tối đa `keep_recent_images=2` ảnh base64 trong lịch sử (tránh tràn 64K token trên GUI task).
- Khi vượt ngưỡng token, thực hiện masking lũy tiến (18K–19K working memory) rồi gọi summarizer (`v-flash`, tối đa `max_llm_summaries=2` lần/task) theo từng turn trọn vẹn, giữ nguyên `[PINNED FACTS]` độc lập với `[WORKING SCRATCHPAD]`.
"""

from __future__ import annotations

import inspect
import json
import os
import re
import shlex
from collections.abc import Awaitable, Callable
from typing import Any

_IMAGE_TOKEN_ESTIMATE = 1_500
_ULTRA_COMPACT_PREFIX = (
    "[ULTRA-COMPACT RETRY: Emit ONLY new/changed keys as STRICT valid JSON, <= 1200 tokens, "
    "omit prose, keep critical entity statuses, required output filenames, completed actions, "
    "and add/done open item deltas.]\n\n"
)
_CODE_FENCE_STRIP_RE = re.compile(
    r"^\s*```(?:json)?\s*\n?(.*?)\n?```\s*$",
    re.DOTALL | re.IGNORECASE,
)
_SCRATCHPAD_SCHEMA_KEYS = frozenset(
    {
        "goal",
        "entities",
        "output_requirements",
        "completed_actions",
        "open_items",
        "add_open_items",
        "done_open_items",
    }
)
_SAVED_SHELL_PATH_RE = re.compile(r"/tmp/run_shell_[^\s\]|,;'\"()]+")
_SUMMARY_BLOCK_RE = re.compile(
    r"\n*\[(CONTEXT SUMMARY|WORKING SCRATCHPAD)\]\n.*?\n\[/\1\]\n*",
    re.DOTALL,
)
_SUMMARY_CONTENT_RE = re.compile(
    r"\[(CONTEXT SUMMARY|WORKING SCRATCHPAD)\]\n(.*?)\n\[/\1\]",
    re.DOTALL,
)
_PINNED_BLOCK_RE = re.compile(
    r"\n*\[PINNED FACTS\]\n.*?\n\[/PINNED FACTS\]\n*",
    re.DOTALL,
)
_EXIT_CODE_HEADER_RE = re.compile(r"\[exit_code=(-?\d+)(?:\s|\])")
_VERIFIED_ID_RE = re.compile(r"\b[A-Z]{2,6}[-_/][A-Z0-9]{1,8}(?:[-_/][A-Z0-9]{1,8})?\b")
_ID_NOISE_PREFIXES = frozenset(
    {
        "HTTP",
        "HTTPS",
        "TLS",
        "SSL",
        "UTF",
        "ASCII",
        "MIME",
        "SHA",
        "MD5",
        "UTC",
        "GMT",
        "YYYY",
        "EXIT",
        "ATIF",
        "EOF",
        "ISO",
        "TEXT",
        "IMAGE",
        "AUDIO",
        "VIDEO",
        "FONT",
        "MODEL",
    }
)
_ID_NOISE_EXACT = frozenset(
    {
        "UTF-8",
        "UTF-16",
        "UTF-32",
        "ISO-8859",
        "TCP-IP",
        "OK-TRUE",
        "OK-FALSE",
    }
)
_GROUNDING_ID_NOISE_PREFIXES = _ID_NOISE_PREFIXES | frozenset(
    {
        "PNG",
        "PDF",
        "CSV",
        "JPG",
        "JPEG",
        "SVG",
        "XLS",
        "XLSX",
        "TXT",
        "DOC",
        "DOCX",
        "ZIP",
        "JSON",
        "HTML",
        "XML",
        "TSV",
        "ERR",
        "ERROR",
        "PAGE",
        "PART",
        "API",
        "FILE",
        "STEP",
        "TURN",
        "ROW",
        "COL",
        "ITEM",
        "TASK",
        "PHASE",
        "STAGE",
        "MAX",
        "MIN",
        "LEN",
        "CODE",
        "STATUS",
        "RETRY",
        "PASS",
        "FAIL",
        "PORT",
        "HOST",
        "LINE",
        "SHEET",
        "TABLE",
    }
)
_GROUNDING_SOURCE_ID_RE = re.compile(
    r"(?<![A-Za-z0-9])(?=([A-Za-z]{2,6}([-_])[A-Za-z0-9]{1,8}(?:\2[A-Za-z0-9]{1,8})?|[A-Za-z]{2,4}\d{3,6})(?![A-Za-z0-9]))"
)
_GROUNDING_SOURCE_2SEG_RE = re.compile(
    r"(?<![A-Za-z0-9])(?=([A-Za-z]{2,6}[-_][A-Za-z0-9]{1,8})(?![A-Za-z0-9]))"
)
_GROUNDING_OUTPUT_ID_RE = re.compile(
    r"(?<![A-Za-z0-9])("
    r"[A-Z]{2,6}([-_])(?:"
    r"(?=[A-Z0-9]{1,8}(?:\2[A-Z0-9]{1,8})?(?![A-Za-z0-9]))[A-Z]*\d[A-Z0-9]*(?:\2[A-Z0-9]{1,8})?"
    r"|[A-Z]{1,8}\2(?=[A-Z0-9]{1,8}(?![A-Za-z0-9]))[A-Z]*\d[A-Z0-9]*"
    r")"
    r"|[A-Z]{2,4}\d{3,6}"
    r")(?![A-Za-z0-9])"
)
_GROUNDING_DATE_RE = re.compile(
    r"(?<!\d)(\d{1,2})([/.-])(\d{1,2})\2(\d{4})(?!\d)|(?<!\d)(\d{4})([/.-])(\d{1,2})\6(\d{1,2})(?!\d)"
)
_GROUNDING_UNVERIFIED_TAG = "[unverified]"
_GROUNDING_RETRY_THRESHOLD = 3
_APP_PATH_RE = re.compile(r"/app/[A-Za-z0-9._/\-]+")
_APP_OUTPUT_REF_RE = re.compile(r"/app/output(?:/|\b)")
_APP_OUTPUT_PATH_RE = re.compile(r"/app/output/[A-Za-z0-9._/\-]+")
_APP_OUTPUT_FILE_RE = re.compile(r"/app/output/[A-Za-z0-9._/\-]+\.[A-Za-z0-9]{1,8}")
_CODE_FILENAME_MAP_RE = re.compile(
    r"\b([A-Z][A-Z0-9_]{1,12})\s*(?:->|=>|:|=)\s*"
    r"([A-Za-z0-9._/\-]+\.(?:csv|json|jsonl|xlsx|xls|pdf|txt|md|tsv|html|xml|png|jpg|jpeg|svg|parquet))\b"
)
_NUMBERED_OUTPUT_FILE_RE = re.compile(
    r"(?:^|\n)\s*\d+[\).]\s*[^\n]{0,60}?"
    r"([A-Za-z0-9._\-]+\.(?:csv|json|jsonl|xlsx|xls|pdf|txt|md|tsv|html|xml|png|jpg|jpeg|svg|parquet))\b",
    re.IGNORECASE,
)
_CODE_MAP_NOISE = frozenset(
    {
        "HTTP",
        "HTTPS",
        "GET",
        "POST",
        "PUT",
        "PATCH",
        "DELETE",
        "FILE",
        "PATH",
        "OUTPUT",
        "INPUT",
        "DIR",
        "SRC",
        "DST",
        "SAVE",
        "WRITE",
        "READ",
        "OPEN",
        "URL",
        "URI",
        "NAME",
        "KEY",
        "TYPE",
        "FORMAT",
        "EXAMPLE",
        "NOTE",
        "SEE",
        "FROM",
        "INTO",
        "TRUE",
        "FALSE",
        "NONE",
        "NULL",
    }
)
_PDF_PATH_RE = re.compile(r"(?:/[A-Za-z0-9._\-]+)+(?:\.pdf)|[A-Za-z0-9._\-]+\.pdf", re.IGNORECASE)
_READ_CMD_RE = re.compile(
    r"\b(?:cat|head|tail|pdftotext|pdfinfo|grep|awk|sed|wc|less|more|strings|"
    r"open\s*\(|read_text|read_bytes|Path\s*\(|csv\.|json\.load|sqlite3)\b"
)
_WRITE_CMD_RE = re.compile(
    r"(?:>>?|\btee\b|\bcp\b|\bmv\b|\bopen\s*\([^)]*['\"][wax+]|"
    r"\bwrite_text\b|\bwrite_bytes\b|\bto_csv\b|\bsavefig\b|\bshutil\.copy\b)"
)
_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,}|localhost))\b")
_PLACEHOLDER_EMAIL_DOMAINS = frozenset(
    {"example.com", "example.org", "example.net", "test.com", "localhost", "invalid"}
)
_LOCAL_URL_RE = re.compile(r"https?://[a-z0-9-]+(?:\.[a-z0-9-]+)*\.local(?::\d+)?(?:/[^\s'\"<>),;]*)?", re.IGNORECASE)
_HTML_FORM_RE = re.compile(r"<form\b([^>]*)>", re.IGNORECASE | re.DOTALL)
_ATTR_ACTION_RE = re.compile(r"""\baction\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.IGNORECASE)
_ATTR_METHOD_RE = re.compile(r"""\bmethod\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.IGNORECASE)
_HTML_HREF_LOCAL_RE = re.compile(
    r"""\b(?:href|action)\s*=\s*["'](https?://[a-z0-9-]+(?:\.[a-z0-9-]+)*\.local(?::\d+)?[^"']*)["']""",
    re.IGNORECASE,
)
_HTTP_OK_OUT_RE = re.compile(
    r"\bHTTP(?:/[\d.]+)?\s+[23]\d\d\b|\bSTATUS\s+[23]\d\d\b|\bhttp=[23]\d\d\b|\"ok\"\s*:\s*true",
    re.IGNORECASE,
)
_HTTP_404_OUT_RE = re.compile(
    r"\bHTTP(?:/[\d.]+|\s+Error)?\s+404\b"
    r"|\b404\s+Not\s+Found\b"
    r"|['\"]status['\"]\s*:\s*404\b"
    r"|\bhttp=404\b"
    r"|curl:\s*\(52\)",
    re.IGNORECASE,
)
_HTTP_BAD_OUT_RE = re.compile(
    r"\bHTTP(?:/[\d.]+|\s+Error)?\s+[45]\d\d\b|\bSTATUS\s+[45]\d\d\b|\bhttp=[45]\d\d\b|\"ok\"\s*:\s*false",
    re.IGNORECASE,
)
_PDFTOTEXT_VALUE_FLAGS = frozenset(
    {"-f", "-l", "-r", "-x", "-y", "-W", "-H", "-enc", "-eol", "-opw", "-upw"}
)
_PDFTOTEXT_SAFE_PASSTHROUGH_CMDS = frozenset(
    {"head", "tail", "cat", "tee", "fold", "fmt", "nl", "wc"}
)
_BATCH_PDF_HEADER_RE = re.compile(
    r"^\s*(?:===\s*(.+?\.pdf)\s*===|---\s*(.+?\.pdf)\s*---|\*\*\*\s*(.+?\.pdf)\s*\*\*\*|"
    r"FILE\s*:\s*(.+?\.pdf)|([A-Za-z0-9._/\-]+\.pdf)\s*:)[ \t\r]*$",
    re.IGNORECASE,
)
_BATCH_PDF_INLINE_RE = re.compile(
    r"^[ \t]*([A-Za-z0-9._/\-]+\.pdf)[ \t]*:[ \t]*(.+?)[ \t\r]*$",
    re.IGNORECASE,
)
_SCANNED_CUE_CORE = (
    r"(?:no\s+text(?:\s+layer)?|need(?:s)?\s+image\s+inspection|scanned(?:\s+pdf)?|"
    r"empty(?:\s+text)?|no\s+extractable\s+text)"
)
_EMPTY_SECTION_MARKER_RE = re.compile(
    r"^(?:\(\s*no\s+output\s*\)|\(\s*empty\s*\)|empty|none|\[\s*empty\s*\]|"
    r"len\s*=\s*0|chars?\s*[:=]\s*0|words?\s*[:=]\s*0|bytes?\s*[:=]\s*0|"
    r"0\s+(?:chars?|words?|bytes?)|"
    r"[\(\[]?\s*" + _SCANNED_CUE_CORE + r"(?:\s*[,;/\-]\s*" + _SCANNED_CUE_CORE + r")*\s*[\)\]]?)$",
    re.IGNORECASE,
)
_PDF_ERROR_LINE_RE = re.compile(
    r"^(?:Syntax Error|I/O Error|Command Line Error|Couldn't open|Error:)",
    re.IGNORECASE,
)
_STDERR_REDIRECT_RE = re.compile(r"\b2>\s*(?:/dev/null|&1)(?=\s|$)")
_CURL_NON_GET_FLAGS = frozenset(
    {
        "-d",
        "--data",
        "--data-raw",
        "--data-binary",
        "--data-urlencode",
        "--data-ascii",
        "-F",
        "--form",
        "--form-string",
        "--json",
        "-T",
        "--upload-file",
    }
)
_PDF_WRITE_TARGET_RE = re.compile(
    r"(?:>>?|\btee(?:\s+-a)?|\s(?:-o|--output))\s+(['\"]?[^\s'\";&|]+\.pdf['\"]?)"
    r"|\bopen\(\s*(['\"][^'\"]+\.pdf['\"])\s*,\s*['\"][wax+]",
    re.IGNORECASE,
)
_CP_MV_PDF_DEST_RE = re.compile(
    r"\b(?:cp|mv)\b[^;&|\n]*\s+(['\"]?[^\s'\";&|]+\.pdf['\"]?)\s*$",
    re.IGNORECASE,
)
_LOCAL_HOST_EXTRACT_RE = re.compile(r"\b([a-z0-9-]+(?:\.[a-z0-9-]+)*\.local(?::\d+)?)\b", re.IGNORECASE)


def _clone_message(msg: dict[str, Any]) -> dict[str, Any]:
    """Shallow structural clone that avoids deep-copying multi-MB base64 strings."""
    cloned = dict(msg)
    content = msg.get("content")
    if isinstance(content, list):
        cloned["content"] = [dict(part) if isinstance(part, dict) else part for part in content]
    tool_calls = msg.get("tool_calls")
    if isinstance(tool_calls, list):
        cloned["tool_calls"] = [dict(tc) if isinstance(tc, dict) else tc for tc in tool_calls]
    return cloned


def _extract_combined_text(content: list[Any]) -> str:
    parts: list[str] = []
    for item in content:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, dict) and item.get("type") == "text":
            parts.append(str(item.get("text", "")))
    return "\n".join(parts)


def _build_tombstone(text: str) -> str:
    lines = text.splitlines()
    first_line = next((ln.strip()[:120] for ln in lines if ln.strip()), "")
    match = _SAVED_SHELL_PATH_RE.search(text)
    if match:
        saved_path = match.group(0).rstrip(").:")
        return (
            f"[omitted earlier tool output: {len(text)} chars | "
            f"file: {saved_path} | head: {first_line}]"
        )
    return f"[omitted earlier tool output: {len(text)} chars | head: {first_line}]"


def mask_old_observations(
    messages: list[dict[str, Any]],
    *,
    keep_recent: int = 3,
    max_old_chars: int = 700,
) -> list[dict[str, Any]]:
    """Replace verbose older tool outputs with concise tombstones without mutating input."""
    cloned = [_clone_message(m) for m in messages]
    tool_indices = [i for i, m in enumerate(cloned) if m.get("role") == "tool"]
    protected = set(tool_indices[-keep_recent:]) if keep_recent > 0 else set()

    for idx in tool_indices:
        if idx in protected:
            continue
        content = cloned[idx].get("content")
        if isinstance(content, str):
            if len(content) > max_old_chars:
                cloned[idx]["content"] = _build_tombstone(content)
        elif isinstance(content, list):
            combined = _extract_combined_text(content)
            if len(combined) > max_old_chars:
                cloned[idx]["content"] = _build_tombstone(combined)
    return cloned


def prune_old_images(
    messages: list[dict[str, Any]],
    *,
    keep_recent_images: int = 3,
) -> list[dict[str, Any]]:
    """Keep only the most recent `keep_recent_images` inline base64 images in conversation."""
    keep = max(0, keep_recent_images)
    cloned = [_clone_message(m) for m in messages]
    image_slots: list[tuple[int, int]] = []
    for mi, msg in enumerate(cloned):
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for pi, part in enumerate(content):
            if isinstance(part, dict) and part.get("type") == "image_url":
                image_slots.append((mi, pi))

    if len(image_slots) <= keep:
        return cloned

    to_drop = image_slots[: len(image_slots) - keep]
    for mi, pi in to_drop:
        cloned[mi]["content"][pi] = {
            "type": "text",
            "text": "[earlier screenshot omitted to save context budget]",
        }
    return cloned


def _estimate_single_message_tokens(msg: dict[str, Any]) -> int:
    image_count = 0
    char_count = len(str(msg.get("role", "")))

    name = msg.get("name")
    if name:
        char_count += len(str(name))

    content = msg.get("content")
    if isinstance(content, str):
        char_count += len(content)
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, str):
                char_count += len(part)
            elif isinstance(part, dict):
                ptype = part.get("type")
                if ptype == "image_url":
                    image_count += 1
                elif ptype == "text":
                    char_count += len(str(part.get("text", "")))
                else:
                    char_count += len(json.dumps(part, ensure_ascii=False))
    elif content is not None:
        char_count += len(json.dumps(content, ensure_ascii=False))

    tool_calls = msg.get("tool_calls")
    if tool_calls:
        char_count += len(json.dumps(tool_calls, ensure_ascii=False))

    return (image_count * _IMAGE_TOKEN_ESTIMATE) + int(char_count / 2.5)


def estimate_messages_tokens(
    messages: list[dict[str, Any]],
    *,
    last_prompt_tokens: int = 0,
    last_msg_count: int = 0,
) -> int:
    """Estimate prompt token count without ever counting raw base64 image payload strings."""
    if last_prompt_tokens > 0 and 0 < last_msg_count <= len(messages):
        delta = sum(_estimate_single_message_tokens(m) for m in messages[last_msg_count:])
        return last_prompt_tokens + delta
    return sum(_estimate_single_message_tokens(m) for m in messages)


def _group_turns(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group messages from index 2 onward into atomic turns (never split tool_calls/tool)."""
    turns: list[list[dict[str, Any]]] = []
    i = 2
    n = len(messages)
    while i < n:
        msg = messages[i]
        if msg.get("role") == "assistant":
            turn = [msg]
            i += 1
            while i < n and messages[i].get("role") == "tool":
                turn.append(messages[i])
                i += 1
            while i < n and messages[i].get("role") == "user":
                turn.append(messages[i])
                i += 1
            turns.append(turn)
        else:
            turns.append([msg])
            i += 1
    return turns


def _extract_previous_summary(user_msg: dict[str, Any]) -> str:
    """Extract existing `[WORKING SCRATCHPAD]` / `[CONTEXT SUMMARY]` content from Turn 0 user msg."""
    content = user_msg.get("content")
    text = _extract_combined_text(content) if isinstance(content, list) else str(content or "")
    matches = [body.strip() for _tag, body in _SUMMARY_CONTENT_RE.findall(text) if body.strip()]
    return "\n".join(matches)


def _render_single_turn(turn: list[dict[str, Any]], turn_idx: int, max_chars: int = 12_000) -> str:
    lines: list[str] = [f"--- Turn {turn_idx} ---"]
    for msg in turn:
        role = msg.get("role", "unknown")
        content = msg.get("content")
        if isinstance(content, list):
            text = _extract_combined_text(content)
            img_n = sum(
                1 for p in content if isinstance(p, dict) and p.get("type") == "image_url"
            )
            if img_n:
                text = f"{text} [+{img_n} image(s)]".strip()
        else:
            text = str(content or "")
        if role == "assistant" and msg.get("tool_calls"):
            calls = [
                f"{tc.get('function', {}).get('name', '?')}({str(tc.get('function', {}).get('arguments', ''))[:160]})"
                for tc in msg["tool_calls"]
                if isinstance(tc, dict)
            ]
            lines.append(f"assistant: {text[:300]} | calls={'; '.join(calls)}")
        else:
            lines.append(f"{role}: {text[:600]}")
    rendered = "\n".join(lines)
    if max_chars > 0 and len(rendered) > max_chars:
        marker = "\n...[turn truncated]...\n"
        budget = max(0, max_chars - len(marker))
        head_len = budget // 4
        tail_len = budget - head_len
        if tail_len <= 0:
            return rendered[-max_chars:]
        return rendered[:head_len] + marker + rendered[-tail_len:]
    return rendered


def _render_turns_for_summary(turns: list[list[dict[str, Any]]], max_chars: int = 32_000) -> str:
    joined = "\n".join(
        _render_single_turn(turn, t_idx, max_chars=0)
        for t_idx, turn in enumerate(turns, start=1)
    )
    if len(joined) > max_chars:
        marker = "\n...[middle turns truncated to preserve newest old turns]...\n"
        budget = max(0, max_chars - len(marker))
        head_len = budget // 4
        tail_len = budget - head_len
        if tail_len <= 0:
            return joined[-max_chars:]
        return joined[:head_len] + marker + joined[-tail_len:]
    return joined


def _split_turns_into_chunks(
    turns: list[list[dict[str, Any]]],
    *,
    max_chars: int = 12_000,
    max_turns: int = 8,
    max_chunks: int = 3,
) -> list[str]:
    """Split old turns into bounded chunks, folding overflow oldest chunks into chunk 0."""
    if not turns:
        return []
    eff_max_chars = max(200, int(max_chars))
    eff_max_turns = max(1, int(max_turns))
    eff_max_chunks = max(1, int(max_chunks))

    rendered_turns = [
        _render_single_turn(turn, t_idx, max_chars=eff_max_chars)
        for t_idx, turn in enumerate(turns, start=1)
    ]

    chunks: list[str] = []
    cur: list[str] = []
    cur_chars = 0
    for t_str in rendered_turns:
        sep = 1 if cur else 0
        if cur and (len(cur) >= eff_max_turns or cur_chars + sep + len(t_str) > eff_max_chars):
            chunks.append("\n".join(cur))
            cur = [t_str]
            cur_chars = len(t_str)
        else:
            cur.append(t_str)
            cur_chars += sep + len(t_str)
    if cur:
        chunks.append("\n".join(cur))

    if len(chunks) > eff_max_chunks:
        keep_tail = eff_max_chunks - 1
        overflow = chunks[: len(chunks) - keep_tail] if keep_tail > 0 else chunks
        tail_chunks = chunks[-keep_tail:] if keep_tail > 0 else []
        packed = "\n".join(overflow)
        if len(packed) > eff_max_chars:
            marker = "\n...[older chunks truncated to preserve newest turns]...\n"
            budget = max(0, eff_max_chars - len(marker))
            head_len = budget // 4
            tail_len = budget - head_len
            if tail_len <= 0:
                packed = packed[-eff_max_chars:]
            else:
                packed = packed[:head_len] + marker + packed[-tail_len:]
        chunks = [packed, *tail_chunks]
    return chunks


def _strip_code_fence(text: str) -> str:
    s = (text or "").strip()
    m = _CODE_FENCE_STRIP_RE.match(s)
    if m:
        return m.group(1).strip()
    return s


def _has_odd_unescaped_quotes(text: str) -> bool:
    count = 0
    escaped = False
    for ch in text:
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == '"':
            count += 1
    return (count % 2) == 1


def _detect_summary_truncation(text: str, finish_reason: str | None) -> tuple[bool, str | None]:
    """Deterministically detect empty, length-truncated, unclosed, or malformed summaries."""
    raw = (text or "").strip()
    if not raw:
        return True, "empty_response"
    if (finish_reason or "").strip().lower() == "length":
        return True, "finish_reason_length"
    if raw.startswith("```") and "```" not in raw[3:]:
        return True, "unclosed_code_fence"

    candidate = _strip_code_fence(raw)
    if candidate.startswith("{"):
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            return True, "truncated_or_invalid_json"
        if not isinstance(obj, dict):
            return True, "invalid_json_root"
        return False, None

    if ("{" in raw and raw.count("{") > raw.count("}")) or (
        "[" in raw and raw.count("[") > raw.count("]")
    ):
        return True, "unbalanced_delimiters"
    if len(raw) >= 120:
        if raw.endswith((",", ":", ";", "(", "[", "{", "\\", "->", "=")) or _has_odd_unescaped_quotes(
            raw
        ):
            return True, "mid_sentence_cutoff"
    return False, None


async def _invoke_summarizer(
    summarizer: Callable[..., Awaitable[Any]],
    payload: str,
    *,
    ultra_compact: bool = False,
    feedback_note: str = "",
) -> tuple[str, str | None]:
    """Invoke summarizer supporting `(payload)`, `ultra_compact=...`, and `feedback_note=...`."""
    try:
        sig_params = inspect.signature(summarizer).parameters
    except (TypeError, ValueError):
        sig_params = {}
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
    accepts_ultra = "ultra_compact" in sig_params or has_var_kw
    accepts_feedback = "feedback_note" in sig_params or has_var_kw

    call_payload = payload
    kwargs: dict[str, Any] = {}
    if accepts_ultra:
        kwargs["ultra_compact"] = ultra_compact
    elif ultra_compact:
        call_payload = f"{_ULTRA_COMPACT_PREFIX}{call_payload}"
    if accepts_feedback:
        kwargs["feedback_note"] = feedback_note
    elif feedback_note:
        call_payload = f"[CORRECTION: {feedback_note}]\n\n{call_payload}"

    raw = await summarizer(call_payload, **kwargs)

    if isinstance(raw, dict):
        text = str(raw.get("text", "") or "").strip()
        fr_raw = raw.get("finish_reason")
        finish_reason = str(fr_raw).strip().lower() if fr_raw else None
        return text, finish_reason
    return str(raw or "").strip(), None


def _grounding_id_forms(token: str) -> set[str]:
    upper = token.upper()
    hyph = re.sub(r"[-_]", "-", upper)
    forms = {upper, hyph}
    no_sep = re.sub(r"[-_]", "", upper)
    if len(no_sep) >= 5:
        forms.add(no_sep)
    return forms


def _is_grounding_candidate_id(token: str) -> bool:
    if not token or not any(ch.isdigit() for ch in token):
        return False
    hyph = re.sub(r"[-_]", "-", token)
    if token in _ID_NOISE_EXACT or hyph in _ID_NOISE_EXACT:
        return False
    prefix_match = re.match(r"^([A-Z]+)", token)
    prefix = prefix_match.group(1) if prefix_match else ""
    if prefix in _GROUNDING_ID_NOISE_PREFIXES:
        return False
    return True


def _normalize_date_candidates(match: re.Match[str]) -> list[str]:
    """Return valid canonical `YYYY-MM-DD` candidates for a date match (d/m/yyyy first)."""
    if match.group(5) is not None:
        y, m, d = int(match.group(5)), int(match.group(7)), int(match.group(8))
        if 1900 <= y <= 2100 and 1 <= m <= 12 and 1 <= d <= 31:
            return [f"{y:04d}-{m:02d}-{d:02d}"]
        return []
    a, b, y = int(match.group(1)), int(match.group(3)), int(match.group(4))
    if not (1900 <= y <= 2100):
        return []
    candidates: list[str] = []
    if 1 <= b <= 12 and 1 <= a <= 31:
        candidates.append(f"{y:04d}-{b:02d}-{a:02d}")
    if 1 <= a <= 12 and 1 <= b <= 31:
        alt = f"{y:04d}-{a:02d}-{b:02d}"
        if alt not in candidates:
            candidates.append(alt)
    return candidates


def _normalize_date_token(match: re.Match[str]) -> str | None:
    """Return canonical `YYYY-MM-DD` for output checking (d/m/yyyy preferred for ambiguous dates)."""
    candidates = _normalize_date_candidates(match)
    return candidates[0] if candidates else None


def _extract_source_grounding_sets(source_text: str) -> tuple[set[str], set[str]]:
    source_ids: set[str] = set()
    source_dates: set[str] = set()
    if not source_text:
        return source_ids, source_dates
    for pattern in (_GROUNDING_SOURCE_ID_RE, _GROUNDING_SOURCE_2SEG_RE):
        for m in pattern.finditer(source_text):
            tok = m.group(1)
            if any(ch.isdigit() for ch in tok):
                source_ids.update(_grounding_id_forms(tok))
    for m in _GROUNDING_DATE_RE.finditer(source_text):
        source_dates.update(_normalize_date_candidates(m))
    return source_ids, source_dates


def _filter_ungrounded_delta_state(
    incoming: dict[str, Any],
    source_text: str,
) -> tuple[dict[str, Any], list[str]]:
    """Deterministically strip ungrounded business IDs and dates without mutating `incoming`."""
    source_ids, source_dates = _extract_source_grounding_sets(source_text)
    ungrounded: list[str] = []
    seen_ungrounded: set[str] = set()

    def _record(tok: str) -> None:
        if tok not in seen_ungrounded:
            seen_ungrounded.add(tok)
            ungrounded.append(tok)

    def _find_spans(text: str) -> list[tuple[int, int, str]]:
        if not text:
            return []
        raw_spans: list[tuple[int, int, str]] = []
        pos = 0
        while pos < len(text):
            m = _GROUNDING_OUTPUT_ID_RE.search(text, pos)
            if not m:
                break
            tok = m.group(1)
            if not _is_grounding_candidate_id(tok):
                sep_m = re.match(r"^[A-Z]+[-_]", tok)
                pos = m.start(1) + sep_m.end() if sep_m else m.end(1)
                continue
            if not (_grounding_id_forms(tok) & source_ids):
                raw_spans.append((m.start(1), m.end(1), tok))
            pos = m.end(1)
        for m in _GROUNDING_DATE_RE.finditer(text):
            norm = _normalize_date_token(m)
            if norm is not None and norm not in source_dates:
                raw_spans.append((m.start(0), m.end(0), m.group(0)))
        if not raw_spans:
            return []
        raw_spans.sort(key=lambda sp: (sp[0], -(sp[1] - sp[0])))
        merged: list[tuple[int, int, str]] = []
        last_end = -1
        for start, end, tok in raw_spans:
            if start < last_end:
                continue
            merged.append((start, end, tok))
            last_end = end
        return merged

    def _scrub_text(text: str) -> str:
        spans = _find_spans(text)
        if not spans:
            return text
        parts: list[str] = []
        cursor = 0
        for start, end, tok in spans:
            _record(tok)
            parts.append(text[cursor:start])
            parts.append(_GROUNDING_UNVERIFIED_TAG)
            cursor = end
        parts.append(text[cursor:])
        return "".join(parts)

    filtered: dict[str, Any] = {}
    if "goal" in incoming:
        filtered["goal"] = _scrub_text(str(incoming.get("goal", "") or ""))

    for map_key in ("entities", "output_requirements", "completed_actions"):
        raw_map = incoming.get(map_key)
        if not isinstance(raw_map, dict):
            filtered[map_key] = {}
            continue
        clean_map: dict[str, str] = {}
        for k, v in raw_map.items():
            if v is None:
                continue
            ks = str(k).strip()
            vs = str(v).strip()
            if not ks:
                continue
            key_spans = _find_spans(ks)
            if key_spans:
                for _s, _e, tok in key_spans:
                    _record(tok)
                for _s, _e, tok in _find_spans(vs):
                    _record(tok)
                continue
            clean_map[ks] = _scrub_text(vs)
        filtered[map_key] = clean_map

    if "open_items" in incoming:
        filtered["open_items"] = [
            _scrub_text(str(item)) for item in (incoming.get("open_items") or [])
        ]
    if "add_open_items" in incoming:
        filtered["add_open_items"] = [
            _scrub_text(str(item)) for item in (incoming.get("add_open_items") or [])
        ]
    if "done_open_items" in incoming:
        filtered["done_open_items"] = list(incoming.get("done_open_items") or [])

    return filtered, ungrounded


def _clone_scratchpad_state(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "goal": str(state.get("goal", "") or ""),
        "entities": dict(state.get("entities") or {}),
        "output_requirements": dict(state.get("output_requirements") or {}),
        "completed_actions": dict(state.get("completed_actions") or {}),
        "open_items": list(state.get("open_items") or []),
    }


def _normalize_str_list(raw: Any) -> list[str]:
    out: list[str] = []
    if isinstance(raw, list):
        for item in raw:
            if item is None:
                continue
            s = str(item).strip()
            if s and s not in out:
                out.append(s)
    elif isinstance(raw, str) and raw.strip():
        out.append(raw.strip())
    return out


def _parse_scratchpad_state(text: str) -> tuple[dict[str, Any] | None, bool]:
    """Parse structured scratchpad JSON into canonical 5-key dict + optional delta keys + `has_explicit_open_items`."""
    candidate = _strip_code_fence(text)
    if not candidate.startswith("{"):
        return None, False
    try:
        obj = json.loads(candidate)
    except json.JSONDecodeError:
        return None, False
    if not isinstance(obj, dict):
        return None, False
    if obj and not any(k in _SCRATCHPAD_SCHEMA_KEYS for k in obj):
        return None, False

    has_explicit_open_items = "open_items" in obj
    goal = str(obj.get("goal", "") or "").strip()
    state: dict[str, Any] = {"goal": goal}
    for map_key in ("entities", "output_requirements", "completed_actions"):
        raw_map = obj.get(map_key)
        norm_map: dict[str, str] = {}
        if isinstance(raw_map, dict):
            for k, v in raw_map.items():
                if v is None:
                    continue
                ks = str(k).strip()
                if ks:
                    norm_map[ks] = str(v).strip()
        state[map_key] = norm_map

    state["open_items"] = _normalize_str_list(obj.get("open_items"))
    if "add_open_items" in obj:
        state["add_open_items"] = _normalize_str_list(obj.get("add_open_items"))
    if "done_open_items" in obj:
        state["done_open_items"] = _normalize_str_list(obj.get("done_open_items"))
    return state, has_explicit_open_items


def _merge_scratchpad_state(
    prev: dict[str, Any] | None,
    incoming: dict[str, Any],
    *,
    has_explicit_open_items: bool = True,
    max_map_entries: int = 80,
    max_open_items: int = 20,
) -> dict[str, Any]:
    """Deterministically merge structured delta/full state so newer keys overwrite stale values."""
    base: dict[str, Any] = (
        prev
        if isinstance(prev, dict)
        else {
            "goal": "",
            "entities": {},
            "output_requirements": {},
            "completed_actions": {},
            "open_items": [],
        }
    )
    inc_goal = str(incoming.get("goal", "") or "").strip()
    merged: dict[str, Any] = {
        "goal": inc_goal if inc_goal else str(base.get("goal", "") or "").strip()
    }
    for map_key in ("entities", "output_requirements", "completed_actions"):
        merged_map: dict[str, str] = dict(base.get(map_key) or {})
        lower_to_key: dict[str, str] = {k.lower(): k for k in merged_map}
        for k, v in (incoming.get(map_key) or {}).items():
            if v is None:
                continue
            ks = str(k).strip()
            vs = str(v).strip()
            if not ks or not vs:
                continue
            kl = ks.lower()
            if kl in lower_to_key:
                canon = lower_to_key[kl]
                merged_map.pop(canon, None)
                merged_map[canon] = vs
            else:
                merged_map[ks] = vs
                lower_to_key[kl] = ks
        while len(merged_map) > max_map_entries:
            oldest_key = next(iter(merged_map))
            merged_map.pop(oldest_key)
        merged[map_key] = merged_map

    add_open = incoming.get("add_open_items")
    done_open = incoming.get("done_open_items")
    if add_open is not None or done_open is not None:
        done_norm = {
            str(x).strip().lower()
            for x in (done_open or [])
            if x is not None and str(x).strip()
        }
        cur_open: list[str] = []
        seen_lower: set[str] = set()
        for item in base.get("open_items") or []:
            if item is None:
                continue
            s = str(item).strip()
            sl = s.lower()
            if s and sl not in done_norm and sl not in seen_lower:
                cur_open.append(s)
                seen_lower.add(sl)
        for item in add_open or []:
            if item is None:
                continue
            s = str(item).strip()
            sl = s.lower()
            if s and sl not in seen_lower:
                cur_open.append(s)
                seen_lower.add(sl)
        if has_explicit_open_items and incoming.get("open_items"):
            for item in incoming.get("open_items") or []:
                if item is None:
                    continue
                s = str(item).strip()
                sl = s.lower()
                if s and sl not in done_norm and sl not in seen_lower:
                    cur_open.append(s)
                    seen_lower.add(sl)
        merged["open_items"] = cur_open[-max_open_items:]
    elif has_explicit_open_items:
        deduped_open: list[str] = []
        for item in incoming.get("open_items") or []:
            if item is None:
                continue
            s = str(item).strip()
            if s and s not in deduped_open:
                deduped_open.append(s)
        merged["open_items"] = deduped_open[-max_open_items:]
    else:
        merged["open_items"] = list(base.get("open_items") or [])[-max_open_items:]
    return merged


def _clip_str(val: str, limit: int) -> str:
    if len(val) <= limit:
        return val
    if limit <= 3:
        return val[:limit]
    return val[: limit - 3] + "..."


def _render_state_key_index(state: dict[str, Any], max_chars: int = 1_200) -> str:
    """Render compact valid JSON key index (no map values) guaranteed `<= max_chars`."""
    limit = max(104, int(max_chars))
    work: dict[str, Any] = {
        "goal": _clip_str(str(state.get("goal", "") or ""), 160),
        "entities_keys": list((state.get("entities") or {}).keys())[-80:],
        "output_requirements_keys": list((state.get("output_requirements") or {}).keys())[-40:],
        "completed_actions_keys": list((state.get("completed_actions") or {}).keys())[-40:],
        "open_items": [_clip_str(str(x), 100) for x in (state.get("open_items") or [])[-20:]],
    }
    compact = json.dumps(work, ensure_ascii=False, separators=(",", ":"))
    if len(compact) <= limit:
        return compact

    for list_key in (
        "entities_keys",
        "completed_actions_keys",
        "open_items",
        "output_requirements_keys",
    ):
        while work[list_key] and len(compact) > limit:
            work[list_key].pop(0)
            compact = json.dumps(work, ensure_ascii=False, separators=(",", ":"))
        if len(compact) <= limit:
            return compact

    if len(compact) > limit:
        empty_goal = json.dumps({**work, "goal": ""}, ensure_ascii=False, separators=(",", ":"))
        avail = max(0, limit - len(empty_goal))
        work["goal"] = _clip_str(work["goal"], avail)
        compact = json.dumps(work, ensure_ascii=False, separators=(",", ":"))
        while work["goal"] and len(compact) > limit:
            work["goal"] = work["goal"][:-1]
            compact = json.dumps(work, ensure_ascii=False, separators=(",", ":"))
    return compact


def _render_scratchpad_state(state: dict[str, Any], max_chars: int = 3_600) -> str:
    """Render canonical state dict as valid JSON guaranteed `<= max_chars`."""
    limit = max(96, int(max_chars))
    work: dict[str, Any] = {
        "goal": str(state.get("goal", "") or ""),
        "entities": dict(state.get("entities") or {}),
        "output_requirements": dict(state.get("output_requirements") or {}),
        "completed_actions": dict(state.get("completed_actions") or {}),
        "open_items": list(state.get("open_items") or []),
    }

    pretty = json.dumps(work, ensure_ascii=False, indent=2)
    if len(pretty) <= limit:
        return pretty

    compact = json.dumps(work, ensure_ascii=False, separators=(",", ":"))
    if len(compact) <= limit:
        return compact

    # Clip long values first (> 160 chars)
    work["goal"] = _clip_str(work["goal"], 160)
    for map_key in ("entities", "output_requirements", "completed_actions"):
        work[map_key] = {k: _clip_str(str(v), 160) for k, v in work[map_key].items()}
    work["open_items"] = [_clip_str(str(v), 160) for v in work["open_items"]]
    compact = json.dumps(work, ensure_ascii=False, separators=(",", ":"))
    if len(compact) <= limit:
        return compact

    # Evict oldest keys from entities, then completed_actions (protect output_requirements & goal)
    for map_key in ("entities", "completed_actions"):
        while work[map_key] and len(compact) > limit:
            oldest = next(iter(work[map_key]))
            work[map_key].pop(oldest)
            compact = json.dumps(work, ensure_ascii=False, separators=(",", ":"))
        if len(compact) <= limit:
            return compact

    while work["open_items"] and len(compact) > limit:
        work["open_items"].pop(0)
        compact = json.dumps(work, ensure_ascii=False, separators=(",", ":"))
    if len(compact) <= limit:
        return compact

    work["goal"] = _clip_str(work["goal"], 80)
    work["output_requirements"] = {
        k: _clip_str(str(v), 80) for k, v in work["output_requirements"].items()
    }
    compact = json.dumps(work, ensure_ascii=False, separators=(",", ":"))
    while work["output_requirements"] and len(compact) > limit:
        oldest = next(iter(work["output_requirements"]))
        work["output_requirements"].pop(oldest)
        compact = json.dumps(work, ensure_ascii=False, separators=(",", ":"))

    if len(compact) > limit:
        empty_goal = json.dumps(
            {**work, "goal": ""}, ensure_ascii=False, separators=(",", ":")
        )
        avail = max(0, limit - len(empty_goal))
        work["goal"] = _clip_str(work["goal"], avail)
        compact = json.dumps(work, ensure_ascii=False, separators=(",", ":"))
        while work["goal"] and len(compact) > limit:
            work["goal"] = work["goal"][:-1]
            compact = json.dumps(work, ensure_ascii=False, separators=(",", ":"))
    return compact


def _merge_summary_into_user_prompt(user_msg: dict[str, Any], summary_text: str) -> dict[str, Any]:
    """Fold/replace a `[WORKING SCRATCHPAD]` block inside Turn 0 user message content."""
    block = f"\n\n[WORKING SCRATCHPAD]\n{summary_text}\n[/WORKING SCRATCHPAD]"
    content = user_msg.get("content")
    if isinstance(content, str):
        base = _SUMMARY_BLOCK_RE.sub("\n", content).rstrip()
        user_msg["content"] = base + block
        return user_msg
    if isinstance(content, list):
        parts = [dict(p) if isinstance(p, dict) else p for p in content]
        for part in parts:
            if isinstance(part, dict) and part.get("type") == "text":
                base = _SUMMARY_BLOCK_RE.sub("\n", str(part.get("text", ""))).rstrip()
                part["text"] = base + block
                user_msg["content"] = parts
                return user_msg
        parts.append({"type": "text", "text": block.strip()})
        user_msg["content"] = parts
        return user_msg
    user_msg["content"] = block.strip()
    return user_msg


def _merge_pinned_facts_into_user_prompt(user_msg: dict[str, Any], pinned_text: str) -> dict[str, Any]:
    """Insert/replace a `[PINNED FACTS]` block independently from `[WORKING SCRATCHPAD]`."""
    clean = (pinned_text or "").strip()
    content = user_msg.get("content")
    if not clean:
        if isinstance(content, str):
            if _PINNED_BLOCK_RE.search(content):
                user_msg["content"] = _PINNED_BLOCK_RE.sub("\n", content).rstrip()
            return user_msg
        if isinstance(content, list):
            parts = [dict(p) if isinstance(p, dict) else p for p in content]
            new_parts: list[Any] = []
            for part in parts:
                if isinstance(part, dict) and part.get("type") == "text":
                    raw_t = str(part.get("text", ""))
                    if _PINNED_BLOCK_RE.search(raw_t):
                        stripped = _PINNED_BLOCK_RE.sub("\n", raw_t).rstrip()
                        if stripped:
                            part["text"] = stripped
                            new_parts.append(part)
                        continue
                new_parts.append(part)
            user_msg["content"] = new_parts
            return user_msg
        return user_msg

    block = f"\n\n[PINNED FACTS]\n{clean}\n[/PINNED FACTS]"
    if isinstance(content, str):
        base = _PINNED_BLOCK_RE.sub("\n", content).rstrip()
        user_msg["content"] = base + block
        return user_msg
    if isinstance(content, list):
        parts = [dict(p) if isinstance(p, dict) else p for p in content]
        for part in parts:
            if isinstance(part, dict) and part.get("type") == "text":
                base = _PINNED_BLOCK_RE.sub("\n", str(part.get("text", ""))).rstrip()
                part["text"] = base + block
                user_msg["content"] = parts
                return user_msg
        parts.append({"type": "text", "text": block.strip()})
        user_msg["content"] = parts
        return user_msg
    user_msg["content"] = block.strip()
    return user_msg


def _normalize_url_key(url: str) -> str:
    s = (url or "").strip().rstrip(".,;:)]}'\"")
    if "://" not in s:
        return s
    scheme, rest = s.split("://", 1)
    if "/" not in rest:
        return f"{scheme.lower()}://{rest.lower()}/"
    host, path = rest.split("/", 1)
    path_clean = path.rstrip("/")
    return f"{scheme.lower()}://{host.lower()}/{path_clean}" if path_clean else f"{scheme.lower()}://{host.lower()}/"


def _add_unique(bucket: list[str], item: str, *, max_items: int | None = None) -> None:
    if not item or item in bucket:
        return
    bucket.append(item)
    if max_items is not None and len(bucket) > max_items:
        del bucket[: len(bucket) - max_items]


def _is_placeholder_email(email: str) -> bool:
    if "@" not in email:
        return True
    domain = email.rsplit("@", 1)[1].strip().lower().rstrip(".")
    if domain in _PLACEHOLDER_EMAIL_DOMAINS:
        return True
    return any(domain.endswith("." + d) for d in _PLACEHOLDER_EMAIL_DOMAINS)


def _is_valid_verified_id(token: str) -> bool:
    if not token or token in _ID_NOISE_EXACT:
        return False
    prefix = re.split(r"[-_/]", token, maxsplit=1)[0]
    if prefix in _ID_NOISE_PREFIXES:
        return False
    if not any(ch.isdigit() for ch in token):
        return False
    return True


def _strip_shell_headers(output: str) -> tuple[int | None, str]:
    """Return `(parsed_exit_code_or_none, body_after_leading_header_lines)`."""
    # Preserve literal '\x0c' form feeds (str.splitlines() splits on '\x0c').
    lines = re.split(r"\r?\n", output or "")
    parsed_rc: int | None = None
    idx = 0
    while idx < len(lines):
        stripped = lines[idx].strip()
        if not stripped:
            idx += 1
            continue
        if stripped.startswith("[exit_code="):
            m = _EXIT_CODE_HEADER_RE.search(stripped)
            if m:
                parsed_rc = int(m.group(1))
            idx += 1
            continue
        if stripped.startswith("[full output:") or stripped.startswith("[saved "):
            idx += 1
            continue
        break
    return parsed_rc, "\n".join(lines[idx:])


def _strip_shell_env_prefix(tokens: list[str]) -> list[str]:
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "env":
            i += 1
            continue
        if "=" in tok and not tok.startswith("-") and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            i += 1
            continue
        break
    return tokens[i:]


def _parse_pdftotext_stage_target(stage: str) -> str | None:
    try:
        tokens = shlex.split(stage)
    except ValueError:
        return None
    tokens = _strip_shell_env_prefix(tokens)
    if not tokens:
        return None
    head = os.path.basename(tokens[0]).lower()
    if head.startswith("python") or head != "pdftotext":
        return None
    pos_args: list[str] = []
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in _PDFTOTEXT_VALUE_FLAGS and i + 1 < len(tokens):
            i += 2
            continue
        if tok.startswith("-") and tok != "-":
            i += 1
            continue
        pos_args.append(tok)
        i += 1
    if len(pos_args) == 2 and pos_args[0].lower().endswith(".pdf") and pos_args[1] == "-":
        return pos_args[0]
    return None


def _parse_piped_pdftotext_stdout_target(command: str) -> tuple[str | None, bool]:
    """Return `(pdf_path, is_wc_pipe)` for `pdftotext <file.pdf> -` or safe passthrough pipes.

    Rejects filtering pipes like `grep`, `awk`, `sed`, `rg`, `cut`, `jq`, or chained commands.
    """
    raw = (command or "").strip()
    if not raw or any(sep in raw for sep in ("\n", "&&", "||", ";")):
        return None, False
    cleaned = _STDERR_REDIRECT_RE.sub(" ", raw).strip()
    if ">" in cleaned:
        return None, False
    stages = [s.strip() for s in cleaned.split("|")]
    if not stages or not stages[0]:
        return None, False
    target = _parse_pdftotext_stage_target(stages[0])
    if target is None:
        return None, False
    is_wc_pipe = False
    for stage in stages[1:]:
        if not stage:
            return None, False
        try:
            stokens = _strip_shell_env_prefix(shlex.split(stage))
        except ValueError:
            return None, False
        if not stokens:
            return None, False
        cmd_name = os.path.basename(stokens[0]).lower()
        if cmd_name not in _PDFTOTEXT_SAFE_PASSTHROUGH_CMDS:
            return None, False
        if cmd_name == "wc":
            is_wc_pipe = True
    return target, is_wc_pipe


def _parse_strict_pdftotext_stdout_target(command: str) -> str | None:
    """Return `<file.pdf>` iff `command` is strictly a standalone `pdftotext ... <file.pdf> -`."""
    raw = (command or "").strip()
    if not raw or "|" in raw:
        return None
    target, _is_wc = _parse_piped_pdftotext_stdout_target(raw)
    return target


def _is_body_empty_pdf(body: str, *, is_wc: bool = False) -> bool:
    stripped = re.sub(r"[\s\x0c]+", " ", body or "").strip()
    if not stripped:
        return True
    if _EMPTY_SECTION_MARKER_RE.match(stripped):
        return True
    if is_wc and re.fullmatch(r"(?:0\s+)*0", stripped):
        return True
    return False


def _extract_batch_pdftotext_results(command: str, body: str) -> tuple[list[str], list[str]]:
    """Parse batch `pdftotext` loop output into `(empty_paths, non_empty_paths)`.

    In shell mode, validates safe passthrough pipelines strictly.
    In Python mode (e.g. `subprocess` calling `pdftotext`), ONLY records positive
    empty-PDF evidence (form-feed-only sections or explicit scanned/no-text markers)
    and returns `non_empty_paths = []` so summary scripts never clear prior detections.
    """
    cmd_clean = _STDERR_REDIRECT_RE.sub(" ", command or "")
    cmd_lower = cmd_clean.lower()
    if "pdftotext" not in cmd_lower or not (body or "").strip():
        return [], []

    if "python" in cmd_lower:
        empty_paths: list[str] = []
        current_pdf: str | None = None
        current_lines: list[str] = []

        def _flush_py_section() -> None:
            nonlocal current_pdf, current_lines
            if not current_pdf:
                current_lines = []
                return
            sec_text = "\n".join(current_lines)
            non_blank = [ln.strip() for ln in current_lines if ln.strip().replace("\x0c", "").strip()]
            if any(_PDF_ERROR_LINE_RE.match(ln) for ln in non_blank):
                current_pdf = None
                current_lines = []
                return
            sec_clean = re.sub(r"[\s\x0c]+", " ", sec_text).strip()
            has_only_ff = "\x0c" in sec_text and not sec_clean
            has_empty_marker = bool(sec_clean) and bool(_EMPTY_SECTION_MARKER_RE.match(sec_clean))
            if has_only_ff or has_empty_marker:
                _add_unique(empty_paths, current_pdf)
            current_pdf = None
            current_lines = []

        # Split strictly on newlines (NOT str.splitlines(), which strips literal '\x0c'!)
        for line in re.split(r"\r?\n", body or ""):
            hm = _BATCH_PDF_HEADER_RE.match(line)
            if hm:
                _flush_py_section()
                current_pdf = next(g for g in hm.groups() if g is not None).strip().strip("'\"")
                continue
            im = _BATCH_PDF_INLINE_RE.match(line)
            if im and current_pdf is None:
                inline_pdf = im.group(1).strip().strip("'\"")
                inline_val = im.group(2).strip(" \t\r")
                if _PDF_ERROR_LINE_RE.match(inline_val):
                    continue
                inline_clean = re.sub(r"[\s\x0c]+", " ", inline_val).strip()
                if ("\x0c" in inline_val and not inline_clean) or (
                    bool(inline_clean) and bool(_EMPTY_SECTION_MARKER_RE.match(inline_clean))
                ):
                    _add_unique(empty_paths, inline_pdf)
                continue
            if current_pdf is not None:
                current_lines.append(line)

        _flush_py_section()
        return empty_paths, []

    pdftotext_segs = list(re.finditer(r"\bpdftotext\b[^;&\n)]*", cmd_clean, re.IGNORECASE))
    if not pdftotext_segs:
        return [], []
    for m in pdftotext_segs:
        seg = m.group(0)
        if ">" in seg:
            return [], []
        stages = [s.strip() for s in seg.split("|")]
        if not re.search(r"(?:^|\s)-(?:\s|$)", stages[0]):
            return [], []
        for st in stages[1:]:
            try:
                stokens = _strip_shell_env_prefix(shlex.split(st))
            except ValueError:
                return [], []
            if not stokens:
                return [], []
            if os.path.basename(stokens[0]).lower() not in _PDFTOTEXT_SAFE_PASSTHROUGH_CMDS:
                return [], []

    is_wc = bool(re.search(r"\|\s*wc\b", cmd_clean))
    empty_paths: list[str] = []
    non_empty_paths: list[str] = []

    current_pdf: str | None = None
    current_lines: list[str] = []

    def _flush_section() -> None:
        nonlocal current_pdf, current_lines
        if not current_pdf:
            current_lines = []
            return
        sec_text = "\n".join(current_lines)
        non_blank = [ln.strip() for ln in current_lines if ln.strip().replace("\x0c", "").strip()]
        if any(_PDF_ERROR_LINE_RE.match(ln) for ln in non_blank):
            current_pdf = None
            current_lines = []
            return
        if _is_body_empty_pdf(sec_text, is_wc=is_wc):
            _add_unique(empty_paths, current_pdf)
        else:
            _add_unique(non_empty_paths, current_pdf)
        current_pdf = None
        current_lines = []

    for line in (body or "").splitlines():
        hm = _BATCH_PDF_HEADER_RE.match(line)
        if hm:
            _flush_section()
            current_pdf = next(g for g in hm.groups() if g is not None).strip().strip("'\"")
            continue
        im = _BATCH_PDF_INLINE_RE.match(line)
        if im and current_pdf is None:
            inline_pdf = im.group(1).strip().strip("'\"")
            inline_val = im.group(2).strip()
            if _PDF_ERROR_LINE_RE.match(inline_val):
                continue
            if _is_body_empty_pdf(inline_val, is_wc=is_wc):
                _add_unique(empty_paths, inline_pdf)
            else:
                _add_unique(non_empty_paths, inline_pdf)
            continue
        if current_pdf is not None:
            current_lines.append(line)

    _flush_section()
    return empty_paths, non_empty_paths


def _extract_strict_curl_get_404_url(command: str) -> str | None:
    """Return the single `*.local` URL iff `command` is a standalone GET `curl`."""
    raw = (command or "").strip()
    if not raw or any(sep in raw for sep in ("\n", "&&", "||", ";", "|")):
        return None
    cleaned = _STDERR_REDIRECT_RE.sub(" ", raw).strip()
    try:
        tokens = shlex.split(cleaned)
    except ValueError:
        return None
    tokens = _strip_shell_env_prefix(tokens)
    if not tokens or os.path.basename(tokens[0]).lower() != "curl":
        return None
    urls: list[str] = []
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-X", "--request") and i + 1 < len(tokens):
            if tokens[i + 1].strip().upper() != "GET":
                return None
            i += 2
            continue
        if tok.startswith("--request="):
            if tok.split("=", 1)[1].strip().upper() != "GET":
                return None
            i += 1
            continue
        if tok.startswith("-X") and len(tok) > 2:
            if tok[2:].strip().upper() != "GET":
                return None
            i += 1
            continue
        if tok in _CURL_NON_GET_FLAGS or any(tok.startswith(f + "=") for f in _CURL_NON_GET_FLAGS):
            return None
        if tok.startswith(("-d", "-F", "-T")) and len(tok) > 2:
            return None
        if tok in (
            "-H",
            "--header",
            "-b",
            "--cookie",
            "-c",
            "--cookie-jar",
            "-u",
            "--user",
            "-o",
            "--output",
            "-w",
            "--write-out",
            "-m",
            "--max-time",
            "--connect-timeout",
        ) and i + 1 < len(tokens):
            i += 2
            continue
        if _LOCAL_URL_RE.fullmatch(tok):
            urls.append(tok)
        elif tok.startswith(("http://", "https://")):
            return None
        i += 1
    return urls[0] if len(urls) == 1 else None


class PinnedFactTracker:
    """Zero-token deterministic Python tracker preserving verified task facts across compaction."""

    def __init__(self) -> None:
        self.required_outputs: list[str] = []
        self.verified_ids: list[str] = []
        self.files_read: list[str] = []
        self.empty_pdfs: list[str] = []
        self.inspected_image_pages: list[tuple[str, int]] = []
        self.saved_shell_paths: list[str] = []
        self.written_outputs: list[str] = []
        self.known_endpoints_ok: list[str] = []
        self.endpoints_404: list[str] = []
        self.internal_emails: list[str] = []
        self.succeeded_mutations: list[str] = []
        self.mutation_fingerprints: set[str] = set()

    def _add_required_output(self, item: str, *, max_items: int = 40) -> None:
        if not item or item in self.required_outputs or len(self.required_outputs) >= max_items:
            return
        self.required_outputs.append(item)

    def _extract_required_outputs(self, text: str) -> None:
        if not text:
            return
        for m in _APP_OUTPUT_FILE_RE.finditer(text):
            p = m.group(0).rstrip(".,;:)]}'\"")
            self._add_required_output(p, max_items=40)
        for m in _CODE_FILENAME_MAP_RE.finditer(text):
            code = m.group(1).strip()
            fname = m.group(2).strip().rstrip(".,;:)]}'\"")
            if code in _CODE_MAP_NOISE:
                continue
            self._add_required_output(f"{code}->{fname}", max_items=40)
        for m in _NUMBERED_OUTPUT_FILE_RE.finditer(text):
            fname = m.group(1).strip().rstrip(".,;:)]}'\"")
            if not fname or fname.startswith("."):
                continue
            if any(x == fname or x.endswith("/" + fname) for x in self.required_outputs):
                continue
            self._add_required_output(fname, max_items=40)

    def _extract_ids_and_emails(self, text: str) -> None:
        if not text:
            return
        for match in _VERIFIED_ID_RE.finditer(text):
            tok = match.group(0)
            if _is_valid_verified_id(tok):
                _add_unique(self.verified_ids, tok, max_items=80)
        for match in _EMAIL_RE.finditer(text):
            addr = match.group(1)
            if not _is_placeholder_email(addr):
                _add_unique(self.internal_emails, addr.lower(), max_items=40)

    def _extract_html_and_endpoints(self, command: str, output: str, *, is_error: bool) -> None:
        for fm in _HTML_FORM_RE.finditer(output):
            attrs = fm.group(1)
            am = _ATTR_ACTION_RE.search(attrs)
            mm = _ATTR_METHOD_RE.search(attrs)
            action = next((g for g in am.groups() if g is not None), "").strip() if am else ""
            method = (next((g for g in mm.groups() if g is not None), "GET") if mm else "GET").strip().upper()
            if action:
                entry = f"{method} {action}"
                _add_unique(self.known_endpoints_ok, entry, max_items=40)
                if action.startswith(("http://", "https://")):
                    nk = _normalize_url_key(action)
                    if nk in self.endpoints_404:
                        self.endpoints_404.remove(nk)

        for hm in _HTML_HREF_LOCAL_RE.finditer(output):
            href = hm.group(1).strip().rstrip(".,;:)]}'\"")
            _add_unique(self.known_endpoints_ok, href, max_items=40)
            nk = _normalize_url_key(href)
            if nk in self.endpoints_404:
                self.endpoints_404.remove(nk)

        cmd_urls = [u.rstrip(".,;:)]}'\"") for u in _LOCAL_URL_RE.findall(command or "")]
        if not cmd_urls:
            return
        has_ok = bool(_HTTP_OK_OUT_RE.search(output or "")) or (
            bool(re.search(r"<(?:!doctype|html|form|body)\b", output or "", re.IGNORECASE))
            and not bool(_HTTP_BAD_OUT_RE.search(output or ""))
            and not is_error
        )
        if _HTTP_404_OUT_RE.search(output or ""):
            if not _HTTP_OK_OUT_RE.search(output or ""):
                solo_get_url = _extract_strict_curl_get_404_url(command or "")
                if solo_get_url is not None:
                    _add_unique(self.endpoints_404, _normalize_url_key(solo_get_url), max_items=40)
            return
        has_bad = bool(_HTTP_BAD_OUT_RE.search(output or ""))
        if has_ok and not has_bad and not is_error:
            for u in cmd_urls:
                _add_unique(self.known_endpoints_ok, u, max_items=40)
                nk = _normalize_url_key(u)
                if nk in self.endpoints_404:
                    self.endpoints_404.remove(nk)

    def observe_instruction(self, instruction: str) -> None:
        text = instruction or ""
        self._extract_required_outputs(text)
        self._extract_ids_and_emails(text)

    def observe_shell_turn(
        self,
        command: str,
        output: str,
        *,
        exit_code: int | None = None,
        is_error: bool = False,
        timed_out: bool = False,
        saved_path: str | None = None,
    ) -> None:
        cmd = command or ""
        out = output or ""
        parsed_rc, body = _strip_shell_headers(out)
        effective_rc = exit_code if exit_code is not None else parsed_rc

        refs_app_output = bool(_APP_OUTPUT_REF_RE.search(cmd))
        if not refs_app_output:
            self._extract_ids_and_emails(out)
            if _READ_CMD_RE.search(cmd) and not is_error and not timed_out and effective_rc in (None, 0):
                self._extract_required_outputs(out)

        if saved_path and saved_path.strip():
            _add_unique(self.saved_shell_paths, saved_path.strip(), max_items=30)
        for m in _SAVED_SHELL_PATH_RE.finditer(out):
            _add_unique(self.saved_shell_paths, m.group(0).rstrip(").:"), max_items=30)

        if _READ_CMD_RE.search(cmd):
            for m in _APP_PATH_RE.finditer(cmd):
                p = m.group(0).rstrip(".,;:)]}'\"")
                if not p.startswith("/app/output/") or _READ_CMD_RE.search(cmd.split(p)[0][-20:]):
                    _add_unique(self.files_read, p, max_items=40)

        if _WRITE_CMD_RE.search(cmd) and not is_error and not timed_out and effective_rc in (None, 0):
            for m in _APP_OUTPUT_PATH_RE.finditer(cmd):
                p = m.group(0).rstrip(".,;:)]}'\"")
                _add_unique(self.written_outputs, p, max_items=30)
                if p.lower().endswith(".pdf") and p in self.empty_pdfs:
                    self.empty_pdfs.remove(p)
            for m in _PDF_WRITE_TARGET_RE.finditer(cmd):
                raw_pdf = next((g for g in m.groups() if g is not None), "").strip("'\"")
                if raw_pdf and raw_pdf in self.empty_pdfs:
                    self.empty_pdfs.remove(raw_pdf)
            cp_m = _CP_MV_PDF_DEST_RE.search(cmd)
            if cp_m:
                dest_pdf = cp_m.group(1).strip("'\"")
                if dest_pdf and dest_pdf in self.empty_pdfs:
                    self.empty_pdfs.remove(dest_pdf)

        # Empty-PDF detection (standalone or safe passthrough pipe, plus batch loops)
        # strictly gated on explicit exit_code == 0, no error, and no timeout.
        if effective_rc == 0 and not is_error and not timed_out:
            piped_target, is_wc_pipe = _parse_piped_pdftotext_stdout_target(cmd)
            if piped_target is not None:
                if _is_body_empty_pdf(body, is_wc=is_wc_pipe):
                    _add_unique(self.empty_pdfs, piped_target, max_items=30)
                elif piped_target in self.empty_pdfs:
                    self.empty_pdfs.remove(piped_target)
            else:
                batch_empty, batch_non_empty = _extract_batch_pdftotext_results(cmd, body)
                for ep in batch_empty:
                    _add_unique(self.empty_pdfs, ep, max_items=30)
                for nep in batch_non_empty:
                    if nep in self.empty_pdfs:
                        self.empty_pdfs.remove(nep)

        self._extract_html_and_endpoints(cmd, out, is_error=is_error)

    def observe_vision_turn(
        self,
        path: str,
        page: int = 1,
        *,
        output: str = "",
        is_error: bool = False,
    ) -> None:
        if is_error:
            return
        clean_path = (path or "").strip()
        if clean_path:
            key = (clean_path, int(page))
            if key not in self.inspected_image_pages:
                self.inspected_image_pages.append(key)
                if len(self.inspected_image_pages) > 40:
                    del self.inspected_image_pages[: len(self.inspected_image_pages) - 40]
        if output:
            self._extract_ids_and_emails(output)

    def record_succeeded_mutation(self, summary: str, fingerprint: str | None = None) -> None:
        clean_sum = (summary or "").strip()
        if clean_sum:
            _add_unique(self.succeeded_mutations, clean_sum, max_items=20)
        if fingerprint:
            self.mutation_fingerprints.add(fingerprint)
        # Invalidate cached 404s because server state changed after a succeeded mutation.
        hosts = {h.lower() for h in _LOCAL_HOST_EXTRACT_RE.findall(clean_sum)}
        if fingerprint and "|" in fingerprint:
            fp_parts = fingerprint.split("|")
            if len(fp_parts) >= 2 and fp_parts[1].split(":")[0].endswith(".local"):
                hosts.add(fp_parts[1].lower())
        if hosts:
            self.endpoints_404 = [
                u
                for u in self.endpoints_404
                if not any(f"://{h}/" in u.lower() or u.lower().endswith(f"://{h}") for h in hosts)
            ]
        else:
            self.endpoints_404.clear()

    def has_mutation_fingerprint(self, fingerprint: str) -> bool:
        return bool(fingerprint) and fingerprint in self.mutation_fingerprints

    def is_empty_pdf(self, path: str) -> bool:
        target = (path or "").strip().strip("'\"")
        return bool(target) and target in self.empty_pdfs

    def is_known_404(self, url: str) -> bool:
        return _normalize_url_key(url) in self.endpoints_404

    def render_block(self, max_chars: int = 3_500) -> str:
        sections: list[str] = []
        if self.required_outputs:
            sections.append("REQUIRED_OUTPUT_FILES: " + "; ".join(self.required_outputs))
        if self.verified_ids:
            sections.append("VERIFIED_IDS: " + ", ".join(self.verified_ids))
        if self.files_read:
            sections.append("FILES_READ: " + ", ".join(self.files_read))
        if self.empty_pdfs:
            sections.append(
                "EMPTY_PDFS (pdf_text=EMPTY -> use inspect_image): " + ", ".join(self.empty_pdfs)
            )
        if self.inspected_image_pages:
            pages = [f"{p}#p{pg}" for p, pg in self.inspected_image_pages]
            sections.append("INSPECTED_IMAGE_PAGES: " + ", ".join(pages))
        if self.saved_shell_paths:
            sections.append("SAVED_SHELL_PATHS: " + ", ".join(self.saved_shell_paths))
        if self.written_outputs:
            sections.append("WRITTEN_OUTPUTS: " + ", ".join(self.written_outputs))
        if self.known_endpoints_ok:
            sections.append("KNOWN_ENDPOINTS_OK: " + "; ".join(self.known_endpoints_ok))
        if self.endpoints_404:
            sections.append("ENDPOINTS_404: " + ", ".join(self.endpoints_404))
        if self.internal_emails:
            sections.append("INTERNAL_EMAILS: " + ", ".join(self.internal_emails))
        if self.succeeded_mutations:
            sections.append("SUCCEEDED_MUTATIONS: " + "; ".join(self.succeeded_mutations))
        if not sections:
            return ""
        text = "\n".join(sections)
        limit = max(0, int(max_chars))
        if len(text) <= limit:
            return text
        if limit <= 3:
            return text[:limit]
        clipped = text[: limit - 3]
        nl = clipped.rfind("\n")
        if nl > limit // 2:
            return clipped[:nl] + "..."
        return clipped + "..."

    def to_dict(self) -> dict[str, Any]:
        return {
            "required_outputs": list(self.required_outputs),
            "verified_ids": list(self.verified_ids),
            "files_read": list(self.files_read),
            "empty_pdfs": list(self.empty_pdfs),
            "inspected_image_pages": [[p, pg] for p, pg in self.inspected_image_pages],
            "saved_shell_paths": list(self.saved_shell_paths),
            "written_outputs": list(self.written_outputs),
            "known_endpoints_ok": list(self.known_endpoints_ok),
            "endpoints_404": list(self.endpoints_404),
            "internal_emails": list(self.internal_emails),
            "succeeded_mutations": list(self.succeeded_mutations),
            "mutation_fingerprints": sorted(self.mutation_fingerprints),
        }


class ContextCompactor:
    """Default compactor combining observation masking, image sliding window, pinned facts, and LLM summary."""

    def __init__(
        self,
        *,
        keep_recent_tools: int = 3,
        max_old_chars: int = 700,
        keep_recent_images: int = 2,
        summarize_threshold_tokens: int = 18_000,
        hard_summarize_threshold_tokens: int = 19_000,
        keep_turns: int = 5,
        max_llm_summaries: int = 2,
        enable_pinned_facts: bool = True,
        max_consecutive_summary_failures: int = 3,
        chunk_max_chars: int = 12_000,
        chunk_max_turns: int = 8,
        max_chunks_per_compaction: int = 3,
    ) -> None:
        self.keep_recent_tools = keep_recent_tools
        self.max_old_chars = max_old_chars
        self.keep_recent_images = keep_recent_images
        self.summarize_threshold_tokens = summarize_threshold_tokens
        self.hard_summarize_threshold_tokens = hard_summarize_threshold_tokens
        self.keep_turns = max(1, int(keep_turns))
        self.max_llm_summaries = max(0, int(max_llm_summaries))
        self.enable_pinned_facts = bool(enable_pinned_facts)
        self.max_consecutive_summary_failures = max(1, int(max_consecutive_summary_failures))
        self.chunk_max_chars = max(200, int(chunk_max_chars))
        self.chunk_max_turns = max(1, int(chunk_max_turns))
        self.max_chunks_per_compaction = max(1, int(max_chunks_per_compaction))
        self.llm_summary_count: int = 0
        self.consecutive_summary_failures: int = 0
        self.last_compaction_event: dict[str, Any] | None = None
        self.canonical_state: dict[str, Any] | None = None

    def compact_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = mask_old_observations(
            messages,
            keep_recent=self.keep_recent_tools,
            max_old_chars=self.max_old_chars,
        )
        out = prune_old_images(out, keep_recent_images=self.keep_recent_images)
        return out

    async def compact_with_llm(
        self,
        messages: list[dict[str, Any]],
        *,
        summarizer: Callable[..., Awaitable[Any]] | None = None,
        last_prompt_tokens: int = 0,
        last_msg_count: int = 0,
        pinned_facts_text: str = "",
        can_retry_ungrounded: Callable[[], bool] | None = None,
    ) -> list[dict[str, Any]]:
        self.last_compaction_event = None
        out = self.compact_messages(messages)
        pinned_clean = str(pinned_facts_text or "").strip() if self.enable_pinned_facts else ""
        est = estimate_messages_tokens(
            out,
            last_prompt_tokens=last_prompt_tokens,
            last_msg_count=last_msg_count,
        )
        if est <= self.summarize_threshold_tokens:
            return out

        # Progressive masking pass A
        out = mask_old_observations(out, keep_recent=3, max_old_chars=700)
        out = prune_old_images(out, keep_recent_images=2)
        if estimate_messages_tokens(out) <= self.summarize_threshold_tokens:
            if pinned_clean and len(out) >= 2:
                out[1] = _merge_pinned_facts_into_user_prompt(_clone_message(out[1]), pinned_clean)
            return out

        # Progressive masking pass B
        out = mask_old_observations(out, keep_recent=2, max_old_chars=500)
        out = prune_old_images(out, keep_recent_images=1)
        hard_threshold = max(self.summarize_threshold_tokens, self.hard_summarize_threshold_tokens)
        est_after_mask = estimate_messages_tokens(out)
        if (
            est_after_mask <= hard_threshold
            or summarizer is None
            or self.llm_summary_count >= self.max_llm_summaries
            or self.consecutive_summary_failures >= self.max_consecutive_summary_failures
            or len(out) <= 2
        ):
            if pinned_clean and len(out) >= 2:
                out[1] = _merge_pinned_facts_into_user_prompt(_clone_message(out[1]), pinned_clean)
            return out

        turns = _group_turns(out)
        if len(turns) <= self.keep_turns:
            if pinned_clean and len(out) >= 2:
                out[1] = _merge_pinned_facts_into_user_prompt(_clone_message(out[1]), pinned_clean)
            return out
        old_turns = turns[: -self.keep_turns]
        recent_turns = turns[-self.keep_turns :]
        while len(recent_turns) > 1 and recent_turns[0][0].get("role") != "assistant":
            old_turns.append(recent_turns.pop(0))
        if not recent_turns or recent_turns[0][0].get("role") != "assistant":
            if pinned_clean and len(out) >= 2:
                out[1] = _merge_pinned_facts_into_user_prompt(_clone_message(out[1]), pinned_clean)
            return out

        chunks = _split_turns_into_chunks(
            old_turns,
            max_chars=self.chunk_max_chars,
            max_turns=self.chunk_max_turns,
            max_chunks=self.max_chunks_per_compaction,
        )
        running_text = _extract_previous_summary(out[1])
        parsed_running, _ = _parse_scratchpad_state(running_text) if running_text else (None, False)
        if self.canonical_state is not None and (not running_text or parsed_running is not None):
            running_state: dict[str, Any] | None = _clone_scratchpad_state(self.canonical_state)
        else:
            running_state = parsed_running
        total_retries_used = 0
        total_ungrounded_filtered = 0
        total_ungrounded_before_filter = 0
        all_ungrounded_sample: list[str] = []
        any_ungrounded_retry = False

        def _record_ungrounded_sample(tokens: list[str]) -> None:
            for tok in tokens:
                if tok not in all_ungrounded_sample and len(all_ungrounded_sample) < 12:
                    all_ungrounded_sample.append(tok)

        for chunk_idx, chunk_text in enumerate(chunks, start=1):
            turns_header = (
                f"=== NEWER TURNS (Chunk {chunk_idx}/{len(chunks)}) ==="
                if len(chunks) > 1
                else "=== NEWER TURNS ==="
            )
            if running_state is not None:
                key_index = _render_state_key_index(running_state)
                payload = (
                    f"=== EXISTING STATE KEY INDEX (reuse exact keys; emit ONLY new/changed keys) ===\n"
                    f"{key_index}\n\n"
                    f"{turns_header}\n{chunk_text}"
                )
            elif running_text:
                payload = (
                    f"=== PREVIOUS SUMMARY ===\n{running_text}\n\n"
                    f"{turns_header}\n{chunk_text}"
                )
            else:
                payload = chunk_text

            grounding_source = "\n".join(
                x
                for x in (
                    chunk_text,
                    json.dumps(running_state, ensure_ascii=False)
                    if running_state is not None
                    else running_text,
                    pinned_clean,
                )
                if x
            )

            chunk_ok = False
            retried_chunk = False
            fail_reason: str | None = None
            resp_text = ""
            feedback_note = ""
            is_grounding_retry = False
            fallback_valid_state: tuple[dict[str, Any], bool, str, list[str]] | None = None
            accepted_parsed: tuple[dict[str, Any] | None, bool] | None = None
            accepted_filtered_tokens: list[str] = []
            chunk_ungrounded_before = 0

            for attempt in range(2):
                if attempt == 1 and is_grounding_retry:
                    try:
                        resp_text, finish_reason = await _invoke_summarizer(
                            summarizer,
                            payload,
                            ultra_compact=False,
                            feedback_note=feedback_note,
                        )
                    except Exception:
                        assert fallback_valid_state is not None
                        fb_state, fb_has_open, fb_text, fb_toks = fallback_valid_state
                        accepted_parsed = (fb_state, fb_has_open)
                        resp_text = fb_text
                        accepted_filtered_tokens = fb_toks
                        chunk_ok = True
                        break
                    is_trunc, _trunc_reason = _detect_summary_truncation(resp_text, finish_reason)
                    if is_trunc:
                        assert fallback_valid_state is not None
                        fb_state, fb_has_open, fb_text, fb_toks = fallback_valid_state
                        accepted_parsed = (fb_state, fb_has_open)
                        resp_text = fb_text
                        accepted_filtered_tokens = fb_toks
                        chunk_ok = True
                        break
                    inc_state, has_open = _parse_scratchpad_state(resp_text)
                    if inc_state is not None:
                        filtered_state, ungrounded = _filter_ungrounded_delta_state(
                            inc_state, grounding_source
                        )
                        chunk_ungrounded_before = max(chunk_ungrounded_before, len(ungrounded))
                        _record_ungrounded_sample(ungrounded)
                        accepted_parsed = (filtered_state, has_open)
                        accepted_filtered_tokens = ungrounded
                    else:
                        assert fallback_valid_state is not None
                        fb_state, fb_has_open, fb_text, fb_toks = fallback_valid_state
                        accepted_parsed = (fb_state, fb_has_open)
                        resp_text = fb_text
                        accepted_filtered_tokens = fb_toks
                    chunk_ok = True
                    break

                ultra = attempt == 1
                if ultra:
                    retried_chunk = True
                    total_retries_used += 1
                try:
                    resp_text, finish_reason = await _invoke_summarizer(
                        summarizer,
                        payload,
                        ultra_compact=ultra,
                    )
                except Exception as exc:
                    fail_reason = f"exception:{type(exc).__name__}"
                    break
                is_trunc, trunc_reason = _detect_summary_truncation(resp_text, finish_reason)
                if is_trunc:
                    fail_reason = trunc_reason or "truncated"
                    continue

                inc_state, has_open = _parse_scratchpad_state(resp_text)
                if inc_state is not None:
                    filtered_state, ungrounded = _filter_ungrounded_delta_state(
                        inc_state, grounding_source
                    )
                    chunk_ungrounded_before = max(chunk_ungrounded_before, len(ungrounded))
                    _record_ungrounded_sample(ungrounded)
                    retry_allowed = (
                        True if can_retry_ungrounded is None else bool(can_retry_ungrounded())
                    )
                    if (
                        attempt == 0
                        and len(ungrounded) >= _GROUNDING_RETRY_THRESHOLD
                        and retry_allowed
                    ):
                        fallback_valid_state = (filtered_state, has_open, resp_text, ungrounded)
                        feedback_note = (
                            f"Các mã/ngày sau KHÔNG có trong log: {', '.join(ungrounded[:12])}. "
                            "Xuất lại delta JSON chỉ dùng chuỗi có mặt nguyên văn trong log."
                        )
                        is_grounding_retry = True
                        any_ungrounded_retry = True
                        retried_chunk = True
                        total_retries_used += 1
                        continue
                    accepted_parsed = (filtered_state, has_open)
                    accepted_filtered_tokens = ungrounded
                else:
                    accepted_parsed = (None, False)
                chunk_ok = True
                break

            if not chunk_ok:
                self.consecutive_summary_failures += 1
                preserved_summary = (
                    _render_scratchpad_state(running_state)
                    if running_state is not None
                    else (running_text or "").strip()
                )
                partial_merged = (chunk_idx - 1) if (chunk_idx > 1 and preserved_summary) else 0
                if partial_merged > 0:
                    self.canonical_state = running_state
                if preserved_summary and len(out) >= 2 and partial_merged > 0:
                    out[1] = _merge_summary_into_user_prompt(
                        _clone_message(out[1]), preserved_summary
                    )
                if pinned_clean and len(out) >= 2:
                    out[1] = _merge_pinned_facts_into_user_prompt(
                        _clone_message(out[1]), pinned_clean
                    )
                self.last_compaction_event = {
                    "status": "fallback_masked",
                    "fallback_reason": fail_reason or "unknown",
                    "chunk_failed": chunk_idx,
                    "chunks_total": len(chunks),
                    "partial_chunks_merged": partial_merged,
                    "structured_state": running_state is not None,
                    "retry_attempted": retried_chunk,
                    "compaction_index": self.llm_summary_count,
                    "tokens_before": est_after_mask,
                    "tokens_after": estimate_messages_tokens(out),
                    "turns_compacted": 0,
                    "turns_kept": len(turns),
                    "summary_text": preserved_summary,
                    "pinned_facts_block": pinned_clean,
                    "ungrounded_tokens_filtered": total_ungrounded_filtered,
                    "ungrounded_tokens_before_filter": total_ungrounded_before_filter,
                    "ungrounded_tokens_sample": all_ungrounded_sample[:12],
                    "ungrounded_retry_triggered": any_ungrounded_retry,
                }
                return out

            total_ungrounded_before_filter += chunk_ungrounded_before
            total_ungrounded_filtered += len(accepted_filtered_tokens)
            inc_state, has_open = accepted_parsed if accepted_parsed is not None else (None, False)
            if inc_state is not None:
                running_state = _merge_scratchpad_state(
                    running_state,
                    inc_state,
                    has_explicit_open_items=has_open,
                )
                running_text = _render_scratchpad_state(running_state)
            else:
                running_state = None
                running_text = resp_text

        self.consecutive_summary_failures = 0
        self.canonical_state = running_state
        summary_clean = (
            _render_scratchpad_state(running_state)
            if running_state is not None
            else running_text.strip()
        )
        est_before = est_after_mask
        self.llm_summary_count += 1
        merged_user = _merge_summary_into_user_prompt(_clone_message(out[1]), summary_clean)
        if pinned_clean:
            merged_user = _merge_pinned_facts_into_user_prompt(merged_user, pinned_clean)
        reassembled = [_clone_message(out[0]), merged_user]
        for turn in recent_turns:
            reassembled.extend(turn)
        est_after = estimate_messages_tokens(reassembled)
        self.last_compaction_event = {
            "status": "compacted",
            "structured_state": running_state is not None,
            "chunks_processed": len(chunks),
            "retries_used": total_retries_used,
            "compaction_index": self.llm_summary_count,
            "tokens_before": est_before,
            "tokens_after": est_after,
            "turns_compacted": len(old_turns),
            "turns_kept": len(recent_turns),
            "summary_text": summary_clean,
            "pinned_facts_block": pinned_clean,
            "ungrounded_tokens_filtered": total_ungrounded_filtered,
            "ungrounded_tokens_before_filter": total_ungrounded_before_filter,
            "ungrounded_tokens_sample": all_ungrounded_sample[:12],
            "ungrounded_retry_triggered": any_ungrounded_retry,
        }
        return reassembled

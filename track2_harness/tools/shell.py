from __future__ import annotations

import ast
import collections
import contextlib
import csv
import hashlib
import itertools
import json
import os
import re
import time
from html.parser import HTMLParser

from track2_harness.protocols import EnvAdapter, ExecResult, ToolResult, ToolSpec, truncate_head_tail

DEFAULT_TIMEOUT_SEC = 60
KILL_GRACE_SEC = 5
EXEC_OVERHEAD_SEC = 10
KEEP_OUTPUT_CHARS = 500
DEDUP_MIN_CHARS = 3_000
DEDUP_HEAD_CHARS = 350
MAX_OUTPUT_CHARS = 12_000
DUPLICATES_BEFORE_STOP = 2
FAILED_REQUESTS_BEFORE_STOP = 3
MAX_TRANSFER_BYTES = 2_000_000
MAX_COMMAND_BYTES = 28_000 if os.name == "nt" else 120_000
NOT_SAVED = "[/tmp is full or not writable: this output is not saved in a file]"

HTML_CONDENSE_THRESHOLD = 8_000
HTML_PARSE_LIMIT = 500_000
HTML_TEXT_PREVIEW_CHARS = 2_000
HTML_SAMPLE_CHARS = 800

CONDENSE_THRESHOLD = 3_000
MIN_VALUE_CHARS = 200
MAX_LITERAL_CHARS = 200_000
MAX_FAILED_VALUES = 200
MIN_TABLE_ROWS = 4
MAX_TABLE_COLUMNS = 12
MIN_LONG_TABLE_ROWS = 20
MAX_REPEATED_LINES = 40
MIN_REPEATED_CHARS = 80
MAX_OUTLINE_LINES = 45
MAX_OUTLINE_DEPTH = 6
MAX_FIELDS = 25
MAX_LINE_CHARS = 300

RUN_SHELL_SPEC = ToolSpec(
    name="run_shell",
    description=(
        "Chạy lệnh bash/Python trong container của task. Mỗi lần gọi là một shell mới (cd/export không được giữ). "
        "Ưu tiên viết script Python ngắn (stdlib urllib/html.parser/re/json khi có thể) để xử lý hàng loạt. "
        "Output dài bị rút gọn; bản đầy đủ nằm ở file ghi trên dòng đầu kết quả, "
        "hãy lọc tiếp từ file đó thay vì chạy lại lệnh."
    ),
    parameters={
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Lệnh bash cần chạy."},
            "timeout_sec": {
                "type": "integer",
                "default": DEFAULT_TIMEOUT_SEC,
                "description": "Thời gian chờ tối đa (giây), giới hạn 1..180.",
            },
        },
        "required": ["command"],
    },
)


_SHELL_ENV = (
    'LANG="${LANG:-C.UTF-8}" CURL_HOME=/tmp PYTHONUNBUFFERED=1 DEBIAN_FRONTEND=noninteractive '
    "PIP_BREAK_SYSTEM_PACKAGES=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_PROGRESS_BAR=off PIP_ROOT_USER_ACTION=ignore "
    "PIP_RETRIES=1"
)
_ESCAPE_PY = r"""import sys
data = sys.stdin.buffer.read()
try:
    data.decode()
except UnicodeDecodeError:
    if b"\0" not in data:
        note = "[bytes that are not UTF-8 are shown as \\xNN: old Vietnamese encoding or a character cut in half]\n"
        data = (note + data.decode("utf-8", "backslashreplace")).encode()
sys.stdout.buffer.write(data)"""


async def exec_with_timeout(env: EnvAdapter, command: str, timeout_sec: int) -> ExecResult:
    try:
        return await env.exec(command, timeout_sec=timeout_sec)
    except (TimeoutError, RuntimeError) as exc:
        if not isinstance(exc, TimeoutError) and "timed out" not in str(exc).lower():
            raise
        return ExecResult(stdout="", stderr="", exit_code=124, timed_out=True)


def wrap_command(command: str, timeout_sec: int, output_path: str) -> str:
    quoted = command.replace("'", "'\\''")
    half = MAX_TRANSFER_BYTES // 2
    return f"""out={output_path}; pipe=$out.pipe; rm -f "$out" "$pipe"
cmd='{quoted}
'
export {_SHELL_ENV}
[ -d /tmp/.vnpt_pylibs ] && export PYTHONPATH="/tmp/.vnpt_pylibs${{PYTHONPATH:+:$PYTHONPATH}}"
[ -f /tmp/.curlrc ] || printf 'silent\\nshow-error\\n' 2>/dev/null >/tmp/.curlrc
run() {{ timeout -k {KILL_GRACE_SEC} {timeout_sec} bash -c "$cmd" </dev/null 2>&1; }}
{{ mkfifo "$pipe" && head -c 65536 /dev/zero >"$out" && exec 3<"$out"; }} 2>/dev/null || {{
  rm -f "$out" "$pipe"; echo "{NOT_SAVED}"
  run | {{ head -c {MAX_TRANSFER_BYTES}; cat >/dev/null; }}; exit ${{PIPESTATUS[0]}}
}}
(ulimit -f 204800; cat || [ $? -gt 128 ] || {{ cat >/dev/null; exit 9; }}) >"$out" <"$pipe" 2>/dev/null 3<&- & collector=$!
run >"$pipe" 3<&-; code=$?
rm -f "$pipe"
for pause in 0.01 0.04 0.15 0.3 0.5; do kill -0 $collector 2>/dev/null || break; sleep $pause; done
kill -0 $collector 2>/dev/null || wait $collector; lost=$?
[ -e "$out" ] || cat <&3 >"$out"
size=$(stat -c %s "$out")
show() {{
  if [ "$size" -le {MAX_TRANSFER_BYTES} ]; then cat "$out"; return; fi
  head -c {half} "$out"; printf '\\n... [%s bytes omitted] ...\\n' $((size - {MAX_TRANSFER_BYTES}))
  tail -c {half} "$out"
}}
if iconv -f UTF-8 -t UTF-8 "$out" >/dev/null 2>&1 || ! command -v python3 >/dev/null; then
  show; keep={KEEP_OUTPUT_CHARS}
else show | python3 -I -c '{_ESCAPE_PY}'; keep={KEEP_OUTPUT_CHARS // 5}; fi
[ $lost -ne 9 ] || printf '\\n[/tmp is full: the command ran to the end but the rest of its output is lost]\\n'
[ "$size" -gt $keep ] || rm -f "$out"
exit $code
"""


_HTML_START_RE = re.compile(r"<!doctype\s+html|<html[\s>]", re.IGNORECASE)
_HTML_TAG_RE = re.compile(
    r"</?(?:html|head|body|div|span|p|a|ul|ol|li|table|thead|tbody|tr|td|th|form|input|select|option|"
    r"button|label|script|style|link|meta|h[1-6]|br|img|nav|section)\b[^<>]*>",
    re.IGNORECASE,
)
_HTML_SAMPLE_RE = re.compile(r"<(?:table|form|main|ul)\b", re.IGNORECASE)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0e-\x1a\x1c-\x1f]")
_BASE64_LINE_RE = re.compile(r"[A-Za-z0-9+/]{60,}={0,2}\r?")
_BASE64_LONG_RE = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{1000,}={0,2}")


def looks_like_html(text: str) -> bool:
    tags = _HTML_TAG_RE.findall(text)
    if len(tags) < 20:
        return False
    if _HTML_START_RE.search(text[:2_000]):
        return True
    return sum(map(len, tags)) >= 0.3 * len(text)


def looks_like_binary(text: str) -> bool:
    sample = text[:20_000]
    return len(_CONTROL_RE.findall(sample)) >= 0.03 * len(sample)


def _is_base64(sample: str) -> bool:
    return all(re.search(chars, sample) for chars in ("[a-z]", "[A-Z]", "[0-9+/]"))


def collapse_base64(text: str) -> str:
    lines: list[str] = []
    block: list[str] = []

    def flush() -> None:
        if len(block) >= 8 and _is_base64("".join(block[:8])):
            lines.append(f"[đã lược {sum(map(len, block))} ký tự base64]")
        else:
            lines.extend(block)
        block.clear()

    for line in text.split("\n"):
        if _BASE64_LINE_RE.fullmatch(line):
            block.append(line)
        else:
            flush()
            lines.append(line)
    flush()
    return _BASE64_LONG_RE.sub(
        lambda m: f"[đã lược {len(m[0])} ký tự base64]" if _is_base64(m[0][:500]) else m[0], "\n".join(lines)
    )


class _PageOutline(HTMLParser):
    _HEADINGS = ("title", "h1", "h2", "h3")
    _BLOCKS = ("p", "div", "li", "tr", "br", "table", "form", "option", "section")
    _FIELDS = ("input", "select", "textarea", "button")

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.headings: list[str] = []
        self.forms: list[str] = []
        self._text: list[str] = []
        self._heading: str | None = None
        self._heading_text: list[str] = []
        self._hidden: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._hidden = tag
        elif tag in self._HEADINGS:
            self._heading, self._heading_text = tag, []
        if tag in self._BLOCKS or tag in self._HEADINGS:
            self._text.append("\n")
        elif tag in ("td", "th"):
            self._text.append(" | ")

        values = {name: value or "" for name, value in attrs}
        if tag == "form":
            method = values.get("method", "get").upper()
            self.forms.append(f"{method} {values.get('action') or '(URL hiện tại)'} |")
        elif tag in self._FIELDS and values.get("name") and self.forms:
            fixed = tag == "button" or values.get("type") in ("hidden", "submit")
            self.forms[-1] += f" {values['name']}" + (f"={values.get('value', '')}" if fixed else "")

    def handle_endtag(self, tag: str) -> None:
        if tag == self._hidden:
            self._hidden = None
        elif tag == self._heading:
            title = " ".join("".join(self._heading_text).split())
            if title:
                self.headings.append(f"<{tag}> {title}")
            self._heading = None

    def handle_data(self, data: str) -> None:
        if self._hidden:
            return
        if self._heading:
            self._heading_text.append(data)
        if self._heading != "title":
            self._text.append(data)

    @property
    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self._text).split("\n"))
        return "\n".join(line for line in lines if line.strip(" |"))


def _first_items(title: str, items: list[str], limit: int, max_chars: int) -> str:
    shown = [item[:max_chars] for item in items[:limit]]
    if len(items) > limit:
        shown.append(f"... và {len(items) - limit} mục khác")
    return "\n".join([title, *shown])


def condense_html(html: str, saved_path: str) -> str:
    page = _PageOutline()
    with contextlib.suppress(Exception):
        page.feed(html[:HTML_PARSE_LIMIT])
        page.close()

    parts = [
        f"[HTML dài {len(html)} ký tự, dưới đây chỉ là bản rút gọn KHÔNG đầy đủ. Trang đầy đủ đã lưu ở {saved_path}: "
        "dùng Python (html.parser/re) đọc file đó và chỉ in các trường cần thiết, không cần gọi lại URL.]"
    ]
    if page.headings:
        parts.append(_first_items("Tiêu đề:", page.headings, limit=12, max_chars=120))
    if page.forms:
        parts.append(_first_items("Form (method action | tên trường):", page.forms, limit=6, max_chars=250))
    if page.text:
        parts.append("Chữ trên trang:\n" + truncate_head_tail(page.text, HTML_TEXT_PREVIEW_CHARS))
    sample = _HTML_SAMPLE_RE.search(html)
    if sample:
        parts.append("Mẫu HTML thô:\n" + html[sample.start() : sample.start() + HTML_SAMPLE_CHARS])
    return "\n\n".join(parts)


def _compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[:limit]}…(+{len(text) - limit} ký tự)"


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    record = dict(pairs)
    if len(record) < len(pairs):
        raise ValueError("duplicate keys")
    return record


def _has_text_keys(value: object) -> bool:
    if isinstance(value, dict):
        return all(isinstance(key, str) and _has_text_keys(item) for key, item in value.items())
    return not isinstance(value, (list, tuple)) or all(map(_has_text_keys, value))


_JSON_DECODER = json.JSONDecoder(object_pairs_hook=_unique_keys)
_VALUE_START_RE = re.compile(r"^[ \t]*(?=[\[{(])", re.MULTILINE)
_DECIMAL_RE = re.compile(
    r""""(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|(-?\d+(?:\.\d+)?[eE][+-]?\d+|-?\d+\.\d+)"""
)


def _keeps_numbers(text: str) -> bool:
    return all(repr(float(match[1])) == match[1] for match in _DECIMAL_RE.finditer(text) if match[1])


def _read_value(text: str, start: int) -> tuple[object, int] | None:
    line_end = text.find("\n", start)
    line_end = len(text) if line_end < 0 else line_end
    with contextlib.suppress(ValueError, RecursionError):
        value, end = _JSON_DECODER.raw_decode(text, start)
        line_end = text.find("\n", end)
        rest = text[end : len(text) if line_end < 0 else line_end]
        return None if rest.strip(" \t\r,") else (value, end)
    line = text[start:line_end].rstrip(" \t\r,")
    if len(text) > MAX_LITERAL_CHARS or line[-1:] not in ("]", "}", ")"):
        return None
    with contextlib.suppress(ValueError, TypeError, SyntaxError, RecursionError, MemoryError):
        value = ast.literal_eval(line)
        if repr(value) == line and _has_text_keys(value):
            return json.loads(_compact(value)), start + len(line)
    return None


def find_values(text: str) -> list[tuple[int, int, list[object]]]:
    found: list[tuple[int, int, list[object]]] = []
    position = failed = 0
    for match in _VALUE_START_RE.finditer(text):
        start = match.end()
        if start < position:
            continue
        result = _read_value(text, start)
        if result is None:
            failed += 1
            if failed > MAX_FAILED_VALUES:
                break
            continue
        value, position = result
        if found and not text[found[-1][1] : start].strip(" \t\r\n,"):
            first, _, values = found.pop()
            values.append(value)
            found.append((first, position, values))
        else:
            found.append((start, position, [value]))
    return found


def _as_table(items: object) -> tuple[list[str], list[str]] | None:
    if not isinstance(items, list) or len(items) < MIN_TABLE_ROWS or not all(isinstance(i, dict) for i in items):
        return None
    names = list(items[0])
    if not 0 < len(names) <= MAX_TABLE_COLUMNS or any(item.keys() != items[0].keys() for item in items):
        return None
    return names, [_compact([item[name] for name in names])[1:-1] for item in items]


def _show_table(title: str, table: tuple[list[str], list[str]]) -> str:
    names, rows = table
    return "\n".join([f"[{title}: {len(rows)} dòng, cột: {_compact(names)[1:-1]}]", *rows])


def show_values(values: list[object]) -> str:
    value = values if len(values) > 1 else values[0]
    table = _as_table(value)
    if table:
        return _show_table("bảng", table)
    if isinstance(value, dict):
        tables = {name: found for name, item in value.items() if (found := _as_table(item))}
        top = {name: f"<bảng {name}>" if name in tables else item for name, item in value.items()}
        return "\n".join([_compact(top), *(_show_table(f"bảng {name}", found) for name, found in tables.items())])
    if len(values) > 1:
        return "\n".join(map(_compact, values))
    if isinstance(value, list) and any(isinstance(item, (dict, list)) for item in value):
        return "[" + ",\n".join(map(_compact, value)) + "]"
    return _compact(value)


def _summarize(values: list[object]) -> str:
    filled = [value for value in values if value is not None and value != ""]
    counts = collections.Counter(map(_compact, filled))
    if len(counts) <= 6:
        parts = [_clip(text, 60) + (f" ×{count}" if count > 1 else "") for text, count in counts.most_common()]
    elif all(isinstance(value, (int, float)) for value in filled):
        parts = [f"{len(counts)} số khác nhau từ {min(filled)} đến {max(filled)}"]
    else:
        parts = [f"{len(counts)} giá trị khác nhau, vd {', '.join(_clip(text, 60) for text in list(counts)[:3])}"]
    if len(filled) < len(values):
        parts.append(f"trống ×{len(values) - len(filled)}")
    return ", ".join(parts)


def _outline(values: list[object], place: str, depth: int = 0) -> list[str]:
    records = [value for value in values if isinstance(value, dict)]
    lists = [value for value in values if isinstance(value, list)]
    others = [value for value in values if not isinstance(value, (dict, list))]
    lines = [f"{place}: {_summarize(others)}"] if others else []
    if depth >= MAX_OUTLINE_DEPTH:
        return lines or [f"{place}: …"]
    names = list(dict.fromkeys(name for record in records for name in record))
    if len(names) > MAX_FIELDS:
        lines.append(f"{place}: {len(names)} khóa, vd {', '.join(map(_compact, names[:3]))}")
        lines += _outline([item for record in records for item in record.values()], f"{place}.*", depth + 1)
    else:
        for name in names:
            items = [record[name] for record in records if name in record]
            some_only = f" (chỉ có ở {len(items)}/{len(records)} mục)" if len(items) < len(records) else ""
            first, *rest = _outline(items, f"{place}.{name}", depth + 1)
            lines += [first + some_only, *rest]
    if lists:
        items = [item for value in lists for item in value]
        lines.append(f"{place}: " + (f"{len(lists)} danh sách, tổng " if len(lists) > 1 else "") + f"{len(items)} mục")
        lines += _outline(items, f"{place}[]", depth + 1)
    return lines or [f"{place}: rỗng"]


def _longest_list(value: object) -> list[object]:
    lists = [value] if isinstance(value, list) else []
    if isinstance(value, dict):
        lists = [_longest_list(item) for item in value.values() if isinstance(item, (dict, list))]
    return max(lists, key=len, default=[])


def _outline_values(values: list[object]) -> str:
    value = values if len(values) > 1 else values[0]
    lines = _outline([value], "$")
    if len(lines) > MAX_OUTLINE_LINES:
        lines = [*lines[:MAX_OUTLINE_LINES], f"… và {len(lines) - MAX_OUTLINE_LINES} trường khác"]
    items = _longest_list(value)
    samples = [(number, items[number - 1]) for number in dict.fromkeys((1, 2, len(items))) if 0 < number <= len(items)]
    shown = [f"mục {number}: {_clip(_compact(item), MAX_LINE_CHARS * 2)}" for number, item in samples]
    if not shown and isinstance(value, dict) and value:
        shown = [f"{_compact(k)}: {_clip(_compact(v), MAX_LINE_CHARS * 2)}" for k, v in list(value.items())[:2]]
    out = ["Cấu trúc:", *(_clip(line, MAX_LINE_CHARS) for line in lines)]
    if shown:
        out += ["Mẫu:", *shown]
    return "\n".join(out)


def condense_json(text: str, saved_path: str, limit: int) -> str | None:
    blocks = []
    for start, end, values in find_values(text):
        raw = text[start:end]
        short = show_values(values) if len(raw) >= MIN_VALUE_CHARS and _keeps_numbers(raw) else raw
        if len(short) <= 0.85 * len(raw) or len(raw) > limit // 2:
            blocks.append([start, end, values, min(short, raw, key=len)])
    if not blocks:
        return None

    total = len(text) - sum(end - start - len(short) for start, end, _, short in blocks)
    outlined = False
    for block in sorted(blocks, key=lambda block: len(block[3]), reverse=True):
        if total <= limit:
            break
        outline = _outline_values(block[2])
        if len(outline) < len(block[3]):
            total -= len(block[3]) - len(outline)
            block[3], outlined = outline, True
    if len(text) - total < 0.15 * len(text):
        return None
    note = (
        f"[JSON dài, dưới đây chỉ là cấu trúc, số lượng và mẫu, KHÔNG đầy đủ. Bản đầy đủ ở {saved_path}: "
        "dùng Python đọc file đó và chỉ in các trường cần thiết, không cần chạy lại lệnh.]"
        if outlined
        else "[JSON được in gọn để tiết kiệm token, KHÔNG thiếu dữ liệu; file gốc vẫn giữ nguyên định dạng.]"
    )
    parts, position = [note + "\n"], 0
    for start, end, _, short in blocks:
        parts += [text[position:start], short]
        position = end
    return "".join([*parts, text[position:]])


def collapse_repeats(text: str) -> str:
    lines, result, position = text.split("\n"), [], 0
    while position < len(lines):
        saved = size = times = 0
        for length in range(1, min(MAX_REPEATED_LINES, (len(lines) - position) // 2) + 1):
            if lines[position] != lines[position + length]:
                continue
            block, count = lines[position : position + length], 1
            while lines[position + count * length : position + (count + 1) * length] == block:
                count += 1
            gain = (count - 1) * sum(len(line) + 1 for line in block)
            if gain > saved:
                saved, size, times = gain, length, count
        if saved < MIN_REPEATED_CHARS:
            result.append(lines[position])
            position += 1
            continue
        result += lines[position : position + size]
        result.append(f"[{f'{size} dòng' if size > 1 else 'dòng'} trên xuất hiện ×{times} lần liên tiếp]")
        position += size * times
    return "\n".join(result)


def _as_number(cell: str) -> object:
    if re.fullmatch(r"-?(?:0|[1-9]\d{0,17})(?:\.\d+)?", cell):
        return float(cell) if "." in cell else int(cell)
    return cell


def outline_table(text: str, saved_path: str) -> str | None:
    lines = [line for line in text.splitlines() if line.strip()]
    for delimiter in ("\t", "|", ";", ","):
        rows = [[cell.strip() for cell in row] for row in csv.reader(lines, delimiter=delimiter)]
        width, count = collections.Counter(map(len, rows)).most_common(1)[0] if rows else (0, 0)
        if width > 1 and count >= max(MIN_LONG_TABLE_ROWS, 0.8 * len(rows)) and len(rows) == len(lines):
            break
    else:
        return None
    inside = [number for number, row in enumerate(rows) if len(row) == width]
    header = rows[inside[0]]
    has_header = all(cell and not re.search(r"\d", cell) for cell in header) and len(set(header)) == width
    if width == 2 and not has_header:
        return None
    names = header if has_header else [f"cột {number}" for number in range(1, width + 1)]
    data = [rows[number] for number in inside[has_header:]]
    parts = [
        f"[Bảng dài {len(data)} dòng × {width} cột, phân cách bằng {delimiter!r}, dưới đây chỉ là thống kê và mẫu, "
        f"KHÔNG đầy đủ. Bản đầy đủ ở {saved_path}: dùng Python (csv) lọc file đó, không cần chạy lại lệnh.]",
        "Cột:" if has_header else "Không thấy dòng tiêu đề. Cột:",
    ]
    for number, name in enumerate(names[:MAX_FIELDS]):
        parts.append(_clip(f"{name}: {_summarize([_as_number(row[number]) for row in data])}", MAX_LINE_CHARS))
    if width > MAX_FIELDS:
        parts.append(f"… và {width - MAX_FIELDS} cột khác")
    others = [lines[number] for number, row in enumerate(rows) if len(row) != width]
    if others:
        parts += [f"{len(others)} dòng nằm ngoài bảng:", *(_clip(line, MAX_LINE_CHARS) for line in others[:8])]
    shown = [_clip(lines[number], MAX_LINE_CHARS * 2) for number in inside]
    return "\n".join([*parts, "Mẫu:", *shown[: 5 + has_header], "...", *shown[-3:]])


_PATTERN_RE = re.compile(r"[0-9a-f]{8,}|\d+", re.IGNORECASE)
_PROBLEM_RE = re.compile(
    r"error|exception|traceback|fail|fatal|critical|denied|refused|timed? ?out|warn|lỗi|thất bại|từ chối|cảnh báo", re.IGNORECASE
)


def outline_lines(text: str, saved_path: str) -> str | None:
    lines = [line for line in text.splitlines() if line.strip()]
    groups: dict[str, list[int]] = {}
    for number, line in enumerate(lines):
        groups.setdefault(_PATTERN_RE.sub("#", line), []).append(number)
    if len(lines) < 2 * MIN_LONG_TABLE_ROWS or len(groups) > 0.3 * len(lines):
        return None
    chosen = sorted(groups.values(), key=lambda group: (not _PROBLEM_RE.search(lines[group[0]]), -len(group)))
    chosen = sorted(chosen[:MAX_OUTLINE_LINES], key=lambda group: group[0])
    parts = [
        f"[Output dài {len(lines)} dòng, các dòng cùng mẫu (chỉ khác số) được gom lại thành ×N, KHÔNG đầy đủ. "
        f"Bản đầy đủ ở {saved_path}: dùng grep hoặc Python lọc file đó, không cần chạy lại lệnh.]"
    ]
    for group in chosen:
        first, last = (_clip(lines[number], MAX_LINE_CHARS) for number in (group[0], group[-1]))
        parts.append(first if len(group) == 1 else f"×{len(group)} {first}" + (f"\n   … đến: {last}" if last != first else ""))
    if len(groups) > len(chosen):
        parts.append(f"… và {len(groups) - len(chosen)} mẫu dòng khác")
    return "\n".join([*parts, "Các dòng cuối:", *(_clip(line, MAX_LINE_CHARS) for line in lines[-5:])])


def condense_text(text: str, saved_path: str, limit: int) -> tuple[str, str]:
    if len(text) >= CONDENSE_THRESHOLD:
        with contextlib.suppress(Exception):
            short = condense_json(text, saved_path, limit)
            if short is not None:
                return "json", short
    short = collapse_repeats(text)
    if len(short) > limit:
        for kind, outline_of in (("table", outline_table), ("log", outline_lines)):
            with contextlib.suppress(Exception):
                outline = outline_of(text, saved_path)
                if outline is not None and len(outline) < limit:
                    return kind, outline
    return ("log" if len(short) < len(text) else "text"), short


def shorten_output(text: str, saved_path: str, limit: int = MAX_OUTPUT_CHARS) -> tuple[str, str]:
    if len(text) <= KEEP_OUTPUT_CHARS:
        return "text", text
    if looks_like_binary(text):
        return "binary", (
            f"[Output là dữ liệu nhị phân ({len(text)} ký tự), không hiển thị. Hãy dùng công cụ đúng loại: "
            "`inspect_image` cho ảnh, `pdftotext` cho PDF, Python `zipfile` cho xlsx/docx, `sqlite3` cho .db, "
            "hoặc mở với đúng bảng mã nếu là văn bản UTF-16.]"
        )
    if len(text) > HTML_CONDENSE_THRESHOLD and looks_like_html(text):
        return "html", condense_html(text, saved_path)
    return condense_text(collapse_base64(text), saved_path, limit)


_WEB_COMMAND_RE = re.compile(r"\b(?:curl|wget|urllib|requests|httpx)\b|https?://", re.IGNORECASE)
_FAILED_REQUEST_RE = re.compile(
    r"curl: \((?:6|7|28|35|52|56)\)|Empty reply from server|Remote end closed connection|Could not resolve host"
    r"|Name or service not known|Connection refused|\bHTTP(?:/[\d.]+| Error)? 404\b|\b404 Not Found\b"
    r"|[\"']status[\"']\s*:\s*404\b|<title>[^<]*\b404\b|Không (?:tìm thấy|có) (?:trang|tài nguyên|đường dẫn)|^\s*404\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_GOOD_REQUEST_RE = re.compile(r"\bHTTP/[\d.]+ 20\d\b|^\s*20\d\s*$|[\"']status[\"']\s*:\s*20\d\b", re.MULTILINE)
_CURL_FAILURE_CODES = (6, 7, 28, 35, 52, 56)
_PLAIN_CSV_RE = re.compile(r"--convert-to[\s=\"',]+csv(?![\w:])")
PLAIN_CSV_NOTE = (
    "[LibreOffice: --convert-to csv writes only the first sheet and breaks Vietnamese letters. For all sheets in UTF-8: "
    "--convert-to 'csv:Text - txt - csv (StarCalc):44,34,76,1,,0,false,true,false,false,false,-1' (files NAME-SHEET.csv)]\n"
)


def is_failed_request(command: str, output: str, exit_code: int) -> bool:
    if len(output) > HTML_CONDENSE_THRESHOLD or _GOOD_REQUEST_RE.search(output):
        return False
    return bool(_FAILED_REQUEST_RE.search(output)) or "curl" in command and exit_code in _CURL_FAILURE_CODES


class ShellTool:
    def __init__(self, *, max_output_chars: int = MAX_OUTPUT_CHARS, max_timeout_sec: int = 180) -> None:
        self.max_output_chars = max_output_chars
        self.max_timeout_sec = max_timeout_sec
        self._numbers = itertools.count(1)
        self._seen_large_outputs: dict[str, tuple[int, str, int]] = {}
        self._repeats: dict[str, int] = {}
        self._dedup_streak = 0
        self._failed_requests = 0

    def _clamp_timeout(self, timeout_sec: object) -> int:
        try:
            value = int(timeout_sec)
        except (TypeError, ValueError, OverflowError):
            value = DEFAULT_TIMEOUT_SEC
        return max(1, min(self.max_timeout_sec, value))

    @staticmethod
    def _reject(command: object) -> str | None:
        if not isinstance(command, str):
            return "command phải là một chuỗi."
        if not command.strip():
            return "empty command (lệnh rỗng)."
        try:
            size = len(command.encode("utf-8")) + command.count('"') + command.count("\\") + 3 * command.count("'")
        except UnicodeEncodeError:
            return "lệnh chứa ký tự Unicode không hợp lệ."
        if "\x00" in command:
            return "lệnh chứa ký tự NUL."
        if size > MAX_COMMAND_BYTES:
            return (
                f"lệnh quá dài (khoảng {size} byte, giới hạn {MAX_COMMAND_BYTES}). "
                "Hãy ghi dữ liệu ra file bằng nhiều lệnh nhỏ (cat >> file <<'EOF') rồi xử lý từ file."
            )
        return None

    def _count_failed_requests(self, command: str, output: str, exit_code: int) -> str:
        if not _WEB_COMMAND_RE.search(command):
            return ""
        self._failed_requests = self._failed_requests + 1 if is_failed_request(command, output, exit_code) else 0
        if self._failed_requests < FAILED_REQUESTS_BEFORE_STOP:
            return ""
        return (
            f" [STOP: {self._failed_requests} web requests in a row failed (404, empty reply or no connection). "
            "Do not guess more URLs. Take real links and forms from a page that already loaded, "
            "or use gui_action if the application only opens in the browser.]"
        )

    async def run(self, env: EnvAdapter, command: str, timeout_sec: int = DEFAULT_TIMEOUT_SEC) -> ToolResult:
        problem = self._reject(command)
        if problem:
            return ToolResult(output=f"Error: {problem}", is_error=True)

        limit = self._clamp_timeout(timeout_sec)
        digest = hashlib.sha256(command.encode("utf-8")).hexdigest()[:4]
        call_no = next(self._numbers)
        path = f"/tmp/run_shell_{call_no}_{digest}.txt"
        started = time.monotonic()
        res = await exec_with_timeout(
            env, wrap_command(command, limit, path), limit + KILL_GRACE_SEC + EXEC_OVERHEAD_SEC
        )
        stopped = res.exit_code in (124, 137) and time.monotonic() - started >= limit
        timed_out = res.timed_out or stopped

        output, stderr = res.stdout or "", res.stderr or ""
        if stderr:
            output += f"\n[STDERR]\n{stderr}"
        output = output.strip("\n") if output.strip() else "(no output)"
        stop_note = self._count_failed_requests(command, output, res.exit_code)

        if res.exit_code == 0 and not timed_out and len(output) >= DEDUP_MIN_CHARS:
            out_hash = hashlib.sha256(output.encode("utf-8", errors="replace")).hexdigest()
            seen = self._seen_large_outputs.get(out_hash)
            if seen is not None:
                prev_call, prev_path, prev_chars = seen
                self._dedup_streak += 1
                self._repeats[out_hash] = times = self._repeats.get(out_hash, 1) + 1
                kind = "binary" if looks_like_binary(output) else ("html" if len(output) > HTML_CONDENSE_THRESHOLD and looks_like_html(output) else "text")
                header = f"[exit_code=0 | full output: {path}]\n"
                notice = (
                    f"[DUPLICATE OUTPUT: identical to call #{prev_call} ({prev_chars} chars, "
                    f"saved at {prev_path}; also saved at {path}). "
                    f"Read/filter {prev_path} with Python/grep instead of repeating this command.]\n"
                )
                if self._dedup_streak >= DUPLICATES_BEFORE_STOP or times > DUPLICATES_BEFORE_STOP:
                    notice += (
                        f"[STOP: {self._dedup_streak} duplicate outputs in a row, this one was returned {times} times. "
                        "Running it again cannot give anything new. Your next step must be different: extract the "
                        f"fields you need from {prev_path}, or change the approach.]"
                    )
                else:
                    notice += f"Head preview:\n{output[:DEDUP_HEAD_CHARS]}"
                return ToolResult(
                    output=header + notice,
                    is_error=False,
                    metadata={
                        "dedup_of_call": prev_call,
                        "dedup_original_path": prev_path,
                        "dedup_streak": self._dedup_streak,
                        "exit_code": 0,
                        "timed_out": False,
                        "original_chars": len(output),
                        "output_kind": kind,
                        "saved_path": path,
                    },
                )
            self._seen_large_outputs[out_hash] = (call_no, path, len(output))

        self._dedup_streak = 0
        is_saved = (len(output) > KEEP_OUTPUT_CHARS or res.timed_out) and not output.startswith(NOT_SAVED)
        header = f"[exit_code={res.exit_code}{' TIMEOUT' if timed_out else ''}"
        header += (f" | full output: {path}]" if is_saved else "]") + stop_note + "\n"
        if timed_out:
            header += (
                f"Lệnh bị dừng sau {limit}s và có thể mới làm được một phần: kiểm tra trạng thái trước khi chạy lại. "
                f"Hãy chia nhỏ việc hoặc tăng timeout_sec (tối đa {self.max_timeout_sec}).\n"
            )
        if res.exit_code == 0 and _PLAIN_CSV_RE.search(command):
            header += PLAIN_CSV_NOTE
        room = max(0, self.max_output_chars - len(header))
        kind, body = shorten_output(output, path, room)
        body = truncate_head_tail(body, max_chars=room)
        return ToolResult(
            output=header + body,
            is_error=(res.exit_code != 0 or timed_out),
            metadata={
                "exit_code": res.exit_code,
                "timed_out": timed_out,
                "original_chars": len(output),
                "output_kind": kind,
                "saved_path": path if is_saved else None,
                "dedup_streak": 0,
                "failed_requests": self._failed_requests,
            },
        )

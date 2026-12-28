from __future__ import annotations

import ast
import asyncio
import base64
import collections
import contextlib
import csv
import hashlib
import itertools
import json
import os
import pathlib
import re
import shlex
import time
import urllib.parse
import zlib

from track2_harness.protocols import EnvAdapter, ExecResult, ToolResult, ToolSpec, truncate_head_tail
from track2_harness.tools import webdoc
from track2_harness.tools.results import NO_RESULTS, list_results, take_results
from track2_harness.tools.webdoc import SURVEY_SEC, outline_script, view_page

DEFAULT_TIMEOUT_SEC = 60
KILL_GRACE_SEC = 5
EXEC_OVERHEAD_SEC = 10
KEEP_OUTPUT_CHARS = 500
SAVE_COMMAND_CHARS = 900
DEDUP_MIN_CHARS = 3_000
DEDUP_HEAD_CHARS = 350
MAX_OUTPUT_CHARS = 12_000
DUPLICATES_BEFORE_STOP = 2
FAILED_REQUESTS_BEFORE_STOP = 3
MAX_TRANSFER_BYTES = 2_000_000
MAX_COMMAND_BYTES = 28_000 if os.name == "nt" else 120_000
NOT_SAVED = "[/tmp is full or not writable: this output is not saved in a file]"

HTML_CONDENSE_THRESHOLD = 8_000
PAGE_LEGEND = "[{tên=giá trị} là ô nhập, chữ (địa chỉ) là link; ô và link cùng dạng chỉ ghi tên, địa chỉ ở lần đầu.]\n"
WEBDOC_DIR = "/tmp/.vnpt_web"
WEBDOC_USE = """from webdoc import get, rows, send  # tự gửi cookie, không cần regex hay HTMLParser
for r in rows(url_danh_sách):  # mọi dòng của MỌI trang, mỗi dòng là dict theo tên cột
    t = get(r["link"])  # trang chi tiết của dòng đó
    t.labels["Nhãn"], t.tables[0][0]["Tên cột"], t.forms["POST /..."]  # form là dict {tên ô: giá trị}
    t.links["chữ của link"], t.status, t.json, t.text, t.body  # body là byte, để lưu file tải về
send(url_đầy_đủ, {**form, "tên ô": giá_trị}, method="POST")  # gửi form hoặc JSON, tự bấm tiếp trang xác nhận, in ra ĐÃ LƯU hay bị từ chối; dữ liệu đã lưu thì không gửi lần hai"""
WEBDOC_LEGEND = f"[Script Python đọc trang web bằng thư viện có sẵn này, url phải đầy đủ:]\n{WEBDOC_USE}\n"
SHORTENED_MARK = "[… đã lược"
LIST_VIEW_CHARS = 5_000
MAX_WEB_HINTS = 3
MAX_SURVEYS_SEC = 45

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
    f'PIP_RETRIES=1 PYTHONPATH="{WEBDOC_DIR}${{PYTHONPATH:+:$PYTHONPATH}}"'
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


_WEB_HOST_RE = re.compile(r"\b(?!gui\.)[\w-]+\.local\b", re.IGNORECASE)
_NOT_SAVED_GREP = r'HTTP(/[0-9.]+| Error)? ?[45][0-9][0-9]|"error" ?:|<title>[^<]*([Kk]hông tìm thấy|[Ll]ỗi|[Xx]ác nhận)|[Xx]ác nhận thao tác'
_USES_SEND_RE = re.compile(r"\bwebdoc\b.*\bsend\(", re.DOTALL)


def note_sent(command: str) -> str:
    if not sends_to_web(command) or _USES_SEND_RE.search(command):
        return ":"
    mark = f"{{ mkdir -p {WEBDOC_DIR} && echo sent >>{WEBDOC_DIR}/{webdoc.SENT_FILE}; }} 2>/dev/null"
    return f"[ $code -ne 0 ] || grep -qE {shlex.quote(_NOT_SAVED_GREP)} \"$out\" || {mark}"


def command_path(command: str) -> str:
    return f"/tmp/cmd_{hashlib.sha256(command.encode('utf-8', 'replace')).hexdigest()[:8]}.sh"


def wrap_command(command: str, timeout_sec: int, output_path: str) -> str:
    quoted = command.replace("'", "'\\''")
    half = MAX_TRANSFER_BYTES // 2
    save = f'printf %s "$cmd" 2>/dev/null >{command_path(command)}' if len(command) >= SAVE_COMMAND_CHARS else ":"
    return f"""out={output_path}; pipe=$out.pipe; rm -f "$out" "$pipe"
cmd='{quoted}
'
{save}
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
{note_sent(command)}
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
{list_results(output_path)}
exit $code
"""


_HTML_START_RE = re.compile(r"<!doctype\s+html|<html[\s>]", re.IGNORECASE)
_ASSIGN_RE = re.compile(
    r"\b([A-Za-z_]\w*)\s*=\s*(?:(?:pathlib\.)?Path\()?f?(?:([\"'])((?:https?:/)?/[^\"'\n]+)\2|((?:https?:/)?/[^\s;\"'`)]+))"
)
URL_RE = re.compile(r"https?://[\w.-]+(?::\d+)?[^\s\"'`<>|;()\\,]*")
ROUTE_RE = re.compile(r"[\"'](/(?!(?:app|tmp|usr|etc|bin|dev|var|opt|home|root|proc|mnt|lib)\b)\w[^\s\"'<>]*)[\"']")
_METHOD_RE = re.compile(
    r"(?:-X|--request)[=\s]*[\"']?(POST|PUT|PATCH|DELETE)\b|[\"'](POST|PUT|PATCH|DELETE)[\"']"
    r"|\b(?:requests|httpx|session|client|s)\.(post|put|patch|delete)\("
)
_BODY_RE = re.compile(r"\bcurl\b[^|;\n]*\s(?:-d|--data(?:-raw|-binary|-urlencode)?|-F|--form)[\s=@\"']")
_CURL_GET_RE = re.compile(r"\bcurl\b[^|;\n]*\s(?:-[a-zA-WYZ]*G[a-zA-Z]*|--get)\b")
_URLLIB_BODY_RE = re.compile(r"\b(?:Request|urlopen)\((?:[^()]|\([^()]*\))*\bdata\s*=")
_HELPER_RE = re.compile(r"\bmethod\s*=\s*[A-Za-z_]|=\s*None\b|\belse None\b")
_FUNCTION_RE = re.compile(r"^([ \t]*)def (\w+)\(.*?(?=^\1\S|\Z)", re.MULTILINE | re.DOTALL)


def expand_variables(command: str) -> str:
    for name, _, quoted, bare in _ASSIGN_RE.findall(command)[:12]:
        value, ends = (quoted or bare).rstrip("/"), (quoted or bare).endswith("/")
        command = re.sub(rf"\$?\{{{name}\}}|\${name}\b", lambda _, v=value: v, command)
        command = re.sub(
            rf"\b{name}\s*([+/])\s*f?([\"'])(/?)", lambda m, v=value, e=ends: f"{m[2]}{v}{'/' if m[1] == '/' or m[3] or e else ''}", command
        )
        command = re.sub(rf"\bjoin\(\s*{name}\s*,\s*f?([\"'])", lambda m, v=value: f"join({m[1]}{v}/", command)
    return command


def method_of(command: str) -> str:
    used = _FUNCTION_RE.sub(lambda m: m[0] if len(re.findall(rf"\b{m[2]}\b", command)) > 1 else "", command)
    joined = used.replace("\\\n", " ")
    match = _METHOD_RE.search(joined)
    if match:
        return next(group for group in match.groups() if group).upper()
    posts = (_BODY_RE.search(joined) and not _CURL_GET_RE.search(joined)) or (_URLLIB_BODY_RE.search(joined) and not _HELPER_RE.search(joined))
    return "POST" if posts else ""


_PAGER_RE = re.compile(r"<a\b[^>]*[?&]\w+=(\d+)[^>]*>\s*(?:\1|(?:(?:trang\s+)?(?:sau|tiếp)|next)\b[^<]*)\s*</a>", re.IGNORECASE)
_NOT_FOUND_RE = re.compile(
    r"\bHTTP(?:/[\d.]+| Error)? 404\b|\b404 Not Found\b|\bstatus\w*[\"']?\s*[:=]\s*404\b|<title>\s*(?:Lỗi )?(?:404|Không tìm thấy|Not Found)"
    r"|\{\s*\"(?:error|message|detail)\"\s*:\s*\"[^\"]*(?:không (?:tìm thấy|tồn tại|có (?:tài nguyên|trang|đường dẫn))|not found)",
    re.IGNORECASE,
)
_LOCAL_HOST_RE = re.compile(r"https?://(?:[\w-]+(?:\.local)?|\d+(?:\.\d+){3})(?::\d+)?(?=[/?#]|$)")
_SCRIPT_FILE_RE = re.compile(r"<script\b[^>]*\bsrc\s*=", re.IGNORECASE)
_NEXT_PART_RE = re.compile(r"\"next(?:_?[A-Za-z]+)?\"\s*:\s*(?:[1-9]\d*|\"[^\"]+\")")
_PART_RE = re.compile(r"(?:trang|page|p|offset)=")
_OPEN_VALUE_RE = re.compile(r"[{}$*\[\\()^|]|%[sd]|=$")
_OPENS_WEB_RE = re.compile(r"\b(?:curl|wget|urlopen|requests|httpx|HTTPConnection)\b")
_USES_WEB_RE = re.compile(rf"{_OPENS_WEB_RE.pattern}|\bwebdoc\b")
_PARSES_HTML_RE = re.compile(r"\bre\.(?:findall|finditer|search|match|compile|split|sub)\(|\bHTMLParser\b")
_NOT_PAGE_RE = re.compile(r"\.(?:pdf|png|jpe?g|gif|webp|xlsx?|docx?|csv|txt|zip|js|css)$", re.IGNORECASE)
_PAGE_MARK = "[Trang web đã đổi thành chữ, KHÔNG phải HTML gốc"
_PAGE_OPEN_RE = re.compile(r"<html[\s>]", re.IGNORECASE)
_PAGE_CLOSE_RE = re.compile(r"</html\s*>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(
    r"</?(?:html|head|body|div|span|p|a|ul|ol|li|table|thead|tbody|tr|td|th|form|input|select|option|"
    r"button|label|script|style|link|meta|h[1-6]|br|img|nav|section)\b[^<>]*>",
    re.IGNORECASE,
)
_CODE_SIGN_RE = re.compile(r"=>|\bfunction\b|\bconst \w")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0e-\x1a\x1c-\x1f]")
_BASE64_LINE_RE = re.compile(r"[A-Za-z0-9+/]{60,}={0,2}\r?")
_BASE64_LONG_RE = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{1000,}={0,2}")


def _is_json(text: str) -> bool:
    if text[:1] in ("{", "["):
        with contextlib.suppress(ValueError, RecursionError):
            json.loads(text)
            return True
    return False


def looks_like_html(text: str) -> bool:
    tags = _HTML_TAG_RE.findall(text)
    if len(tags) < 5 or _is_json(text):
        return False
    if _HTML_START_RE.search(text[:2_000]):
        return True
    return len(tags) >= 20 and sum(map(len, tags)) >= 0.3 * len(text)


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


def show_page(html: str, limit: int) -> str | None:
    with contextlib.suppress(Exception):
        view, is_full = view_page(html, limit - 400)
        if len(view) < 0.8 * len(html):
            note = "đủ nội dung" if is_full else "bảng dài chỉ hiện một phần, KHÔNG đủ dòng: dùng Python lọc file trên, không cần gọi lại URL"
            if len(_PAGE_OPEN_RE.findall(html)) > len(_PAGE_CLOSE_RE.findall(html)):
                note = "KHÔNG đủ: HTML bị cắt trước </html>, trang còn phần chưa tải về"
            return f"{_PAGE_MARK}, {note}. File trên là HTML gốc, {len(html)} ký tự.]\n{view}"
    return None


def _whole_list(url: str) -> str:
    address, _, query = url.partition("?")
    kept = [pair for pair in query.split("&") if pair and not _PART_RE.match(pair)]
    return address + ("?" + "&".join(kept) if kept else "")


def page_urls(command: str) -> list[str]:
    if not _OPENS_WEB_RE.search(command) or re.search(r"\bwebdoc\b", command) or _CURL_GET_RE.search(command) or method_of(command):
        return []
    text = expand_variables(command)
    urls = [url.rstrip(".") for url in URL_RE.findall(text)]
    if len({url.split("/")[2] for url in urls}) != 1:
        return []
    urls += [f"{'/'.join(urls[0].split('/')[:3])}{route}" for route in ROUTE_RE.findall(text)]
    lists = [_whole_list(url) for url in sorted(urls, key=lambda url: url == _whole_list(url)) if url.count("/") > 2]
    return [
        url
        for url in dict.fromkeys(lists)
        if not _OPEN_VALUE_RE.search(url)
        and not _NOT_PAGE_RE.search(url.partition("?")[0])
        and (urllib.parse.urlsplit(url).hostname or "").lower() != "gui.local"
    ]


def has_more(output: str) -> bool:
    if _HTML_START_RE.search(output):
        is_cut = _PAGE_CLOSE_RE.search(output) is None
        return is_cut or _PAGER_RE.search(output) is not None or len(re.findall(r"<tr\b", output, re.IGNORECASE)) > webdoc.LONG_TABLE_ROWS
    return _NEXT_PART_RE.search(output) is not None


def install_webdoc() -> str:
    code = base64.b64encode(zlib.compress(pathlib.Path(webdoc.__file__).read_bytes(), 9)).decode()
    unpack = "import base64,sys,zlib;open(sys.argv[1],'wb').write(zlib.decompress(base64.b64decode(sys.argv[2])))"
    return f'mkdir -p {WEBDOC_DIR} && python3 -c "{unpack}" {WEBDOC_DIR}/$$.new {code} && mv -f {WEBDOC_DIR}/$$.new {WEBDOC_DIR}/webdoc.py'


def survey_command(url: str, csv_path: str, *, install: bool) -> str:
    config = json.dumps({"url": url, "csv": csv_path, "limit": LIST_VIEW_CHARS})
    run = f"python3 {WEBDOC_DIR}/webdoc.py {shlex.quote(config)}"
    return f"{install_webdoc()} && {run}" if install else run


def app_command(url: str, *, install: bool) -> str:
    run = f"python3 {WEBDOC_DIR}/webdoc.py {shlex.quote(json.dumps({'url': url, 'app': True}))}"
    return f"{install_webdoc()} && {run}" if install else run


def list_note(found: dict[str, object]) -> str:
    pages, left = found["pages"], found["left"]
    read = f"Danh sách dài {pages} trang, hệ thống đã đọc hết (chỉ GET)" if pages > 1 else "Bảng dài"
    if left:
        read = f"Danh sách rất dài, hệ thống mới đọc {pages} trang đầu (chỉ GET), còn khoảng {left} trang"
    return (
        f"{read}: {found['rows']} dòng, lưu đủ ở {found['csv']} (đọc bằng csv.DictReader"
        + ("; cột link là địa chỉ của dòng). " if found.get("link") else "). ")
        + ("Dưới đây là đủ các dòng" if found.get("full") else "Dưới đây chỉ là thống kê và các dòng đáng chú ý")
    )


def show_script(script: str, saved_path: str) -> str | None:
    if len(script) <= HTML_CONDENSE_THRESHOLD or len(_CODE_SIGN_RE.findall(script)) < 20:
        return None
    with contextlib.suppress(Exception):
        outline = outline_script(script)
        if outline is not None and len(outline) < 0.5 * len(script):
            return (
                f"[File JavaScript {len(script)} ký tự, dưới đây chỉ là các chỗ gọi máy chủ. Cần xem kỹ mục nào thì "
                f"grep -n -A12 'tên-mục' {saved_path}]\n{outline}"
            )
    return None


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


def shorten_output(text: str, saved_path: str, limit: int = MAX_OUTPUT_CHARS, *, keep_html: bool = False) -> tuple[str, str]:
    if len(text) <= KEEP_OUTPUT_CHARS:
        return "text", text
    if looks_like_binary(text):
        return "binary", (
            f"[Output là dữ liệu nhị phân ({len(text)} ký tự), không hiển thị. Hãy dùng công cụ đúng loại: "
            "`inspect_image` cho ảnh, `pdftotext` cho PDF, Python `zipfile` cho xlsx/docx, `sqlite3` cho .db, "
            "hoặc mở với đúng bảng mã nếu là văn bản UTF-16.]"
        )
    is_long = len(text) > HTML_CONDENSE_THRESHOLD
    if (is_long or (_HTML_START_RE.search(text) and not keep_html)) and looks_like_html(text):
        page = show_page(text, limit)
        if page is not None:
            return "html", page
    script = show_script(text, saved_path)
    if script is not None:
        return "script", script
    return condense_text(collapse_base64(text), saved_path, limit)


_WEB_COMMAND_RE = re.compile(r"\b(?:curl|wget|urllib|requests|httpx)\b|https?://", re.IGNORECASE)
_FAILED_REQUEST_RE = re.compile(
    r"curl: \((?:6|7|28|35|52|56)\)|Empty reply from server|Remote end closed connection|Could not resolve host"
    r"|Name or service not known|Connection refused|\bHTTP(?:/[\d.]+| Error)? 404\b|\b404 Not Found\b"
    r"|[\"']status[\"']\s*:\s*404\b|<title>[^<\n]*(?<![\w-])404\b|Không (?:tìm thấy|có) (?:trang|tài nguyên|đường dẫn)|^\s*404\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_GOOD_REQUEST_RE = re.compile(r"\bHTTP/[\d.]+ 20\d\b|^\s*20\d\s*$|\bstatus\w*[\"']?\s*[:=]\s*20\d\b|\bmáy chủ trả 20\d\b", re.MULTILINE | re.IGNORECASE)
_CURL_FAILURE_CODES = (6, 7, 28, 35, 52, 56)
_PLAIN_CSV_RE = re.compile(r"--convert-to[\s=\"',]+csv(?![\w:])")
PLAIN_CSV_NOTE = (
    "[LibreOffice: --convert-to csv writes only the first sheet and breaks Vietnamese letters. For all sheets in UTF-8: "
    "--convert-to 'csv:Text - txt - csv (StarCalc):44,34,76,1,,0,false,true,false,false,false,-1' (files NAME-SHEET.csv)]\n"
)


SENT_IN_PART_NOTE = (
    "[Script có gửi dữ liệu (POST) rồi lỗi giữa chừng: các mục gửi trước chỗ lỗi có thể ĐÃ được lưu. Đọc lại trạng thái từng mục trên hệ thống, "
    "chỉ gửi tiếp mục chưa xong, đừng chạy lại cả script vì máy chủ từ chối mục đã xử lý. Gặp HTTPError thì in e.read() để biết lý do.]\n"
)


_QUOTED = r"\"(?:[^\"\\]|\\.)*\"|'[^']*'"
_CURL_RE = re.compile(rf"\bcurl\b(?:[^|;&\n\"'\\]|\\.|{_QUOTED})*", re.DOTALL)
_CURL_DATA_RE = re.compile(rf"\s(?:-d|-F|--data(?:-raw|-binary|-urlencode|-ascii)?|--form(?:-string)?)[=\s]*({_QUOTED})", re.DOTALL)
_TEXT_VARIABLE_RE = re.compile(rf"\b([A-Za-z_]\w*)=({_QUOTED})", re.DOTALL)
_COMPUTED_RE = re.compile(r"(?:^.|=)\s*[\[{]|\$\(|`", re.DOTALL)
RAW_BREAK_NOTE = (
    "Error: lệnh CHƯA được chạy. Dữ liệu gửi bằng curl có \\n nằm trong nháy thường, máy chủ sẽ nhận nguyên hai ký tự \\n "
    "chứ không xuống dòng. Hãy xuống dòng thật ngay trong chuỗi, hoặc ghi nội dung ra file bằng cat <<'EOF' rồi dùng "
    "--data-urlencode 'tên_trường@/tmp/noi_dung.txt'. Nếu đúng là muốn gửi ký tự \\n thì gọi lại nguyên lệnh này."
)


_CONFIRM_PAGE_RE = re.compile(
    r"<title>\s*xác nhận|\bxác nhận thao tác\b|\btrước khi xác nhận\b|\bname=[\"']?(?:xac_nhan|confirm\w*)\b", re.IGNORECASE
)
CONFIRM_NOTE = (
    "[CHƯA LƯU: máy chủ mới trả về trang xác nhận, mã 200 ở đây chưa phải là xong. Phải gửi tiếp form trên trang đó, đủ ô cũ kèm ô ẩn mới. "
    'Hàm có sẵn tự làm cả hai bước và in kết quả: from webdoc import send; send(url_đầy_đủ, {tên ô: giá trị}, method="POST")]\n'
)


def sends_to_web(command: str) -> bool:
    return _WEB_HOST_RE.search(command) is not None and method_of(command) != ""


def stops_at_confirmation(command: str, output: str) -> bool:
    knows_it = re.search(r"xac_nhan|confirm", command, re.IGNORECASE) is not None
    return not knows_it and sends_to_web(command) and _CONFIRM_PAGE_RE.search(output) is not None


def sends_raw_breaks(command: str) -> bool:
    def _is_raw(text: str) -> bool:
        return r"\n" in text and not _COMPUTED_RE.search(text)

    names = [name for name, value in _TEXT_VARIABLE_RE.findall(command) if _is_raw(value)]
    uses_name = re.compile(rf"\$\{{?(?:{'|'.join(names)})\b") if names else None
    data = [value for call in _CURL_RE.findall(command) for value in _CURL_DATA_RE.findall(call) if "=" in value]
    return any(_is_raw(value) or (uses_name and value[0] == '"' and uses_name.search(value)) for value in data)


def stopped_while_sending(command: str, output: str) -> bool:
    ends_early = output.rpartition("\n")[2].startswith(("ModuleNotFoundError", "ImportError"))
    return "Traceback (most recent call last):" in output and not ends_early and method_of(command) != "" and not _USES_SEND_RE.search(command)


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
        self._warned: set[str] = set()
        self._has_webdoc = False
        self._surveyed: dict[str, dict[str, object]] = {}
        self._views: set[str] = set()
        self._survey_sec = 0.0
        self._web_hints = 0
        self._address_hints = 0
        self._apis: dict[str, list[str]] = {}
        self._seen_results: dict[str, object] = {}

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
        if SHORTENED_MARK in command:
            return (
                f"lệnh có đoạn '{SHORTENED_MARK} ...]': đó chỉ là bản rút gọn của lệnh cũ trong lịch sử, không chạy được. "
                "Hãy viết đủ script; muốn chạy lại đúng lệnh cũ thì chạy file /tmp/cmd_... ghi trong đoạn đó."
            )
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

    async def _read_whole_list(self, env: EnvAdapter, command: str, output: str, call_no: int) -> tuple[dict[str, object], str] | None:
        url, is_page = next(iter(page_urls(command)), ""), _HTML_START_RE.search(output) is not None
        is_whole = not re.search(r"\||\bpython", command) and (is_page or _is_json(output)) and not has_more(output)
        if not url or url in self._surveyed or (is_whole and (self._has_webdoc or not is_page)) or self._survey_sec > MAX_SURVEYS_SEC:
            return None
        self._surveyed[url] = {}
        started = time.monotonic()
        with contextlib.suppress(ValueError, TypeError, KeyError):
            command = survey_command(url, f"/tmp/bang_{call_no}.csv", install=not self._has_webdoc)
            res = await exec_with_timeout(env, command, SURVEY_SEC + EXEC_OVERHEAD_SEC)
            self._survey_sec += time.monotonic() - started
            about, _, view = (res.stdout or "").partition("\n")
            self._has_webdoc = self._has_webdoc or (res.exit_code == 0 and about.startswith("{"))
            found = json.loads(about)
            if isinstance(found, dict) and found.get("csv") and view.strip():
                self._surveyed[url] = found
                is_new = view not in self._views
                self._views.add(view)
                return (found, view.strip("\n")) if is_new else None
        return None

    async def _read_app(self, env: EnvAdapter, command: str, output: str, *, not_found: bool) -> str:
        hosts = {
            match[0]
            for match in map(_LOCAL_HOST_RE.match, URL_RE.findall(expand_variables(command)))
            if match and (urllib.parse.urlsplit(match[0]).hostname or "").lower() != "gui.local"
        }
        is_app = _HTML_START_RE.search(output) and _SCRIPT_FILE_RE.search(output)
        if len(hosts) != 1 or not (is_app or not_found):
            return ""
        host, started, view = hosts.pop(), time.monotonic(), ""
        real = webdoc.name_routes(self._apis.get(host, []))
        if real and not_found and self._address_hints < MAX_WEB_HINTS:
            self._address_hints += 1
            return f"\n[Nhắc: có địa chỉ không có thật, đừng đoán tiếp. Các địa chỉ thật của {host}: {real}]"
        if host in self._apis or self._survey_sec > MAX_SURVEYS_SEC:
            return ""
        page = next((url for url in page_urls(command) if is_app and url.startswith(host)), f"{host}/")
        res = await exec_with_timeout(env, app_command(page, install=not self._has_webdoc), SURVEY_SEC + EXEC_OVERHEAD_SEC)
        self._survey_sec += time.monotonic() - started
        if res.exit_code == 0:
            self._has_webdoc, view = True, (res.stdout or "").strip("\n")
            self._apis[host] = webdoc.list_api(view).get(host, [])
        return f"\n{view}" if self._apis.get(host) else ""

    def _web_hint(self, command: str, *, not_found: bool) -> str:
        url = next(iter(page_urls(command)), "")
        known = self._surveyed.get(url)
        notes = [f"Danh sách {url} đã có đủ {known['rows']} dòng ở {known['csv']} (đọc bằng csv.DictReader), không cần tải lại."] if known else []
        real = next((found for found in self._surveyed.values() if found.get("link")), None)
        if not_found and real and self._address_hints < MAX_WEB_HINTS and _USES_WEB_RE.search(command):
            self._address_hints += 1
            notes = [
                f"Có địa chỉ bị 404 vì đoán. Địa chỉ thật của từng dòng ở cột link của {real['csv']}, vd {real['link']}; "
                "địa chỉ của file đính kèm và trang khác lấy ở get(link).links."
            ]
        if url and "/api/" not in url and self._has_webdoc and self._web_hints < MAX_WEB_HINTS and _PARSES_HTML_RE.search(command):
            self._web_hints += 1
            notes.append(
                "Tách HTML bằng regex rất dễ sót (dòng có ô nhập khác dòng thường), hãy dùng thư viện có sẵn: from webdoc import get, rows; "
                "rows(url) = mọi dòng của mọi trang (dict), get(r['link']).labels['Nhãn'], .tables, .forms, .links."
            )
        return f"\n[Nhắc: {' '.join(notes)}]" if notes else ""

    def _legend(self) -> str:
        legends = [PAGE_LEGEND, *([WEBDOC_LEGEND] if self._has_webdoc else [])]
        fresh = [legend for legend in legends if legend not in self._warned]
        self._warned.update(fresh)
        return "".join(fresh)

    async def run(self, env: EnvAdapter, command: str, timeout_sec: int = DEFAULT_TIMEOUT_SEC) -> ToolResult:
        problem = self._reject(command)
        if problem:
            return ToolResult(output=f"Error: {problem}", is_error=True)

        if command not in self._warned and sends_raw_breaks(command):
            self._warned.add(command)
            return ToolResult(output=RAW_BREAK_NOTE, is_error=True)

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

        output, listed = await asyncio.to_thread(take_results, res.stdout or "", path, self._seen_results)
        results, stderr = "" if listed is None else f"\n{listed or NO_RESULTS}", res.stderr or ""
        if stderr:
            output += f"\n[STDERR]\n{stderr}"
        output = output.strip("\n") if output.strip() else "(no output)"
        stop_note = self._count_failed_requests(command, output, res.exit_code)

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
        if stopped_while_sending(command, output):
            header += SENT_IN_PART_NOTE
        if stops_at_confirmation(command, output):
            header += CONFIRM_NOTE
        room = max(0, self.max_output_chars - len(header) - len(results))
        opens_page = re.search(r"\b(?:curl|wget)\b", command) is not None and not re.search(r"\bpython", command)
        kind, body = shorten_output(output, path, room, keep_html=not opens_page)
        if method_of(command):
            self._surveyed.clear()
        succeeded = res.exit_code == 0 and not timed_out
        not_found = _NOT_FOUND_RE.search(output) is not None
        whole = await self._read_whole_list(env, command, output, call_no) if succeeded or not_found else None
        legend = self._legend() if whole or (kind == "html" and body.startswith(_PAGE_MARK)) else ""
        if whole is not None:
            found, view = whole
            is_same = opens_page and len(page_urls(command)) == 1
            if is_same and (kind == "html" or ("|" not in command and output.startswith(("{", "[")))):
                kind, mark = str(found["kind"]), _PAGE_MARK if kind == "html" else "[JSON đã đổi thành bảng"
                body = f"{legend}{mark}. {list_note(found)}.]\n{view}"
            else:
                body = truncate_head_tail(body, max(500, room - len(view) - len(legend) - 600))
                body = f"{body}\n{legend}[{list_note(found)}.]\n{view}"
        else:
            hint = await self._read_app(env, command, output, not_found=not_found) if succeeded or not_found else ""
            hint = hint or (self._web_hint(command, not_found=not_found) if succeeded or not_found else "")
            body = truncate_head_tail(legend + body, max(500, room - len(hint))) + hint

        if res.exit_code == 0 and not timed_out and len(output) >= DEDUP_MIN_CHARS:
            out_hash = hashlib.sha256((body if whole else output).encode("utf-8", errors="replace")).hexdigest()
            seen = self._seen_large_outputs.get(out_hash)
            times = self._repeats[out_hash] = self._repeats.get(out_hash, 0) + 1
            is_short_page = kind == "html" and len(body) < DEDUP_MIN_CHARS and times <= DUPLICATES_BEFORE_STOP
            if seen is not None and not is_short_page:
                prev_call, prev_path, prev_chars = seen
                self._dedup_streak += 1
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
                    notice += f"Head preview:\n{(body if kind == 'html' else output)[:DEDUP_HEAD_CHARS]}"
                return ToolResult(
                    output=header + notice + results,
                    is_error=False,
                    metadata={
                        "dedup_of_call": prev_call,
                        "dedup_original_path": prev_path,
                        "dedup_streak": self._dedup_streak,
                        "exit_code": 0,
                        "timed_out": False,
                        "original_chars": len(output),
                        "output_kind": kind if kind in ("binary", "html") else "text",
                        "saved_path": path,
                    },
                )
            self._seen_large_outputs[out_hash] = (call_no, path, len(output))

        self._dedup_streak = 0
        body = truncate_head_tail(body, max_chars=room)
        return ToolResult(
            output=header + body + results,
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

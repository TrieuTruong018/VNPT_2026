from __future__ import annotations

import contextlib
import hashlib
import itertools
import os
import re
import time
import uuid
from html.parser import HTMLParser

from track2_harness.protocols import EnvAdapter, ExecResult, ToolResult, ToolSpec, truncate_head_tail

DEFAULT_TIMEOUT_SEC = 60
KILL_GRACE_SEC = 5
EXEC_OVERHEAD_SEC = 10
KEEP_OUTPUT_CHARS = 500
DEDUP_MIN_CHARS = 3_000
DEDUP_HEAD_CHARS = 350
MAX_TRANSFER_BYTES = 2_000_000
MAX_COMMAND_BYTES = 28_000 if os.name == "nt" else 120_000

HTML_CONDENSE_THRESHOLD = 8_000
HTML_PARSE_LIMIT = 500_000
HTML_TEXT_PREVIEW_CHARS = 2_000
HTML_SAMPLE_CHARS = 800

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
    "PIP_BREAK_SYSTEM_PACKAGES=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_PROGRESS_BAR=off PIP_ROOT_USER_ACTION=ignore"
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
    eof = f"EOF_{uuid.uuid4().hex}"
    half = MAX_TRANSFER_BYTES // 2
    return f"""out={output_path}; pipe=$out.pipe; rm -f "$out" "$pipe"
IFS= read -r -d '' cmd <<'{eof}'
{command}
{eof}
export {_SHELL_ENV}
[ -f /tmp/.curlrc ] || printf 'silent\\nshow-error\\n' 2>/dev/null >/tmp/.curlrc
run() {{ timeout -k {KILL_GRACE_SEC} {timeout_sec} bash -c "$cmd" </dev/null 2>&1; }}
mkfifo "$pipe" 2>/dev/null || {{ run; exit; }}
(ulimit -f 204800; exec cat <"$pipe" >"$out" 2>/dev/null) & collector=$!
run >"$pipe"; code=$?
rm -f "$pipe"
for pause in 0.01 0.04 0.15 0.3 0.5; do kill -0 $collector 2>/dev/null || break; sleep $pause; done
size=$(stat -c %s "$out")
show() {{
  if [ "$size" -le {MAX_TRANSFER_BYTES} ]; then cat "$out"; return; fi
  head -c {half} "$out"; printf '\\n... [%s bytes omitted] ...\\n' $((size - {MAX_TRANSFER_BYTES}))
  tail -c {half} "$out"
}}
if iconv -f UTF-8 -t UTF-8 "$out" >/dev/null 2>&1 || ! command -v python3 >/dev/null; then
  show; keep={KEEP_OUTPUT_CHARS}
else show | python3 -I -c '{_ESCAPE_PY}'; keep={KEEP_OUTPUT_CHARS // 5}; fi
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


def shorten_output(text: str, saved_path: str) -> tuple[str, str]:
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
    return "text", collapse_base64(text)


class ShellTool:
    def __init__(self, *, max_output_chars: int = 24_000, max_timeout_sec: int = 180) -> None:
        self.max_output_chars = max_output_chars
        self.max_timeout_sec = max_timeout_sec
        self._numbers = itertools.count(1)
        self._seen_large_outputs: dict[str, tuple[int, str, int]] = {}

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
            size = len(command.encode("utf-8")) + command.count('"') + command.count("\\")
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

        if res.exit_code == 0 and not timed_out and len(output) >= DEDUP_MIN_CHARS:
            out_hash = hashlib.sha256(output.encode("utf-8", errors="replace")).hexdigest()
            seen = self._seen_large_outputs.get(out_hash)
            if seen is not None:
                prev_call, prev_path, prev_chars = seen
                kind = "binary" if looks_like_binary(output) else ("html" if len(output) > HTML_CONDENSE_THRESHOLD and looks_like_html(output) else "text")
                header = f"[exit_code=0 | full output: {path}]\n"
                head = output[:DEDUP_HEAD_CHARS]
                notice = (
                    f"[DUPLICATE OUTPUT: identical to call #{prev_call} ({prev_chars} chars, "
                    f"saved at {prev_path}; also saved at {path}). "
                    f"Read/filter {prev_path} with Python/grep instead of repeating this command.]\n"
                    f"Head preview:\n{head}"
                )
                return ToolResult(
                    output=header + notice,
                    is_error=False,
                    metadata={
                        "dedup_of_call": prev_call,
                        "dedup_original_path": prev_path,
                        "exit_code": 0,
                        "timed_out": False,
                        "original_chars": len(output),
                        "output_kind": kind,
                        "saved_path": path,
                    },
                )
            self._seen_large_outputs[out_hash] = (call_no, path, len(output))

        kind, body = shorten_output(output, path)

        is_saved = len(output) > KEEP_OUTPUT_CHARS or res.timed_out
        header = f"[exit_code={res.exit_code}{' TIMEOUT' if timed_out else ''}"
        header += f" | full output: {path}]\n" if is_saved else "]\n"
        if timed_out:
            header += (
                f"Lệnh bị dừng sau {limit}s và có thể mới làm được một phần: kiểm tra trạng thái trước khi chạy lại. "
                f"Hãy chia nhỏ việc hoặc tăng timeout_sec (tối đa {self.max_timeout_sec}).\n"
            )
        body = truncate_head_tail(body, max_chars=max(0, self.max_output_chars - len(header)))
        return ToolResult(
            output=header + body,
            is_error=(res.exit_code != 0 or timed_out),
            metadata={
                "exit_code": res.exit_code,
                "timed_out": timed_out,
                "original_chars": len(output),
                "output_kind": kind,
                "saved_path": path if is_saved else None,
            },
        )

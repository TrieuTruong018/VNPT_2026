from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import re
import tarfile
import zipfile
from typing import Any

from track2_harness.protocols import truncate_head_tail
from track2_harness.tools.workbook import Workbook
from track2_harness.tools.workbook_outline import outline

RESULTS_DIR = "/app/output"
RESULTS_STATE = "/tmp/.vnpt_results"
RESULTS_START = f"[Đang có trong {RESULTS_DIR}"
RESULTS_TITLE = "Nội dung thật trong file lúc này, không cần in lại:"
RESULTS_END = f"[hết {RESULTS_DIR}]"
NO_RESULTS = f"{RESULTS_START}: không còn file nào]"
RESULT_LEVELS = ((0, 0), (1, 1), (2, 4), (3, 8), (8, 20), (20, 40), (40, 80))
MAX_RESULTS_CHARS = 2_000
MAX_NAMES_CHARS = 500
MAX_NAMES_PER_FOLDER = 12
MAX_RESULT_FILES = 300
MAX_READ_FILES = 40
MAX_READ_BYTES = 32_768
MAX_TABLE_BYTES = 204_800
MAX_PACKED_CHARS = 2_000_000
MAX_UNZIPPED_BYTES = 4 << 20
MAX_CHANGED_CELLS = 10
MAX_CELL_CHARS = 40
NOT_TEXT = "pdf png jpg jpeg gif webp bmp tif tiff zip gz doc docx pptx xls ods db sqlite".split()


def _mark(path: str) -> str:
    return f"[files {path}]"


def list_results(path: str) -> str:
    skipped = " ".join(f"! -iname '*.{kind}'" for kind in NOT_TEXT)
    tables = " -o ".join(f"-iname '*.{kind}'" for kind in ("xlsx", "csv", "json"))
    return f"""now=$(find {RESULTS_DIR} -type f -printf '%P %s %C@\\n' 2>/dev/null | sort | cksum)
if [ "$now" != "$(cat {RESULTS_STATE} 2>/dev/null)" ]; then
  printf %s "$now" 2>/dev/null >{RESULTS_STATE}
  printf '\\n%s\\n' '{_mark(path)}'
  find {RESULTS_DIR} -type f -printf '%s %P\\n' 2>/dev/null | sort -k2 | head -n {MAX_RESULT_FILES}
  echo
  (cd {RESULTS_DIR} && find . -type f \\( -size -{MAX_READ_BYTES + 1}c {skipped} -o -size -{MAX_TABLE_BYTES + 1}c \\( {tables} \\) \\) -print0 |
    sort -z | head -zn {MAX_READ_FILES} |
    tar --null --no-recursion -T - -czf - | base64 -w0 | head -c {MAX_PACKED_CHARS}) 2>/dev/null
fi"""


def take_results(stdout: str, path: str, seen: dict[str, Any] | None = None) -> tuple[str, str | None]:
    output, found, rest = stdout.rpartition(f"\n{_mark(path)}\n")
    if not found:
        return stdout, None
    listed, _, packed = rest.partition("\n\n")
    sizes = {name: int(size) for size, _, name in (line.partition(" ") for line in listed.splitlines()) if name and size.isdigit()}
    contents: dict[str, bytes] = {}
    with contextlib.suppress(Exception), tarfile.open(fileobj=io.BytesIO(base64.b64decode(packed)), mode="r:gz") as tar:
        for item in tar:
            if item.isfile() and item.size <= MAX_TABLE_BYTES:
                contents[item.name.removeprefix("./")] = tar.extractfile(item).read()
    before, now = dict(seen or {}), {name: _content_of(name, contents.get(name), size) for name, size in sizes.items()}
    if seen is not None:
        if now == seen:
            return output, None
        seen.clear()
        seen.update(now)
    return output, show_results(sizes, contents, _show_changes(before, now))


def _is_book(name: str) -> bool:
    return name.lower().endswith((".xlsx", ".xlsm"))


def _fits(data: bytes) -> bool:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return sum(item.file_size for item in z.infolist()) <= MAX_UNZIPPED_BYTES


def _content_of(name: str, data: bytes | None, size: int) -> Any:
    if data is None:
        return size
    with contextlib.suppress(Exception):
        if _is_book(name) and _fits(data):
            return Workbook(io.BytesIO(data)).values
    return hashlib.sha256(data).hexdigest()


def _show_changes(before: dict[str, Any], now: dict[str, Any]) -> list[str]:
    def _text(value: str | None) -> str:
        text = "trống" if value is None else value.removeprefix("'")
        return text if len(text) <= MAX_CELL_CHARS else f"{text[:MAX_CELL_CHARS]}…"

    lines = []
    for name, cells in now.items():
        old = before.get(name)
        if isinstance(cells, dict) and isinstance(old, dict):
            changed = [ref for ref in {**old, **cells} if old.get(ref) != cells.get(ref)]
            shown = "; ".join(f"{ref}: {_text(old.get(ref))} → {_text(cells.get(ref))}" for ref in changed[:MAX_CHANGED_CELLS])
            more = f" và {len(changed) - MAX_CHANGED_CELLS} ô khác" if len(changed) > MAX_CHANGED_CELLS else ""
            lines += [f"{name} đã đổi {len(changed)} ô so với lần trước: {shown}{more}"] if changed else []
    return lines


def show_results(sizes: dict[str, int], contents: dict[str, bytes], changes: list[str] | None = None) -> str:
    if not sizes:
        return ""
    title, shown, room = f"{RESULTS_START}: {_names(sizes)}]", {}, MAX_RESULTS_CHARS
    top = sorted((name for name in contents if "/" not in name), key=lambda name: len(contents[name]))
    for n, name in enumerate(top):
        with contextlib.suppress(Exception):
            shown[name] = _show_file(name, contents[name], max(0, room // (len(top) - n) - len(name)))
            room -= len(name) + len(shown[name]) + 2
    inner = {}
    for name in sorted(name for name in contents if "/" in name):
        with contextlib.suppress(Exception):
            inner[name] = _show_file(name, contents[name], MAX_READ_BYTES)
    if sum(len(name) + len(text) + 2 for name, text in inner.items()) <= room:
        shown |= inner
    lines = [f"{name}:{chr(10) if chr(10) in text else ' '}{text}" for name, text in sorted(shown.items()) if text] + (changes or [])
    return "\n".join([title, RESULTS_TITLE, *lines, RESULTS_END] if lines else [title])


def split_results(text: str) -> tuple[str, str]:
    start = text.rfind(f"\n{RESULTS_START}")
    if start < 0:
        return text, ""
    results = text[start + 1 :]
    end = results.find(f"\n{RESULTS_END}")
    size = end + len(RESULTS_END) + 1 if end >= 0 else len(results.partition("\n")[0])
    return text[:start] + results[size:], results[:size]


def result_paths(text: str) -> dict[str, str]:
    start = text.rfind(f"{RESULTS_START}: ")
    listed = text[start + len(RESULTS_START) + 2 :].partition("]\n")[0].removesuffix("]") if start >= 0 else ""
    paths = {}
    for group in filter(None, listed.split("; ")):
        folder = re.match(r"(.*)/ \(\d+ file\): ", group)
        for name in group[folder.end() if folder else 0 :].split(", "):
            name = re.sub(r" \((?:\d+ byte|RỖNG)\)$", "", name)
            paths[name] = "/".join([RESULTS_DIR, *([folder[1]] if folder else []), name])
    return paths


def _names(sizes: dict[str, int]) -> str:
    folders: dict[str, list[str]] = {}
    for name, size in sizes.items():
        folder, _, base = name.rpartition("/")
        folders.setdefault(folder, []).append(f"{base} (RỖNG)" if size == 0 else base if folder else f"{base} ({size} byte)")
    rows = []
    for folder, names in folders.items():
        more = f" và {len(names) - MAX_NAMES_PER_FOLDER} file khác" if len(names) > MAX_NAMES_PER_FOLDER else ""
        rows.append((f"{folder}/ ({len(names)} file): " if folder else "") + ", ".join(names[:MAX_NAMES_PER_FOLDER]) + more)
    text = "; ".join(rows)
    return text if len(text) <= MAX_NAMES_CHARS else f"{text[:MAX_NAMES_CHARS].rpartition(' ')[0]} …"


def _show_file(name: str, data: bytes, room: int) -> str:
    if _is_book(name):
        try:
            return outline(io.BytesIO(data), room, RESULT_LEVELS) if _fits(data) else ""
        except Exception as exc:
            return f"KHÔNG MỞ ĐƯỢC như file Excel ({type(exc).__name__})"
    text = data.decode("utf-8-sig")
    if any(not c.isprintable() and c not in "\t\r\n" for c in text):
        return ""
    if name.lower().endswith(".json"):
        try:
            text = json.dumps(json.loads(text), ensure_ascii=False)
        except ValueError as exc:
            text = f"JSON SAI CÚ PHÁP ({exc})\n{text}"
    return _shorten(text.strip("\r\n"), room)


def _shorten(text: str, room: int) -> str:
    if len(text) <= room:
        return text
    lines = text.splitlines()
    kept, used = 0, len(lines[-1]) + 30
    while kept < len(lines) - 1 and used + len(lines[kept]) + 1 <= room:
        used += len(lines[kept]) + 1
        kept += 1
    if not kept:
        return truncate_head_tail(text, room)
    return "\n".join([*lines[:kept], f"… (còn {len(lines) - 1 - kept} dòng nữa)", lines[-1]])

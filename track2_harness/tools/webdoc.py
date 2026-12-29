from __future__ import annotations

import contextlib
import csv
import json
import os
import re
import sys
import time
from collections import Counter
from html.parser import HTMLParser
from urllib import error, parse, request

FULL_PAGE_CHARS = 9_000
SINGLE_PAGE_CHARS = 5_000
MAX_VALUE_CHARS = 200
MAX_CHOICES_CHARS = 500
MAX_CELL_CHARS = 80
LONG_TABLE_ROWS = 20
HEAD_ROWS = 8
NEXT_HEAD_ROWS = 3
TAIL_ROWS = 3
MAX_KINDS = 8
MAX_COUNTED_COLUMNS = 4
MAX_RARE_ROWS = 12
ROW_SAMPLE_CHARS = 400
MIN_SCRIPT_CHARS = 200
MIN_SCRIPT_PATHS = 3
MAX_SCRIPT_CALLS = 90
MAX_SCRIPT_FILES = 4
MAX_ROUTES_TRIED = 40
MAX_API_CHARS = 2_600
MAX_SENDER_CHARS = 420
MAX_OBJECT_CHARS = 1_000
MAX_REPLY_CHARS = 200
MAX_DATA_CHARS = 160
MAX_SHOWN_VALUE_CHARS = 40
MAX_BESIDE_CHARS = 500
MAX_TOLD = 4
MAX_PAGES = 400
REQUEST_SEC = 15
SURVEY_SEC = 12
SESSION_FILE = "/app/.session"
SENT_FILE = "sent.txt"
FORMS_FILE = "forms.txt"
PAGED_LISTS = "danh sách dài bị chia trang, lấy đủ bằng webdoc.rows"

_BLOCKS = frozenset(
    "address article blockquote br caption div dl dt fieldset figcaption figure form h1 h2 h3 h4 h5 h6 hr legend li main ol p pre "
    "section summary table tbody tfoot thead tr ul".split()
)
_FRAME = frozenset(("aside", "footer", "header", "nav"))
_APART = frozenset(("a", "abbr", "button", "input", "label", "select", "small", "span", "textarea"))
_HIDDEN = frozenset(("script", "style", "svg", "template"))
_KNOWN = _BLOCKS | _FRAME | _APART | _HIDDEN | frozenset(
    "b body code dd del details em font head html i img ins link mark meta noscript option s strong sub sup td th title u".split()
)
_MARKS = {"h1": "# ", "h2": "## ", "h3": "### ", "li": "- "}
_ID_RE = re.compile(r"[\w.-]*\d[\w.-]*")
_ROW_RE = re.compile(r"<tr\b[^>]*>\s*<td\b.*?</tr>", re.IGNORECASE | re.DOTALL)
_FIELD_VALUE_RE = re.compile(r"\{(?:[^{}=]*=)?([^{}]*?)(?:; .*)?\}")
_LABEL_RE = re.compile(r"([^:{}|]{1,60}):(?:\s+(.*))?")
_PAGE_NUMBER_RE = re.compile(r"[?&](\w+)=(\d+)(?=&|$)")
_NEXT_TEXT_RE = re.compile(r"(?:(?:trang\s+)?(?:sau|tiếp(?:\s+theo)?)|next(?:\s+page)?)?\s*[›»>→]*", re.IGNORECASE)
_NEXT_ADDRESS_RE = re.compile(r"[?&](?:trang|page|p|offset|start)=\d", re.IGNORECASE)
_ADDRESS_RE = re.compile(r"\s*\((?:/|https?://)[^()\s]*\)")
_VARYING_RE = re.compile(_ADDRESS_RE.pattern + r"|\s*[\w-]+=\S*|\{[^{}]*\}|\d+|…|\s")
_NUMBERS_RE = re.compile(r"(?<!\S)(\d+(?: \d+){7,})(?!\S)")
_PATH_RE = re.compile(
    r"(?:([\w$.]+)\(\s*)?([\"'`])((?:https?:/)?/[A-Za-z][^\"'`\s<>]*)\2(?:\s*,\s*(\{[^{}\n]{0,80}\}|[\w$.]+))?"
)
_SENT_NAME_RE = re.compile(r"\bname:\s*[\"']([\w.\[\]-]+)[\"']")
_VARIABLE_RE = re.compile(r"\$\{(?:encodeURIComponent\()?([\w.]+)\)?\}")
_BAD_SECTION_RE = re.compile(r"<!\[(?!CDATA\[)")
_PAGE_START_RE = re.compile(r"(?=<html[\s>])", re.IGNORECASE)
_TITLE_RE = re.compile(r"<title>\s*([^<\n]+)", re.IGNORECASE)
_FORM_RE = re.compile(r"FORM (GET|POST)(?: multipart/form-data)? (\(trang này\)|[^\s}]+)([^}]*)")
_LIST_FILE_RE = re.compile(r"(\d+) dòng, lưu đủ ở (/tmp/bang_\d+\.csv)")
_FIELD_NAME_RE = re.compile(r"\{(?:nút [^{}]*?: ([^{}]+)\}|(?!nút |FORM |ảnh: )([^{}=;]+)=)")
_SEND_RE = re.compile(r"\b(?:fetch|axios(?:\.\w+)?|\$\.(?:ajax|post|get)|XMLHttpRequest)\(")
_NOT_TRIED_RE = re.compile(r"[{?]|\.\w{2,5}$|log-?(?:out|off)|sign-?out|dang-?xuat|thoat|delete|remove|cancel|close|reset|xoa|huy", re.IGNORECASE)
_WRITES_RE = re.compile(r"\b(?:POST|PUT|PATCH|DELETE)\b", re.IGNORECASE)
_FUNCTION_RE = re.compile(r"\bfunction\b|=>")
_CONFIRM_RE = re.compile(r"xác nhận|confirm", re.IGNORECASE)
_REFUSED_RE = re.compile(r"(?:lỗi|error|chưa đăng nhập|không (?:được|lưu|gửi|tìm thấy|hợp lệ|có quyền))\b", re.IGNORECASE)
_NUMBERED_RE = re.compile(r"\[[^\]]*\d[^\]]*\]|\d+")
_CONTROL_LINE_RE = re.compile(r"^\||^FORM |^Trang:? \d|\{[^{}]*\}")
_ROUTE_LINE_RE = re.compile(r"(?:GET |[\w$.]+\()?(?:https?:/)?/")
_API_RE = re.compile(r"^\[API thật của (https?://[^\s,]+), [^\n]*\]\n(.*?)\n\[hết API\]$", re.MULTILINE | re.DOTALL)
_NEXT_KEYS = {
    "nextOffset": "offset", "next_offset": "offset", "nextPage": "page", "next_page": "page", "nextCursor": "cursor", "next_cursor": "cursor",
}


class PageText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self.is_whole = True
        self.script = ""
        self.files: list[str] = []
        self.notes: dict[str, str] = {}
        self.labels: dict[str, str] = {}
        self.label_links: dict[str, str] = {}
        self.forms: dict[str, dict[str, str]] = {}
        self.typed: set[str] = set()
        self.links: list[tuple[str, str]] = []
        self.tables: list[tuple[str, list[str], list[tuple[list[str], str]]]] = []
        self._line = ""
        self._line_links: dict[str, str] = {}
        self._inside = False
        self._hidden = ""
        self._title: str | None = None
        self._pre = 0
        self._frame = 0
        self._cells: list[bool] = []
        self._form: int | None = None
        self._sent: dict[str, str] | None = None
        self._open: list[tuple[str, str, int, int]] = []
        self._select: tuple[str, str, list[list]] | None = None
        self._area: list[str] | None = None
        self._about = ""
        self._after_link = False
        self._seen: set[str] = set()
        self._swaps: list[tuple[str, str]] = []
        self._row: list[str] = []
        self._row_kinds = ""
        self._row_link = ""
        self._cell: int | None = None
        self._heading = ""

    def _in_cell(self) -> bool:
        return bool(self._cells) and self._cells[-1]

    def _space(self) -> None:
        if self._line and (self._line[-1].isalnum() or self._line[-1] in ")]}:;,.%₫"):
            self._line += " "

    def _plain(self, text: str) -> str:
        for shown, value in self._swaps:
            text = text.replace(shown, value, 1)
        self._swaps = []
        return " ".join(text.split())

    def _end_cell(self) -> None:
        if self._cell is not None:
            self._row.append(self._plain(self._line[self._cell :]))
            self._cell = None

    def _end_row(self) -> None:
        self._end_cell()
        if self._row and self.tables:
            _, head, rows = self.tables[-1]
            if "d" not in self._row_kinds and not head:
                head.extend(self._row)
            elif self._row_kinds == "hd":
                self._add_label(self._row[0].rstrip(" :"), self._row[1], self._row_link)
            else:
                rows.append((self._row, self._row_link))
        self._row, self._row_kinds, self._row_link = [], "", ""

    def _add_label(self, name: str, value: str, address: str = "") -> None:
        if name not in self.labels:
            self.labels[name] = value
            if address:
                self.label_links[name] = address

    def _break(self) -> None:
        if self._in_cell():
            self._space()
            return
        self._end_cell()
        line, self._line = self._line.rstrip(), ""
        links, self._line_links = self._line_links, {}
        plain = self._plain(line)
        if not line.strip(" |-#"):
            return
        if self._inside and not line.startswith("|"):
            for part in re.split(r" · | \| ", plain):
                match = _LABEL_RE.fullmatch(part.strip().lstrip("-# "))
                if match:
                    value = (match[2] or "").strip()
                    self._add_label(match[1].strip(), value, links.get(value, ""))
        if line.startswith("# "):
            self._about += line
        if line.startswith("#"):
            self._heading = plain.strip("# ")
        if self._frame:
            if line in self._seen:
                return
            self._seen.add(line)
        self.lines.append(line)

    def _shape(self, text: str, near: str = "") -> str:
        text = parse.unquote(text)
        if len(near) > 1:
            text = text.replace(near, "\0")
        around = self._about + self._line
        return _ID_RE.sub(lambda match: "\0" if match[0] in around else match[0], text)

    def _is_new(self, key: str) -> bool:
        if key in self._seen:
            return False
        self._seen.add(key)
        return True

    def _show(self, shown: str, value: str = "") -> None:
        self._line += shown
        self._swaps.append((shown, value))

    def _add_field(self, name: str, value: str, hint: str = "", *, is_sent: bool = True, is_typed: bool = True) -> None:
        if name and is_typed:
            self.typed.add(name)
        if name and is_sent and self._sent is not None:
            self._sent[name] = value
        short = value if len(value) <= MAX_VALUE_CHARS else value[:MAX_VALUE_CHARS] + "…"
        named = bool(name) and self._is_new("{" + self._shape(name))
        hinted = bool(hint) and (self._is_new("?" + hint) or named)
        self._space()
        self._show("{" + (f"{name}={short}" if named else short) + (f"; {hint}" if hinted else "") + "}", value)

    def _start_form(self, values: dict[str, str]) -> None:
        kind = " multipart/form-data" if "multipart" in values.get("enctype", "") else ""
        method, action = values.get("method", "get").upper(), values.get("action") or "(trang này)"
        name, number = f"{method} {action}", 1
        while (name if number == 1 else f"{name} ({number})") in self.forms:
            number += 1
        self._sent = self.forms[name if number == 1 else f"{name} ({number})"] = {}
        text = f"FORM {method}{kind} {action}"
        self._form = None
        if self._in_cell():
            self._space()
            self._show("{" + (text if self._is_new(self._shape(text)) else "FORM") + "}")
            return
        self._break()
        self.lines.append(text)
        self._form = len(self.lines) - 1

    def _add_input(self, values: dict[str, str]) -> None:
        kind, name, value = values.get("type", "text").lower(), values.get("name", ""), values.get("value", "")
        if kind == "hidden":
            if self._form is not None and not self._in_cell():
                self.lines[self._form] += f" {name}={value}"
                self._sent[name] = value
            elif name:
                self._add_field(name, value, is_typed=False)
        elif kind in ("submit", "button", "reset", "image"):
            self.typed |= {name} - {""}
            self._space()
            self._show("{nút " + (value or kind) + (f": {name}={value}" if name else "") + "}", value)
        elif kind in ("checkbox", "radio"):
            is_on = "checked" in values
            self._add_field(name, (value or "on") + (" ✓" if is_on else ""), is_sent=False)
            if is_on and name and self._sent is not None:
                self._sent[name] = value or "on"
        else:
            self._add_field(name, value, "chọn file" if kind == "file" else values.get("placeholder", ""), is_sent=kind != "file")

    def _end_title(self) -> None:
        if self._title is not None:
            title, self._title = " ".join(self._title.split()), None
            self._break()
            self._about += title
            self.lines.append(f"<title> {title}")

    def _end_select(self) -> None:
        if self._select is None:
            return
        name, title, options = self._select
        self._select = None
        pairs = [(label if value is None else value, " ".join(label.split()), chosen) for value, label, chosen in options]
        value = next((value for value, _, chosen in pairs if chosen), pairs[0][0] if pairs else "")
        choices = " / ".join(dict.fromkeys(value if value == label else f"{value}={label}" for value, label, _ in pairs))
        if len(choices) > MAX_CHOICES_CHARS:
            choices = f"{choices[:MAX_CHOICES_CHARS]}… ({len(pairs)} lựa chọn)"
        if title and title != value:
            self.notes.setdefault(value, title)
        self._add_field(name, value, f"chọn: {choices}")

    def _end_area(self) -> None:
        if self._area is not None:
            (name, value), self._area = self._area, None
            self._add_field(name, " ".join(value.split()))

    def _close(self, tag: str) -> None:
        place = next((n for n in range(len(self._open) - 1, -1, -1) if self._open[n][0] == tag), None)
        if place is None:
            return
        _, about, start, line = self._open.pop(place)
        same_line = line == len(self.lines)
        text = self._line[start:].strip() if same_line else ""
        if tag == "a":
            if not about or about.startswith(("#", "javascript:", "data:")):
                return
            self.links.append((text, about))
            self._line_links.setdefault(text, about)
            self._row_link = self._row_link or about
            if self._is_new("(" + self._shape(about, text)):
                self._line = f"{self._line.rstrip()} ({about})".lstrip()
                self._swaps.append((f"({about})", ""))
        elif tag == "button":
            self._line = self._line[:start] if same_line else self._line
            self._show("{nút " + text + (f": {about}" if about else "") + "}", text)
        elif about and text and about != text:
            self.notes.setdefault(text, about)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in _KNOWN:
            if not self._inside:
                self._line += self.get_starttag_text() or ""
            return
        values = {name: " ".join((value or "").split()) for name, value in attrs}
        if tag == "html":
            self._break()
            self._inside, self._about = True, ""
        elif tag in _HIDDEN:
            self._hidden = tag
            if values.get("src"):
                self.files.append(values["src"])
        elif tag == "title":
            self._title = ""
        elif tag == "option":
            if self._select is not None:
                self._select[2].append([values.get("value"), "", "selected" in values])
        elif tag in _FRAME:
            self._break()
            self._frame += 1
        elif tag in ("td", "th"):
            self._end_cell()
            if self._cells:
                self._cells[-1] = True
            self._line = f"{self._line.rstrip()} | " if self._line.strip() else "| "
            self._cell, self._swaps = len(self._line), []
            self._row_kinds += "d" if tag == "td" else "h"
        elif tag == "dd":
            self._line = f"{self._line.rstrip(' :')}: "
        elif tag == "form":
            self._start_form(values)
        elif tag in _BLOCKS:
            if tag in ("tr", "table"):
                self._end_row()
            if tag == "tr" and self._cells:
                self._cells[-1] = False
            if tag == "br" and self._in_cell():
                self._line = f"{self._line.rstrip()} / "
            self._break()
            if tag == "table":
                self._cells.append(False)
                self.tables.append((self._heading, [], []))
            self._pre += tag == "pre"
            if not self._in_cell():
                self._line += _MARKS.get(tag, "")
        elif tag in _APART:
            self._space()
            if tag == "input":
                self._add_input(values)
            elif tag == "select":
                self._select = (values.get("name", ""), values.get("title", ""), [])
            elif tag == "textarea":
                self._area = [values.get("name", ""), ""]
            elif tag == "button":
                self.typed |= {values.get("name", "")} - {""}
                about = f"{values['name']}={values.get('value', '')}" if values.get("name") else ""
                about = " ".join(filter(None, (about, values.get("formaction"))))
                self._open.append((tag, about, len(self._line), len(self.lines)))
            elif tag in ("a", "span", "abbr"):
                self._open.append((tag, values.get("href" if tag == "a" else "title", ""), len(self._line), len(self.lines)))
        elif tag == "img" and values.get("src") and not values["src"].startswith("data:"):
            self._space()
            if self._is_new("img" + self._shape(values["src"])):
                self._show("{ảnh: " + values["src"] + "}")

    def handle_endtag(self, tag: str) -> None:
        if self._hidden:
            self._hidden = "" if tag == self._hidden else self._hidden
        elif tag == "title":
            self._end_title()
        elif tag == "select":
            self._end_select()
        elif tag == "textarea":
            self._end_area()
        elif tag in ("a", "span", "abbr", "button"):
            self._close(tag)
            self._after_link = tag in ("a", "button")
        elif tag in _FRAME:
            self._break()
            self._frame = max(0, self._frame - 1)
        elif tag == "html":
            self.end_page()
        elif tag in _BLOCKS and tag not in ("br", "dt"):
            if tag in ("tr", "table"):
                self._end_row()
            if tag == "table" and self._cells:
                self._cells.pop()
            elif tag == "tr" and self._cells:
                self._cells[-1] = False
            self._break()
            self._pre -= tag == "pre" and self._pre > 0
            if tag == "form":
                self._form = self._sent = None

    def handle_data(self, data: str) -> None:
        after_link, self._after_link = self._after_link, False
        if self._hidden:
            self.script += data if self._hidden == "script" else ""
        elif self._title is not None:
            self._title += data
        elif self._select is not None:
            if self._select[2]:
                self._select[2][-1][1] += data
        elif self._area is not None:
            self._area[1] += data
        elif self._inside and (not self._pre or self._in_cell()):
            text = re.sub(r"\s+", " ", data)
            if after_link and text[:1].isalnum():
                self._space()
            self._line += text.lstrip() if not self._line or self._line[-1] == " " else text
        else:
            first, *rest = data.split("\n")
            self._line += first
            for part in rest:
                if self._line.strip():
                    self.lines.append(self._line.rstrip())
                self._line = part

    def end_page(self) -> None:
        self._end_title()
        self._end_area()
        self._end_select()
        self._end_row()
        self._cells.clear()
        self._open.clear()
        self._break()
        self._hidden, self._inside, self._form, self._sent, self._pre, self._frame, self._heading = "", False, None, None, 0, 0, ""

    def read(self, html: str) -> None:
        self.reset()
        try:
            self.feed(html)
            self.close()
        except Exception:
            self.is_whole = False
        self.end_page()


def _read_page(html: str) -> PageText:
    page = PageText()
    for part in _PAGE_START_RE.split(_BAD_SECTION_RE.sub("&lt;![", html)):
        page.read(part)
    text = "\n".join(page.lines)
    notes = [f"{code} = {label}" for code, label in page.notes.items() if f"{code} {label}" not in text]
    page.lines += ["Chú thích: " + "; ".join(notes)] if notes else []
    return page


def list_forms(text: str) -> dict[str, str]:
    forms: dict[str, list[str]] = {}
    current: list[str] = []
    for line in _read_page(text).lines if re.search(r"<form\b", text, re.IGNORECASE) else text.splitlines():
        match = _FORM_RE.search(line)
        if match:
            current = [match[3].strip()]
            forms.setdefault(f"{match[1]} {match[2]}", current)
            line = line[match.end() :]
        elif line.startswith("<title>"):
            current = []
        current += [button or name for button, name in _FIELD_NAME_RE.findall(line)]
    return {form: " ".join(dict.fromkeys(filter(None, fields))) for form, fields in forms.items()}


def list_files(text: str) -> dict[str, str]:
    return {path: f"{number} dòng" for number, path in _LIST_FILE_RE.findall(text)}


def name_page(text: str) -> str:
    title = _TITLE_RE.search(text)
    names = [f"trang {title[1].strip()[:80]}"] if title else []
    names += [f"{number} ở {path}" for path, number in list_files(text).items()]
    names += [f"API thật của {host} ({PAGED_LISTS}): {name_routes(lines, counted=True)}"[:800] for host, lines in list_api(text).items()]
    forms = [f"form {form} | {fields}"[:210] for form, fields in list_forms(text).items() if form.startswith("POST ")]
    return "; ".join([*names, *forms[:2]])


def _values_only(cell: str) -> str:
    return _FIELD_VALUE_RE.sub(r"{\1}", cell.strip())


def _shorten_table(head: str, body: list[str], row_sample: str = "", head_rows: int = HEAD_ROWS) -> list[str]:
    names = [name.strip() for name in head.split("|")]
    table = [(row, [_values_only(cell) for cell in row.split("|")]) for row in body]
    table = [(row, cells) for row, cells in table if len(cells) == len(names)]
    counts, rare, kinds_shown = [], [], []
    for column, name in enumerate(names):
        kinds = Counter(cells[column].strip("{}") for _, cells in table)
        if not name or not 2 <= len(kinds) <= MAX_KINDS or len(counts) >= MAX_COUNTED_COLUMNS:
            continue
        counts.append(f"{name}: " + ", ".join(f"{kind or '(trống)'} ×{number}" for kind, number in kinds.most_common()))
        if kinds.most_common(1)[0][1] >= 0.5 * len(table):
            few = [kind for kind, number in kinds.items() if number <= min(MAX_RARE_ROWS, 0.1 * len(table))]
            rare += [row for row, cells in table if cells[column].strip("{}") in few]
            kinds_shown += [f"{name} {', '.join(few)}"] if few else []
    editable = [row for row in body if re.search(r"\| \{(?!ảnh|nút|FORM)", row)]
    if len(editable) > min(2 * MAX_RARE_ROWS, 0.5 * len(body)):
        editable = []
    rare = list(dict.fromkeys(rare))
    if len(rare) > 2 * MAX_RARE_ROWS or set(rare) <= set(editable):
        rare = []
    first = body[: NEXT_HEAD_ROWS if editable or rare else head_rows]
    last = [row for row in body[-TAIL_ROWS:] if row not in editable + rare]
    shown = [*first, f"… {len(body) - len(first) - len(last)} dòng nữa, có trong file …", *last]
    if counts:
        shown.append(f"Đếm {len(body)} dòng theo cột: " + " | ".join(counts))
    if editable:
        shown += [f"Chỉ {len(editable)} dòng có ô nhập (còn xử lý được):", *editable]
    if rare:
        shown += [f"Đủ {len(rare)} dòng có giá trị ít gặp ({'; '.join(kinds_shown)}):", *rare]
    return [*shown, f"HTML của 1 dòng: {row_sample}"] if row_sample else shown


def _split_blocks(lines: list[str]) -> list[tuple[str, list[str]]]:
    blocks: list[tuple[str, list[str]]] = []
    in_table = False
    for line in lines:
        if line.startswith("|") and not in_table:
            blocks.append((line, []))
        elif blocks and bool(blocks[-1][0]) == line.startswith("|"):
            blocks[-1][1].append(line)
        else:
            blocks.append(("", [line]))
        in_table = line.startswith("|")
    return blocks


def _repeated(pages: list[list]) -> set:
    common = set(pages[0]).intersection(*pages[1:]) if len(pages) > 1 else set()
    if len(pages) != 2:
        return common
    first, second = pages
    return {row for row in common if first.index(row) - second.index(row) in (0, len(first) - len(second))}


def _group_pages(lines: list[str], *, is_list: bool = False) -> list[list[list[str]]]:
    starts = [number for number, line in enumerate(lines) if line.startswith("<title>")]
    bounds = [0, *starts[1:], len(lines)]
    groups: list[tuple[str, list[list[str]]]] = []
    for begin, end in zip(bounds, bounds[1:]):
        title = "".join(next((line for line in lines[begin:end] if line.startswith(mark)), "") for mark in ("<title>", "# "))
        if not groups or not (is_list or title == groups[-1][0]):
            groups.append((title, []))
        groups[-1][1].append(lines[begin:end])
    return [pages for _, pages in groups]


def _merge_pages(pages: list[list[str]]) -> list[tuple[str, list[str]]]:
    tables: dict[tuple[str, int], list[list[str]]] = {}
    merged: list[str | tuple[str, int]] = []
    shapes: set[str] = set()
    for page in pages:
        blocks: list[tuple[tuple[str, int], list[str]]] = []
        times: Counter[str] = Counter()
        for head, rows in _split_blocks(page):
            times[head] += 1
            blocks.append(((head, times[head] if head else 0), rows))
        lists = [key for key, rows in blocks if key[0] and len(rows) > HEAD_ROWS]
        is_next = any(key in tables for key, _ in blocks)
        for key, rows in blocks:
            if key in lists or (is_next and key in tables):
                if key not in tables:
                    tables[key] = []
                    merged.append(key)
                tables[key].append(rows)
            else:
                for line in ([key[0]] if key[0] else []) + rows:
                    if not is_next or _VARYING_RE.sub("", line) not in shapes:
                        merged.append(line)
                    shapes.add(_VARYING_RE.sub("", line))
    result: list[tuple[str, list[str]]] = []
    for line in merged:
        if isinstance(line, str):
            result.append((line, []))
            continue
        parts = [[_ADDRESS_RE.sub("", _values_only(row)) for row in rows] for rows in tables[line]]
        fixed = _repeated(parts)
        result.append(
            (line[0], [row for n, rows in enumerate(tables[line]) for row, plain in zip(rows, parts[n]) if n == 0 or plain not in fixed])
        )
    return result


def _shorten(blocks: list[tuple[str, list[str]]], html: str) -> list[str]:
    short: list[str] = []
    heads: set[str] = set()
    for line, rows in blocks:
        short.append(line)
        if len(rows) <= LONG_TABLE_ROWS:
            short += rows
            continue
        first = rows[0].split("|")[1].split("(")[0].strip()[:20]
        sample = _ROW_RE.search(html, max(0, html.find(f"{first}</") - 300)) if html else None
        short += _shorten_table(line, rows, sample[0][:ROW_SAMPLE_CHARS] if sample else "", NEXT_HEAD_ROWS if line in heads else HEAD_ROWS)
        heads.add(line)
    return short


def _script_calls(script: str) -> dict[str, tuple[str, list[str]]]:
    calls: dict[str, tuple[str, list[str]]] = {}
    end = 0
    for match in _PATH_RE.finditer(script):
        callee, _, path, argument = match.groups()
        path = _VARIABLE_RE.sub(r"{\1}", path)
        call = f"{callee}({path}{', ' + argument if argument else ''})" if callee else path
        names = _SENT_NAME_RE.findall(script, end, match.start()) if callee and argument else []
        calls.setdefault(call, (path, list(dict.fromkeys(names))))
        end = match.end()
    return calls if len(calls) >= MIN_SCRIPT_PATHS and _SEND_RE.search(script) else {}


def _sender(script: str) -> str:
    place = _SEND_RE.search(script).start()
    start = max((match.start() for match in _FUNCTION_RE.finditer(script, max(0, place - 600), place)), default=max(0, place - 250))
    line, end = script.rfind("\n", 0, start) + 1, script.find("\n", place)
    end = end if 0 < end - place < 300 else place + 120
    return " ".join(script[line if start - line < 120 else start - 30 : end].split())[:MAX_SENDER_CHARS]


def _only_reads(call: str, path: str, names: list[str]) -> bool:
    has_body = names or f"({path}, {{" in call and not _SEND_RE.match(call)
    return not has_body and not _WRITES_RE.search(call) and not _NOT_TRIED_RE.search(path)


def _show_call(call: str, names: list[str]) -> str:
    return call + (f" gửi: {', '.join(names)}" if names else "")


def outline_script(script: str) -> str | None:
    calls = _script_calls(script)
    if not calls:
        return None
    lines = script.splitlines()
    place = next(number for number, line in enumerate(lines) if _SEND_RE.search(line))
    sender = [line[:200] for line in lines[max(0, place - 9) : place + 5]]
    listed = [_show_call(call, names) for call, (_, names) in calls.items()][:MAX_SCRIPT_CALLS]
    more = [f"… và {len(calls) - len(listed)} chỗ khác"] if len(calls) > len(listed) else []
    return "\n".join(["Đoạn gửi yêu cầu lên máy chủ:", *sender, "Các đường dẫn được gọi:", *listed, *more])


def _shorten_numbers(line: str) -> str:
    def _join(match: re.Match[str]) -> str:
        numbers = list(map(int, match[1].split()))
        in_order = numbers == list(range(numbers[0], numbers[0] + len(numbers)))
        return f"{numbers[0]} {numbers[1]} … {numbers[-1]}" if in_order else match[0]

    return _NUMBERS_RE.sub(_join, line)


def view_page(html: str, limit: int = FULL_PAGE_CHARS, *, is_list: bool = False) -> tuple[str, bool]:
    page = _read_page(html)
    lines = [line if line.startswith("|") else _shorten_numbers(line) for line in page.lines]
    if len(page.script.strip()) >= MIN_SCRIPT_CHARS:
        lines.append(outline_script(page.script) or f"[trang có {len(page.script)} ký tự script, xem trong file HTML gốc]")
    if page.files and sum(map(len, lines)) < 400:
        lines.append("Script: " + ", ".join(dict.fromkeys(page.files)))
    groups = _group_pages(lines, is_list=is_list)
    blocks = [block for pages in groups for block in _merge_pages(pages)]
    text = "\n".join(line for head, rows in blocks for line in (head, *rows))
    if len(text) <= (limit if len(groups) > 1 else min(limit, SINGLE_PAGE_CHARS)):
        return text, page.is_whole
    short = "\n".join(_shorten(blocks, "" if is_list else html))
    return short, page.is_whole and short == text


class Named(dict):
    def __missing__(self, name: object) -> str:
        raise KeyError(f"không có {name!r}, ở đây chỉ có: {', '.join(map(str, self))[:400]}")


class Linked(str):
    link = ""

    def __repr__(self) -> str:
        return f"{super().__repr__()} (link: {self.link})"


def _linked(text: str, address: str) -> Linked:
    value = Linked(text)
    value.link = address
    return value


class Doc:
    def __init__(self, url: str, body: bytes | str, status: int = 200, headers: object = None) -> None:
        self.url, self.status, self.json, self.headers = url, status, None, headers or {}
        self.body = body.encode() if isinstance(body, str) else body
        is_text = b"\0" not in self.body[:4_000] and not self.body.startswith(b"%PDF")
        self.html = html = self.body.decode("utf-8", "replace") if is_text else ""
        if html.lstrip()[:1] in ("{", "["):
            try:
                self.json = json.loads(html)
            except ValueError:
                pass
        page = _read_page(html if self.json is None else "")
        self.text = html if self.json is not None else "\n".join(page.lines)
        self.labels = Named(page.labels)
        self.labels.update({name: _linked(page.labels[name], parse.urljoin(url, address)) for name, address in page.label_links.items()})
        self.forms = Named({form: Named(fields) for form, fields in page.forms.items()})
        self.typed = page.typed
        self.links = Named()
        for text, address in page.links:
            self.links.setdefault(text, parse.urljoin(url, address))
        self.pager = [(text, parse.urljoin(url, address)) for text, address in page.links if text and _PAGE_NUMBER_RE.search(address)]
        self.lists = [(title, head or [f"cột {n}" for n in range(1, len(rows[0][0]) + 1)], rows) for title, head, rows in page.tables if rows]
        times = Counter(tuple(head) for _, head, _ in self.lists)
        self.tables = [
            [self._record(head, *row, title if times[tuple(head)] > 1 else "") for row in rows] for title, head, rows in self.lists
        ]

    def _record(self, head: list[str], cells: list[str], link: str, title: str) -> dict[str, str]:
        record = Named({"mục": title} if title and "mục" not in head else {})
        for number, name in enumerate(head):
            record[name if name and name not in record else f"{name or 'cột'} {number + 1}"] = cells[number] if number < len(cells) else ""
        if link:
            record.setdefault("link", parse.urljoin(self.url, link))
        return record

    def __repr__(self) -> str:
        return f"<{self.status} {self.url}: labels {list(self.labels)}, tables {[len(t) for t in self.tables]}, forms {list(self.forms)}>"


def _own_file(name: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), name)


def _read_file(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as file:
            return file.read().strip()
    except OSError:
        return ""


def _cookie() -> str:
    text = _read_file(SESSION_FILE)
    fields = [line.split("\t") for line in text.splitlines() if line.count("\t") >= 6]
    return "; ".join(f"{field[5]}={field[6]}" for field in fields) or text


def _ask(url: str, body: bytes | None = None, kind: str = "", method: str = "GET") -> Doc:
    url = parse.quote(parse.urljoin(_read_file(_own_file("base.txt")), url), safe="%/:=&?~#+!$,;'@()*[]")
    hostname = (parse.urlsplit(url).hostname or "").lower()
    if hostname == "gui.local":
        raise PermissionError(
            "GUI_ONLY: không được gọi HTTP tới gui.local qua webdoc; hãy thao tác trực tiếp bằng gui_action."
        )
    headers = {name: value for name, value in (("Cookie", _cookie()), ("Content-Type", kind)) if value}
    try:
        with request.urlopen(request.Request(url, body, headers, method=method), timeout=REQUEST_SEC) as reply:
            doc = Doc(reply.geturl(), reply.read(), reply.status, reply.headers)
    except error.HTTPError as problem:
        return Doc(url, problem.read(), problem.code, problem.headers)
    _remember_forms(doc)
    return doc


_known_forms: set[str] = set()
_looked_at: set[str] = set()


def _plain_name(name: str) -> str:
    return _NUMBERED_RE.sub("#", name)


def _remember_forms(doc: Doc) -> None:
    for name, fields in doc.forms.items():
        method, _, action = re.sub(r" \(\d+\)$", "", name).partition(" ")
        if method != "POST" or not doc.typed & fields.keys():
            continue
        address = doc.url if action.startswith("(") else parse.urljoin(doc.url, action)
        form = {
            "url": address.partition("?")[0],
            "hidden": {field: value for field, value in fields.items() if field not in doc.typed},
            "fields": {_plain_name(field): field for field in reversed(fields)},
            "other": sorted({_plain_name(field) for field in doc.typed - fields.keys()}),
        }
        line = json.dumps(form, ensure_ascii=False)
        if line not in _known_forms:
            _known_forms.add(line)
            with contextlib.suppress(OSError), open(_own_file(FORMS_FILE), "a", encoding="utf-8") as file:
                file.write(line + "\n")


def _find_form(url: str, sent: dict[str, str]) -> dict:
    address, names = url.partition("?")[0], set(map(_plain_name, sent))

    def _search() -> dict:
        found = []
        for line in _read_file(_own_file(FORMS_FILE)).splitlines():
            with contextlib.suppress(ValueError, KeyError, TypeError):
                form = json.loads(line)
                if form["url"] == address and all(sent.get(name, value) == value for name, value in form["hidden"].items()):
                    found.append(form)
        return max(found, key=lambda form: len(names & form["fields"].keys()), default={})

    form, page = _search(), address.rpartition("/")[0]
    if not form and page not in _looked_at:
        _looked_at.add(page)
        with contextlib.suppress(OSError, ValueError):
            _ask(page)
        form = _search()
    return form


_told: Counter[str] = Counter()


def _tell(kind: str, note: str) -> None:
    _told[kind] += 1
    if _told[kind] <= MAX_TOLD:
        print(f"[webdoc] {note}", file=sys.stderr)


def get(url: str) -> Doc:
    doc = _ask(url)
    if doc.status >= 400:
        _tell("get", f"{doc.url}: {doc.status}{', không có trang này' if doc.status == 404 else ''}")
    return doc


def _asks_again(doc: Doc, url: str, data: dict[str, str]) -> dict[str, str]:
    forms = [(name.partition(" ")[2], fields) for name, fields in doc.forms.items() if name.startswith("POST ")]
    if doc.status != 200 or len(forms) != 1 or not _CONFIRM_RE.search(doc.text):
        return {}
    (action, fields), sent = forms[0], {name: " ".join(value.split()) for name, value in data.items()}
    is_same_place = action.startswith("(") or parse.urljoin(doc.url, action) == parse.urljoin(doc.url, url)
    is_same_data = all(fields.get(name) == value for name, value in sent.items())
    more = {name: value for name, value in fields.items() if name not in sent}
    return more if is_same_place and is_same_data and not doc.typed & fields.keys() else {}


def message_lines(text: str) -> list[str]:
    lines = [line for line in text.splitlines() if line.strip()]
    start = next((number for number, line in enumerate(lines) if line.startswith("# ")), 0)
    return [line.strip("# ") for line in lines[start:] if not _CONTROL_LINE_RE.search(line)]


def _short_data(data: object) -> str:
    if not isinstance(data, dict):
        return json.dumps(data, ensure_ascii=False)[:MAX_DATA_CHARS]

    def _short(value: object) -> str:
        text = " ".join(str("" if value is None else value).split())
        return text if len(text) <= MAX_SHOWN_VALUE_CHARS else text[:MAX_SHOWN_VALUE_CHARS] + "…"

    text = ", ".join(f"{name}={_short(value)}" for name, value in data.items())
    return text if len(text) <= MAX_DATA_CHARS else text[:MAX_DATA_CHARS] + "…"


def _show_row(record: dict) -> str:
    return " | ".join(str(value) for name, value in record.items() if name != "link")


def _saved_row(doc: Doc, data: dict[str, str]) -> str:
    sent = {" ".join(value.split()) for value in data.values()} - {""}
    amounts = {value.lstrip("-") for value in sent if re.fullmatch(r"-?\d{3,}", value)}

    def _matches(record: dict) -> int:
        cells = {str(value) for value in record.values()}
        return len(sent & cells) + len(amounts & ({re.sub(r"\D", "", cell) for cell in cells} - cells))

    found = [(_matches(record), number, record) for table in doc.tables for number, record in enumerate(table)]
    best = max(found, key=lambda item: item[:2], default=(0, 0, {}))
    return _show_row(best[2]) if sent and best[0] >= min(len(sent), max(2, len(sent) / 2)) else ""


def _compare_names(url: str, sent: dict[str, str]) -> str:
    form = _find_form(url, sent) if sent else {}
    if not form:
        return ""
    names = set(map(_plain_name, sent))
    unknown = ", ".join(name for name in sent if _plain_name(name) not in {*form["fields"], *form["other"]})
    left = ", ".join(field for name, field in reversed(form["fields"].items()) if name not in names)
    if unknown and left:
        real = ", ".join(reversed(form["fields"].values()))
        raise ValueError(f"CHƯA GỬI GÌ: form gửi tới {url} không có ô {unknown}. Tên ô thật: {real}. Sửa tên ô rồi gửi lại")
    notes = [f"Ô của form chưa được điền: {left}"] if left else [f"Form không có ô {unknown}, máy chủ có thể đã bỏ qua"] if unknown else []
    return "".join(f". {note}"[: MAX_REPLY_CHARS + 2] for note in notes)


def _sent_before(request_key: str) -> dict:
    for line in _read_file(_own_file(SENT_FILE)).splitlines():
        with contextlib.suppress(ValueError):
            entry = json.loads(line)
            if isinstance(entry, dict) and entry.get("key") == request_key:
                return entry
    return {}


def send(url: str, data: object, *, method: str, again: bool = False) -> Doc:
    if not parse.urlsplit(url).netloc:
        raise ValueError(f"url phải đầy đủ, vd {parse.urljoin(_read_file(_own_file('base.txt')) or 'http://máy_chủ:cổng', url)}")
    is_json = "/api/" in parse.urlsplit(url).path or not isinstance(data, dict) or any(isinstance(v, (dict, list)) for v in data.values())
    fields = {} if is_json else {str(name): "" if value is None else str(value) for name, value in data.items()}

    def _post(more: dict[str, str]) -> Doc:
        if is_json:
            return _ask(url, json.dumps(data, ensure_ascii=False).encode(), "application/json", method.upper())
        return _ask(url, parse.urlencode({**fields, **more}).encode(), "application/x-www-form-urlencoded", method.upper())

    title, plain = f"[send] {method.upper()} {url} ({_short_data(data)})", json.loads(json.dumps(data if is_json else fields, default=str))
    request_key = json.dumps([method.upper(), url, plain], ensure_ascii=False, sort_keys=True)
    earlier = {} if again else _sent_before(request_key)
    if earlier:
        print(f"{title}: KHÔNG gửi lại, đúng dữ liệu này đã được lưu lúc {earlier['time']}. Nếu đề cần thêm một bản nữa y hệt: send(..., again=True)", flush=True)
        return Doc(earlier["url"], earlier["body"], earlier["status"])
    remark = _compare_names(url, fields)
    doc = _post({})
    more = {} if is_json else _asks_again(doc, url, fields)
    doc = _post(more) if more else doc
    message = doc.text.splitlines()[:1] if doc.json is not None else message_lines(doc.text)
    is_refused = _REFUSED_RE.match(message[0] if message else "") or isinstance(doc.json, dict) and (doc.json.get("ok") is False or doc.json.get("error"))
    if doc.status >= 400 or is_refused:
        about = f"HTTP {doc.status}, KHÔNG được lưu"
    elif message and _CONFIRM_RE.search(message[0]) and any(name.startswith("POST ") for name in doc.forms):
        about = "CHƯA LƯU, máy chủ hỏi lại, phải gửi tiếp form trên trang trả về"
    else:
        about = f"ĐÃ LƯU, máy chủ trả {doc.status}{' sau khi bấm tiếp trang xác nhận' if more else ''}"
        entry = {"key": request_key, "time": time.strftime("%H:%M:%S"), "url": doc.url, "status": doc.status, "body": doc.html}
        with contextlib.suppress(OSError), open(_own_file(SENT_FILE), "a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")
    row = _saved_row(doc, fields) if about.startswith("ĐÃ LƯU") else ""
    proof = f". Trên trang có dòng: {row[:MAX_REPLY_CHARS]}" if row else ""
    print(f"{title}: {about}. Trả lời: {' / '.join(message[:2 if row else 4])[:MAX_REPLY_CHARS]}{proof}{remark}", flush=True)
    return doc


def _with_value(url: str, name: str, value: object) -> str:
    parts = parse.urlsplit(url)
    pairs = [pair for pair in parse.parse_qsl(parts.query, keep_blank_values=True) if pair[0] != name]
    pairs += [(name, str(value))] if value is not None else []
    return parse.urlunsplit(parts._replace(query=parse.urlencode(pairs)))


def _items_of(data: object) -> list[dict]:
    lists = [data] if isinstance(data, list) else [value for value in data.values() if isinstance(value, list)] if isinstance(data, dict) else []
    items = max(lists, key=len, default=[])
    return items if items and all(isinstance(item, dict) for item in items) else []


def _next_part(doc: Doc) -> str:
    for text, address in doc.pager:
        if _NEXT_TEXT_RE.fullmatch(text) and _NEXT_ADDRESS_RE.search(address):
            return address
    for key, name in _NEXT_KEYS.items():
        value = doc.json.get(key) if isinstance(doc.json, dict) else None
        if value not in (None, "", False):
            return _with_value(doc.url, name, value)
    return ""


def _numbered_pages(doc: Doc) -> tuple[str, dict[int, str]]:
    found = {
        int(text): (match[1], address) for text, address in doc.pager for match in _PAGE_NUMBER_RE.finditer(address) if text == match[2]
    }
    if not found:
        return "", {}
    name, address = found[max(found)]
    return name, {number: re.sub(rf"([?&]{name}=)\d+", rf"\g<1>{number}", address) for number in range(1, max(found) + 1)}


def _main_head(docs: list[Doc]) -> tuple[str, ...]:
    sizes: Counter[tuple[str, ...]] = Counter()
    for doc in docs:
        for _, head, rows in doc.lists:
            sizes[tuple(head)] += len(rows)
    return sizes.most_common(1)[0][0] if sizes else ()


def read_all(first: Doc, seconds: float = 600) -> tuple[list[Doc], int]:
    until = time.monotonic() + seconds
    name, pages = _numbered_pages(first)
    if not pages:
        docs, following = [first], _next_part(first)
        while following and len(docs) < MAX_PAGES and time.monotonic() < until:
            doc = _ask(following)
            if doc.status != 200 or (first.json is not None and not _items_of(doc.json)):
                break
            docs.append(doc)
            following = _next_part(doc)
            following = "" if following in [doc.url for doc in docs] else following
        return docs, 1 if following else 0
    shown = dict(parse.parse_qsl(parse.urlsplit(first.url).query)).get(name, "")
    numbered = {int(shown) if shown.isdigit() else 1: first}
    while len(numbered) < MAX_PAGES and time.monotonic() < until:
        number = next((number for number in pages if number not in numbered), None)
        if number is None:
            break
        numbered[number] = _ask(pages[number])
        if number == max(pages):
            pages = {**_numbered_pages(numbered[number])[1], **pages}
    good = [numbered[number] for number in sorted(numbered) if numbered[number].status == 200]
    return good, max(0, len(pages) - len(good))


def records_of(docs: list[Doc]) -> list[dict]:
    if docs[0].json is not None:
        return [Named(item) for doc in docs for item in _items_of(doc.json)]
    main = _main_head(docs)
    if not main:
        return []
    groups = [[record for (_, head, _), table in zip(doc.lists, doc.tables) if tuple(head) == main for record in table] for doc in docs]
    fixed = _repeated([[tuple(record.values()) for record in group] for group in groups])
    return [record for n, group in enumerate(groups) for record in group if n == 0 or tuple(record.values()) not in fixed]


def _beside(doc: Doc, main: tuple[str, ...]) -> list[str]:
    lines = []
    for (title, head, _), table in zip(doc.lists, doc.tables):
        if tuple(head) != main:
            shown = " / ".join(map(_show_row, table)) if len(table) <= 3 else f"cột {', '.join(head)}"
            lines.append(f'bảng "{title}" {len(table)} dòng: {shown}'[:MAX_BESIDE_CHARS // 2])
    forms = [(form, fields) for form, fields in doc.forms.items() if form.startswith("POST ") and fields]
    return lines + [f"FORM {form} {' '.join(f'{{{name}=}}' for name in fields)}"[:MAX_BESIDE_CHARS // 2] for form, fields in forms]


def rows(url: str) -> list[dict]:
    first = _ask(url)
    if first.status != 200:
        known = ", ".join(dict.fromkeys(_read_file(_own_file("lists.txt")).split()))
        real = f"Danh sách thật đã đọc được: {known}" if known else "Lấy địa chỉ thật từ get(trang chủ).links"
        why = "không có trang này, đừng đoán địa chỉ" if first.status == 404 else "chưa đọc được trang này"
        raise LookupError(f"{first.url}: máy chủ trả {first.status}, {why}. {real}")
    docs, left = read_all(first)
    records, notes = records_of(docs), _beside(first, _main_head(docs)) if first.json is None else []
    if not records:
        links = "; ".join(f"{text} ({address})" for text, address in first.links.items())
        notes = [f"trang này không có bảng nào, xem get(url).text. Link trên trang: {links[:MAX_BESIDE_CHARS] or 'không có'}", *notes]
    elif notes:
        notes = ["rows() chỉ lấy bảng chính, trên trang còn:", *notes]
    if left:
        print(f"[webdoc] {first.url}: CHƯA ĐỦ, còn {left} trang chưa đọc được", file=sys.stderr)
    if notes:
        _tell("rows", f"{first.url}: " + "\n".join(notes)[:2 * MAX_BESIDE_CHARS])
    return records


def _show_items(items: list[dict], limit: int) -> tuple[str, bool]:
    def _cell(value: object) -> str:
        text = "" if value is None else value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        text = " ".join(text.replace("|", "/").split())
        return text if len(text) <= MAX_CELL_CHARS else text[:MAX_CELL_CHARS] + "…"

    names = list(dict.fromkeys(name for item in items for name in item))
    head, *body = ["| " + " | ".join(cells) for cells in [names, *([_cell(item.get(name)) for name in names] for item in items)]]
    text = "\n".join([head, *body])
    is_full = len(text) <= limit or len(body) <= LONG_TABLE_ROWS
    return (text, True) if is_full else ("\n".join([head, *_shorten_table(head, body)]), False)


def survey(url: str, csv_path: str, limit: int) -> tuple[dict, str]:
    first = _ask(url)
    if first.status != 200:
        return {}, ""
    if first.json is not None and _items_of(first.json):
        first = _ask(_with_value(_with_value(url, "offset", None), "page", None)) if re.search(r"[?&](?:offset|page)=", url) else first
    docs, left = read_all(first, SURVEY_SEC)
    records = records_of(docs)
    if len(docs) < 2 and len(records) <= LONG_TABLE_ROWS:
        return {}, ""
    names = list(dict.fromkeys(name for record in records for name in record))
    with open(csv_path, "w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, names)
        writer.writeheader()
        for record in records:
            writer.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for k, v in record.items()})
    if first.json is not None:
        kind, (view, is_full) = "json", _show_items(records, limit)
    else:
        kind, (view, is_full) = "html", view_page("\n".join(doc.html for doc in docs), limit, is_list=True)
    link = next((record["link"] for record in records if record.get("link")), "")
    return {"pages": len(docs), "left": left, "rows": len(records), "csv": csv_path, "kind": kind, "full": is_full, "link": link}, view


def _lists_in(data: object) -> list[list]:
    values = list(data.values()) if isinstance(data, dict) else [data]
    return [] if any(isinstance(value, dict) for value in values) else [value for value in values if isinstance(value, list)]


def _describe(doc: Doc) -> str:
    lists = _lists_in(doc.json)
    if len(lists) != 1:
        text = json.dumps(doc.json, ensure_ascii=False)
        return text if len(text) <= MAX_OBJECT_CHARS else f"có {', '.join(map(str, doc.json))[:240]}"
    total = doc.json.get("total") if isinstance(doc.json, dict) else None
    number = total if isinstance(total, int) else f"{len(lists[0])}{'+' if _next_part(doc) else ''}"
    return f"{number} dòng" + (f", cột {', '.join(lists[0][0])[:240]}" if lists[0] and isinstance(lists[0][0], dict) else "")


def _whole_lines(lines: list[str], limit: int) -> list[str]:
    kept: list[str] = []
    for line in lines:
        if sum(map(len, kept)) + len(kept) + len(line) > limit:
            return [*kept, f"… (+{len(lines) - len(kept)} dòng nữa)"]
        kept.append(line)
    return kept


def survey_app(url: str) -> str:
    for address in dict.fromkeys((url, parse.urljoin(url, "/"))):
        home = _ask(address)
        host, page = parse.urlsplit(home.url)[:2], _read_page(home.html)
        files = [file for file in (parse.urljoin(home.url, name) for name in dict.fromkeys(page.files)) if parse.urlsplit(file)[:2] == host]
        script = "\n".join([page.script, *(_ask(file).html for file in files[:MAX_SCRIPT_FILES])])
        calls = {call: found for call, found in _script_calls(script).items() if parse.urlsplit(parse.urljoin(home.url, found[0]))[:2] == host}
        if calls:
            break
    until = time.monotonic() + SURVEY_SEC
    tried: dict[str, Doc] = {}
    for call, (path, names) in calls.items():
        if _only_reads(call, path, names) and path not in tried and len(tried) < MAX_ROUTES_TRIED and time.monotonic() < until:
            tried[path] = _ask(parse.urljoin(home.url, path))
    good = {path: doc for path, doc in tried.items() if doc.status == 200 and doc.json is not None}
    if not good:
        return ""
    lists = [f"GET {path}: {_describe(doc)}" for path, doc in good.items() if len(_lists_in(doc.json)) == 1]
    others = [f"GET {path}: {_describe(doc)}" for path, doc in good.items() if len(_lists_in(doc.json)) != 1]
    long = next((path for path, doc in good.items() if _next_part(doc)), "")
    if long:
        lists.append(f"Danh sách dài bị chia trang, một lần GET chỉ có phần đầu. Lấy đủ: from webdoc import rows; rows('{parse.urljoin(home.url, long)}')")
    listed, shapes = [], set()
    for call, (path, names) in calls.items():
        group = max((known for known in tried if path == known or path.startswith(f"{known}/")), key=len, default="")
        shape = re.sub(r"\{[^{}]*\}", "{}", call)
        if (names or path not in tried) and (group in good or not group) and shape not in shapes:
            listed.append(_show_call(call, names))
            shapes.add(shape)
    about = f"[API thật của {host[0]}://{host[1]}, đọc từ {', '.join(parse.urlsplit(file).path for file in files) or 'script của trang'} và đã thử GET. "
    about += "HTML của trang này trống, dữ liệu chỉ có" if sum(map(len, page.lines)) < 300 else "Dữ liệu có"
    about += " ở các địa chỉ dưới đây (gửi kèm cookie); địa chỉ khác không có thật, đừng đoán.]"
    if sum(map(len, [*lists, *listed, *others])) > MAX_API_CHARS - MAX_SENDER_CHARS:
        lists = [line.partition(", cột ")[0] for line in lists]
    lines = _whole_lines([f"Cách gọi trong script: {_sender(script)}", *lists, *listed, *others], MAX_API_CHARS)
    return "\n".join([about, *lines, "[hết API]"])


def list_api(text: str) -> dict[str, list[str]]:
    return {host: body.splitlines() for host, body in _API_RE.findall(text)}


def name_routes(lines: list[str], *, counted: bool = False) -> str:
    def _short(line: str) -> str:
        route, _, about = line.partition(": ")
        return f"{route} ({about.partition(',')[0]})" if counted and re.match(r"\d+\+? dòng", about) else route

    return ", ".join(_short(line) if line.startswith("GET ") else line for line in lines if _ROUTE_LINE_RE.match(line))


def main() -> None:
    config = json.loads(sys.argv[1])
    sys.stdout.reconfigure(encoding="utf-8")
    base = "{0.scheme}://{0.netloc}/".format(parse.urlsplit(config["url"]))
    if _read_file(_own_file("base.txt")) != base:
        with open(_own_file("base.txt"), "w", encoding="utf-8") as file:
            file.write(base)
    if config.get("app"):
        print(survey_app(config["url"]))
        return
    about, view = survey(config["url"], config["csv"], config["limit"])
    if about:
        with open(_own_file("lists.txt"), "a", encoding="utf-8") as file:
            file.write(config["url"] + "\n")
    print(json.dumps(about))
    print(view)


if __name__ == "__main__":
    main()

from __future__ import annotations

import contextlib
import json
import posixpath
import re
from collections.abc import Iterable, Mapping
from itertools import takewhile
from typing import Any

from track2_harness.tools.shell import ROUTE_RE, URL_RE, command_path, expand_variables, method_of
from track2_harness.tools.webdoc import MAX_API_CHARS, list_api, list_files, list_forms

MAX_FACTS_CHARS = 9_400
MAX_CODES_CHARS = 1_100
MAX_SAVED_CHARS = 1_600
MAX_NOTES_CHARS = 7_000
MAX_NOTE_CHARS = 1_500
LOOKS_BEFORE_WARNING = 2
QUIET_TURNS = 6

_HEADER_RE = re.compile(r"\[exit_code=(-?\d+)[^|\]\n]*(?:\| full output: ([^\]\s]+))?\][^\n]*\n?")
_PATH_RE = re.compile(r"([\"'])(/(?:app|tmp)/[^\"'\n]*?)\1|(/(?:app|tmp)/[^\s\"'`;|&<>(){}\[\],*?$\\]+)")
_FILE_RE = re.compile(r"/[^/{}$*%]*\.[A-Za-z]\w{0,5}$")
_CD_RE = re.compile(r"(?:^|[;&|\n(]\s*)cd\s+[\"']?(/app(?:/[^\s\"';&|)]*)?)")
_SHORT_PATH_RE = re.compile(r"(?<![\w./$%{}*?-])(?:\./)?((?:[\w.-]+/)*\w[^\s/\"'`;|&<>(){}\[\],*?$\\=:]*\.[A-Za-z]\w{0,5})(?![\w/(*])")
_PATTERN_RE = re.compile(r"[\\()^|]")
_LOCAL_URL_RE = re.compile(r"(https?://(?:[A-Za-z][\w-]*(?:\.local)?|\d+(?:\.\d+){3})(?::\d+)?)(/.*)?")
WEB_RE = re.compile(r"\b(?:curl|wget|urlopen|urlretrieve|requests|httpx|aiohttp|HTTPS?Connection|build_opener|webdoc)\b")
SEND_LINE_RE = re.compile(r"^\[send\] (\w+) (\S+) \(.*\): (?:(ĐÃ LƯU|KHÔNG gửi lại)|HTTP \d+, KHÔNG được lưu|CHƯA LƯU).*$", re.MULTILINE)
_STATUS = r"(20[0-6]|30[1-8]|40\d|41\d|42\d|50[0-4])"
_STATUS_RE = re.compile(
    rf"\bHTTP(?:/[\d.]+| Error)?[ :]+{_STATUS}\b|\b(?:http|status|code|http_code|status_code)[\"']?\s*[=:]\s*[\"']?{_STATUS}\b"
    rf"|^\s*{_STATUS}\s*$",
    re.IGNORECASE,
)
_PRINTS_STATUS_RE = re.compile(r"\bstatus|\bgetcode\(|\bhttp_code\b|\.code\b")
_LINE_STATUS_RE = re.compile(rf"^\W*{_STATUS}(?=[\s,:;)]|$)|(?:->|=>|→|(?:^|\s)/\S+)\s*:?\s*{_STATUS}\b|\b{_STATUS}\W*$")
_AFTER_ROUTE_RE = re.compile(rf"[^\s\d]*[\s'\",:=>→|-]*{_STATUS}\b")
_FAILED_RE = re.compile(
    r"\"ok\"\s*:\s*false|\b404 Not Found\b|curl: \(\d+\)|Connection refused|Empty reply|Traceback \(most recent"
    r"|[\"']error[\"']\s*:\s*(?!null|None|false|False|[\"']{2})|<title>\s*(?:(?:Error )?4\d\d\b|Không tìm thấy|Not Found|Page not found|Chưa đăng nhập)",
    re.IGNORECASE,
)
_NOT_FOUND_PAGE_RE = re.compile(
    r"<title>\s*(?:(?:Error )?404\b|Không tìm thấy|Not Found|Page not found)"
    r"|\A\s*\{\s*\"(?:error|message|detail)\"\s*:\s*\"[^\"]*(?:không (?:tìm thấy|tồn tại|có (?:tài nguyên|trang|đường dẫn))|not found)",
    re.IGNORECASE,
)
_LINK_RE = re.compile(r"(?:\b(?:href|src)=[\"']?|\()(?:https?://[\w.:-]+)?(/[^\s\"'<>()#]+)")
_DONE_RE = re.compile(r"[\"']ok[\"']\s*:\s*true|\b(?:thành công|success|successful|successfully|created)\b|\bđã (?:gửi|lưu|tạo|lập|duyệt)\b", re.IGNORECASE)
_SENT_ROUTE_RE = re.compile(
    r"(?:[\"'](?:POST|PUT|PATCH|DELETE)[\"']\s*,\s*|\.(?:post|put|patch|delete)\(\s*|\b(?:Request|urlopen)\(\s*(?=[^)]*(?:data|method)\s*=))"
    r"f?[\"'](?:https?://[^/\"']+)?(/[^\"'?]*)"
)
_WRITE_RE = re.compile(
    r">\s*[\"']?/app/output|\bopen\([^)]*,\s*(?:mode\s*=\s*)?[\"'][wax]|\.(?:save|write_text|write_bytes|to_csv|to_excel)\("
    r"|\bjson\.dump\(|\bshutil\.\w+\(|\b(?:cp|mv|tee|touch|sed -i|zip)\s|--outdir\b"
)
_FORMULA_RE = re.compile(r"[\w)\]] [*/] [\w(]")
_SCRIPT_RE = re.compile(
    r"\bcat\s*(?:>\s*([^\s<>|;&]+)\s*<<-?\s*[\"']?(\w+)[\"']?|<<-?\s*[\"']?(\w+)[\"']?\s*>\s*([^\s<>|;&]+))[^\n]*\n(.*?)\n\s*(?:\2|\3)(?=\s|$)",
    re.DOTALL,
)

_PDF_TOOL_RE = re.compile(r"pdftotext|pypdf|PdfReader|fitz|pdfplumber|extract_text", re.IGNORECASE)
_PDF_NAME_RE = re.compile(r"(?:/app/(?:[^\s\"'`:=()\[\]|,{}$*%]*/)?)?[^\s/\"'`:=()\[\]|,{}$*%]+\.pdf\b", re.IGNORECASE)
_PDF_TITLE_RE = re.compile(r"\s*(?:[=#>*\[]|--|file\b)|.*[:=\]#-]\s*$", re.IGNORECASE)
_LISTING_RE = re.compile(r"\s*[-dl][rwxsStT-]{9}")
_NO_TEXT_RE = re.compile(
    r"(?<![\d.,])0\s*(?:chars?|characters|bytes?|ký tự|chữ|dòng)\b|\b(?:len|length|chars?|size|text)\s*[=:]\s*0\b"
    r"|\.pdf[\"']?[\s:|,=>→-]*0\s*$|\b(?:empty|no text|rỗng|trống)\b|không có (?:text|chữ|lớp chữ|nội dung)",
    re.IGNORECASE,
)

_CODE_RE = re.compile(r"(?<![\w./?-])[A-ZĐ][A-Z0-9Đ]*(?:[-_/][A-Z0-9Đ]+)*(?![\w]|\.[a-z])")
_NOT_CODE_RE = re.compile(
    r"[A-Z]\d{1,4}|UTF-?\d+.*|ISO-\d.*|HTTP.*|SHA-?\d.*|MD5|CP125\d|TCVN\d?|BASE64|LATIN-?1|WINDOWS-\d+|ASCII.*|EOF\d?|RFC-?\d+|PDF-\d.*|DIV/0"
)
CODE_PATTERNS = (_CODE_RE.pattern, _NOT_CODE_RE.pattern)
_ANCHOR_RE = re.compile(r"\b([A-ZĐ]{1,10})(?=[-_/]?(?:\d|\.{2,}|…|[X#]{2,}|<))")
_NOTE_FILE_RE = re.compile(
    r"[^\s/\"'`:=()\[\]|,*]+\.(?:pdf|png|jpe?g|xlsx?|csv|txt|docx?|json|env|ini|conf|eml|xml|log)\b(?:#(?:page=|p)?\d+)?",
    re.IGNORECASE,
)
_PLAN_RE = re.compile(
    r"\b(?:tôi (?:cần|sẽ|phải)|cần (?:xem|đọc|mở|kiểm tra)|bây giờ|(?:^|bước )tiếp theo|tiếp tục|hãy|let me|i need|i will|now)\b",
    re.IGNORECASE,
)
_NAME = r"#?\w[\w.-]*(?:#(?:page=|p)?\d+)?"
_AND = r"\s*[,&]\s*|\s+và\s+"
_NAMES_RE = re.compile(rf"[\s(\[]*(?:[^\W\d_]+\s+){{0,2}}?({_NAME}(?:(?:{_AND}){_NAME})*)(?=[)\]]*\s*(?:[:(=|]|[-–—]\s|$))")
_NAME_PARTS_RE = re.compile(r"(#?)([\w.-]+?)(?:#(?:page=|p)?(\d+))?")
_BULLET_RE = re.compile(r"\s*(?:\||(?:[-*•+]|\d{1,2}[.)])\s)")
_MARKDOWN_RE = re.compile(r"\*\*|`|^\s*#{1,6}\s")
_JSON_RE = re.compile(r"\{|\[\s*[\"{\[]")
_WORD_RE = re.compile(r"\w+|[✓✗]")
_FILLERS = set("từ ảnh tôi đã thấy đọc được thông tin các trong theo nội dung sau là có và file tệp trang quan trọng chi tiết này xem".split())
_SCANS_RE = re.compile(r"^PDF chỉ là ảnh scan[^\n]*?\): (.*)$", re.MULTILINE)
_FOLDER_RE = re.compile(r"(/app(?:/.*)?)/ \(\d+ files, \d+ dirs\)")
_LISTED_RE = re.compile(r"  (.+) \(\d[^()]*\)")
_PAGE_LINE_RE = re.compile(r"\s*(?:<|\[(?:Trang web|HTML dài)\b)")
_IMAGE_RE = re.compile(r".+\.(?:png|jpe?g|gif|bmp|webp|tiff?)", re.IGNORECASE)
_OUTPUT_CODES_RE = re.compile(r"^CODES=(.+)$", re.MULTILINE)


def text_of(content: Any) -> str:
    if not isinstance(content, list):
        return str(content or "")
    parts = (part.get("text", "") if isinstance(part, dict) else part for part in content)
    return "\n".join(part for part in parts if isinstance(part, str) and part)


def codes_in(text: str) -> list[str]:
    found = dict.fromkeys(_CODE_RE.findall(text))
    return [
        code
        for code in found
        if 4 <= len(code) <= 32 and any(c.isdigit() for c in code) and not _NOT_CODE_RE.fullmatch(code)
    ]


def _files_in(text: str) -> list[str]:
    found = dict.fromkeys((quoted or bare).rstrip(".,:") for _, quoted, bare in _PATH_RE.findall(text))
    return [path for path in found if _FILE_RE.search(path)]


def _urls_in(command: str) -> list[tuple[str, str]]:
    found = [_LOCAL_URL_RE.fullmatch(url.rstrip(".,:")) for url in dict.fromkeys(URL_RE.findall(command))]
    urls = [(match[1], match[2] or "/") for match in found if match]
    hosts = list(dict.fromkeys(host for host, _ in urls))
    if len(hosts) == 1:
        urls += [(hosts[0], route) for route in ROUTE_RE.findall(command) if not _PATTERN_RE.search(route)]
    detailed = {host for host, route in urls if route != "/"}
    return list(dict.fromkeys((host, route) for host, route in urls if route != "/" or host not in detailed))


def _statuses(command: str, body: str) -> list[str]:
    printed = _PRINTS_STATUS_RE.search(command) is not None
    found = []
    for line in body.splitlines():
        match = _STATUS_RE.search(line) or (_LINE_STATUS_RE.search(line[:300]) if printed else None)
        if match:
            found.append(next(group for group in match.groups() if group))
    return found + ["404"] * (_NOT_FOUND_PAGE_RE.search(body) is not None)


def _pdf_text_states(command: str, body: str) -> dict[str, bool]:
    if not _PDF_TOOL_RE.search(command):
        return {}
    in_command = list(dict.fromkeys(_PDF_NAME_RE.findall(command)))
    if len(in_command) == 1:
        empty = body.strip() in ("", "(no output)")
        return {in_command[0]: not empty} if empty or len(body) > 200 else {}
    states: dict[str, bool] = {}
    current = ""
    for line in body.splitlines():
        name = _PDF_NAME_RE.search(line)
        if name and _NO_TEXT_RE.search(line):
            states[name[0]], current = False, ""
        elif name and _PDF_TITLE_RE.match(line) and not _LISTING_RE.match(line):
            current = name[0]
            states.setdefault(current, False)
        elif current and line.strip(" \f\t=-_*#"):
            states[current] = True
    return states


def _pages(pages: Iterable[int]) -> str:
    spans: list[list[int]] = []
    for page in sorted(pages):
        if spans and page == spans[-1][1] + 1:
            spans[-1][1] = page
        else:
            spans.append([page, page])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in spans)


def _join(items: Iterable[str], limit: int, *, newest: bool = False, sep: str = ", ") -> str:
    every = [" ".join(item.split())[:240] for item in items]
    shown: list[int] = []
    room = limit
    for index in sorted(range(len(every)), reverse=newest):
        room -= len(every[index]) + len(sep)
        if shown and room < 0 and (len(shown) < len(every) - 1 or len(every[index]) > 40):
            break
        shown.append(index)
    hidden = len(every) - len(shown)
    return sep.join(every[index] for index in sorted(shown)) + (f"{sep}… (+{hidden})" if hidden else "")


def number_ranges(numbers):
    spans = []
    for number in sorted(set(numbers), key=lambda text: (int(text or -1), len(text))):
        if spans and spans[-1][-1] and number == f"{int(spans[-1][-1]) + 1:0{len(spans[-1][0])}}":
            spans[-1].append(number)
        else:
            spans.append([number])
    return ",".join(f"{span[0]}..{span[-1]}" if len(span) > 2 else ",".join(span) for span in spans)


def short_names(names: Iterable[tuple[str, str]]) -> list[str]:
    groups: dict[tuple[str, str, str], list[str]] = {}
    for name, note in names:
        head, number, tail = re.fullmatch(r"(.*?)(\d*)(\.\w+|)", name, re.DOTALL).groups()
        groups.setdefault((head, tail, note), []).append(number)
    rows = []
    for (head, tail, note), found in groups.items():
        numbers = f"{{{number_ranges(found)}}}" if len(set(found)) > 1 else found[0]
        rows.append(f"{head}{numbers}{tail} {note}".rstrip())
    return rows


def long_names(name: str) -> list[str]:
    match = re.fullmatch(r"(.*)\{([^{}]*)\}(.*)", name, re.DOTALL)
    if not match:
        return [name]
    every: list[str] = []
    for part in match[2].split(","):
        first, dots, last = part.partition("..")
        every += [f"{n:0{len(first)}}" for n in range(int(first), int(last) + 1)] if dots else [first]
    return [f"{match[1]}{number}{match[3]}" for number in every]


def _listed_files(task: str) -> list[str]:
    files: list[str] = []
    folder = ""
    for line in task.partition("Cây thư mục /app:\n")[2].splitlines():
        title = _FOLDER_RE.fullmatch(line)
        if title:
            folder = title[1]
        elif not line.startswith(("  ", "...")):
            break
        else:
            listed = _LISTED_RE.fullmatch(line)
            files += [f"{folder}/{name}" for name in ([listed[1]] if listed else line[2:].split(", "))]
    return files


def _scan_pages(task: str) -> dict[str, int]:
    listed = _SCANS_RE.search(task)
    fields = re.split(r" \((\d+) trang/file\)(?:, )?", listed[1]) if listed else []
    pages: dict[str, int] = {}
    images = [name for name in _listed_files(task) if _IMAGE_RE.fullmatch(name) and not name.startswith("/app/output/")]
    for names, count in [*((name, 1) for name in images), *zip(fields[::2], fields[1::2])]:
        with contextlib.suppress(ValueError):
            pages.update(dict.fromkeys(long_names(names), int(count)))
    return pages


def _page_name(path: str, page: int | str) -> str:
    name = posixpath.basename(path)
    return f"{name}#{page}" if name.lower().endswith(".pdf") else name


def _words(note: str) -> set[str]:
    return set(_WORD_RE.findall(note.lower()))


def _by_folder(paths: dict[str, str]) -> list[str]:
    folders: dict[str, list[tuple[str, str]]] = {}
    for path, note in paths.items():
        folder, name = posixpath.split(path)
        folders.setdefault(folder, []).append((name, note))
    return [
        f"{folder.rstrip('/')}/: {name}" if n == 0 and folder else name
        for folder, names in folders.items()
        for n, name in enumerate(short_names(names))
    ]


class PinnedFacts:
    def __init__(self, task: str = "") -> None:
        self._instruction = task.partition("=== ẢNH CHỤP MÔI TRƯỜNG")[0]
        self.anchors = set(_ANCHOR_RE.findall(self._instruction))
        self.sent: dict[str, dict[str, None]] = {}
        self.unsure: dict[str, dict[str, None]] = {}
        self.written: dict[str, None] = {}
        self.codes: dict[str, dict[str, int]] = {}
        self.endpoints: dict[tuple[str, str], str] = {}
        self.forms: dict[str, str] = {}
        self.missing: dict[tuple[str, str], str] = {}
        self._links: set[str] = set()
        self.apis: dict[str, str] = {}
        self.scans: dict[str, None] = {}
        self.viewed: dict[str, set[int]] = {}
        self.scan_pages = _scan_pages(task)
        self._listed: set[str] = set()
        for name in _listed_files(task):
            with contextlib.suppress(ValueError):
                self._listed.update(long_names(name))
        self._outputs = {posixpath.basename(path) for path in _files_in(self._instruction) if path.startswith("/app/output/")}
        self.read: dict[str, str] = {}
        self.temporary: dict[str, None] = {}
        self.notes: dict[str, list[str]] = {}
        self.saved: dict[str, str] = {}
        self._calls: dict[str, tuple[str, dict[str, Any]]] = {}
        self._scripts: dict[str, str] = {}
        self._views: dict[tuple[str, int], int] = {}
        self._new_pages: list[tuple[str, int]] = []
        self._again: dict[tuple[str, int], int] = {}
        self.tried: list[str] = []
        self._turn = 0
        self._looks: set[int] = set()
        self.copied: dict[str, set[int]] = {}
        self._copied_names: set[str] = set()
        self._real_codes = set(codes_in(task))
        self._used_screen = False
        self._warned = False
        self._computes = False
        self._told_formulas = False
        self._has_results = False
        self._quiet = 0
        self._quiet_hints = 0

    def add_pages(self, texts: Mapping[tuple[str, int], str]) -> None:
        for (path, page), text in texts.items():
            if page not in self.copied.setdefault(path, set()):
                self.copied[path].add(page)
                self._copied_names.add(_page_name(path, page))
                self.notes.pop(_page_name(path, page), None)
                self._add_codes(text, weight=1, real=True)

    def _uncopied(self, pages: Mapping[str, set[int]]) -> dict[str, set[int]]:
        left = {path: numbers - self.copied.get(path, set()) for path, numbers in pages.items()}
        return {path: numbers for path, numbers in left.items() if numbers}

    def see_results(self) -> None:
        self._has_results = True
        self._quiet = self._quiet_hints = 0

    def observe(self, message: dict[str, Any]) -> None:
        with contextlib.suppress(Exception):
            if message.get("role") == "assistant":
                self._observe_reply(message)
            elif message.get("role") == "tool":
                name, arguments = self._calls.pop(str(message.get("tool_call_id")), ("", {}))
                self._observe_result(name, arguments, text_of(message.get("content")))

    def _observe_reply(self, message: dict[str, Any]) -> None:
        text = text_of(message.get("content"))
        self._add_codes(text, weight=2)
        self._observe_notes(text)
        self._new_pages, self._again, self.tried = [], {}, []
        self._turn += 1
        calls = message.get("tool_calls") or []
        for call in calls:
            function = call.get("function") or {}
            try:
                arguments = json.loads(function.get("arguments") or "{}")
            except (TypeError, ValueError):
                arguments = {}
            self._calls[str(call.get("id"))] = (
                str(function.get("name", "")),
                arguments if isinstance(arguments, dict) else {},
            )
        asked = [self._calls[str(call.get("id"))] for call in calls]
        is_quiet = all(name == "run_shell" and not WEB_RE.search(self._executed(str(used.get("command", "")))) for name, used in asked)
        self._quiet = self._quiet + 1 if self._has_results and is_quiet else 0

    def _observe_notes(self, text: str) -> None:
        pages = [_page_name(path, page) for path, page in dict.fromkeys(self._new_pages)]
        named = self._read_notes(text, pages if len(pages) == 1 else [])
        if pages and not named:
            self._read_notes(text, pages)

    def _read_notes(self, text: str, unnamed: list[str]) -> bool:
        titles, kept = unnamed, False
        gap, empty, planning = False, True, False

        def _keep(names: list[str], note: str) -> None:
            nonlocal kept
            if names and _WORD_RE.search(note):
                self._keep_note(names, note)
                kept = True

        for raw in text.splitlines()[:400]:
            bullet = _BULLET_RE.match(raw)
            line = " ".join(_MARKDOWN_RE.sub("", raw[bullet.end() if bullet else 0 :][:4_000]).strip(" -*•|\t").split())
            if not _WORD_RE.search(line) or _JSON_RE.match(line):
                gap = gap or not raw.strip()
                continue
            names, content = self._names_at_start(line)
            if bullet and planning and not names:
                continue
            mentioned = [] if bullet else self._viewed_in(line)
            follows = bullet or (not mentioned and not _PLAN_RE.search(line) and (empty or not gap))
            if titles and not names and follows:
                _keep(titles, line)
                gap = empty = False
                continue
            titles, gap, empty, planning = [], False, True, False
            sentences = re.split(r"(?<=[.!?])\s", line)
            told = " ".join(sentence for sentence in sentences if not _PLAN_RE.search(sentence))
            before_plan = " ".join(takewhile(lambda sentence: not _PLAN_RE.search(sentence), sentences))
            if names:
                _keep(names, content)
                if line.endswith(":") or not _WORD_RE.search(content):
                    titles = names
            elif not line.endswith(":"):
                mentioned = self._viewed_in(told)[:1]
                _keep(mentioned or unnamed, told if mentioned else before_plan)
            elif told.endswith(sentences[-1]):
                titles = self._viewed_in(sentences[-1]) or unnamed
                if _words(_NOTE_FILE_RE.sub("", sentences[-1])) - _FILLERS:
                    _keep(titles, sentences[-1])
            else:
                planning = True
            if told != line or not set(unnamed).issuperset(names or mentioned):
                unnamed = []
        return kept

    def _names_at_start(self, line: str) -> tuple[list[str], str]:
        match = _NAMES_RE.match(line[:300])
        names = [self._key(name) for name in re.split(_AND, match[1])] if match else []
        return (names, line[match.end() :].lstrip(" *:=|>)]-–—")) if names and all(names) else ([], line)

    def _viewed_in(self, line: str) -> list[str]:
        seen = {posixpath.basename(path) for path in self.viewed}
        return [self._key(name[0]) for name in _NOTE_FILE_RE.finditer(line[:1_000]) if name[0].partition("#")[0] in seen]

    def _key(self, name: str) -> str:
        parts = _NAME_PARTS_RE.fullmatch(name)
        if not parts:
            return ""
        mark, stem, page = parts.groups()
        if bool(mark) != stem.isdecimal():
            return ""
        wanted = re.compile(rf"(?:.*\D)?0*{int(stem)}\.\w+" if mark else rf"{re.escape(stem)}(?:\.\w+)?")
        found = [path for path in self.viewed if wanted.fullmatch(posixpath.basename(path))]
        if len(found) != 1:
            return "" if mark or not _NOTE_FILE_RE.fullmatch(stem) else f"{stem}#{page}" if page else stem
        new_pages = [new for path, new in self._new_pages if path == found[0]]
        page = page or (new_pages[0] if len(new_pages) == 1 else "")
        return _page_name(found[0], page) if page else posixpath.basename(found[0])

    def _keep_note(self, names: list[str], note: str) -> None:
        note = note[:MAX_NOTE_CHARS]
        words = _words(note)
        for name in dict.fromkeys(name for name in names if name not in self._copied_names):
            kept = self.notes.pop(name, [])
            if not any(words <= _words(old) for old in kept):
                kept = [old for old in kept if not _words(old) <= words] + [note]
            while sum(map(len, kept)) > MAX_NOTE_CHARS:
                kept.remove(min(kept, key=lambda old: len(_words(old))))
            self.notes[name] = kept

    def _observe_result(self, name: str, arguments: dict[str, Any], output: str) -> None:
        if name == "run_shell":
            self._observe_shell(str(arguments.get("command", "")), output)
        elif name == "inspect_image" and output.startswith("Loaded image"):
            path, page = str(arguments.get("path", "")), int(arguments.get("page") or 1)
            self.viewed.setdefault(path, set()).add(page)
            self._new_pages.append((path, page))
            if not any(arguments.get(key) for key in ("crop_box", "rotate_deg")) and arguments.get("enhance", "none") == "none":
                times = self._views[path, page] = self._views.get((path, page), 0) + 1
                self._again.update({(path, page): times} if times > 1 else {})
                self._looks.update({self._turn} if page in self.copied.get(path, ()) else ())
        elif name != "load_skill":
            self._used_screen = self._used_screen or name == "gui_action"
            self._add_codes(json.dumps(arguments, ensure_ascii=False), weight=2)
            self._add_codes(output, weight=1, real=True)

    def _observe_shell(self, command: str, output: str) -> None:
        header = _HEADER_RE.match(output)
        if header is None:
            return
        self._scripts[command_path(command)] = command
        succeeded, body = header[1] == "0", output[header.end() :]
        self._add_codes(expand_variables(command), weight=2)
        self._add_codes(body, weight=1, real=True)
        command = self._with_full_paths(expand_variables(self._executed(command)))
        files = _files_in(command)
        for path, has_text in _pdf_text_states(command, body).items():
            name = posixpath.basename(path)
            if path == name:
                known = (*files, *self.scans, *self.viewed, *self.read)
                path = next((file for file in known if posixpath.basename(file) == name), name)
            self.scans.pop(name, None)
            self.scans.pop(path, None)
            if not has_text:
                self.scans[path] = None
                self.tried += [path] if path in self.scan_pages and path not in self.copied else []
        self._observe_web(command, body, succeeded)
        self._links.update(link.replace("&amp;", "&") for link in _LINK_RE.findall(body))
        if succeeded:
            writes = _WRITE_RE.search(command) is not None
            for path in files:
                if path.startswith("/app/output/") and writes:
                    self.written[path] = None
                    self._computes = self._computes or len(_FORMULA_RE.findall(command)) > 1
                elif path.startswith("/app/"):
                    self.read.setdefault(path, "")
                elif not path.startswith("/tmp/run_shell_"):
                    self.temporary[path] = None
        self.apis |= {host: " | ".join(lines) for host, lines in list_api(body).items()}
        lists = list_files(body)
        for path, number in lists.items():
            self.saved.pop(path, None)
            self.saved[path] = f"{number}, cả danh sách {next((route for _, route in _urls_in(command)), '')}"[:90]
        if header[2] and not lists and "[DUPLICATE OUTPUT" not in body:
            targets = [posixpath.basename(path) for path in files if not path.startswith(("/tmp/run_shell_", "/tmp/cmd_"))]
            targets += [route for _, route in _urls_in(command)]
            first_line = next((line for line in body.splitlines() if line.strip(" =-#*") and not _PAGE_LINE_RE.match(line)), "")
            self.saved[header[2]] = f"{', '.join(dict.fromkeys(targets[:2]))[:50]}: {' '.join(first_line.split())[:45]}".strip(": ")

    def _with_full_paths(self, command: str) -> str:
        whole, *parts = _CD_RE.split(command)
        for folder, text in zip(parts[::2], parts[1::2]):

            def _full(match: re.Match[str], folder: str = folder) -> str:
                path = posixpath.normpath(posixpath.join(folder, match[1]))
                known = path in self._listed or (path.startswith("/app/output/") and _NOTE_FILE_RE.fullmatch(posixpath.basename(path)))
                return path if known else match[0]

            whole += f"\ncd {folder}{_SHORT_PATH_RE.sub(_full, text)}"
        return whole

    def _executed(self, command: str) -> str:
        def _store(match: re.Match[str]) -> str:
            path = (match[1] or match[4]).strip("\"'")
            if path.startswith("/app/output/"):
                return f"cat > {path}\n"
            self._scripts[path] = match[5]
            return ""

        command = _SCRIPT_RE.sub(_store, command)
        return "\n".join([command, *(body for path, body in self._scripts.items() if path in command)])

    def _observe_web(self, command: str, body: str, succeeded: bool) -> None:
        self.forms |= {form: fields[:120] for form, fields in list_forms(body).items()}
        sends = list(SEND_LINE_RE.finditer(body))
        for line in sends:
            target, codes = f"{line[1]} {line[2]}", dict.fromkeys(codes_in(line[0]))
            (self.sent if line[3] else self.unsure).setdefault(target, {}).update(codes)
            if line[3] and self.unsure.get(target, {}).keys() <= codes.keys():
                self.unsure.pop(target, None)

        urls = _urls_in(command)
        if not urls or not WEB_RE.search(command):
            return
        failed = not succeeded or _FAILED_RE.search(body) is not None
        statuses = _statuses(command, body)
        lines = body.splitlines()
        for host, route in urls:
            stem = re.split(r"[{$%]", route)[0]
            own = next((line.partition(stem)[2] for line in lines if stem != "/" and stem in line), "")
            match = _AFTER_ROUTE_RE.match(own)
            status = match[1] if match else statuses[-1] if statuses and len(urls) == 1 else ""
            if not status and not failed and body.strip() not in ("", "(no output)"):
                status = "ok"
            elif not status and not failed and route in self._links:
                status = "đã tải"
            if status == "404":
                self.missing[(host, route)] = ""
                self.endpoints.pop((host, route), None)
            elif status:
                self.missing.pop((host, route), None)
                self.endpoints[(host, route)] = status
        method = method_of(command)
        if not method or sends:
            return
        accepted = any(status[0] in "23" for status in statuses) or (not statuses and _DONE_RE.search(body) is not None)
        refused = failed or any(status[0] in "45" for status in statuses)
        if refused and not accepted and not re.search(r"\b(?:for|while)\b", command):
            return
        routes = list(dict.fromkeys(_SENT_ROUTE_RE.findall(command))) or [route for _, route in urls if len(urls) == 1]
        target = f"{method} {urls[0][0]}{', '.join(routes[:3])}"
        group = self.sent if accepted and not refused else self.unsure
        group.setdefault(target, {}).update(dict.fromkeys(codes_in(command)))

    def _add_codes(self, text: str, weight: int, real: bool = False) -> None:
        known = {code for group in self.codes.values() for code in group}
        for code in codes_in(text):
            if real:
                self._real_codes.add(code)
            if "/" in code and known.issuperset(code.split("/")):
                continue
            group = self.codes.setdefault(re.sub(r"\d+", "#", code), {})
            group[code] = max(weight, group.get(code, 0))

    def _known_codes(self) -> dict[str, dict[str, int]]:
        if self._used_screen or self._uncopied(self.viewed):
            return self.codes
        real = {shape: {code: used for code, used in codes.items() if code in self._real_codes} for shape, codes in self.codes.items()}
        return {shape: codes for shape, codes in real.items() if codes}

    def _code_rows(self) -> str:
        def rank(item: tuple[str, dict[str, int]]) -> tuple[bool, int, int]:
            prefix = re.match(r"[A-ZĐ]*", item[0])[0]
            return prefix not in self.anchors, -max(item[1].values()), -len(item[1])

        groups = sorted(self._known_codes().items(), key=rank)
        names, rows = [], []
        room = MAX_CODES_CHARS
        for shape, codes in groups:
            other, used, _ = rank((shape, codes))
            ordered = sorted(codes, key=lambda code: -codes[code])
            row = _join(ordered, 420 if not other else 220 if used == -2 else 60)
            if rows and len(row) + 3 > room:
                break
            room -= len(row) + 3
            names.append(ordered)
            rows.append(row)
        for index, ordered in enumerate(names):
            missing = len(", ".join(ordered)) - len(rows[index])
            if 0 < missing <= room:
                room -= missing
                rows[index] = ", ".join(ordered)
        return " | ".join(rows + [f"… (+{len(groups) - len(rows)} loại mã)"] * (len(rows) < len(groups)))

    def _saved_rows(self) -> str:
        rows: list[str] = []
        labels = {""}
        room = 900
        for path, label in reversed(self.saved.items()):
            row = f"{path} ({label})"
            rows.append(path if label in labels or len(row) > room else row)
            labels.add(label)
            room -= len(rows[-1]) + 2
        return _join(reversed(rows), MAX_SAVED_CHARS, newest=True)

    def _note_rows(self, limit: int) -> str:
        def rank(text: str) -> int:
            anchored = any(re.match(r"[A-ZĐ]*", code)[0] in self.anchors for code in codes_in(text))
            return 2 * any(name.partition("#")[0] in self._instruction for name in same[text]) + anchored

        outputs = self._outputs | {posixpath.basename(path) for path in self.written}
        same: dict[str, list[str]] = {}
        for name, notes in self.notes.items():
            if name.partition("#")[0] not in outputs:
                same.setdefault("; ".join(notes).replace(":; ", ": "), []).append(name)
        shown: set[str] = set()
        rows: dict[str, list[str]] = {}
        hidden = 0
        for text in sorted(reversed(same), key=rank, reverse=True):
            title, page = self._note_title(same[text])
            cost = len(text) + len(page) + 4 + (len(title) + 4) * (title not in rows)
            if shown and cost > limit:
                hidden += len(same[text])
                continue
            limit -= cost
            shown.add(text)
            rows[title] = []
        for text in filter(shown.__contains__, same):
            title, page = self._note_title(same[text])
            rows[title].append(f"{page} {text}".lstrip())
        return " ¶ ".join(sorted(f"{title}: {'; '.join(notes)}" for title, notes in rows.items()) + [f"… (+{hidden})"] * bool(hidden))

    def _note_title(self, names: list[str]) -> tuple[str, str]:
        file, mark, page = names[0].partition("#")
        if len(names) == 1:
            return file, mark + page
        return ", ".join(short_names((file, mark + page) for file, mark, page in (name.partition("#") for name in names))), ""

    def unread(self) -> str:
        opened = [(path, page) for seen in (self.viewed, self.copied) for path, pages in seen.items() for page in pages]
        moved = {_page_name(path, page) for path, page in opened if not path.startswith("/app/")}
        left = {
            path: {page for page in range(1, count + 1) if page not in self.viewed.get(path, ()) and _page_name(path, page) not in moved}
            for path, count in self.scan_pages.items()
        }
        notes = {path: "" if _IMAGE_RE.fullmatch(path) else f"p{_pages(pages)}" for path, pages in self._uncopied(left).items()}
        return _join(_by_folder(notes), 500)

    def first_write_hint(self) -> str:
        if self._warned or not self.written:
            return ""
        self._warned = True
        hints = []
        unread, downloads = self.unread(), [path for path in self.copied if path.startswith("/app/output/")]
        if unread:
            hints.append(
                f"trong /app còn ảnh, trang scan chưa mở lần nào: {unread}. Nếu chúng có thể chứa quy định, bảng hay phiếu liên quan "
                "thì mở xem trước khi chốt kết quả."
            )
        if downloads:
            names = _join(_by_folder(dict.fromkeys(downloads, "")), 300)
            hints.append(f"file tải về đang nằm lẫn với kết quả: {names}. Đề không yêu cầu nộp chúng thì xóa ngay trong lệnh tới.")
        return f"[GỢI Ý: {' '.join(hints)}]" if hints else ""

    def formula_hint(self) -> str:
        if self._told_formulas or not self._computes:
            return ""
        self._told_formulas = True
        return (
            "[Soát công thức trước khi nộp: với từng khoản, viết ra một dòng 'câu quy định → dòng code' rồi so tính trên gì, nhân hệ số nào, "
            "phần nào được trừ hay miễn. Sai thì sửa và chạy lại cả script; khớp hết thì gọi finish_task, không cần tính tay từng dòng.]"
        )

    def quiet_hint(self) -> str:
        if self._quiet < QUIET_TURNS * (self._quiet_hints + 1):
            return ""
        self._quiet_hints += 1
        if self._quiet_hints > 1:
            return (
                f"[Đã {self._quiet} lượt chỉ đọc và soát, file kết quả không đổi. Không chỉ ra được dòng nào sai thì gọi finish_task ngay lượt này.]"
            )
        return (
            f"[Đã {self._quiet} lượt chỉ đọc và soát, file kết quả không đổi. Còn việc chưa làm thì làm tiếp. Nếu chỉ còn soát số: viết MỘT script "
            "tính lại mọi dòng từ dữ liệu gốc theo đúng câu chữ quy định, so với file kết quả và chỉ in dòng lệch; không lệch thì gọi finish_task, "
            "đừng soát tay từng dòng.]"
        )

    def finish_hints(self, report: str) -> str:
        hints = []
        unread = self.unread()
        if unread:
            hints.append(
                f"- Ảnh, trang scan chưa mở lần nào: {unread}. Cái nào có thể chứa quy định, bảng hay phiếu liên quan thì mở xem trước khi nộp."
            )
        listed = _OUTPUT_CODES_RE.search(report)
        written = {code for name in listed[1].split(", ") for code in long_names(name)} if listed else set()
        for codes in self._known_codes().values():
            left = [code for code in codes if code not in written]
            if 0 < len(left) <= min(3, len(codes) - len(left) - 1):
                hints.append(f"- Đã gặp nhưng không có trong file kết quả: {', '.join(left)}. Kiểm tra xem có bỏ sót không.")
        return "\n".join(["[GỢI Ý TRƯỚC KHI NỘP]", *hints]) if hints else ""

    def repeated_views(self) -> str:
        if self._turn in self._looks and len(self._looks) > LOOKS_BEFORE_WARNING:
            return (
                f"[Đây là lượt thứ {len(self._looks)} mở lại trang đã có bản chép. Mỗi lượt gửi lại cả hội thoại nên rất tốn, mà nội dung không đổi. "
                "Lấy điều cần dùng từ BẢN CHÉP ẢNH rồi viết kết quả. Nếu thật sự còn trang phải soát thì gọi inspect_image cho các trang đó "
                "trong cùng một lượt tới (tối đa 4 ảnh), đừng mở từng trang nữa.]"
            )
        if self._again and all(page in self.copied.get(path, ()) for path, page in self._again):
            names = _join((_page_name(path, page) for path, page in self._again), 400)
            return f"[Bạn đang mở lại trang đã có bản chép: {names}. Nội dung không đổi: lấy điều cần dùng từ BẢN CHÉP ẢNH rồi sang bước khác.]"
        rows = []
        for (path, page), times in self._again.items():
            name = _page_name(path, page)
            note = "; ".join(self.notes.get(name) or self.notes.get(posixpath.basename(path)) or [])
            rows.append(f"{name} (lần {times}{f', đã ghi: {note[:200]}' if note else ''})")
        if not rows:
            return ""
        unread = self.unread()
        return (
            f"[Bạn đang mở lại trang đã xem: {_join(rows, 900, sep='; ')}. Nội dung không đổi: chép đủ điều cần dùng ngay lần này "
            "rồi sang bước khác. Điều mà tài liệu không nói thì coi là không có, đừng tìm lại."
            f"{f' Ảnh, trang scan chưa xem: {unread}.' if unread else ''}]"
        )

    def render(self, limit: int = MAX_FACTS_CHARS) -> str:
        viewed = {path: f"p{_pages(pages)}" if path.lower().endswith(".pdf") else "" for path, pages in self._uncopied(self.viewed).items()}
        scans = dict.fromkeys((path for path in self.scans if path not in self.copied), "")

        def by_host(routes: dict[tuple[str, str], str], limit: int) -> str:
            hosts: dict[str, list[tuple[str, str]]] = {}
            for (host, route), status in routes.items():
                hosts.setdefault(host, []).append((route, f"({status})" if status else ""))
            texts = []
            for host, named in hosts.items():
                rows, short = [f"{route} {note}".rstrip() for route, note in named], short_names(reversed(named))[::-1]
                fits = sum(len(row) + 2 for row in rows) <= limit or max(map(len, short)) > 240
                texts.append(f"{host}: {_join(rows if fits else short, limit, newest=True)}")
            return "; ".join(texts)

        def sent(group: dict[str, dict[str, None]], limit: int) -> str:
            rows = (f"{target} [{_join(codes, 120)}]" if codes else target for target, codes in group.items())
            return _join(rows, limit, newest=True, sep="; ")

        sections = (
            ("Lệnh gửi dữ liệu đã thành công (đừng gửi lại)", sent(self.sent, 600)),
            ("Lệnh gửi chưa rõ kết quả hoặc có phần lỗi (xem lại trên hệ thống trước khi gửi tiếp)", sent(self.unsure, 400)),
            ("File kết quả đã ghi (mở kiểm tra trước khi nộp)", "" if self._has_results else _join(self.written, 500)),
            ("Mã thật đã gặp", self._code_rows()),
            ("API thật của trang (đọc từ script, đừng đoán địa chỉ khác)", " ; ".join(f"{host}: {text}" for host, text in self.apis.items())[:MAX_API_CHARS]),
            ("URL thật đã mở được", by_host(self.endpoints, 420)),
            ("Form thật trên trang", _join((f"{form} [{fields}]" for form, fields in self.forms.items()), 400, sep="; ")),
            ("URL không tồn tại (404, đừng gọi lại)", by_host(self.missing, 300)),
            ("PDF không có lớp chữ (xem bằng inspect_image, đừng pdftotext lại)", _join(_by_folder(scans), 700)),
            ("Đã xem ảnh", _join(_by_folder(viewed), 900)),
            ("Ảnh, trang scan chưa xem (mở nếu cần)", self.unread()),
            ("Đã đọc", _join(_by_folder(self.read), 500)),
            ("Ghi chú của bạn theo từng file", self._note_rows(MAX_NOTES_CHARS)),
            ("File tạm đã dùng", _join(self.temporary, 260, newest=True)),
            ("Kết quả lệnh đã lưu đủ, đọc lại từ đây", self._saved_rows()),
        )
        lines: list[str] = []
        room = limit
        for title, text in sections:
            if text and room > 80:
                line = f"- {title}: {text}"[:room]
                lines.append(line)
                room -= len(line) + 1
        return "\n".join(lines)

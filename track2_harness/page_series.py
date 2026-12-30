from __future__ import annotations

import os
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from typing import NamedTuple

SAMPLE_SHARE = 3

_MARK_RE = re.compile(r"[✓✗☐]")
_VALUE_RE = re.compile(r"[^\s|:·(),;]*\d[^\s|:·(),;]*")
_VERDICT_RE = re.compile(
    r"\b(?:không|khong|hủy|huỷ|huy|đạt|dat|miễn|mien|loại|loai|duyệt|duyet|"
    r"từ chối|tu choi|hết hạn|het han|hợp lệ|hop le|tạm|tam|áp dụng|ap dung|"
    r"bắt buộc|bat buoc|đình chỉ|dinh chi|niêm phong|niem phong)\b",
    re.IGNORECASE,
)
_TONE_RE = re.compile("([\u0300\u0301\u0303\u0309\u0323])(\\w+)")
_DASHES = str.maketrans("—–−·•“”‘’", "-----\"\"''")


class Line(NamedTuple):
    page: int
    text: str


class Shape(NamedTuple):
    form: str
    values: list[str]
    parts: list[str]


def series_labels(names: Sequence[str]) -> list[str]:
    start = os.path.commonprefix(names).rstrip("0123456789")
    end = os.path.commonprefix([name[::-1] for name in names])[::-1].lstrip("0123456789")
    return [name[len(start) : len(name) - len(end)] for name in names]


def _key(text: str) -> str:
    text = unicodedata.normalize("NFD", text.casefold().translate(_DASHES))
    return re.sub(r"\s+|[.,;]+$", "", _TONE_RE.sub(r"\2\1", text))


def _digits_out(value: str) -> str:
    return re.sub(r"\d+", "#", value)


def _shape(text: str, others: Iterable[str]) -> Shape:
    parts = [other for other in sorted(set(others), key=len, reverse=True) if len(other) >= 8 and other != text and other in text]
    for part in parts:
        text = text.replace(part, "~")
    return Shape(_key(_VALUE_RE.sub("#", text)), _VALUE_RE.findall(text), parts)


def _share(form: str) -> float:
    return 1.0 if _MARK_RE.search(form) else 0.9 if re.search(r"[#~:|]", form) else 0.8


def _cells(lines: Sequence[Line], shown: Sequence[str]) -> set[tuple[str, str]]:
    cells: set[tuple[str, str]] = set()
    titles, page = [""], 0
    for line in lines:
        row = line.text.split(" | ")
        if len(row) > 1 and (line.page != page or len(row) != len(titles)):
            titles, page = row, line.page
        elif len(row) > 1 and line.text in shown:
            cells.update(zip(map(_key, titles), map(_key, row)))
    return cells


class SeriesShortener:
    def __init__(self, labels: Sequence[str], files: Sequence[Sequence[Line]]) -> None:
        self._labels = labels
        self._files = files
        self._shapes = [{line.text: _shape(line.text, (other.text for other in lines)) for line in lines} for lines in files]
        self._forms: list[defaultdict[str, list[str]]] = [defaultdict(list) for _ in files]
        for forms, shapes in zip(self._forms, self._shapes):
            for text, shape in shapes.items():
                forms[shape.form].append(text)
        times = Counter(form for forms in self._forms for form in forms)
        self._usual = [form for form, count in times.items() if count >= max(4, _share(form) * len(files))]
        self._fixed = self._find_fixed()
        self.sample = max(range(len(files)), key=lambda n: (sum(form in self._forms[n] for form in self._usual), -n))

    def _find_fixed(self) -> dict[tuple[str, int], str]:
        found: defaultdict[tuple[str, int], Counter[str]] = defaultdict(Counter)
        for shapes, forms in zip(self._shapes, self._forms):
            for form in self._usual:
                for place, value in enumerate(shapes[forms[form][0]].values if form in forms else ()):
                    found[form, place][value] += 1
        usual = {key: values.most_common(1)[0] for key, values in found.items()}
        return {key: value for key, (value, times) in usual.items() if times >= 0.9 * found[key].total()}

    def missing(self, number: int) -> list[str]:
        left = [form for form in self._usual if form not in self._forms[number]]
        return [next(forms[form][0] for forms in (self._forms[self.sample], *self._forms) if form in forms) for form in left]

    def own_lines(self, number: int) -> list[Line]:
        lines, kept = self._files[number], [*self._files[number]]
        codes: defaultdict[str, set[str]] = defaultdict(set)
        for line in lines:
            for value in _VALUE_RE.findall(line.text):
                codes[_digits_out(value)].add(value)
        for place in reversed(range(len(kept))):
            text, others = kept[place].text, [other.text for n, other in enumerate(kept) if n != place]
            shape = self._shapes[number][text]
            is_usual = shape.form in self._usual and len(self._forms[number][shape.form]) == 1
            if is_usual and self._adds_nothing(shape, others, codes, self._labels[number]) or self._is_said(text, lines, others):
                del kept[place]
        return kept

    @staticmethod
    def _is_said(text: str, lines: Sequence[Line], others: Sequence[str]) -> bool:
        if _MARK_RE.search(text):
            return False
        cells, key = _cells(lines, others), _key(text)
        title, _, value = map(_key, text.partition(":"))
        if value and (title, value) in cells or len(text) >= 20 and key in {cell for _, cell in cells}:
            return True
        return len(text) >= 25 and any(key in _key(other) for other in others)

    def _adds_nothing(self, shape: Shape, others: Sequence[str], codes: dict[str, set[str]], label: str) -> bool:
        said = {value for other in others for value in _VALUE_RE.findall(other)}
        for place, value in enumerate(shape.values):
            if self._fixed.get((shape.form, place)) == value:
                continue
            is_label = label.isdigit() and re.fullmatch(rf"#0*{int(label)}", value)
            is_code = re.search(r"[^\W\d_]", value) and value in said
            if _MARK_RE.search(shape.form) or len(codes[_digits_out(value)]) > 1 or not is_label and not is_code:
                return False
        return all(any(part in other for other in others) for part in shape.parts)


def _line_priority(text: str) -> int:
    """Rank lines so marks > codes/numbers/dates > verdicts/negations > generic prose."""
    if _MARK_RE.search(text):
        return 3
    if _VALUE_RE.search(text):
        return 2
    if _VERDICT_RE.search(text):
        return 1
    return 0


def _cut(text: str, cap: int) -> str:
    """Trim a single short label (e.g., missing-sentence preview) at word boundary."""
    if len(text) <= cap:
        return text
    if cap <= 4:
        return text[:cap]
    head = text[: cap - 2].rsplit(" ", 1)[0] or text[: cap - 2]
    return f"{head} …"


def _trim_single_oversized_line(text: str, cap: int) -> str:
    """Fallback ONLY when a single line without newlines exceeds cap.

    Preserves trailing mark segments (e.g. `| ✗`) at a clean separator boundary.
    """
    if len(text) <= cap:
        return text
    if cap <= 12:
        return text[:cap]
    mark_match = None
    for m in _MARK_RE.finditer(text):
        mark_match = m
    if mark_match is not None and mark_match.start() >= cap // 2:
        # Keep trailing cell/phrase containing the last mark
        sep_idx = text.rfind(" | ", 0, mark_match.start())
        if sep_idx == -1:
            sep_idx = text.rfind(" ", 0, mark_match.start())
        tail_start = sep_idx + 1 if sep_idx != -1 else max(0, mark_match.start() - 8)
        tail = text[tail_start:]
        if len(tail) + 5 <= cap:
            head_budget = cap - len(tail) - 3
            head = text[:head_budget].rsplit(" ", 1)[0] or text[:head_budget]
            return f"{head} … {tail}"
    return _cut(text, cap)


def _fit_page_lines(texts: Sequence[str], cap: int, joint: str, *, is_saved: bool = True) -> tuple[str, int]:
    """Fit whole lines into `cap` without mid-line cuts, preserving high-priority lines."""
    if not texts:
        return "", 0
    full = joint.join(texts)
    if len(full) <= cap:
        return full, 0

    if len(texts) == 1:
        trimmed = _trim_single_oversized_line(texts[0], max(20, cap))
        if _MARK_RE.search(texts[0]) and trimmed.endswith(("✓", "✗", "☐")):
            return trimmed, 1
        note = " (dòng dài bị rút gọn, đọc bằng docs())" if is_saved else " (dòng dài bị rút gọn)"
        body_cap = max(20, cap - len(note))
        return f"{_trim_single_oversized_line(texts[0], body_cap)}{note}", 1

    # Reserve space for omitted-lines notice; use compact form only at very tight caps (<=140)
    note_tpl = " (còn {n} dòng chưa hiện, đọc bằng docs())" if is_saved else " (còn {n} dòng chưa hiện)"
    short_tpl = " (còn {n} dòng)"
    tpl = short_tpl if cap <= 140 else note_tpl
    max_note_len = len(tpl.format(n=len(texts)))
    budget = max(20, cap - max_note_len)

    # Select whole lines by priority (marks -> codes/numbers -> verdicts/negations -> prose),
    # keeping original document order among kept lines. Never drop identical independent records
    # unless needed to stay within `budget`.
    order = sorted(range(len(texts)), key=lambda idx: (-_line_priority(texts[idx]), idx))
    kept_indices: list[int] = []
    used = 0
    for idx in order:
        line_len = len(texts[idx])
        added = line_len + (len(joint) if kept_indices else 0)
        if used + added <= budget:
            kept_indices.append(idx)
            used += added

    kept_indices.sort()
    omitted = len(texts) - len(kept_indices)
    if not kept_indices:
        # Even the highest-priority single line exceeded `budget`: trim that single line cleanly
        best_idx = order[0]
        trimmed = _trim_single_oversized_line(texts[best_idx], budget)
        note = tpl.format(n=len(texts))
        return f"{trimmed}{note}", len(texts)

    note = tpl.format(n=omitted) if omitted > 0 else ""
    return f"{joint.join(texts[i] for i in kept_indices)}{note}", omitted


def write_pages_checked(
    lines: Iterable[Line],
    cap: int,
    many: bool,
    *,
    folded: bool = True,
    is_saved: bool = True,
) -> tuple[str, int]:
    """Render lines grouped by page without mid-line cuts, returning `(text, omitted_lines)`."""
    pages: dict[int, list[str]] = {}
    for line in lines:
        pages.setdefault(line.page, []).append(line.text)
    if not pages:
        return "", 0
    joints = {number: " / " if folded or len(texts) <= 8 else "\n  " for number, texts in pages.items()}
    rendered_pages: list[str] = []
    total_omitted = 0
    for number, texts in pages.items():
        prefix = f"tr.{number} " * many
        page_text, omitted = _fit_page_lines(texts, max(20, cap - len(prefix)), joints[number], is_saved=is_saved)
        total_omitted += omitted
        rendered_pages.append(f"{prefix}{page_text}")
    return (" / " if folded else "\n  ").join(rendered_pages), total_omitted


def write_pages(lines: Iterable[Line], cap: int, many: bool, *, folded: bool = True) -> str:
    text, _omitted = write_pages_checked(lines, cap, many, folded=folded)
    return text


def short_rows_checked(
    files: dict[str, list[Line]],
    cap: int,
    noun: str = "file",
    *,
    is_saved: bool = True,
) -> list[tuple[str, str, int]]:
    """Render a series of similar files, returning `(file_name, row_text, omitted_lines)`."""
    names, lines = [*files], [*files.values()]
    shortener = SeriesShortener(series_labels(names), lines)
    own = [shortener.own_lines(number) for number in range(len(lines))]
    many = any(file[-1].page > 1 for file in lines if file)
    sample = shortener.sample
    result: list[tuple[str, str, int]] = []
    if sum(map(len, own)) < 0.8 * sum(map(len, lines)):
        result.append(
            (
                "",
                f"({len(names)} {noun} cùng mẫu dưới đây: {names[sample]} chép đủ, {noun} khác chỉ ghi phần riêng, đã bỏ câu giống hệt "
                f"{names[sample]} và câu chỉ nhắc lại mã, tên, tiêu đề đã có trong cùng {noun}.)",
                0,
            )
        )
        own[sample] = lines[sample]
    else:
        own = lines
    for number, name in enumerate(names):
        missing = [_cut(text, 60) for text in shortener.missing(number)] if own is not lines else []
        note = f" (riêng {noun} này không có câu: {'; '.join(missing[:3])}{'...' * (len(missing) > 3)})" * bool(missing)
        row_cap = SAMPLE_SHARE * cap if number == sample else cap
        page_text, omitted = write_pages_checked(own[number], row_cap, many, is_saved=is_saved)
        result.append((name, f"{name}: {page_text}{note}", omitted))
    return result


def short_rows(files: dict[str, list[Line]], cap: int, noun: str = "file") -> Iterable[str]:
    for _name, row_text, _omitted in short_rows_checked(files, cap, noun):
        yield row_text

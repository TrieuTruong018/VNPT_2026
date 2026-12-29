from __future__ import annotations

import os
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from typing import NamedTuple

_MARK_RE = re.compile(r"[✓✗☐]")
_VALUE_RE = re.compile(r"[^\s|:·(),;]*\d[^\s|:·(),;]*")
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

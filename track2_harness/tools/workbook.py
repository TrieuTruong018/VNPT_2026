import collections
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
CELL_ERROR = re.compile(r"#(REF!|VALUE!|DIV/0!|NUM!|NULL!|NAME\?|N/A)|Err:\d{3}")
CELL_REF = re.compile(r"(?<![\w.$'])(\$?[A-Z]{1,3})(\$?)(\d+)(?![\w(!'])")
TEXT_KINDS = ("s", "str", "inlineStr")
DATE_FORMATS = {*range(14, 23), *range(27, 37), *range(45, 48), *range(50, 59)}


class Cell(collections.namedtuple("Cell", "sheet column row kind text formula is_date")):
    __slots__ = ()

    @property
    def ref(self):
        return f"{self.sheet}!{self.column}{self.row}"

    @property
    def is_text(self):
        return self.formula is None and self.kind in TEXT_KINDS

    @property
    def is_number(self):
        return self.formula is None and self.kind in (None, "n")

    @property
    def content(self):
        if self.formula is not None:
            return "=" + re.sub(r"\s", "", self.formula)
        if self.kind in TEXT_KINDS:
            return "'" + self.text
        try:
            return format(float(self.text) + 0.0, ".12g")
        except ValueError:
            return self.text

    def pattern(self):
        return CELL_REF.sub(lambda m: m[1] + (m[2] + m[3] if m[2] else f"[{int(m[3]) - self.row}]"), self.formula or "")

    def is_like(self, other):
        if self.formula is not None and other.formula is not None:
            return self.pattern() == other.pattern()
        return self.is_text and other.is_text or self.is_number and other.is_number


def date_styles(z):
    if "xl/styles.xml" not in z.namelist():
        return []
    root = ET.fromstring(z.read("xl/styles.xml"))
    codes = {int(f.get("numFmtId")): f.get("formatCode") or "" for f in root.iter(MAIN + "numFmt")}
    styles = []
    for xf in root.iterfind(f"{MAIN}cellXfs/{MAIN}xf"):
        number = int(xf.get("numFmtId") or 0)
        code = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", codes.get(number, "")).lower()
        styles.append(bool(re.search("[dmyh]", code)) if number in codes else number in DATE_FORMATS)
    return styles


def column_name(number):
    name = ""
    while number:
        number, rest = divmod(number - 1, 26)
        name = chr(65 + rest) + name
    return name


class Workbook:
    def __init__(self, path):
        self.sheets, self.cells, self.hidden, self.merged = [], [], [], {}
        with zipfile.ZipFile(path) as z:
            self.read(z)
        self.values = {cell.ref: cell.content for cell in self.cells}
        self.columns, self.rows = collections.defaultdict(dict), collections.defaultdict(dict)
        for cell in self.cells:
            self.columns[cell.sheet, cell.column][cell.row] = cell
            self.rows[cell.sheet].setdefault(cell.row, []).append(cell)
        self.titles, self.title_rows = {}, {}
        for sheet, rows in self.rows.items():
            widest = max(map(len, rows.values()))
            for number in sorted(rows):
                line = rows[number]
                if 2 * len(line) >= max(4, widest) and line[0].is_text and all(c.formula is None for c in line):
                    self.titles.update({(sheet, cell.column): cell.text.strip() for cell in line})
                    self.title_rows[sheet] = number
                    break

    def read(self, z):
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            for item in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(MAIN + "si"):
                shared.append("".join(t.text or "" for t in item.iter(MAIN + "t")))
        dates = date_styles(z)
        rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
        for sheet in ET.fromstring(z.read("xl/workbook.xml")).iter(MAIN + "sheet"):
            name = sheet.get("name")
            self.sheets.append(name)
            if sheet.get("state") in ("hidden", "veryHidden"):
                self.hidden.append(name)
            part = posixpath.normpath(posixpath.join("/xl", rels[sheet.get(REL_ID)])).lstrip("/")
            if not part.startswith("xl/worksheets/"):
                continue
            row, root = 0, ET.fromstring(z.read(part))
            self.merged[name] = [area.get("ref") for area in root.iter(MAIN + "mergeCell")]
            for line in root.iter(MAIN + "row"):
                row = int(line.get("r") or row + 1)
                for position, c in enumerate(line.iter(MAIN + "c"), 1):
                    kind, text, formula = c.get("t"), c.findtext(MAIN + "v") or "", c.find(MAIN + "f")
                    if kind == "s" and text:
                        text = shared[int(text)]
                    elif kind == "inlineStr":
                        text = "".join(t.text or "" for t in c.iter(MAIN + "t"))
                    code = None if formula is None else formula.text or ""
                    if code and code.rstrip("()") in ("TRUE", "FALSE"):
                        kind, text, code = "b", str(int(code[0] == "T")), None
                    elif code and CELL_ERROR.fullmatch(code):
                        kind, text, code = "e", code, None
                    if text or code is not None:
                        column, number = re.fullmatch(r"([A-Z]*)(\d*)", c.get("r") or "").groups()
                        style = int(c.get("s") or 0)
                        self.cells.append(Cell(name, column or column_name(position), int(number or row), kind, text, code,
                                               style < len(dates) and dates[style]))

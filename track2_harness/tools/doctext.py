import gzip
import html
import math
import os
import re
import subprocess
import unicodedata
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree

from track2_harness.tools.workbook import Workbook
from track2_harness.tools.workbook_outline import show_value

COPY_FILE = "/tmp/ban_chep_anh.txt"
MAX_FILES = 400
MAX_TEXT_BYTES = 8 << 20
MAX_UNZIPPED_BYTES = 60 << 20
MAX_COPY_CHARS = 3_990
READ_PDF_SEC = 20
PICTURES = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff")
NOT_TEXT = (".zip", ".7z", ".rar", ".tgz", ".exe", ".bin", ".doc", ".xls", ".ppt", ".pptx", ".mp3", ".mp4", ".db", ".sqlite")
NOT_COPIED = "(trang này là ảnh chưa chép thành chữ: mở bằng inspect_image)"


def read_docx(path):
    with zipfile.ZipFile(path) as z:
        parts = [item for item in z.infolist() if re.fullmatch(r"word/(?:header\d*|document|footnotes|comments|footer\d*)\.xml", item.filename)]
        if sum(item.file_size for item in parts) > MAX_UNZIPPED_BYTES:
            raise ValueError("too large")
        parts.sort(key=lambda item: ("header" not in item.filename, "document" not in item.filename, item.filename))
        texts, pictures = [z.read(item).decode("utf-8") for item in parts], sum(name.startswith("word/media/") for name in z.namelist())
    lines = []
    for xml in texts:
        xml = re.sub(r"<w:del\b.*?</w:del>|<w:instrText\b.*?</w:instrText>", "", xml, flags=re.DOTALL)
        xml = re.sub(
            r"<w:r\b(?:(?!</w:r>).)*?<w:d?strike(?: w:val=\"(?:1|true|on)\")?/>.*?</w:r>",
            lambda run: "~~" + "".join(re.findall(r"<w:t\b[^>]*>([^<]*)</w:t>", run[0])) + "~~", xml, flags=re.DOTALL,
        )
        xml = re.sub(r"\s*</w:p>\s*</w:tc>", " | ", xml)
        xml = re.sub(r"<w:(?:tab|br|cr)\b[^>]*/>", " ", xml)
        xml = re.sub(r"</w:p>|</w:tr>", "\n", xml)
        text = html.unescape(re.sub(r"<[^>]*>", "", xml)).replace("~~~~", "")
        lines += [" ".join(line.split()).removesuffix(" |") for line in text.splitlines()]
    note = [f"(có {pictures} ảnh nằm trong file Word này)"] if pictures else []
    return "\n".join([line for line in lines if line] + note)


def read_xlsx(path):
    book = Workbook(path)
    lines = []
    for sheet in book.sheets:
        lines.append(f'=== Sheet "{sheet}"{" (ẩn)" if sheet in book.hidden else ""} ===')
        for number, cells in sorted(book.rows[sheet].items()):
            lines.append(" | ".join(show_value(cell, 2_000) for cell in cells))
    return "\n".join(lines)


def flat_xml(text):
    lines = []

    def _name(node):
        return node.tag.rpartition("}")[2]

    def _walk(node, place):
        values = [f"{name}={value}" for name, value in node.attrib.items()]
        values += [f"{_name(child)}={' '.join((child.text or '').split())}" for child in node if not len(child) and not child.attrib]
        if values:
            lines.append(f"{place}: {', '.join(values)}")
        for child in node:
            if len(child) or child.attrib:
                _walk(child, _name(child))

    if "<!ENTITY" in text:
        return text
    try:
        root = ElementTree.fromstring(text.strip())
        _walk(root, _name(root))
    except (ElementTree.ParseError, ValueError, AttributeError):
        return text
    return "\n".join(lines) or text


def sample_xml(text):
    if "<!ENTITY" in text:
        return "", ""
    try:
        nodes = list(ElementTree.fromstring(text.strip()).iter())
    except (ElementTree.ParseError, ValueError):
        return "", ""
    for node in nodes:
        name, leaves = node.tag.rpartition("}")[2], [child.tag.rpartition("}")[2] for child in node if not len(child)]
        if leaves:
            values = "".join(f' {key.rpartition("}")[2]}="…"' for key in node.attrib)
            return f"<{name}{values}>{''.join(f'<{leaf}>…</{leaf}>' for leaf in leaves[:3])}</{name}>", f"{'' if node is nodes[0] else f'.//{{*}}{name}/'}{{*}}{leaves[0]}"
    return "", ""


def _copied_pages():
    pages = {}
    if os.path.exists(COPY_FILE):
        with open(COPY_FILE, encoding="utf-8") as file:
            parts = re.split(r"(?m)^=== (/.+?)(?:#page=(\d+))? ===$", file.read())
        for path, number, text in zip(parts[1::3], parts[2::3], parts[3::3]):
            pages[path, int(number or 1)] = text.strip()
    return pages


def gap(match):
    before, after = match.string[match.start() - 1], match.string[match.end()]
    return " " if before.islower() and after.islower() else " | "


def read_pdf(path, copies):
    command = ["pdftotext", "-layout", "-enc", "UTF-8", path, "-"]
    raw = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=READ_PDF_SEC, check=True).stdout
    texts = unicodedata.normalize("NFC", raw.decode("utf-8", "replace")).split("\f")[:-1]
    pages = []
    for number, text in enumerate(texts, 1):
        lines = [re.sub(r"\s{2,}", gap, line.strip()) for line in text.splitlines()]
        copy, is_scan = copies.get((path, number), ""), len("".join(text.split())) < 5
        if is_scan or copy and len(copy) < MAX_COPY_CHARS:
            pages.append(copy or NOT_COPIED)
        else:
            pages.append("\n".join(line for line in lines if line))
    return "\n".join(pages)


def _decode(data):
    for encoding in ("utf-8-sig", "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "cp1258"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1")


def _read(path, copies):
    path, kind = os.path.abspath(path), os.path.splitext(path)[1].lower()
    if kind in PICTURES:
        return copies.get((path, 1), NOT_COPIED)
    if kind == ".pdf":
        return read_pdf(path, copies)
    if kind == ".docx":
        return read_docx(path)
    if kind in (".xlsx", ".xlsm"):
        return read_xlsx(path)
    if kind in NOT_TEXT or path.endswith(".tar.gz"):
        return ""
    with (gzip.open if kind == ".gz" else open)(path, "rb") as file:
        data = file.read(MAX_TEXT_BYTES)
    if b"\0" in data and data[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        return ""
    text = _decode(data)
    return flat_xml(text) if kind == ".xml" else text


def doc(path):
    return _read(path, _copied_pages())


def docs(folder="/app"):
    copies, found = _copied_pages(), {}
    for base, folders, names in os.walk(folder):
        folders[:] = sorted(name for name in folders if not name.startswith(".") and os.path.join(base, name) != "/app/output")
        for name in sorted(names):
            path = os.path.join(base, name)
            if name.startswith((".", "~$")) or len(found) >= MAX_FILES:
                continue
            try:
                found[path] = _read(path, copies)
            except Exception as error:
                found[path] = f"(không đọc được: {type(error).__name__})"
    return found


# --- Standalone Vietnamese parser facade (mirrors track2_harness.tools.vnparse) ---
# Embedded here so container scripts can always `import doctext as vnparse` via
# bootstrap.py:READERS even before `vnparse` is registered directly in bootstrap.py.

_VN_TONES = "\u0300\u0301\u0309\u0303\u0323"
_NO_WORD_TAIL = r"(?![A-Za-z\u00C0-\u024F\u1E00-\u1EFF\u0300-\u036F])"
_NEW_OA_OE_RE = re.compile(rf"([oO])([aAeE])([{_VN_TONES}]){_NO_WORD_TAIL}")
_OLD_QUY_RE = re.compile(rf"([qQ][uU])([{_VN_TONES}])([yY]){_NO_WORD_TAIL}")
_NEW_UY_RE = re.compile(rf"(?<![qQ])([uU])([yY])([{_VN_TONES}]){_NO_WORD_TAIL}")

_ISO_DATE_RE = re.compile(
    r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[T\s]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$"
)
_DMY_DATE_RE = re.compile(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$")
_VN_PROSE_DATE_RE = re.compile(r"^(?:ngay\s+)?(\d{1,2})\s+thang\s+(\d{1,2})\s+nam\s+(\d{4})$")
_YM_ISO_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})$")
_MY_SLASH_RE = re.compile(r"^(?:t\s*)?(\d{1,2})[-/.](\d{4})$")
_VN_PROSE_MONTH_RE = re.compile(r"^thang\s+(\d{1,2})(?:\s*(?:/|-|nam)\s*)(\d{4})$")

_CURRENCY_PREFIX_RE = re.compile(r"^(?:vn[dđ]|vnd|[đ₫])\s*", re.IGNORECASE)
_CURRENCY_SUFFIX_RE = re.compile(r"\s*(?:vn[dđ]|vnd|đồng|dong|[đ₫])$", re.IGNORECASE)
_THOUSANDS_SPACE_RE = re.compile(r"^\d{1,3}(?:[\s\u00a0\u202f]\d{3})+$")
_THOUSANDS_DOT_RE = re.compile(r"^\d{1,3}(?:\.\d{3})+$")
_THOUSANDS_COMMA_RE = re.compile(r"^\d{1,3}(?:,\d{3})+$")
_VN_MONEY_UNIT_TOKEN_RE = re.compile(r"([0-9][0-9.,]*)\s*(ty|ti|trieu|tr|nghin|ngan)(?![a-z0-9])", re.IGNORECASE)
_VN_MONEY_UNIT_MULT = {
    "ty": (3, Decimal("1000000000")),
    "ti": (3, Decimal("1000000000")),
    "trieu": (2, Decimal("1000000")),
    "tr": (2, Decimal("1000000")),
    "nghin": (1, Decimal("1000")),
    "ngan": (1, Decimal("1000")),
}

_ACCENTED_DUNG_NEG_RE = re.compile(r"(?<!\w)đừng(?!\w)", re.IGNORECASE)
_ACCENTED_VA_CONJ_RE = re.compile(r"(?<!\w)và(?!\w)", re.IGNORECASE)
_CLAUSE_SPLIT_RE = re.compile(
    r"[;,.\n!?()]+|\s+[-–—]\s+|\b(?:__sep_va__|nhung\s+ma|nhung|tuy\s+nhien|tru\s+khi|ngoai\s+tru|chi\s+la|con\s+lai)\b"
)
_NEG_PREFIX_RE = re.compile(
    r"\b(?:__neg_dung__"
    r"|khong(?:\s+(?:phai|co|bi|duoc|con|tinh|ap\s+dung|thuoc|can|he))?"
    r"|chua(?:\s+(?:co|bi|duoc|tung))?"
    r"|bo\s+qua)\b"
)
_NEG_TRAILING_RE = re.compile(r"^\s*[:=]\s*(?:khong|chua|no|false|0)\b")
_MAX_NEG_GAP_WORDS = 5


def norm_vn(text):
    if text is None:
        return ""
    s = unicodedata.normalize("NFD", str(text))
    s = _NEW_OA_OE_RE.sub(r"\1\3\2", s)
    s = _OLD_QUY_RE.sub(r"\1\3\2", s)
    s = _NEW_UY_RE.sub(r"\1\3\2", s)
    s = unicodedata.normalize("NFC", s)
    return " ".join(s.split())


def fold_vn(text):
    s = norm_vn(text).lower().replace("đ", "d")
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return " ".join(s.split())


def _parse_excel_serial_date(value, excel_epoch):
    if excel_epoch not in (1900, 1904):
        raise ValueError(f"excel_epoch must be 1900 or 1904, got {excel_epoch!r}")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"Non-finite Excel serial date: {value!r}")
    serial = int(math.floor(value))
    if excel_epoch == 1900:
        if serial == 60 or serial < 1 or serial > 2958465:
            raise ValueError(f"Invalid Excel 1900 serial date: {value!r}")
        if serial < 60:
            return date(1899, 12, 31) + timedelta(days=serial)
        return date(1899, 12, 30) + timedelta(days=serial)
    if serial < 0 or serial > 2957003:
        raise ValueError(f"Invalid Excel 1904 serial date: {value!r}")
    return date(1904, 1, 1) + timedelta(days=serial)


def parse_date(value, *, dayfirst=True, excel_epoch=1900):
    if isinstance(value, bool) or value is None:
        raise ValueError(f"Invalid or empty date value: {value!r}")
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)):
        return _parse_excel_serial_date(value, excel_epoch)
    if not isinstance(value, str):
        raise ValueError(f"Unsupported date type ({type(value).__name__}): {value!r}")
    raw = norm_vn(value)
    if not raw:
        raise ValueError(f"Empty date value: {value!r}")
    m = _ISO_DATE_RE.match(raw)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError as exc:
            raise ValueError(f"Invalid calendar date {value!r}: {exc}") from exc
    m = _DMY_DATE_RE.match(raw)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        d, mo = (a, b) if dayfirst else (b, a)
        try:
            return date(y, mo, d)
        except ValueError as exc:
            raise ValueError(f"Invalid calendar date {value!r}: {exc}") from exc
    m = _VN_PROSE_DATE_RE.match(fold_vn(raw))
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError as exc:
            raise ValueError(f"Invalid calendar date {value!r}: {exc}") from exc
    raise ValueError(f"Cannot parse date from {value!r}")


def _parse_numeric_decimal(s, raw_value, *, allow_unit_decimal=False):
    if _THOUSANDS_SPACE_RE.match(s):
        return Decimal(re.sub(r"[\s\u00a0\u202f]+", "", s))
    if re.search(r"[\s\u00a0\u202f]", s):
        raise ValueError(f"Unexpected whitespace in money value: {raw_value!r}")
    if s.isdigit():
        return Decimal(s)
    if not re.fullmatch(r"[0-9.,]+", s):
        raise ValueError(f"Invalid characters in money value: {raw_value!r}")
    dots, commas = s.count("."), s.count(",")
    if dots and commas:
        if s.rfind(",") > s.rfind("."):
            int_raw, frac_part = s.rsplit(",", 1)
            if not _THOUSANDS_DOT_RE.match(int_raw):
                raise ValueError(f"Invalid thousands grouping in money value: {raw_value!r}")
            int_part = int_raw.replace(".", "")
        else:
            int_raw, frac_part = s.rsplit(".", 1)
            if not _THOUSANDS_COMMA_RE.match(int_raw):
                raise ValueError(f"Invalid thousands grouping in money value: {raw_value!r}")
            int_part = int_raw.replace(",", "")
        max_dec = 6 if allow_unit_decimal else 2
        if not (1 <= len(frac_part) <= max_dec):
            raise ValueError(f"Invalid decimal precision in money value: {raw_value!r}")
        return Decimal(f"{int_part}.{frac_part}")
    if dots > 1:
        if not _THOUSANDS_DOT_RE.match(s):
            raise ValueError(f"Invalid dot grouping in money value: {raw_value!r}")
        return Decimal(s.replace(".", ""))
    if commas > 1:
        if not _THOUSANDS_COMMA_RE.match(s):
            raise ValueError(f"Invalid comma grouping in money value: {raw_value!r}")
        return Decimal(s.replace(",", ""))
    if dots == 1 or commas == 1:
        sep = "." if dots == 1 else ","
        left, right = s.split(sep)
        if not left or not right:
            raise ValueError(f"Malformed separator in money value: {raw_value!r}")
        if len(right) == 3 and 1 <= len(left) <= 3 and not allow_unit_decimal:
            return Decimal(left + right)
        max_dec = 6 if allow_unit_decimal else 2
        if 1 <= len(right) <= max_dec:
            return Decimal(f"{left}.{right}")
        raise ValueError(f"Ambiguous or invalid separator in money value: {raw_value!r}")
    raise ValueError(f"Cannot parse money value: {raw_value!r}")


def _parse_vn_unit_money(folded_s, raw_value):
    matches = list(_VN_MONEY_UNIT_TOKEN_RE.finditer(folded_s))
    if not matches:
        return None
    pos, total, last_rank = 0, Decimal(0), 99
    for m in matches:
        gap = folded_s[pos : m.start()].strip()
        if gap:
            raise ValueError(f"Invalid token {gap!r} in unit money value: {raw_value!r}")
        num_str, unit = m.group(1), m.group(2).lower()
        rank, mult = _VN_MONEY_UNIT_MULT[unit]
        if rank >= last_rank:
            raise ValueError(f"Duplicate or out-of-order unit in money value: {raw_value!r}")
        last_rank = rank
        total += _parse_numeric_decimal(num_str, raw_value, allow_unit_decimal=True) * mult
        pos = m.end()
    tail = folded_s[pos:].strip()
    if tail:
        if tail.isdigit() and last_rank == 1 and int(tail) < 1000:
            total += Decimal(tail)
        else:
            raise ValueError(f"Unexpected trailing text {tail!r} in money value: {raw_value!r}")
    return total


def parse_money(value, *, allow_float=False):
    if isinstance(value, bool) or value is None:
        raise ValueError(f"Invalid or empty money value: {value!r}")
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"Non-finite money value: {value!r}")
        if value == value.to_integral_value():
            return int(value)
        if allow_float:
            return float(value)
        raise ValueError(f"Fractional money value {value!r} requires allow_float=True")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Non-finite money value: {value!r}")
        if value.is_integer():
            return int(value)
        if allow_float:
            return value
        raise ValueError(f"Fractional money value {value!r} requires allow_float=True")
    if not isinstance(value, str):
        raise ValueError(f"Unsupported money type ({type(value).__name__}): {value!r}")
    s = norm_vn(value)
    if not s:
        raise ValueError(f"Empty money value: {value!r}")
    s = _CURRENCY_SUFFIX_RE.sub("", _CURRENCY_PREFIX_RE.sub("", s)).strip()
    sign = 1
    if s.startswith("(") or s.endswith(")"):
        if not (s.startswith("(") and s.endswith(")")):
            raise ValueError(f"Unbalanced parentheses in money value: {value!r}")
        s = _CURRENCY_SUFFIX_RE.sub("", _CURRENCY_PREFIX_RE.sub("", s[1:-1].strip())).strip()
        if not s or s[0] in "+-−–—":
            raise ValueError(f"Invalid signed parenthesized money value: {value!r}")
        sign = -1
    elif s[0] in "+-−–—":
        if s[0] != "+":
            sign = -1
        s = _CURRENCY_PREFIX_RE.sub("", s[1:].strip()).strip()
    if not s:
        raise ValueError(f"Empty numeric part in money value: {value!r}")
    try:
        unit_total = _parse_vn_unit_money(fold_vn(s), value)
        dec = unit_total if unit_total is not None else _parse_numeric_decimal(s, value)
    except InvalidOperation as exc:
        raise ValueError(f"Cannot parse money value {value!r}: {exc}") from exc
    dec = dec * sign
    if dec == dec.to_integral_value():
        return int(dec)
    if allow_float:
        return float(dec)
    raise ValueError(f"Fractional money value {value!r} requires allow_float=True")


def _shift_month(year, month, delta):
    total = year * 12 + (month - 1) + delta
    return divmod(total, 12)[0], divmod(total, 12)[1] + 1


def period_of(value, *, cutoff_day=None, start_day=1, dayfirst=True, excel_epoch=1900):
    if cutoff_day is not None and start_day != 1:
        raise ValueError("Specify at most one of cutoff_day or start_day")
    if cutoff_day is not None and not (1 <= cutoff_day <= 31):
        raise ValueError(f"cutoff_day must be 1..31, got {cutoff_day!r}")
    if not (1 <= start_day <= 31):
        raise ValueError(f"start_day must be 1..31, got {start_day!r}")
    if isinstance(value, bool) or value is None:
        raise ValueError(f"Invalid or empty period value: {value!r}")
    if isinstance(value, str):
        raw = norm_vn(value)
        if not raw:
            raise ValueError(f"Empty period value: {value!r}")
        folded = fold_vn(raw)
        ym = None
        m = _YM_ISO_RE.match(folded)
        if m:
            ym = (int(m.group(1)), int(m.group(2)))
        else:
            m = _MY_SLASH_RE.match(folded) or _VN_PROSE_MONTH_RE.match(folded)
            if m:
                ym = (int(m.group(2)), int(m.group(1)))
        if ym is not None:
            y, mo = ym
            if not (1 <= mo <= 12):
                raise ValueError(f"Invalid month in period value: {value!r}")
            if cutoff_day is not None or start_day != 1:
                raise ValueError(f"Month-only value {value!r} cannot apply cutoff_day/start_day without a day")
            return f"{y:04d}-{mo:02d}"
    d = parse_date(value, dayfirst=dayfirst, excel_epoch=excel_epoch)
    y, mo = d.year, d.month
    if cutoff_day is not None and d.day > cutoff_day:
        y, mo = _shift_month(y, mo, +1)
    elif start_day > 1 and d.day < start_day:
        y, mo = _shift_month(y, mo, -1)
    return f"{y:04d}-{mo:02d}"


def period_key(value, *, cutoff_day=None, start_day=1, dayfirst=True, excel_epoch=1900):
    y_s, m_s = period_of(value, cutoff_day=cutoff_day, start_day=start_day, dayfirst=dayfirst, excel_epoch=excel_epoch).split("-")
    return int(y_s), int(m_s)


def _prepare_for_clauses(text):
    s = norm_vn(text)
    s = _ACCENTED_DUNG_NEG_RE.sub("__neg_dung__", s)
    s = _ACCENTED_VA_CONJ_RE.sub("__sep_va__", s)
    return fold_vn(s)


def _split_clauses(prepared_text):
    return [c.strip() for c in _CLAUSE_SPLIT_RE.split(prepared_text) if c.strip()]


def _term_pattern(folded_term):
    escaped = re.escape(folded_term).replace(r"\ ", r"\s+")
    return re.compile(rf"(?<!\w){escaped}(?!\w)")


def _has_local_negation(before, after):
    if _NEG_TRAILING_RE.match(after):
        return True
    last_neg = None
    for nm in _NEG_PREFIX_RE.finditer(before):
        last_neg = nm
    if last_neg is None:
        return False
    return len(re.findall(r"\w+", before[last_neg.end() :])) <= _MAX_NEG_GAP_WORDS


def _clause_term_states(text, term):
    ft = fold_vn(term)
    if not ft:
        raise ValueError(f"Empty search term: {term!r}")
    pat = _term_pattern(ft)
    states = []
    for clause in _split_clauses(_prepare_for_clauses(text)):
        for m in pat.finditer(clause):
            states.append(_has_local_negation(clause[: m.start()], clause[m.end() :]))
    return states


def is_negated(text, term):
    states = _clause_term_states(text, term)
    return bool(states) and all(states)


def has_term(text, term, *, allow_negated=False):
    states = _clause_term_states(text, term)
    if not states:
        return False
    return True if allow_negated else any(not neg for neg in states)


def match_clause(text, keywords, *, allow_negated=False):
    folded_kws = [fold_vn(k) for k in keywords]
    if not folded_kws or any(not k for k in folded_kws):
        raise ValueError(f"Keywords must be non-empty: {keywords!r}")
    pats = [_term_pattern(k) for k in folded_kws]
    for clause in _split_clauses(_prepare_for_clauses(text)):
        matches = [p.search(clause) for p in pats]
        if all(matches):
            if allow_negated:
                return True
            last_end = max(m.end() for m in matches if m is not None)
            if _NEG_TRAILING_RE.match(clause[last_end:]):
                continue
            if any(_has_local_negation(clause[: m.start()], clause[m.end() :]) for m in matches if m is not None):
                continue
            return True
    return False


def normalize_code(raw, prefix="", *, width=None):
    if width is not None and (isinstance(width, bool) or not isinstance(width, int) or width <= 0):
        raise ValueError(f"width must be a positive int or None, got {width!r}")
    if isinstance(raw, bool) or raw is None:
        raise ValueError(f"Invalid or empty code: {raw!r}")
    s = norm_vn(str(raw)).replace("–", "-").replace("—", "-").upper()
    if not s:
        raise ValueError(f"Empty code: {raw!r}")
    clean_prefix = norm_vn(prefix).strip().upper()
    if not clean_prefix:
        return s.zfill(width) if (width and s.isdigit()) else s
    stem = clean_prefix.rstrip("-_ ")
    if not stem:
        raise ValueError(f"Invalid prefix: {prefix!r}")
    if s.isdigit():
        return f"{clean_prefix}{s.zfill(width) if width else s}"
    m = re.fullmatch(rf"{re.escape(stem)}[-_\s]*([A-Z0-9-]+)", s)
    if m:
        body = m.group(1)
        if width and body.isdigit():
            body = body.zfill(width)
        return f"{clean_prefix}{body}"
    raise ValueError(f"Code {raw!r} does not match expected prefix {prefix!r}")


def _escape_cell(value):
    return str(value).replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("|", r"\|")


def format_audit_table(records, *, excluded=()):
    lines = ["ID | Nhãn | Lý do"]
    for rid, label, reason in records:
        lines.append(f"{_escape_cell(rid)} | {_escape_cell(label)} | {_escape_cell(reason)}")
    excl = list(excluded)
    if excl:
        lines.append("--- Bị loại / không đọc được ---")
        for rid, reason in excl:
            lines.append(f"{_escape_cell(rid)} | LOẠI | {_escape_cell(reason)}")
    return "\n".join(lines)

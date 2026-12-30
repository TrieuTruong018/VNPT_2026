"""Shared Vietnamese business-data parsers (dates, money, periods, notes, codes).

Standalone pure-stdlib module designed to be imported both from
``track2_harness.tools.vnparse`` and directly as ``vnparse`` inside containers.
Invalid or ambiguous inputs raise ``ValueError`` with the offending value
instead of silently returning ``None``.
"""

from __future__ import annotations

import math
import re
import unicodedata
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Literal, Sequence

__all__ = [
    "norm_vn",
    "fold_vn",
    "parse_date",
    "parse_money",
    "period_of",
    "period_key",
    "is_negated",
    "has_term",
    "match_clause",
    "normalize_code",
    "format_audit_table",
]

# Canonical Vietnamese tone placement on open syllables (standard Telex / office spelling):
# - oa/oe: tone on o (hoà -> hòa, khoá -> khóa, hoè -> hòe)
# - quy:   tone on y (qúy -> quý, qùy -> quỳ) because 'qu' is a consonant digraph
# - uy (non-qu): tone on u (huỷ -> hủy, thuỷ -> thủy, tuỳ -> tùy, HUỶ -> HỦY)
_VN_TONES = "\u0300\u0301\u0309\u0303\u0323"
_NO_WORD_TAIL = r"(?![A-Za-z\u00C0-\u024F\u1E00-\u1EFF\u0300-\u036F])"
_NEW_OA_OE_RE = re.compile(rf"([oO])([aAeE])([{_VN_TONES}]){_NO_WORD_TAIL}")
_OLD_QUY_RE = re.compile(rf"([qQ][uU])([{_VN_TONES}])([yY]){_NO_WORD_TAIL}")
_NEW_UY_RE = re.compile(rf"(?<![qQ])([uU])([yY])([{_VN_TONES}]){_NO_WORD_TAIL}")

_ISO_DATE_RE = re.compile(
    r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[T\s]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$"
)
_DMY_DATE_RE = re.compile(
    r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$"
)
_VN_PROSE_DATE_RE = re.compile(
    r"^(?:ngay\s+)?(\d{1,2})\s+thang\s+(\d{1,2})\s+nam\s+(\d{4})$"
)

_YM_ISO_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})$")
_MY_SLASH_RE = re.compile(r"^(?:t\s*)?(\d{1,2})[-/.](\d{4})$")
_VN_PROSE_MONTH_RE = re.compile(r"^thang\s+(\d{1,2})(?:\s*(?:/|-|nam)\s*)(\d{4})$")

_CURRENCY_PREFIX_RE = re.compile(r"^(?:vn[dđ]|vnd|[đ₫])\s*", re.IGNORECASE)
_CURRENCY_SUFFIX_RE = re.compile(r"\s*(?:vn[dđ]|vnd|đồng|dong|[đ₫])$", re.IGNORECASE)
_THOUSANDS_SPACE_RE = re.compile(r"^\d{1,3}(?:[\s\u00a0\u202f]\d{3})+$")
_THOUSANDS_DOT_RE = re.compile(r"^\d{1,3}(?:\.\d{3})+$")
_THOUSANDS_COMMA_RE = re.compile(r"^\d{1,3}(?:,\d{3})+$")

_VN_MONEY_UNIT_TOKEN_RE = re.compile(
    r"([0-9][0-9.,]*)\s*(ty|ti|trieu|tr|nghin|ngan)(?![a-z0-9])",
    re.IGNORECASE,
)
_VN_MONEY_UNIT_MULT: dict[str, tuple[int, Decimal]] = {
    "ty": (3, Decimal("1000000000")),
    "ti": (3, Decimal("1000000000")),
    "trieu": (2, Decimal("1000000")),
    "tr": (2, Decimal("1000000")),
    "nghin": (1, Decimal("1000")),
    "ngan": (1, Decimal("1000")),
}

# Accent-preserving pre-markers BEFORE fold_vn() so homographs never collide:
# - "đừng" (imperative negation) != "đúng" (correct)
# - "và" (coordinating conjunction) != "va" ("va chạm")
_ACCENTED_DUNG_NEG_RE = re.compile(r"(?<!\w)đừng(?!\w)", re.IGNORECASE)
_ACCENTED_VA_CONJ_RE = re.compile(r"(?<!\w)và(?!\w)", re.IGNORECASE)

# Clause splitters: NEVER split on "con" ("còn") or "song" ("sống"/"sóng")!
_CLAUSE_SPLIT_RE = re.compile(
    r"[;,.\n!?()]+|\s+[-–—]\s+|\b(?:__sep_va__|nhung\s+ma|nhung|tuy\s+nhien|tru\s+khi|ngoai\s+tru|chi\s+la|con\s+lai)\b"
)
# Direct negation cues only (never unaccented "dung", "mien", or "tru")
_NEG_PREFIX_RE = re.compile(
    r"\b(?:__neg_dung__"
    r"|khong(?:\s+(?:phai|co|bi|duoc|con|tinh|ap\s+dung|thuoc|can|he))?"
    r"|chua(?:\s+(?:co|bi|duoc|tung))?"
    r"|bo\s+qua)\b"
)
_NEG_TRAILING_RE = re.compile(r"^\s*[:=]\s*(?:khong|chua|no|false|0)\b")
_MAX_NEG_GAP_WORDS = 5


def norm_vn(text: Any) -> str:
    """Normalize Vietnamese text to NFC, canonical tone placement (huỷ -> hủy), single spaces."""
    if text is None:
        return ""
    s = unicodedata.normalize("NFD", str(text))
    s = _NEW_OA_OE_RE.sub(r"\1\3\2", s)
    s = _OLD_QUY_RE.sub(r"\1\3\2", s)
    s = _NEW_UY_RE.sub(r"\1\3\2", s)
    s = unicodedata.normalize("NFC", s)
    return " ".join(s.split())


def fold_vn(text: Any) -> str:
    """Lowercase, accent-stripped Vietnamese text for reliable comparison (đ -> d)."""
    s = norm_vn(text).lower().replace("đ", "d")
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return " ".join(s.split())


def _parse_excel_serial_date(value: int | float, excel_epoch: Literal[1900, 1904]) -> date:
    if excel_epoch not in (1900, 1904):
        raise ValueError(f"excel_epoch must be 1900 or 1904, got {excel_epoch!r}")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"Non-finite Excel serial date: {value!r}")
    serial = int(math.floor(value))
    if excel_epoch == 1900:
        # Excel 1900 system: 1 = 1900-01-01, 59 = 1900-02-28, 60 = Lotus bug (invalid), 61 = 1900-03-01
        if serial == 60 or serial < 1 or serial > 2958465:
            raise ValueError(f"Invalid Excel 1900 serial date: {value!r}")
        if serial < 60:
            return date(1899, 12, 31) + timedelta(days=serial)
        return date(1899, 12, 30) + timedelta(days=serial)
    # Excel 1904 system: 0 = 1904-01-01, no leap-year bug
    if serial < 0 or serial > 2957003:
        raise ValueError(f"Invalid Excel 1904 serial date: {value!r}")
    return date(1904, 1, 1) + timedelta(days=serial)


def parse_date(
    value: Any,
    *,
    dayfirst: bool = True,
    excel_epoch: Literal[1900, 1904] = 1900,
) -> date:
    """Parse date from date/datetime, Excel serial (int/float), or string.

    2-digit years (e.g. ``31/12/26``) are rejected as ambiguous.
    Always raises ``ValueError`` with the offending raw value on failure.
    """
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
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return date(y, mo, d)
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

    folded = fold_vn(raw)
    m = _VN_PROSE_DATE_RE.match(folded)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return date(y, mo, d)
        except ValueError as exc:
            raise ValueError(f"Invalid calendar date {value!r}: {exc}") from exc

    raise ValueError(f"Cannot parse date from {value!r}")


def _parse_numeric_decimal(s: str, raw_value: Any, *, allow_unit_decimal: bool = False) -> Decimal:
    """Parse a sign-free numeric token into exact Decimal."""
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
            # In Vietnamese VND, single sep + 3 digits (500.000 / 500,000) is thousands
            return Decimal(left + right)
        max_dec = 6 if allow_unit_decimal else 2
        if 1 <= len(right) <= max_dec:
            return Decimal(f"{left}.{right}")
        raise ValueError(f"Ambiguous or invalid separator in money value: {raw_value!r}")
    raise ValueError(f"Cannot parse money value: {raw_value!r}")


def _parse_vn_unit_money(folded_s: str, raw_value: Any) -> Decimal | None:
    """Parse Vietnamese word-unit money (e.g. '1,5 triệu', '150 nghìn', '1 tỷ 200 triệu') using Decimal."""
    matches = list(_VN_MONEY_UNIT_TOKEN_RE.finditer(folded_s))
    if not matches:
        return None
    # Ensure entire string is consumed by valid (number, unit) pairs with optional spaces
    pos = 0
    total = Decimal(0)
    last_rank = 99
    for m in matches:
        gap = folded_s[pos : m.start()].strip()
        if gap:
            raise ValueError(f"Invalid token {gap!r} in unit money value: {raw_value!r}")
        num_str, unit = m.group(1), m.group(2).lower()
        rank, mult = _VN_MONEY_UNIT_MULT[unit]
        if rank >= last_rank:
            raise ValueError(f"Duplicate or out-of-order unit in money value: {raw_value!r}")
        last_rank = rank
        num = _parse_numeric_decimal(num_str, raw_value, allow_unit_decimal=True)
        total += num * mult
        pos = m.end()
    tail = folded_s[pos:].strip()
    if tail:
        # Allow a trailing bare integer remainder smaller than last unit? Only if purely digits & < 1000
        if tail.isdigit() and last_rank == 1 and int(tail) < 1000:
            total += Decimal(tail)
        else:
            raise ValueError(f"Unexpected trailing text {tail!r} in money value: {raw_value!r}")
    return total


def parse_money(value: Any, *, allow_float: bool = False) -> int | float:
    """Parse Vietnamese/accounting monetary amounts using exact Decimal arithmetic.

    Handles ``1.979.000``, ``1,979,000``, ``(500.000)``, ``-500.000 đ``,
    ``1.979.000 VNĐ``, ``1.979.000,00``, ``1,979,000.00``, Excel floats, and
    Vietnamese units (``1,5 triệu``, ``150 nghìn``, ``1 tỷ 200 triệu``).
    Raises ``ValueError`` with the offending raw value on empty/invalid inputs.
    """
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

    s = _CURRENCY_PREFIX_RE.sub("", s)
    s = _CURRENCY_SUFFIX_RE.sub("", s).strip()

    sign = 1
    if s.startswith("(") or s.endswith(")"):
        if not (s.startswith("(") and s.endswith(")")):
            raise ValueError(f"Unbalanced parentheses in money value: {value!r}")
        s = s[1:-1].strip()
        s = _CURRENCY_PREFIX_RE.sub("", s)
        s = _CURRENCY_SUFFIX_RE.sub("", s).strip()
        if not s or s[0] in "+-−–—":
            raise ValueError(f"Invalid signed parenthesized money value: {value!r}")
        sign = -1
    elif s[0] in "+-−–—":
        if s[0] != "+":
            sign = -1
        s = s[1:].strip()
        s = _CURRENCY_PREFIX_RE.sub("", s).strip()

    if not s:
        raise ValueError(f"Empty numeric part in money value: {value!r}")

    try:
        folded = fold_vn(s)
        unit_total = _parse_vn_unit_money(folded, value)
        dec = unit_total if unit_total is not None else _parse_numeric_decimal(s, value)
    except InvalidOperation as exc:
        raise ValueError(f"Cannot parse money value {value!r}: {exc}") from exc

    dec = dec * sign
    if dec == dec.to_integral_value():
        return int(dec)
    if allow_float:
        return float(dec)
    raise ValueError(f"Fractional money value {value!r} requires allow_float=True")


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    total = year * 12 + (month - 1) + delta
    return divmod(total, 12)[0], divmod(total, 12)[1] + 1


def period_of(
    value: Any,
    *,
    cutoff_day: int | None = None,
    start_day: int = 1,
    dayfirst: bool = True,
    excel_epoch: Literal[1900, 1904] = 1900,
) -> str:
    """Return canonical accounting/payroll period ``YYYY-MM`` for a date, Excel serial, or month string."""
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
        ym: tuple[int, int] | None = None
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
                raise ValueError(
                    f"Month-only value {value!r} cannot apply cutoff_day/start_day without a day"
                )
            return f"{y:04d}-{mo:02d}"

    d = parse_date(value, dayfirst=dayfirst, excel_epoch=excel_epoch)
    y, mo = d.year, d.month
    if cutoff_day is not None and d.day > cutoff_day:
        y, mo = _shift_month(y, mo, +1)
    elif start_day > 1 and d.day < start_day:
        y, mo = _shift_month(y, mo, -1)
    return f"{y:04d}-{mo:02d}"


def period_key(
    value: Any,
    *,
    cutoff_day: int | None = None,
    start_day: int = 1,
    dayfirst: bool = True,
    excel_epoch: Literal[1900, 1904] = 1900,
) -> tuple[int, int]:
    """Return ``(year, month)`` tuple from :func:`period_of`."""
    p = period_of(
        value,
        cutoff_day=cutoff_day,
        start_day=start_day,
        dayfirst=dayfirst,
        excel_epoch=excel_epoch,
    )
    y_s, m_s = p.split("-")
    return int(y_s), int(m_s)


def _prepare_for_clauses(text: Any) -> str:
    """Mark accent-sensitive Vietnamese cues ('đừng', 'và') before folding accents."""
    s = norm_vn(text)
    s = _ACCENTED_DUNG_NEG_RE.sub("__neg_dung__", s)
    s = _ACCENTED_VA_CONJ_RE.sub("__sep_va__", s)
    return fold_vn(s)


def _split_clauses(prepared_text: str) -> list[str]:
    return [c.strip() for c in _CLAUSE_SPLIT_RE.split(prepared_text) if c.strip()]


def _term_pattern(folded_term: str) -> re.Pattern[str]:
    escaped = re.escape(folded_term).replace(r"\ ", r"\s+")
    return re.compile(rf"(?<!\w){escaped}(?!\w)")


def _has_local_negation(before: str, after: str) -> bool:
    if _NEG_TRAILING_RE.match(after):
        return True
    last_neg: re.Match[str] | None = None
    for nm in _NEG_PREFIX_RE.finditer(before):
        last_neg = nm
    if last_neg is None:
        return False
    gap_words = re.findall(r"\w+", before[last_neg.end() :])
    return len(gap_words) <= _MAX_NEG_GAP_WORDS


def _clause_term_states(text: Any, term: str) -> list[bool]:
    """Return list of booleans (True = negated, False = affirmed) for each match of term."""
    ft = fold_vn(term)
    if not ft:
        raise ValueError(f"Empty search term: {term!r}")
    pat = _term_pattern(ft)
    states: list[bool] = []
    for clause in _split_clauses(_prepare_for_clauses(text)):
        for m in pat.finditer(clause):
            states.append(_has_local_negation(clause[: m.start()], clause[m.end() :]))
    return states


def is_negated(text: Any, term: str) -> bool:
    """Return True iff ``term`` appears in ``text`` and every occurrence is negated."""
    states = _clause_term_states(text, term)
    return bool(states) and all(states)


def has_term(text: Any, term: str, *, allow_negated: bool = False) -> bool:
    """Return True if ``term`` matches ``text`` (accent-insensitive, huỷ==hủy, negation-aware)."""
    states = _clause_term_states(text, term)
    if not states:
        return False
    return True if allow_negated else any(not neg for neg in states)


def match_clause(text: Any, keywords: Sequence[str], *, allow_negated: bool = False) -> bool:
    """Return True if all ``keywords`` appear in the same clause regardless of word order."""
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


def normalize_code(raw: Any, prefix: str = "", *, width: int | None = None) -> str:
    """Normalize an entity code and repair missing prefix on bare-digit codes.

    Validates that ``width`` is a positive int or None, trims ``prefix`` whitespace,
    and raises ``ValueError`` on empty values or conflicting alphabetic prefixes.
    """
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
        body = s.zfill(width) if width else s
        return f"{clean_prefix}{body}"

    m = re.fullmatch(rf"{re.escape(stem)}[-_\s]*([A-Z0-9-]+)", s)
    if m:
        body = m.group(1)
        if width and body.isdigit():
            body = body.zfill(width)
        return f"{clean_prefix}{body}"

    raise ValueError(f"Code {raw!r} does not match expected prefix {prefix!r}")


def _escape_cell(value: Any) -> str:
    text = str(value).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return text.replace("|", r"\|")


def format_audit_table(
    records: Iterable[tuple[Any, str, str]],
    *,
    excluded: Iterable[tuple[Any, str]] = (),
) -> str:
    """Format a compact ``ID | Nhãn | Lý do`` audit summary escaping ``|`` and newlines."""
    lines = ["ID | Nhãn | Lý do"]
    for rid, label, reason in records:
        lines.append(f"{_escape_cell(rid)} | {_escape_cell(label)} | {_escape_cell(reason)}")
    excl = list(excluded)
    if excl:
        lines.append("--- Bị loại / không đọc được ---")
        for rid, reason in excl:
            lines.append(f"{_escape_cell(rid)} | LOẠI | {_escape_cell(reason)}")
    return "\n".join(lines)

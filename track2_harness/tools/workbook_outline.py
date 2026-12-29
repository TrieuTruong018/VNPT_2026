import datetime
import json
import re

from track2_harness.tools.workbook import TEXT_KINDS, Workbook, column_name

LIKE_A_VALUE = re.compile(r"[\d\s.,:/+-]*\d[\d\s.,:/+-]*(?:đ|₫|vnđ|vnd|%)?", re.IGNORECASE)
MAX_VALUE_CHARS, MAX_NOTE_CHARS, MAX_ROW_CHARS, MAX_BLOCKS, MAX_MERGED, MIN_RUN = 60, 200, 320, 4, 6, 5
OUTLINE_LEVELS = ((0, 0), (1, 1), (2, 4), (3, 8))
RARE_SHARE, MAX_RARE_ROWS = 0.2, 12


def column_number(name):
    number = 0
    for letter in name:
        number = number * 26 + ord(letter) - 64
    return number


def show_number(cell):
    try:
        number = float(cell.text)
        if not cell.is_date:
            return format(number, ".15g")
        moment = datetime.datetime(1899, 12, 30) + datetime.timedelta(seconds=round(number * 86_400))
    except (ValueError, OverflowError):
        return cell.text
    return moment.strftime("%H:%M" if number < 1 else "%Y-%m-%d %H:%M" if moment.hour or moment.minute else "%Y-%m-%d")


def show_value(cell, limit):
    if cell.formula:
        text, value = f"={cell.formula}", f" → {cell.text}" * bool(cell.text)
        text = (text if len(text + value) <= limit else text[:max(0, limit - len(value) - 1)] + "…") + value
    elif cell.kind in TEXT_KINDS:
        text = cell.text
        if text != text.strip() or not text.isprintable() or len(text) < 40 and LIKE_A_VALUE.fullmatch(text):
            text = json.dumps(text, ensure_ascii=False).replace("\u00a0", "\\u00a0")
    elif cell.kind == "b":
        text = "TRUE" if cell.text == "1" else "FALSE"
    else:
        text = show_number(cell)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def counts_on(cell, after):
    adjacent = column_number(after.column) == column_number(cell.column) + 1
    whole = cell.is_number and after.is_number and not cell.is_date and cell.text.isdigit() and after.text.isdigit()
    return adjacent and whole and int(after.text) == int(cell.text) + 1


def show_column(cell):
    number = column_number(cell.column)
    return f"{cell.column}({number})=" if number > 26 else f"{cell.column}="


def show_row(number, cells, titled, limit):
    cells, parts, past, n = sorted(cells, key=lambda cell: column_number(cell.column)), [], 0, 0
    while n < len(cells):
        last = n
        while last + 1 < len(cells) and counts_on(cells[last], cells[last + 1]):
            last += 1
        position = column_number(cells[n].column)
        parts.append((show_column(cells[n]) if titled or position != past + 1 else "") + show_value(cells[n], limit))
        if last - n + 1 >= MIN_RUN:
            parts += ["…", show_column(cells[last]) + show_value(cells[last], limit)]
            n = last
        past = column_number(cells[n].column)
        n += 1
    line = f"{number}: {' | '.join(parts)}"
    if len(line) > MAX_ROW_CHARS + limit:
        line = f"{line[:MAX_ROW_CHARS + limit].rpartition(' | ')[0]} | … tới cột {cells[-1].column}"
    return line


def rare_rows(book, sheet):
    title, most = book.title_rows.get(sheet), RARE_SHARE * len(book.rows[sheet])
    filled = [set(cells) - {title} for (owner, _), cells in book.columns.items() if owner == sheet]
    return sorted(set().union(*(rows for rows in filled if len(rows) <= most)))[:MAX_RARE_ROWS]


def show_sheet(book, sheet, per_block, small):
    rows, notes = book.rows.get(sheet, {}), ["đang ẩn"] if sheet in book.hidden else []
    if not rows:
        return [f"Sheet {json.dumps(sheet, ensure_ascii=False)} ({', '.join(['trống', *notes])})"]
    blocks = []
    for number in sorted(rows):
        if not blocks or number != blocks[-1][-1] + 1:
            blocks.append([])
        blocks[-1].append(number)
    chosen, limit, starts = set(rows), MAX_NOTE_CHARS, {block[0] for block in blocks}
    if len(rows) > small:
        chosen = {n for block in [*blocks[:MAX_BLOCKS], blocks[-1][-1:]] for n in [*block[:per_block], block[-1]]} if per_block else set()
        chosen.update(rare_rows(book, sheet) if per_block > 2 else ())
        limit = MAX_VALUE_CHARS
    lines = [show_row(number, rows[number], number in starts, limit) for number in sorted(chosen)]
    positions = [column_number(column) for owner, column in book.columns if owner == sheet]
    area = f"{column_name(min(positions))}{min(rows)}:{column_name(max(positions))}{max(rows)}"
    merged = book.merged.get(sheet) or []
    if merged:
        notes.append(f"gộp ô {', '.join(merged[:MAX_MERGED])}" + (f" và {len(merged) - MAX_MERGED} chỗ khác" if len(merged) > MAX_MERGED else ""))
    if len(chosen) == len(rows) and "…" not in "".join(lines):
        notes.append("đã hiện đủ")
    return [f"Sheet {json.dumps(sheet, ensure_ascii=False)} ({', '.join([area, *notes])})", *lines]


def outline(path, room, levels=OUTLINE_LEVELS):
    book = Workbook(path)
    shown = ["\n".join(show_sheet(book, sheet, *levels[0])) for sheet in book.sheets]
    for level in levels[1:]:
        for n, sheet in enumerate(book.sheets):
            longer = "\n".join(show_sheet(book, sheet, *level))
            if len("\n".join(shown)) - len(shown[n]) + len(longer) <= room:
                shown[n] = longer
    return "\n".join(shown)[:room]

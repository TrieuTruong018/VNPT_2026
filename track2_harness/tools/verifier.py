from __future__ import annotations

import base64
import inspect
import json
import re
import time
import unicodedata
import zlib

from track2_harness.pinned_facts import CODE_PATTERNS, number_ranges
from track2_harness.protocols import EnvAdapter, ToolResult, ToolSpec, truncate_head_tail
from track2_harness.tools import workbook
from track2_harness.tools.bootstrap import APP_DIR, OUTPUT_DIR, SCAN_PY, STATE_DIR, packed
from track2_harness.tools.shell import WEBDOC_DIR, exec_with_timeout
from track2_harness.tools.webdoc import SENT_FILE, SESSION_FILE

VERIFY_TIMEOUT_SEC = 100
MAX_HOLDS = 2
TIME_BUDGET_SEC = 545
MAX_REPORT_CHARS = 10_000
MAX_F_HARD_CHARS = 8_000
MAX_KEY_CHARS = 200
MAX_TASK_CHARS = 20_000
MAX_EDIT_CHARS = 1_500
MAX_AREAS = 200

FINISH_TASK_SPEC = ToolSpec(
    name="finish_task",
    description=(
        "Gọi công cụ này khi bạn tin rằng đã hoàn tất toàn bộ yêu cầu và đã lưu kết quả đúng định dạng. "
        "Hệ thống sẽ tự động kiểm tra sơ bộ các tệp trong /app/output/ trước khi đóng nhiệm vụ."
    ),
    parameters={
        "type": "object",
        "properties": {
            "summary": {
                "type": "string",
                "description": (
                    "Tóm tắt ngắn những gì đã hoàn thành và kiểm chứng, "
                    "kèm đường dẫn đầy đủ của từng tệp đã tạo trong /app/output/."
                ),
            }
        },
        "required": ["summary"],
    },
)

VERIFY_PY = (
    SCAN_PY
    + inspect.getsource(number_ranges)
    + inspect.getsource(workbook)
    + r"""
import base64, collections, csv, difflib, filecmp, hashlib, io, itertools, json, pathlib, posixpath, re, shutil, signal
import subprocess, sys, tempfile
import time
import unicodedata, zlib
import xml.etree.ElementTree as ET
import zipfile

sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
csv.field_size_limit(2**31 - 1)
config = json.loads(zlib.decompress(base64.b85decode(sys.argv[1])))
errors, warnings, notes, about, texts = [], [], [], {}, {}
facts = {name: {} for name in ("schema", "row_counts", "excel_diff", "read_only_diff", "preview")}

MAX_ITEMS = 30
MAX_BYTES = 100 << 20
MAX_SOURCE_BYTES = 5 << 20
MAX_COMPARED_BYTES = 200_000
MAX_COMPARED_LINES = 3_000
MAX_CHANGED_LINES = 8
MAX_SHORT_LIST_CHARS = 100
CHECK_CHANGES = "CHANGED_LINES: check every changed line above against the task and undo what it does not ask for"
CODE_HINT = ". Write the code that the documents define (a column or line such as \"Mã ...\"), not a file name, a row number or a sentence"
MAX_PREVIEW_CHARS = 3000
MAX_CODES_CHARS = 400
MIN_SECONDS_FOR_REVIEW = 90
MIN_SECONDS_FOR_ERROR_HOLD = 45
TEXT_TYPES = {".txt", ".md", ".html", ".xml", ".log", ".sql", ".ini", ".cfg", ".conf", ".yaml", ".yml", ".toml"}
MAGIC = {
    ".pdf": b"%PDF", ".png": b"\x89PNG", ".jpg": b"\xff\xd8", ".jpeg": b"\xff\xd8", ".gz": b"\x1f\x8b",
    ".zip": b"PK", ".docx": b"PK", ".pptx": b"PK", ".xlsx": b"PK", ".xlsm": b"PK",
}
BOM = "\ufeff"
NUMBER = re.compile(r"[\s\d.,:/%+-]+")
TAIL = "\u0080-\u009f\u00a1-\u00bf\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192\u02c6\u02dc\u2013-\u203a\u20ac\u2122"
MOJIBAKE = re.compile("\u00e1[\u00ba\u00bb][" + TAIL + "]|[\u00c3\u00c4\u00c6][" + TAIL + "]")
COMBINING = re.compile("[\u0300-\u036f]")


def some(items, limit=8):
    items = [str(i) for i in items]
    return ", ".join(items[:limit]) + (f", ... +{len(items) - limit} more" if len(items) > limit else "")


def original_of(path):
    copy = os.path.join(config["state"], "originals", os.path.relpath(path, config["app"]))
    return copy if os.path.isfile(copy) else path


def seconds_left():
    try:
        started = os.path.getmtime(os.path.join(config["state"], "snapshot.json"))
    except OSError:
        return config["budget"] - config["elapsed"]
    return config["budget"] - (time.time() - started)


def ends(lines, head=3, tail=1):
    hidden = len(lines) - head - tail
    return lines if hidden < 2 else lines[:head] + [f"... {hidden} more ..."] + lines[-tail:]


def brief(value):
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key}: {brief(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        shown = [brief(item) for item in value[: MAX_SHORT_LIST_CHARS + 1]]
        if len(value) > 2 and sum(map(len, shown)) > MAX_SHORT_LIST_CHARS:
            shown[2:] = [f"... {len(value)} items"]
        return "[" + ", ".join(shown) + "]"
    return json.dumps(value, ensure_ascii=False)


def plain(text):
    text = COMBINING.sub("", unicodedata.normalize("NFD", text.lower())).replace("\u0111", "d")
    return re.sub(r"[\W_]+", "", text)


def list_codes():
    pattern, not_code = config["codes"]
    groups = collections.defaultdict(set)
    for text in texts.values():
        for code in re.findall(pattern, re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), text)):
            if 4 <= len(code) <= 32 and re.search("[0-9]", code) and not re.fullmatch(not_code, code):
                head, number, tail = re.fullmatch("(.*?)([0-9]*)([^0-9]*)", code).groups()
                groups[head, tail].add(number)
    return [f"{head}{{{number_ranges(numbers)}}}{tail}" if len(numbers) > 1 else head + min(numbers) + tail
            for (head, tail), numbers in sorted(groups.items())]


def check_text(path, text):
    texts[path] = text
    if "\ufffd" in text:
        errors.append(f"BROKEN_TEXT: {path} has {text.count(chr(0xFFFD))} replacement characters (U+FFFD), "
                      "the source was decoded with the wrong encoding")
    broken = MOJIBAKE.findall(text)
    if len(broken) >= 3:
        errors.append(f"BROKEN_TEXT: {path} looks like UTF-8 decoded as cp1252/latin-1 (e.g. {some(broken[:3])})")
    if BOM in text[1:]:
        errors.append(f"BOM_INSIDE: {path} has a byte order mark in the middle of the text, "
                      "read every source with encoding='utf-8-sig' before joining")
    if COMBINING.search(text) and unicodedata.normalize("NFC", text) != text:
        warnings.append(f"DECOMPOSED_TEXT: {path} stores accents as separate characters, "
                        "use unicodedata.normalize('NFC', text) unless the task wants this form")


def digest(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).digest()


def kind_of(path):
    return os.path.splitext(path)[1].lower()


def is_copy(path, size):
    if not same_sizes:
        for name, entry in (before or {}).items():
            if entry[0] == "file":
                same_sizes[entry[1]].append(name)
    if size not in digests:
        digests[size] = collections.defaultdict(list)
        for name in sorted(same_sizes[size]):
            if os.path.isfile(original_of(name)):
                digests[size][digest(original_of(name)), kind_of(name)].append(name)
    names = digests[size].get((digest(path), kind_of(path))) if digests[size] else None
    if names:
        about[path] = [f"exact copy of {some(names, 3)}" + " (same content)" * (len(names) > 1)]
    return bool(names)


def find_original(path):
    if str(path) in before:
        return str(path)
    names = [name for name, entry in before.items() if entry[0] == "file" and os.path.basename(name) == path.name]
    names = [name for name in names if os.path.basename(os.path.dirname(name)) == path.parent.name] or names
    return names[0] if len(names) == 1 else ""


def read_lines(path):
    with open(path, "rb") as f:
        data = f.read(MAX_COMPARED_BYTES + 1)
    if len(data) > MAX_COMPARED_BYTES or data.count(b"\n") > MAX_COMPARED_LINES or b"\0" in data:
        raise ValueError
    return data.decode("utf-8-sig").splitlines()


def cut_around(was, now, width=80):
    start = max(0, len(os.path.commonprefix([was, now])) - 30) if max(len(was), len(now)) > width else 0
    return ["..." * (start > 0) + line[start:start + width] + "..." * (len(line) > start + width) for line in (was, now)]


def compare_lines(path):
    name = find_original(path) if before else ""
    if not name or original_of(name) == str(path):
        return
    try:
        old, new = read_lines(original_of(name)), read_lines(path)
    except (OSError, ValueError):
        return
    rows, same = [], 0
    for action, start, end, first, last in difflib.SequenceMatcher(None, old, new).get_opcodes():
        if action == "equal":
            same += end - start
            continue
        for number, (was, now) in enumerate(itertools.zip_longest(old[start:end], new[first:last]), first + 1):
            if now is None:
                rows.append(f"  removed: {cut_around(was.strip(), '')[0]}")
            elif was is None:
                rows.append(f"  line {number} added: {cut_around(now.strip(), '')[0]}")
            else:
                rows.append(f"  line {number}: " + " -> ".join(cut_around(was.strip(), now.strip())))
    is_table = kind_of(path) in (".csv", ".json", ".jsonl", ".ndjson")
    if same * 2 < max(len(old), 2) and (is_table or len(rows) > MAX_CHANGED_LINES):
        return
    title = f"{len(rows)} line{'s' * (len(rows) > 1)} changed from {name}:" if rows else f"same lines as {name}"
    if rows and CHECK_CHANGES not in notes:
        notes.append(CHECK_CHANGES)
    more = [f"  ... {len(rows) - MAX_CHANGED_LINES} more"] * (len(rows) > MAX_CHANGED_LINES)
    about[path] = [*(about.get(path, []) if is_table else []), title, *rows[:MAX_CHANGED_LINES], *more]


def is_asked(path):
    name = unicodedata.normalize("NFC", str(path))
    same_series = re.sub(r"\d+", "0", name) in {re.sub(r"\d+", "0", place) for place in config["asked"] if re.search(r"\d", place)}
    return name.startswith(tuple(config["asked"])) or path.name in config["names"] or same_series


def find_unrequested():
    if not config["wants_output"] and not config["asked"]:
        return {}
    copied, extra = {}, []
    for path in files:
        size = path.stat().st_size
        if not size or path.name.startswith((".~lock.", "~$")) or is_asked(path):
            continue
        if is_copy(path, size):
            if not config["open_copies"]:
                copied[path] = about[path][0].removeprefix("exact copy of ")
        elif not config["open_output"] and path.name not in config["mentioned"]:
            extra.append(path)
    if copied:
        warnings.append(f"UNREQUESTED_SOURCE_COPY: {len(copied)} files are exact copies of source files that the task does "
                        f"not ask to submit, delete them unless a document or e-mail of the task wants them: "
                        f"{some([f'{path} (= {name})' for path, name in copied.items()], 5)}")
    if extra:
        warnings.append(f"UNREQUESTED_FILE: {some(extra, 5)} not named in the task, which only asks for "
                        f"{some(config['asked'], 5)}. Delete drafts, downloads and scripts from {out}, keep only files "
                        "that a document or e-mail of the task wants")
    return copied


def is_blank(value):
    if isinstance(value, (dict, list)):
        return all(map(is_blank, value.values() if isinstance(value, dict) else value))
    return value is None or isinstance(value, str) and not value.strip() or value == 0 and value is not False


def find_input():
    for folder in sorted(p for p in out.iterdir() if p.is_dir()):
        count = sum(p.is_file() for p in folder.rglob("*"))
        if count:
            return f"{folder} has {count} files"
    count = sum(entry[0] == "file" for entry in (before or {}).values())
    if count:
        return f"{config['app']} has {count} input files"
    access = [name for name in (".session", ".gui_token") if os.path.exists(os.path.join(config["app"], name))]
    return "the task has an application to read from" if access else ""


def check_bom(path, text):
    wanted, found = config["bom"], text.startswith(BOM)
    if wanted and not found and path.suffix.lower() == ".csv":
        errors.append(f"NO_BOM: {path} must start with a UTF-8 BOM as the task says, write it with encoding='utf-8-sig'")
    elif wanted is False and found:
        errors.append(f"HAS_BOM: {path} starts with a BOM but the task says UTF-8 without BOM")


def walk(value, key=""):
    if isinstance(value, dict):
        for name, item in value.items():
            yield from walk(item, name)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item, key)
    elif value is not None and not isinstance(value, bool):
        yield key, str(value)


def grouped(pairs):
    groups = collections.defaultdict(list)
    for key, value in pairs:
        groups[key].append(value)
    return groups


def reject_constant(name):
    raise ValueError(f"{name} is not valid JSON")


def looks_right(value, rule):
    known = "like" not in rule or re.fullmatch(rule["like"], value) or value in config["quoted"]
    return bool(known) and value in rule.get("choices", [value])


def input_labels():
    found = {}
    for path, entry in (before or {}).items():
        name = os.path.basename(path)
        stem = os.path.splitext(name)[0]
        if entry[0] == "file":
            for label in (name, stem, *re.findall(r"\d+$", stem)):
                found.setdefault(label, name)
    return found


def describe_misuse(value, rule):
    sample, file = rule.get("sample", ""), labels.get(value, "")
    is_name = file and value != value.upper()
    misused = {
        "<mã": is_name or file and value.isdigit() or " " in value.strip(),
        "<số": is_name,
        "<tê": file and value != file,
    }
    if value in config["quoted"] or not misused.get(sample[:3].lower()):
        return ""
    label = f" (only a label of the file {file})" if file else ""
    return f"{value[:80]!r}{label}, the task shows {sample}"


def spread(value, shape):
    if isinstance(value, list):
        return {"items": shape}
    parts = list(value.values()) if isinstance(value, dict) and not shape["keys"].keys() & value.keys() else []
    if parts and all(isinstance(part, dict) and shape["keys"].keys() & part.keys() for part in parts):
        return {"keys": {}, "other": {"value": shape}}
    return {} if any(isinstance(part, (dict, list)) for part in parts) else shape


KIND_OF = {type(None): "z", bool: "b", int: "n", float: "n", str: "s"}


def shape_of(values, depth=0):
    records, lists = ([value for value in values if isinstance(value, kind)] for kind in (dict, list))
    shapes = sorted({KINDS[KIND_OF[type(value)]] for value in values if type(value) in KIND_OF})
    names = dict.fromkeys(name for record in records for name in record)
    if depth > 4 and (records or lists):
        shapes.append("more levels")
    elif len(names) > MAX_ITEMS:
        items = [item for record in records for item in record.values()]
        shapes.append({f"{len(names)} keys like {next(iter(names))}": shape_of(items, depth + 1)})
    elif records:
        found = {name: [record[name] for record in records if name in record] for name in names}
        shapes.append({name + "?" * (len(items) < len(records)): shape_of(items, depth + 1) for name, items in found.items()})
    if lists and depth <= 4:
        items = [item for value in lists for item in value]
        shapes.append([shape_of(items, depth + 1)] if items else [])
    simple = all(isinstance(shape, str) for shape in shapes)
    return " or ".join(shapes) if simple else shapes[0] if len(shapes) == 1 else shapes


def count_rows(value):
    if not isinstance(value, dict):
        return len(value) if isinstance(value, list) else 1
    if len(value) > 1 and all(isinstance(item, dict) for item in value.values()):
        return len(value)
    return {key: len(item) for key, item in value.items() if isinstance(item, (dict, list))} or 1


def compare_shape(value, shape, place, broken, odd):
    kind = KIND_OF.get(type(value), "?")
    for group, wanted, name in (("keys", dict, "an object"), ("items", list, "a list")):
        if group in shape and not isinstance(value, wanted) and not (value is None and shape.get("null")):
            broken.append(f"{place} must be {name}")
    if "keys" in shape and isinstance(value, dict):
        other = shape.get("other", {})
        missing = [key for key in [*shape["keys"], *other.get("named", [])] if key not in value]
        unknown = [key for key in value if key not in shape["keys"]]
        if missing:
            broken.append(f"{place} has no {some(missing)}" + f" (found {some(unknown)})" * bool(unknown and not other))
        for key, item in value.items():
            if key in shape["keys"]:
                compare_shape(item, shape["keys"][key], f"{place}.{key}", broken, odd)
            elif other:
                if not looks_right(key, other):
                    odd.append(f"key {key!r} of {place} is not like {other['form']!r}")
                elif describe_misuse(key, other):
                    odd.append(f"a key of {place} is {describe_misuse(key, other)}")
                compare_shape(item, other["value"], f"{place}.{key}", broken, odd)
    elif "items" in shape and isinstance(value, list):
        for position, item in enumerate(value):
            compare_shape(item, shape["items"], f"{place}[{position}]", broken, odd)
    elif "types" in shape and kind not in shape["types"]:
        if not (kind == "z" and "null" in config["allowed"] or kind == "s" and value in config["quoted"]):
            wanted = " or ".join(KINDS[kind] for kind in shape["types"])
            odd.append(f"{place} is {brief(value)[:80]}, the task shows {wanted}")
    elif kind == "s" and not looks_right(value, shape):
        wanted = f"one of {some(shape['choices'])}" if "choices" in shape else f"the form {shape['form']!r}"
        odd.append(f"{place} is {value[:80]!r}, the task shows {wanted}")
    elif kind == "s" and describe_misuse(value, shape):
        odd.append(f"{place} is {describe_misuse(value, shape)}")


def check_json(path):
    text = path.read_text(encoding="utf-8")
    check_text(path, text)
    if path.suffix.lower() != ".json":
        value = []
        for number, line in enumerate(text.splitlines(), 1):
            if line.strip():
                try:
                    value.append(json.loads(line, parse_constant=reject_constant))
                except ValueError as exc:
                    raise ValueError(f"line {number}: {exc}")
        about[path] = ends(text.splitlines())
    else:
        value = json.loads(text, parse_constant=reject_constant)
        about[path] = [brief(value)]
        if value in ({}, []):
            warnings.append(f"EMPTY_JSON: {path} contains no data")
        elif isinstance(value, dict):
            found = path.parent == out and is_blank(value) and value not in config["blank_answers"] and find_input()
            if found:
                warnings.append(f"SUSPICIOUSLY_EMPTY_JSON: every value in {path} is empty or 0 ({some(value)}) but {found}. "
                                "Read the sources again and fill in what you found, keep it only if nothing really matches")
            if set(value) != {str(number) for number in range(1, len(value) + 1)}:
                check_values(path, "the keys", None, list(value))
    facts["schema"][str(path)], facts["row_counts"][str(path)] = shape_of([value]), count_rows(value)
    shape, broken, odd = formats.get(str(path), {}).get("json"), [], []
    if shape:
        compare_shape(value, spread(value, shape) if shape.get("many") else shape, "answer", broken, odd)
    if broken:
        errors.append(f"JSON_SHAPE: {path} does not follow the sample in the task: {some(broken, 6)}")
    if odd:
        hint = CODE_HINT if any("the task shows <m" in problem.lower() for problem in odd) else ""
        warnings.append(f"JSON_VALUES: {path} {some(odd, 6)}{hint}")
    for key, values in grouped(walk(value)).items():
        check_values(path, f"field {key!r}", key, values)
        if not odd:
            check_amounts(path, f"field {key!r}", values)


def read_table(text, separator=""):
    first_line = text.split("\n", 1)[0]
    delimiter = separator if separator and separator in first_line else max(",;\t|", key=first_line.count)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    return first_line, delimiter, [(reader.line_num, row) for row in reader if any(cell.strip() for cell in row)]


def check_csv(path):
    text = path.read_bytes().decode("utf-8")
    check_bom(path, text)
    text = text[text.startswith(BOM):]
    check_text(path, " " + text)
    shape = formats.get(str(path), {})
    separator = shape.get("separator", "")
    first_line, delimiter, rows = read_table(text, separator)
    if not rows:
        errors.append(f"EMPTY_CSV: {path}")
        return
    header, wanted, bare = rows[0][1], shape.get("header"), shape.get("bare")
    if "template" in shape and not wanted:
        wanted = read_template(shape["template"])
    names, spaced = [cell.strip() for cell in header], [cell for cell in header if cell != cell.strip()]
    count = f"{len(rows)} rows, no header" if bare else f"{len(rows) - 1} rows below the header"
    about[path] = [count] + ends([" | ".join(row) for _, row in rows])
    if bare:
        if names == wanted:
            warnings.append(f"HEADER_NOT_WANTED: {path} starts with the header {some(names)} but the task wants only data rows")
        elif wanted and len(names) != len(wanted):
            errors.append(f"COLUMNS_DIFFER: {path} has {len(names)} columns, the task shows {len(wanted)}: {some(wanted)}")
        names = wanted or [str(number) for number in range(1, len(names) + 1)]
        rows.insert(0, (0, names))
    elif wanted and names != wanted:
        errors.append(f"HEADER_DIFFERS: {path} starts with {','.join(names)} but the task shows {','.join(wanted)}")
    elif not first_line.strip():
        errors.append(f"NO_HEADER: {path} starts with a blank line")
    elif all(NUMBER.fullmatch(name) for name in names if name):
        errors.append(f"NO_HEADER: {path} first line has only numbers: {some(names)}")
    elif "" in names:
        errors.append(f"NO_HEADER: {path} column {names.index('') + 1} has no name (pandas needs index=False)")
    elif len(set(names)) < len(names):
        warnings.append(f"DUPLICATE_HEADER: {path} {some(sorted({n for n in names if names.count(n) > 1}))}")
    facts["schema"][str(path)] = {"columns": names, "delimiter": delimiter}
    facts["row_counts"][str(path)] = len(rows) - 1
    if spaced:
        warnings.append(f"HEADER_SPACES: {path} has spaces around the column names {some(map(repr, spaced))}")
    if delimiter in first_line and delimiter != (separator or ","):
        if separator:
            errors.append(f"WRONG_DELIMITER: {path} separates columns with {delimiter!r} but the task wants {separator!r}")
        elif delimiter not in separators:
            warnings.append(f"WRONG_DELIMITER: {path} separates columns with {delimiter!r}, "
                            "programs read .csv files with ',' unless the task says otherwise")
    uneven = [f"line {line} has {len(row)}" for line, row in rows[1:] if len(row) != len(names)]
    if uneven:
        errors.append(f"UNEVEN_CSV: {path} header has {len(names)} columns but {some(uneven)} "
                      f"(quote values that contain {delimiter!r})")
    failed = [f"line {line}: {cell}" for line, row in rows for cell in row if CELL_ERROR.fullmatch(cell.strip())]
    if failed:
        errors.append(f"FORMULA_ERROR: {path} {len(failed)} cells: {some(failed)}")
    for i, name in enumerate(names):
        values = [row[i].strip() for _, row in rows[1:] if i < len(row)]
        rule = shape.get("rules", {}).get(name, {})
        check_values(path, f"column {name!r}", name, values)
        if not rule:
            check_amounts(path, f"column {name!r}", values)
        filled = [value for value in values if value]
        whole = len(filled) > 1 and all(re.fullmatch(r"-?\d+\.0+", value) for value in filled)
        if whole and not config["decimals"] and not source_values.issuperset(filled):
            warnings.append(f"DECIMAL_INTEGERS: {path} column {name!r} writes whole numbers as {some(filled, 2)}, "
                            "convert them to int (pandas turns a column with empty cells into float)")
        else:
            check_rule(path, name, filled, rule)
    different = {tuple(row) for _, row in rows[1:]}
    copies = len(rows) - 1 - len(different)
    if copies and len(names) > 1 and len({row[0] for row in different}) == len(different):
        repeated = [row for row, count in collections.Counter(tuple(row) for _, row in rows[1:]).items() if count > 1]
        if not any(row[0].strip() in source_repeats or source_rows[row] > 1 for row in repeated):
            warnings.append(f"DUPLICATE_ROWS: {path} repeats {copies} rows, e.g. {' | '.join(repeated[0])}")
    if "rows" in shape and len(wanted) == 2:
        key, value = (names.index(name) if name in names else i for i, name in enumerate(wanted))
        pairs = [(row[key].strip(), row[value].strip()) for _, row in rows[1:] if len(row) > max(key, value)]
        found = collections.Counter(name for name, _ in pairs)
        problems = [f"no row {key!r}" for key in shape["rows"] if key not in found]
        problems += [f"{count} rows {key!r}" for key, count in found.items() if count > 1 or key not in shape["rows"]]
        if problems:
            errors.append(f"ROWS_DIFFER: {path} must have one row for each of {some(shape['rows'])}: {some(problems)}")
        for name, value in pairs:
            check_rule(path, name, [value], shape["rows"].get(name, {}))


def read_template(path):
    try:
        with open(original_of(path), encoding="utf-8-sig") as f:
            return [cell.strip() for cell in read_table(f.read())[2][0][1]]
    except (OSError, ValueError, IndexError):
        return []


def check_rule(path, name, values, rule):
    odd = [value for value in values if value and not looks_right(value, rule)]
    if odd:
        wanted = f"one of {some(rule['choices'])}" if "choices" in rule else f"like {rule['form']!r}"
        warnings.append(f"VALUES_DIFFER: {path} {name!r} has {len(odd)} values that are not {wanted}: {some(odd, 4)}")
    if rule.get("zeros") and values and all(re.fullmatch("[1-9][0-9]*", value) for value in values):
        warnings.append(f"ZEROS_LOST: {path} {name!r} must keep leading zeros as the task says but no value has one: "
                        f"{some(values, 4)}")


def check_lines(path, text):
    starts = [re.sub(r"\s", "", line) for line in text.splitlines()]
    missing = [key for key in formats.get(str(path), {}).get("lines", []) if not any(s.startswith(key.strip()) for s in starts)]
    if missing:
        errors.append(f"LINES_MISSING: {path} has no line that starts with {some(missing)}")


KINDS = {"s": "text", "n": "a number", "b": "true or false", "z": "null"}
EMPTY_MARK = re.compile(r"nan|nat|none|null|undefined|<[^<>@]*>|\.{3}|\u2026|todo|tbd|\[object object\]", re.I)
DATE_TEXT = re.compile(r"\d{1,2}[/.-]\d{1,2}[/.-]\d{4}|\d{4}[/.-]\d{1,2}[/.-]\d{1,2}(?:[ T].*)?")
NOTHING = re.compile(r"'?(?:\W*|todo|tbd|n/?a|nan|null|none|x+)", re.I)
MONEY_TEXT = re.compile(
    "-?[1-9]\\d{0,2}(?:[., ]\\d{3})+(?:[.,]\\d{1,2})?\\s*(?:\u0111|\u20ab|vn\u0111|vnd|\u0111\u1ed3ng)?", re.I
)
LONG_AMOUNT = re.compile(r"(?:[., ]\d{3}){2}|[^\d]$")
PLAIN_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:[.,]\d+)?")
AMOUNT_TITLE = re.compile(
    ".*?(?<!\\w)(?:ti\u1ec1n|l\u01b0\u01a1ng|gi\u00e1|t\u1ed5ng|doanh (?:thu|s\u1ed1)|s\u1ed1 l\u01b0\u1ee3ng|ph\u1ee5 c\u1ea5p"
    "|kh\u1ea5u tr\u1eeb|th\u1ef1c l\u0129nh|tien|luong|gia|tong|doanh (?:thu|so)|phu cap|khau tru|thuc linh|amount|total|price"
    "|qty|quantity)(?!\\w)", re.I
)
CODE_TITLE = re.compile(
    "(?:m\u00e3|ma|mst|s\u0111t|sdt|stk|cccd|cmnd|id|code|phone|barcode"
    "|(?:s\u1ed1|so) (?:hi\u1ec7u|hieu|h\u00f3a|ho\u00e1|hoa|h\u0111|hd|ct|ch\u1ee9ng"
    "|chung|phi\u1ebfu|phieu|th\u1ebb|the|\u0111i\u1ec7n|dien|\u0111t|dt|t\u00e0i|tai|serial|seri))(?!\\w)", re.I
)
TOTAL_ROW = re.compile("(?:t\u1ed5ng(?! c\u00f4ng ty| c\u1ee5c)|c\u1ed9ng|total|subtotal)\\b", re.I)
FORMULA_NUMBER = re.compile(r"(?<![\w.$])(?:\d+\.?\d*|\.\d+)(?:E[+-]?\d+)?(?![\w.])")
RANGE_REF = re.compile(r"(?:('(?:[^']|'')+'|[^\W\d][\w.]*)!)?\$?([A-Z]{1,3})\$?(\d+):\$?[A-Z]{1,3}(\$?)(\d+)(?![\w(])")
VOLATILE = re.compile(r"\b(?:TODAY|NOW|RAND|RANDBETWEEN|RANDARRAY|OFFSET|INDIRECT|CELL|INFO)\(")
NEW_FUNCTIONS = set(
    "AGGREGATE CEILING.MATH CHOOSECOLS CONCAT COVARIANCE.P COVARIANCE.S DAYS DROP FILTER FLOOR.MATH FORECAST.LINEAR "
    "FORMULATEXT HSTACK IFNA IFS ISFORMULA ISOWEEKNUM LET MAXIFS MINIFS MODE.MULT MODE.SNGL NORM.DIST NORM.INV "
    "NORM.S.DIST NUMBERVALUE PERCENTILE.EXC PERCENTILE.INC QUARTILE.EXC QUARTILE.INC RANDARRAY RANK.AVG RANK.EQ "
    "SEQUENCE SORT SORTBY STDEV.P STDEV.S SWITCH TAKE TEXTAFTER TEXTBEFORE TEXTJOIN TEXTSPLIT TOCOL UNICHAR UNICODE "
    "UNIQUE VAR.P VAR.S VSTACK XLOOKUP XMATCH XOR".split()
)
RECALC_ALWAYS = '''<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="OOXMLRecalcMode" oor:op="fuse"><value>0</value></prop></item>
</oor:items>
'''


class Book(Workbook):
    def key(self, sheet, column):
        return sheet, plain(self.titles.get((sheet, column), "")) or column

    def is_total(self, sheet, row):
        return any(cell.is_text and TOTAL_ROW.match(cell.text.strip()) for cell in self.rows[sheet].get(row, []))


def reduced(formula):
    formula = re.sub(r"\b(TRUE|FALSE)\(\)", r"\1", formula.upper()).replace("~", ",")
    return FORMULA_NUMBER.sub(lambda m: format(float(m[0]), ".12g"), formula)


def same(old, new):
    if old == new or not old or not new or not old[0] == new[0] == "=":
        return old == new
    return "=" in (old, new) or reduced(old) == reduced(new)


def source_files(*suffixes):
    originals, budget = pathlib.Path(config["state"], "originals"), MAX_SOURCE_BYTES
    for path in sorted(p for p in originals.rglob("*") if p.suffix.lower() in suffixes):
        budget -= path.stat().st_size
        if budget < 0:
            break
        yield path, os.path.join(config["app"], str(path.relative_to(originals)))


def read_source_books():
    for path, name in source_files(".xlsx", ".xlsm"):
        try:
            source_books[name] = Book(path)
        except Exception:
            pass


def read_source_codes():
    columns = [(name, cell.content.lstrip("'"), book.titles.get((sheet, column), ""))
               for name, book in source_books.items() for (sheet, column), cells in book.columns.items()
               for cell in cells.values() if cell.formula is None]
    for path, name in source_files(".csv", ".json"):
        try:
            text = path.read_bytes().decode("utf-8-sig", "replace")
            if path.suffix.lower() == ".json":
                columns += [(name, value, key) for key, value in walk(json.loads(text))]
            else:
                _, separator, rows = read_table(text)
                separators.add(separator)
                rows = [row for _, row in rows]
                source_rows.update(map(tuple, rows))
                columns += [(name, cell.strip(), rows[0][i]) for row in rows[1:] for i, cell in enumerate(row[:len(rows[0])])]
        except Exception:
            pass
    source_repeats.update(value for (_, value, _), count in collections.Counter(columns).items() if count > 1)
    for name, value, title in columns:
        source_values.add(value)
        if re.fullmatch("0+[1-9][0-9]*", value):
            codes.setdefault(value.lstrip("0"), (value, name, set()))[2].add(plain(title))


def check_amounts(path, place, values):
    values = [value for value in values if value]
    if not config["digits"] or any(not MONEY_TEXT.fullmatch(value) for value in values):
        return
    if any(LONG_AMOUNT.search(value) for value in values):
        warnings.append(f"NUMBERS_AS_TEXT: {path} {place} writes amounts like {values[0]!r}, "
                        "use plain digits such as 1250000 unless the task shows separators")


def check_values(path, place, title, values):
    values = [value for value in values if value]
    marks = [value for value in values if EMPTY_MARK.fullmatch(value) and value.lower() not in config["allowed"]
             and value not in source_values]
    if marks:
        warnings.append(f"EMPTY_MARKS: {path} {place} holds {len(marks)} times the text {some(sorted(set(marks)))}, "
                        "leave the cell empty or use null unless the task asks for this text")
    lost = [value for value in values if value in codes]
    full = any(re.fullmatch("0[0-9]+", value) for value in values)
    if lost and not full and 5 * len(lost) >= 3 * len(values):
        code, source, titles = codes[lost[0]]
        long = [value for value in lost if len(value) >= 3 and value not in source_values]
        same_name = len(code) > 2 if title is None else plain(title) in titles - {""}
        if same_name or len(long) > 1 or any(len(value) >= 6 for value in long):
            warnings.append(f"ZEROS_LOST: {path} {place} has {len(lost)} codes without the leading zeros they have in "
                            f"{source}, e.g. {lost[0]} instead of {code}. Store codes as text")


def find_source(path, book):
    best, most = None, 0
    for name, source in source_books.items():
        kept, close = 0, os.path.basename(name) == path.name
        best = name if close and not best else best
        for sheet, rows in source.rows.items():
            cells = [cell.ref for line in rows.values() for cell in line]
            count = sum(same(source.values[ref], book.values.get(ref)) for ref in cells)
            share = 2 if re.fullmatch(r"(?:sheet|trang tính)\s*\d*", sheet, re.I) else 4
            kept, close = kept + count, close or share * count >= len(cells)
        if close and kept > most:
            best, most = name, kept
    if not best and len(source_books) == 1 and config["workbook"]["keep_sheets"]:
        best = next(iter(source_books))
    return best


def lost_formulas(book, source):
    before, after = collections.Counter(), collections.Counter()
    for counts, owner in ((before, source), (after, book)):
        for (sheet, column), cells in owner.columns.items():
            counts[owner.key(sheet, column)] += sum(cell.formula is not None for cell in cells.values())
    lost = {}
    for (sheet, title), count in before.items():
        if not count or sheet not in book.sheets:
            continue
        removed_rows = max(0, len(source.rows[sheet]) - len(book.rows[sheet]))
        gone = (sheet, title) not in after and not title.isupper()
        if gone and any(after[key] for key in after if key[0] == sheet):
            continue
        missing = count - after[sheet, title] - removed_rows
        if missing > 0:
            lost[sheet, title] = missing
    return lost


def compare_with_source(path, book, name):
    source = source_books[name]
    old, new = source.values, book.values
    gone = [sheet for sheet in source.sheets if sheet not in book.sheets]
    unseen = {cell.ref for cell in source.cells if cell.sheet in gone}
    changed = [f"{ref}: {value} -> {new.get(ref, '(empty)')}" for ref, value in old.items()
               if ref not in unseen and not same(value, new.get(ref))]
    added = [f"{ref}={value}" for ref, value in new.items() if ref not in old and value]
    about[path].append(f"compared with {name}: {len(new.keys() - old.keys())} cells added, {len(changed)} changed"
                       + (f", sheets missing: {some(gone)}" if gone else "") + (f": {some(changed)}" if changed else ""))
    if added:
        about[path].append(f"added: {', '.join(ends(added, 8, 4))}")
    lost = lost_formulas(book, source)
    facts["excel_diff"][str(path)] = {
        "source": name, "cells_added": len(new.keys() - old.keys()), "cells_changed": len(changed),
        "formulas_lost": sum(lost.values()), "sheets_added": [sheet for sheet in book.sheets if sheet not in source.sheets],
        "sheets_lost": gone,
        "changed": changed[:MAX_ITEMS], "added": ends(added, 6, 4),
    }
    if lost:
        cells = [cell.ref for cell in source.cells if cell.formula is not None and new.get(cell.ref, "")[:1] != "="
                 and source.key(cell.sheet, cell.column) in lost]
        warnings.append(f"FORMULAS_LOST: {path} has no formula in {sum(lost.values())} cells where {name} has one: "
                        f"{some(cells or [f'{sheet} column {title}' for sheet, title in lost], 3)}")
    numbers = [cell.ref for cell in source.cells if re.fullmatch("0[0-9]+", cell.text) and cell.is_text
               and new.get(cell.ref) == format(float(cell.text), ".12g")]
    if numbers:
        warnings.append(f"ZEROS_LOST: {path} stores {len(numbers)} codes as numbers without the leading zeros "
                        f"they have in {name}: {some(numbers, 3)}")
    if not changed and new.keys() == old.keys() and path.parent == out:
        warnings.append(f"UNCHANGED_COPY: {path} has the same content as {name}")
    return bool(numbers)


def is_in(cell, area):
    first, _, last = area.partition(":")
    (left, top), (right, bottom) = (re.fullmatch(r"([A-Z]+)(\d*)", corner).groups() for corner in (first, last or first))
    inside = (len(left), left) <= (len(cell.column), cell.column) <= (len(right), right)
    return inside and (not top or int(top) <= cell.row <= int(bottom))


def check_layout(path, book, name):
    rules, source, wanted = config["workbook"], source_books.get(name), formats.get(str(path), {}).get("header", [])
    if wanted:
        lines = [{cell.text.strip() for cell in line} for rows in book.rows.values() for line in rows.values()]
        found = max(lines, key=lambda line: len(line & set(wanted)), default=set())
        missing = [column for column in wanted if column not in found]
        if missing:
            errors.append(f"COLUMNS_MISSING: {path} has no header row with all of {some(wanted)}, missing: {some(missing)}")
    sheets = source.sheets if source else rules["sheets"]
    lost = [sheet for sheet in sheets if sheet not in book.sheets]
    extra = [sheet for sheet in book.sheets if sheet not in sheets] if sheets and rules["same_sheets"] else []
    if extra or lost and (rules["same_sheets"] or not source):
        errors.append(f"SHEETS_DIFFER: {path} has the sheets {some(book.sheets)} but the task wants {some(sheets)}")
    elif lost and not rules["moved_sheets"]:
        warnings.append(f"SHEETS_LOST: {path} does not have these sheets of {name}: {some(lost)}")
    if not source or not (rules["locked_cells"] or rules["locked_sheets"]):
        return
    cells = {cell.ref: cell for cell in book.cells + source.cells}
    old, new = ({ref: " ".join(value.split()) for ref, value in b.values.items()} for b in (source, book))
    letters = {cell.column for cell in cells.values()}
    areas = [area for area in rules["areas"] if re.match("[A-Z]+", area)[0] in letters]
    quoted = {plain(quote) for quote in config["quoted"]} - {""}
    asked = {place for place, title in source.titles.items() if title in rules["areas"]}
    edited = {place for place, title in source.titles.items()
              if re.search(rf"(?<!\w){re.escape(title.lower())}(?!\w)", rules["edits"])}
    named = set() if areas else {place for place, title in source.titles.items() if plain(title) in quoted}
    named_sheets = {sheet for sheet, _ in named}
    touched = []
    for ref, cell in cells.items():
        if same(old.get(ref), new.get(ref)) or cell.sheet not in source.sheets or cell.sheet not in book.sheets:
            continue
        if cell.sheet not in rules["locked_sheets"]:
            place, is_empty = (cell.sheet, cell.column), bool(NOTHING.fullmatch(old.get(ref, "")))
            is_title = not is_empty and cell.row <= source.title_rows.get(cell.sheet, 0)
            if not rules["locked_cells"] or place in asked:
                continue
            if any(is_in(cell, area) and (area[-1].isdigit() or not is_title) for area in areas):
                continue
            if not is_empty:
                may_change = rules["rewrites"] and (cell.sheet not in named_sheets or place in named | edited)
            elif place in source.columns:
                may_change = not areas or rules["new_rows"] or place in edited
            else:
                may_change = rules["new_columns"]
            if may_change:
                continue
        touched.append(f"{ref}: {old.get(ref, '(empty)')} -> {new.get(ref, '(empty)')}")
    if touched:
        errors.append(f"CELLS_CHANGED: {path} differs from {name} in {len(touched)} cells that the task does not seem "
                      f"to ask for, all other cells must stay as they are: {some(touched, 6)}")


def ranges_of(cell):
    for quoted, start, top, absolute, bottom in RANGE_REF.findall(cell.formula or ""):
        yield quoted.strip("'").replace("''", "'") or cell.sheet, start, int(top), absolute, int(bottom)


def check_formula_columns(path, book, source):
    old = source.values if source else {}
    typed, empty, copied, short = [], [], [], {}
    longest = collections.Counter()
    for target, start, top, _, bottom in (area for cell in book.cells for area in ranges_of(cell)):
        longest[target, start, top] = max(longest[target, start, top], bottom)
    for (sheet, column), cells in book.columns.items():
        formulas = {row: cell for row, cell in cells.items() if cell.formula is not None}
        rows = book.rows[sheet]
        if len(formulas) >= 4:
            first, last = min(formulas), max(formulas)
            width = sorted(len(rows[row]) for row in formulas)[len(formulas) // 2]
            inside = [row for row in sorted(rows) if first < row < last and row not in formulas]
            numbers = [cells[row].ref for row in inside if row in cells and cells[row].is_number
                       and cells[row].text not in config["typed"]]
            blanks = [f"{sheet}!{column}{row}" for row in inside if row not in cells and 2 * len(rows[row]) >= width]
            had_formulas = source and any(c.formula is not None for c in source.columns.get((sheet, column), {}).values())
            if 3 * len(numbers) <= len(formulas):
                typed += [ref for ref in numbers if not same(old.get(ref), book.values[ref])]
            if 3 * len(blanks) <= len(formulas):
                empty += [ref for ref in blanks if ref in old or not had_formulas]
        same_text = collections.defaultdict(list)
        for row, cell in formulas.items():
            same_text[cell.formula].append(row)
        for formula, group in same_text.items():
            is_new = any(not same(old.get(formulas[row].ref), formulas[row].content) for row in group)
            for name, absolute, row in CELL_REF.findall(RANGE_REF.sub("", formula)) if len(group) > 2 and is_new else ():
                other = book.columns.get((sheet, name.lstrip("$")), {})
                if not absolute and int(row) in group and 2 * sum(r in other for r in group) >= len(group):
                    copied.append(f"{sheet}!{column}{min(group)}:{column}{max(group)} all use ={formula}")
                    break
        patterns = collections.Counter(cell.pattern() for cell in formulas.values())
        for row, cell in formulas.items():
            for target, start, top, absolute, bottom in ranges_of(cell):
                filled_down = target == sheet and not absolute and patterns[cell.pattern()] > 1
                area = book.columns.get((target, start), {})
                end, after = area.get(bottom), area.get(bottom + 1)
                if bottom - top < 2 or filled_down or not end or not after or not end.is_like(after):
                    continue
                if longest[target, start, top] > bottom or (target, start, bottom + 1) in longest:
                    continue
                own_row = target == sheet and bottom + 1 == row
                narrow = 2 * len(book.rows[target][bottom + 1]) < len(book.rows[target][bottom])
                if own_row or narrow or book.is_total(target, bottom + 1):
                    continue
                if not same(old.get(cell.ref), cell.content) or not same(old.get(after.ref), after.content):
                    short.setdefault(f"{target}!{start}{top}:{start}{bottom}", (cell.ref, after.ref))
    if typed:
        warnings.append(f"TYPED_NUMBERS: {path} has numbers in columns where the other cells are formulas: {some(typed)}")
    if empty:
        warnings.append(f"EMPTY_FORMULA_CELLS: {path} has empty cells inside formula columns: {some(empty)}")
    if copied:
        errors.append(f"SAME_FORMULA: {path} repeats one formula without moving to the row of each cell: {some(copied, 3)}")
    if short:
        found = [f"{cell} uses {area} but the data continues at {after}" for area, (cell, after) in short.items()]
        warnings.append(f"RANGE_TOO_SHORT: {path} {some(found, 4)}")


def is_serial(cell):
    return cell.is_number and not cell.is_date and 30000 < float(cell.text or 0) < 60000


def check_formats(path, book, source):
    before = {source.key(*place): cells for place, cells in source.columns.items()} if source else {}
    old = source.values if source else {}
    known = {cell.text for cell in source.cells if cell.is_text} if source else set()
    serials, dates, texts = [], [], []
    for (sheet, column), cells in book.columns.items():
        title, past = plain(book.titles.get((sheet, column), "")), before.get(book.key(sheet, column), {}).values()
        had_dates = any(cell.is_date and cell.is_number for cell in past)
        had_serials = not had_dates and any(map(is_serial, past))
        fresh = [cell for cell in cells.values() if not same(old.get(cell.ref), cell.content)]
        has_dates = had_dates or title.startswith(("ngay", "date")) or any(c.is_date and c.is_number for c in cells.values())
        if has_dates and not had_serials:
            serials += [cell.ref for cell in cells.values() if is_serial(cell)]
        if had_dates or config["workbook"]["dates"] and title.startswith(("ngay", "date")):
            dates += [cell.ref for cell in fresh if cell.is_text and DATE_TEXT.fullmatch(cell.text.strip())]
        numbers = sum(cell.is_number and not cell.is_date for cell in (*past, *cells.values()))
        mixed = any(cell.is_text and PLAIN_NUMBER.fullmatch(cell.text.strip()) for cell in past)
        words = book.titles.get((sheet, column), "").replace("_", " ").strip()
        is_code = CODE_TITLE.match(words) and " ".join(words.lower().split()[:2]) not in config["workbook"]["number_words"]
        wanted = (config["workbook"]["numbers"] or AMOUNT_TITLE.match(words)) and not is_code
        written = [cell for cell in fresh if cell.is_text]
        found = [cell for cell in written if MONEY_TEXT.fullmatch(cell.text.strip())]
        if wanted or numbers > 1 and not mixed:
            found += [cell for cell in written if PLAIN_NUMBER.fullmatch(cell.text.strip()) and cell.text not in known]
        if len(found) > 1 or found and numbers:
            texts += [f"{cell.ref} {cell.text!r}" for cell in found]
    if serials:
        warnings.append(f"DATES_AS_NUMBERS: {path} shows dates as numbers, set number_format to a date format: {some(serials)}")
    if dates:
        warnings.append(f"DATES_AS_TEXT: {path} stores text where the source or the task has real dates: {some(dates)}")
    if texts:
        warnings.append(f"NUMBERS_AS_TEXT: {path} stores numbers as text, formulas and sums ignore them: {some(texts, 4)}")


def recalculate(paths, tmp):
    office = shutil.which("libreoffice") or shutil.which("soffice")
    seconds = min(60, seconds_left() - MIN_SECONDS_FOR_ERROR_HOLD)
    if not office or not paths or seconds < 10:
        return {}
    source, target, profile = tmp / "in", tmp / "out", tmp / "profile"
    source.mkdir()
    (profile / "user").mkdir(parents=True)
    (profile / "user" / "registrymodifications.xcu").write_text(RECALC_ALWAYS, encoding="utf-8")
    copies = {path: source / f"{i}{path.suffix.lower()}" for i, path in enumerate(paths)}
    for path, copy in copies.items():
        shutil.copyfile(path, copy)
    try:
        process = subprocess.Popen(
            [office, "-env:UserInstallation=" + profile.as_uri(), "--headless", "--convert-to", "xlsx",
             "--outdir", str(target)] + [str(copy) for copy in copies.values()],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        process.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        return {}
    results = {}
    for path, copy in copies.items():
        try:
            results[path] = Book(target / (copy.stem + ".xlsx")).cells
        except Exception:
            pass
    return results


def suspicious_formulas(book):
    known = {name.casefold() for name in book.sheets}
    for cell in book.cells:
        if not cell.formula:
            continue
        code = re.sub(r'"[^"]*"', '""', cell.formula)
        if "#REF!" in code:
            yield cell.ref, " contains #REF!"
            code = code.replace("#REF!", "")
        for quoted, name in re.findall(r"'((?:[^']|'')+)'!|(?<![\w.\]])([^\W\d][\w.]*)!", code):
            name = quoted.replace("''", "'") or name
            if not re.search(r"[\[\]:]", name) and name.casefold() not in known:
                yield cell.ref, f" refers to missing sheet {name!r}"
        if ";" in re.sub(r"\{[^}]*\}|'[^']*'", "", code):
            yield cell.ref, " separates arguments with ';' instead of ','"
        for name in re.findall(r"(?<![\w.])([A-Z][A-Z.]*)\(", code.upper()):
            if name in NEW_FUNCTIONS:
                prefix = "_xlfn._xlws." if name in ("FILTER", "SORT") else "_xlfn."
                yield cell.ref, f" must write {name} as {prefix}{name}"


def is_failed(cell):
    return cell.kind == "e" or bool(CELL_ERROR.fullmatch(cell.text))


def check_errors(path, book, name, results, unverified):
    source = source_books.get(name)
    old = {cell.ref: cell.content for cell in source.cells if is_failed(cell) or cell.formula and not cell.text} if source else {}
    problems = [(cell.ref, f"={cell.text or '?'}") for cell in results if is_failed(cell)]
    if problems or unverified:
        problems = list(suspicious_formulas(book)) + problems
    kept, found = [], []
    for ref, problem in problems:
        (kept if ref in old and same(old[ref], book.values.get(ref)) else found).append(ref + problem)
    if found:
        errors.append(f"FORMULA_ERROR: {path} {len(found)} problems: {some(found)}")
    if kept:
        warnings.append(f"OLD_ERRORS: {path} has errors in {len(kept)} cells that are the same in {name}, leave them "
                        f"unless your edits caused them or the task asks to fix them: {some(kept)}")


def check_results(path, book, fresh):
    if config["workbook"]["recalculated"]:
        return
    empty, old = [], []
    for cell in book.cells:
        if cell.formula is None or not cell.text and (cell.kind == "str" or not fresh.get(cell.ref, "?")):
            continue
        now = fresh.get(cell.ref, cell.text)
        try:
            differs = abs(float(cell.text) - float(now)) > 1e-6 * max(1, abs(float(now)))
        except ValueError:
            differs = cell.text != now
        if not cell.text:
            empty.append(cell.ref)
        elif differs and not VOLATILE.search(cell.formula):
            old.append(f"{cell.ref} stores {cell.text} but calculates {now or 'nothing'}")
    fix = "Convert the file once with libreoffice --headless --convert-to xlsx to store the results"
    if empty:
        (errors if config["workbook"]["stored"] else warnings).append(
            f"NO_RESULTS: {path} has {len(empty)} formulas without a stored result, programs that do not calculate read "
            f"empty cells: {some(empty)}. {fix}")
    if old:
        warnings.append(f"OLD_RESULTS: {path} stores results from before the last change: {some(old, 3)}. "
                        f"Remove the <v> of formula cells first. {fix}")


def check_workbooks(paths, tmp):
    books = {}
    for path in paths:
        try:
            books[path] = Book(path)
            check_text(path, "\n".join(cell.text for cell in books[path].cells))
        except Exception as exc:
            errors.append(f"INVALID_XLSX: {path} ({type(exc).__name__}: {exc})")
    with_formulas = [p for p, book in books.items() if any(c.formula is not None for c in book.cells)]
    recalculated = recalculate(with_formulas, tmp)
    for path, book in books.items():
        about[path] = [f"{len(book.cells)} cells in sheets: {some(book.sheets)}"]
        facts["schema"][str(path)] = {sheet: {
            "columns": [title for (owner, _), title in book.titles.items() if owner == sheet],
            "formulas": sum(cell.sheet == sheet and cell.formula is not None for cell in book.cells),
        } for sheet in book.sheets}
        facts["row_counts"][str(path)] = {
            sheet: sum(row > book.title_rows.get(sheet, 0) for row in book.rows[sheet]) for sheet in book.sheets}
        results = [f"{cell.ref}={cell.text}" for cell in recalculated.get(path, []) if cell.formula is not None]
        if results:
            about[path].append(f"{len(results)} calculated cells: {', '.join(ends(results, 4, 4))}")
        name = find_source(path, book)
        zeros_lost = name and compare_with_source(path, book, name)
        source = source_books.get(name)
        check_layout(path, book, name)
        check_formula_columns(path, book, source)
        check_formats(path, book, source)
        for (sheet, column), cells in book.columns.items():
            values = [cell.content.lstrip("'") for cell in cells.values() if cell.formula is None]
            if not zeros_lost:
                title = book.titles.get((sheet, column), "")
                check_values(path, f"{sheet}!{column}", title, values[bool(title):])
        added = [cell for cell in book.cells if not source or not same(source.values.get(cell.ref), cell.content)]
        if config["formulas"] and any(c.is_number for c in added) and all(c.formula is None for c in added):
            warnings.append(f"NO_NEW_FORMULAS: the task asks for formulas but {path} only adds typed numbers")
        check_results(path, book, {cell.ref: cell.text for cell in recalculated.get(path, [])})
        unverified = path in with_formulas and path not in recalculated
        if unverified:
            notes.append(f"NOT_RECALCULATED: {path} (no result from libreoffice, checked stored values and syntax)")
        check_errors(path, book, name, recalculated.get(path, book.cells), unverified)


def check_sources():
    read_only = [d.rstrip("/\\") for d in config["read_only"]]
    facts["read_only_diff"] = {"read_only": read_only, "compared": before is not None}
    if before is None:
        notes.append("SOURCES_NOT_COMPARED: no snapshot from turn 0")
        return read_only, []
    after = scan(config["app"], config["output"])
    originals = os.path.join(config["state"], "originals")
    sources = tuple(folder + os.sep for folder in source_folders)
    changes, edited, covered, restorable = {True: [], False: []}, [], (), False
    for path in sorted(before.keys() | after.keys()):
        old, new = before.get(path), after.get(path)
        has_locked = any(d.startswith(path + os.sep) for d in read_only)
        locked = has_locked and new is None or any((path + os.sep).startswith(d + os.sep) for d in read_only)
        if path.startswith(covered) or old == new and not locked:
            continue
        original = os.path.join(originals, os.path.relpath(path, config["app"]))
        same_size = old and new and old[:2] == new[:2]
        if old == new and not os.path.isfile(original):
            continue
        if same_size and os.path.isfile(original) and filecmp.cmp(path, original, shallow=False):
            continue
        if old and new and old[0] == new[0] == "file" and sources and path.startswith(sources):
            edited.append(pathlib.Path(path))
        action = "CREATED" if old is None else "DELETED" if new is None else "MODIFIED"
        if (new or old)[0] == "dir" and (locked or not has_locked):
            covered += (path + os.sep,)
        if locked or sources and (path + os.sep).startswith(sources):
            changes[locked].append(f"{action} {path}")
            restorable = restorable or action != "CREATED"
    facts["read_only_diff"].update(changed=changes[True][:MAX_ITEMS], other_sources_changed=changes[False][:MAX_ITEMS])
    if changes[True]:
        errors.append(f"READ_ONLY_CHANGED: {len(changes[True])} changes in read-only sources: "
                      f"{some(changes[True], 30)}")
    if changes[False]:
        warnings.append(f"SOURCE_CHANGED: {len(changes[False])} source paths differ from the start, keep them if the "
                        f"task asked for it and undo only accidental ones: {some(changes[False], 30)}")
    if restorable and os.path.isdir(originals):
        notes.append(f"ORIGINALS: copies from the start are in {originals} (same layout as {config['app']}), "
                     "restore with cp -a only what should not have changed")
    return [d for d in read_only if not (d + os.sep).startswith(config["app"].rstrip("/\\") + os.sep)], edited


def check_folders():
    wanted = [path for path in config["expected"] if os.path.isdir(path)] + config["folders"]
    empty = [path for path in wanted if not any(p.is_file() for p in pathlib.Path(path).rglob("*"))]
    if empty:
        warnings.append(f"EMPTY_FOLDER: {some(empty)} has no files but the task asks for files there")
    pairs = [(folder, os.path.join(config["output"], os.path.basename(folder))) for folder in source_folders]
    pairs += [(folder, copy) for copy in config["copies"] for folder, entry in (before or {}).items() if entry[0] == "dir"]
    for folder, copy in sorted({tuple(map(pathlib.Path, pair)) for pair in pairs}):
        if copy.is_dir():
            wanted = {str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file()}
            missing = sorted(wanted - {str(p.relative_to(copy)) for p in copy.rglob("*")})
            if missing and len(missing) < len(wanted):
                warnings.append(f"FILES_MISSING: {copy} does not have {len(missing)} files of {folder}, "
                                f"right only if the task leaves them out: {some(missing)}")


out = pathlib.Path(config["output"])
files = sorted(p for p in out.rglob("*") if p.is_file())
source_books, source_values, source_repeats, codes, before, formats = {}, set(), set(), {}, None, config["formats"]
separators, same_sizes, digests = set(config["delimiters"]), collections.defaultdict(list), {}
source_rows = collections.Counter()
try:
    with open(os.path.join(config["state"], "snapshot.json"), encoding="utf-8") as f:
        before = json.load(f)
except (OSError, ValueError):
    pass
report_file = os.path.join(config["state"], "last_report.json")
holds, last = 0, {"files": {}}
try:
    with open(report_file, encoding="utf-8") as f:
        holds, last = json.load(f)
except (OSError, ValueError):
    pass
labels = input_labels()
source_folders = [path for path, entry in (before or {}).items()
                  if entry[0] == "dir" and os.path.dirname(path) == config["app"].rstrip("/\\")]
read_source_books()
read_source_codes()
unchecked, edited = check_sources()
check_folders()
missing = [path for path in config["expected"] if not os.path.exists(path)]
source_names = {os.path.basename(path) for path in before or scan(config["app"], config["output"])}
missing += [name for name in config["names"] if name not in source_names and all(p.name != name for p in files)]
claimed = [path for path in config["claimed"] if path not in last["files"] and not os.path.exists(path)]
errors += [f"MISSING_FILE: {path} is asked for in the task but does not exist" for path in missing]
errors += [f"MISSING_FILE: {path} is named in the summary but does not exist" for path in claimed]
if config["web"] and not os.path.exists(config["sent"]):
    warnings.append(f"NOTHING_SENT: no successful change on {config['web']} was seen yet. What the task asks to create, approve, "
                    "apply or send there must really be done, DONE in a file is not enough. Look at the page first and never send "
                    "the same thing twice. If it is already done or nothing has to be changed there, call finish_task again")
if not files and config["wants_output"] and not missing + claimed:
    errors.append(f"NO_OUTPUT: {out} has no files but the task asks for results there")
elif not files:
    notes.append(f"NO_OUTPUT: {out} has no files (fine only if the task changes data in an application)")
workbooks = []
unrequested = find_unrequested()
for p in files + edited:
    size, kind = p.stat().st_size, p.suffix.lower()
    if p.name.startswith((".~lock.", "~$")):
        warnings.append(f"LEFTOVER: {p} is an office lock file")
        continue
    if p in unrequested:
        continue
    if p.parent != out and out in p.parents and not config["utf8"] and is_copy(p, size):
        continue
    if size == 0:
        (notes if config["empty_files"] else errors).append(f"EMPTY_FILE: {p}")
        continue
    if size > MAX_BYTES:
        notes.append(f"NOT_CHECKED: {p} is too large")
        continue
    try:
        if kind in MAGIC:
            with p.open("rb") as f:
                if not f.read(8).startswith(MAGIC[kind]):
                    errors.append(f"WRONG_FORMAT: {p} is not a real {kind} file")
                elif kind in (".xlsx", ".xlsm"):
                    workbooks.append(p)
        elif kind in (".json", ".jsonl", ".ndjson"):
            check_json(p)
        elif kind == ".csv":
            check_csv(p)
        elif kind in TEXT_TYPES:
            text = p.read_text(encoding="utf-8")
            about[p] = ends(text.splitlines())
            facts["row_counts"][str(p)] = len(text.splitlines())
            check_text(p, text)
            check_bom(p, text)
            check_lines(p, text)
        if kind not in MAGIC:
            compare_lines(p)
    except UnicodeDecodeError as exc:
        where = f"{p} is not valid UTF-8 (byte {exc.start})"
        (warnings if kind in TEXT_TYPES else errors).append(f"NOT_UTF8: {where}")
    except Exception as exc:
        errors.append(f"INVALID_{kind[1:].upper()}: {p} ({exc})")

tmp = pathlib.Path(tempfile.mkdtemp(prefix="vnpt_verify_"))
try:
    check_workbooks(workbooks, tmp)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

for problems in (errors, warnings):
    problems[:] = [problem for problem in problems if problem.partition(":")[0] not in config["skipped"]]
report = {"problems": errors + warnings, "files": scan(config["output"], "")}
left = seconds_left()
review = (warnings or (config["confirm"] and files)) and left > MIN_SECONDS_FOR_REVIEW
can_hold = last != report and holds < config["holds"]
hold = bool(errors and left > MIN_SECONDS_FOR_ERROR_HOLD or review) and can_hold
if errors and can_hold and not hold:
    notes.append(f"OUT_OF_TIME: about {max(0, left):.0f} seconds left, too late for another round, accepted as it is")
try:
    os.makedirs(config["state"], mode=0o700, exist_ok=True)
    with open(report_file, "w", encoding="utf-8") as f:
        json.dump([holds + hold, report], f)
except OSError:
    hold = hold and config["held"] < config["holds"]

budget = MAX_PREVIEW_CHARS
for title, paths in [("OUTPUT_FILES", files)] + [("EDITED_SOURCE_FILES", edited)] * bool(edited):
    print(f"{title}={len(paths)}")
    for p in paths[:MAX_ITEMS]:
        print(f" - {p} ({p.stat().st_size} bytes)")
        for line in about.get(p, []):
            line = line.replace("\n", "\\n")[:400]
            budget -= len(line)
            if budget > 0:
                print("     " + line)
                if str(p) not in facts["excel_diff"] or not line.startswith(("compared with ", "added: ")):
                    facts["preview"].setdefault(str(p), []).append(line)
    if len(paths) > MAX_ITEMS:
        print(f" ... +{len(paths) - MAX_ITEMS} more files")
output_codes = ", ".join(list_codes())
if 0 < len(output_codes) <= MAX_CODES_CHARS:
    print("CODES=" + output_codes)
for title, mark, items in (("ERRORS", "!", errors), ("WARNINGS", "?", warnings), ("NOTES", "-", notes)):
    if items:
        print(title + ":")
        for item in items[:MAX_ITEMS]:
            print(f" {mark} {item}")
        if len(items) > MAX_ITEMS:
            print(f" ... +{len(items) - MAX_ITEMS} more")
if not hold:
    print("VERIFY_ACCEPTED" if errors else "VERIFY_OK")
facts["read_only_diff"]["not_covered"] = unchecked
facts["files"] = [{"path": str(p), "bytes": p.stat().st_size, **({"edited_source": True} if p in edited else {})}
                  for p in (files + edited)[:200]]
facts["file_count"] = len(files)
print("RESULT=" + json.dumps({
    "errors": errors[:MAX_ITEMS], "warnings": warnings[:MAX_ITEMS], "unchecked": unchecked, "facts": facts,
}))
sys.exit(2 if hold else 0)
"""
)

_QUOTES = "\"'`“”‘’"
_FILE_TYPES = "csv|tsv|xlsx|xlsm|xls|jsonl?|txt|md|html?|xml|pdf|docx?|pptx|png|jpe?g|zip|ics|eml|sql|py|sh|ya?ml|ini|conf|cfg|log"
_FILE_NAME = rf"[^\s{_QUOTES}<>|*?{{}}\[\](),;:/]+\.(?:{_FILE_TYPES})(?![\w/])"
_OUTPUT_PATH_RE = re.compile(
    rf"(?<=[{_QUOTES}]){OUTPUT_DIR}/(?:(?!/app/)[^{_QUOTES}\n<>{{}}*?])+\.\w{{1,5}}(?=[{_QUOTES}])"
    rf"|{OUTPUT_DIR}/[^\s{_QUOTES}<>|*?{{}}\[\](),;:]+\.[A-Za-z0-9]{{1,5}}(?![\w/])"
)
_OUTPUT_FOLDER_RE = re.compile(
    rf"{OUTPUT_DIR}/[^\s{_QUOTES}<>|*?{{}}\[\](),;:]*[^\s{_QUOTES}<>|*?{{}}\[\](),;:/.]/(?![\w<{{*\[])"
    rf"|(?<=thư mục ){OUTPUT_DIR}/[\w/-]+(?![\w/]|\.\w)"
)
_OUTPUT_TEMPLATE_RE = re.compile(rf"({OUTPUT_DIR}/[\w-]+(?:/[\w-]+)*)/(?=[<{{*\[]|x{{2,}}|\.{{3}}|…)")
_OUTPUT_RE = re.compile(rf"{OUTPUT_DIR}(?:/[^\s{_QUOTES}(),;]*)?")
_PLACE_RE = re.compile(rf"{OUTPUT_DIR}(?!\w)(?:/[^\s{_QUOTES}(),;<>{{}}*\[\]…]*)?")
_FILE_SERIES_RE = re.compile(
    rf"\b(?:mỗi|từng|ví dụ|vd|each|per|e\.g\.)(?!\w)[^\n]{{0,60}}?{OUTPUT_DIR}/[\w.-]+\.\w|{OUTPUT_DIR}/[\w.-]+\.\w+[{_QUOTES}]?\s*,?\s*(?:\.{{3}}|…|v\.v)", re.I
)
_BLANK_ANSWER_RE = re.compile(
    r"\b(?:không có|không còn|nếu không|trống|rỗng|no|none|empty|nothing)\b[^\n`]{0,80}(?<!`)`(\{[^`\n]+\})`(?!`)", re.I
)
_KEEPS_FILES_RE = re.compile(
    r"\b(?:chép|copy|lưu|chuyển|đặt|gom|phân loại|sắp xếp|tách|khôi phục|giữ|nộp|xuất|save|move|put|place|restore|keep|submit)\b", re.I
)
_OUTPUT_ROOT_RE = re.compile(rf"{OUTPUT_DIR}(?!/?[\w<{{*\[])")
_FILE_NAME_RE = re.compile(
    rf"(?<=[{_QUOTES}])[^{_QUOTES}\n<>{{}}*?/:]+\.(?:{_FILE_TYPES})(?=[{_QUOTES}])|(?<![\w/.-]){_FILE_NAME}", re.I
)
_QUOTED_PATH_RE = re.compile(rf"(?<=[{_QUOTES}])/app/[^{_QUOTES}\n]+(?=[{_QUOTES}])")
_SOURCE_PATH_RE = re.compile(rf"/app/(?!output\b)(?:[^\s{_QUOTES}<>|()\[\],;:]|(?<=[*?])\w)+")
_TEMPLATE_RE = re.compile(r"(?<![a-z])x{2,}(?![a-z])|yyyy|\.{3}|…", re.I)

_WORDS = (
    "gì|bất kỳ|bất kì|bất cứ|các|những|mọi|toàn bộ|tất cả|file|tệp|tập tin|thư mục|dữ liệu|nội dung|tài liệu|bản|nguồn|gốc|cũ|"
    "đầu vào|nào|trong|vào|ở|tại|của|lên|đến|tới|có sẵn|đè|nằm|thuộc|điều|thứ|trực tiếp|này|đó|đây|trên|sau|và|hoặc|hay|"
    "pdf|excel|word|csv|ảnh|PATH"
)
_NOT = r"\b(?:không|đừng|chớ|cấm|tránh)\s+(?:(?:được phép|được|cần|nên|phải|tự ý|tự|trực tiếp|hề)\s+)*"
_CHANGE = (
    "(?:chỉnh sửa|sửa đổi|sửa|làm thay đổi|thay đổi|cập nhật|ghi đè|ghi(?! chú| nhận)|thêm|bớt|xóa|xoá|di chuyển|đổi tên|đổi|"
    "động chạm|động|đụng|chạm|tạo|chỉnh|tác động)"
)
_JOIN = r"\s*(?:,|/|hay|hoặc|và)\s*(?:không\s+)?"
_CHANGES = rf"{_CHANGE}(?:{_JOIN}{_CHANGE})*"
_BAN = rf"{_NOT}(?!(?:xóa|xoá|bớt|thêm|tạo|đổi tên|di chuyển)\b(?!{_JOIN}{_CHANGE})){_CHANGES}"
_WRITE = "(?:tạo|ghi|lưu|xuất|sinh|đặt|nộp)"
_KEEP = "(?:giữ|để) nguyên(?: vẹn| trạng| như cũ)?"

_IF_BEFORE_RE = re.compile(
    r"\b(?:nếu|khi nào|trường hợp|giả sử)\b(?:(?!\bthì\b)[^,;])*(?:,|\bthì\b)?[^,;]*$"
    rf"|{_NOT}{_WRITE}\s+(?:(?:{_WORDS}|thêm|ra|tạm)\s+)*$",
    re.I,
)
_IF_AFTER_RE = re.compile(
    rf"^[^\w.;,]*(?:nếu|chỉ khi)\b(?![^).;]*\bthì\b)|{_NOT}{_WRITE}\s+(?:file|tệp)\s+(?:này|đó)\b", re.I
)
_THEN_RE = re.compile(r"^(?!.*\b(?:khi|sau|xong|cuối cùng)\b).*\bthì\b[^,;]*$", re.I)
_NOT_GRADED_RE = re.compile(
    rf"\bkhông\s+(?:(?:cần|phải|yêu cầu|bắt buộc)\s+)+{_WRITE}\s+(?:gì|(?:ra\s+)?(?:file|tệp))\b"
    r"|\bkhông (?:được |bị )?(?:chấm|tính điểm)\b",
    re.I,
)
_EXAMPLE_RE = re.compile(r"(?:\bví dụ|\bvd|\bchẳng hạn|e\.g\.)\W*(?:\w+\s+){0,3}$", re.I)
_REMOVED_RE = re.compile(r"\b(?:xóa|xoá|gỡ|dọn|loại bỏ|deleted?|removed?|cleaned)\b", re.I)
_READ_BEFORE_RE = re.compile(
    rf"\b(?:đọc|mở|xem|từ|theo|dựa trên|dựa vào|đối chiếu|so với|lưu ý|trong)\s+(?:(?:{_WORDS}|bảng|mẫu|với)\s+)*$", re.I
)
_WRITE_BEFORE_RE = re.compile(
    r"\b(?:tạo|lập|lưu(?! ý)|ghi(?! chú| nhận)|xuất|nộp|đặt tên|tên file|tên là|kết quả|đầu ra)\b[^.;,]{0,40}$", re.I
)
_LOCKED_BEFORE_RE = re.compile(
    rf"(?:{_BAN}|\b(?:{_KEEP}|bảo toàn|chỉ (?:được |được phép )?đọc))\s+(?:(?:{_WORDS})\s+)*$"
    r"|\b(?:do not|don't|never|must not)\s+(?:change|modify|edit|alter|touch|delete|remove|overwrite|write|add|move|rename)\b"
    r"(?:(?!\b(?:other|except|unless|besides|outside)\b)[^.;])*$",
    re.I,
)
_LOCKED_RE = re.compile(
    rf"(?:\b(?:{_KEEP}|(?P<read>chỉ (?:được |để |dùng |có |quyền |mang tính )*(?:đọc|xem|tham khảo|tra cứu)|read[- ]?only))"
    rf"|{_BAN})"
    rf"(?:\s+(?:{_WORDS}|nhé|nha))*\s*(?:$|[.,;:!)\]—–-]|(?:rồi|mà|nhưng|vì|khi|để)\b)",
    re.I,
)
_BANNED_THING_RE = re.compile(rf"{_BAN}\s+(?:(?:{_WORDS})\s+)*([^.,;:()]+)", re.I)
_LINK_RE = re.compile(
    rf"(?:(?:{_WORDS}|là|phải|cần|được|chỉ|dùng|coi như|đều|luôn|nên|hãy|vui lòng|xin|nhưng|mà|vì|thì|tuyệt đối|nghiêm|"
    r"cả|hai|ba|bốn|năm|\d+)(?:\s+|$))*", re.I
)
_ORIGINAL_RE = re.compile(
    r"\b(?:(?:file|tệp|tập tin|thư mục|dữ liệu|tài liệu|văn bản|thông tin|bản|sổ|mẫu|pdf|excel|word|csv|ảnh)"
    r" (?:nguồn|gốc|đầu vào|cũ)"
    r"|đầu vào|bản lưu)\b", re.I
)
_THIS_RE = re.compile(r"\b(?:này|đó|trên)\b", re.I)
_MANY_RE = re.compile(r"\b(?:các|những|mọi|tất cả|cả|hai|ba|bốn|trên)\b", re.I)
_CLAUSE_RE = re.compile(rf"[,;]|{OUTPUT_DIR}\S*")
_BEFORE_PATH_RE = re.compile(r"(?:[\s:(,]|\b(?:trong|ở|tại|nằm|thư mục|file|tệp|là)\b)+$", re.I)
_EDIT_RE = re.compile(rf"\b(?:{_CHANGE}|điền|bổ sung|nhập|sắp xếp|dọn|gộp)\b[^,;]*", re.I)
_NOT_EDIT_RE = re.compile(
    rf"{_NOT}{_CHANGES}(?: trực tiếp)?|\blưu ý\b|\bbản sao.*"
    r"|(?<=\w )(?:ghi|nhập|bổ sung|cập nhật|sửa đổi|(?:điều |hiệu )?chỉnh)\s+(?:trong|ở|tại|trên|bởi|theo)\b"
    r"|(?<=\w )(?:điều|hiệu) chỉnh\b|\blàm thêm\b",
    re.I,
)
_IN_PLACE_RE = re.compile(r"\b(?:(?:lưu|ghi) (?:đè|lại|trực tiếp)|tại chỗ|chính (?:file|tệp)|sửa trực tiếp|ngay trong)\b", re.I)
_EXCEPT_RE = re.compile(
    r"\b(?:khác|ngoài(?! ra)|(?<!khấu )(?<!giảm )trừ|còn lại"
    r"|chỉ (?:được )?(?:thêm|sửa|cập nhật|điền|bổ sung|thay|đổi|xóa|xoá))\b", re.I
)
_ONLY_OUTPUT_RE = re.compile(
    rf"{_NOT}{_CHANGES}\s[^.;]{{0,60}}?ngoài\s+(?:thư mục\s+)?{OUTPUT_DIR}"
    rf"|\bchỉ\s+(?:(?:được phép|được|nên)\s+)?(?:{_WRITE}|{_CHANGE})\s+(?:(?:{_WORDS}|mới)\s+)*{OUTPUT_DIR}",
    re.I,
)
_BOM_RE = re.compile(r"(\b(?:không|without|no)\s+(?:\w+\s+){0,2})?(?:utf-?8-sig\b|\bBOM\b)", re.I)
_BOM_CLAUSE_RE = re.compile(rf"[,;:()]|\b(?:sang|thành)\b|{OUTPUT_DIR}/\S+")
_BOM_WORDS_RE = re.compile(r"utf|\b(?:có|cần|kèm|thêm|không|with|without|no)\b", re.I)
_OLD_FILE_RE = re.compile(r"\b(?:từ|nguồn|gốc|đầu vào|đang|bị|cũ|hiện)\b", re.I)
_FORMULA_RE = re.compile(
    r"\b(?:dùng|bằng|sử dụng|viết|đặt|để|nhập|điền|là|chứa|có)\s+(?:(?:các|một|được|đúng|ở|dưới|dạng)\s+)*"
    r"(?:công thức(?!\s*(?:sau|dưới|trên|này|:|=))|hàm\s+[A-Z]{2,}|(?:SUMIFS?|[VHX]LOOKUP|INDEX|SUMPRODUCT|COUNTIFS?|SUM|IF)\b)"
    r"|\bcông thức\s+(?:excel|sống)|\((?:dùng |bằng )?công thức\b"
    r"|\b(?:không|đừng)\s+(?:\w+\s+)?(?:ghi|điền|gõ|nhập|để)\s+(?:\w+\s+)?(?:giá trị|số)\s+(?:cứng|chết|tĩnh)|hard-?code",
    re.I,
)
_NO_FORMULA_RE = re.compile(rf"{_NOT}(?:dùng|để|có|chứa|viết|sử dụng|đặt|ghi|nhập)\s+(?:\w+\s+)?công thức", re.I)
_OPTION_BEFORE_RE = re.compile(r"\b(?:được|có thể|nếu|nếu có|khi|muốn|cho phép|hoặc|hay|đã|đang|vốn|sẵn)\s*$", re.I)
_EMPTY_MARK_RE = re.compile(r"(?<!\w)(?:nan|nat|none|null|undefined|<na>)(?!\w)", re.I)
_RECALCULATED_RE = re.compile(
    r"(?<!không )(?<!không tự )(?<!không tự động )(?<!chưa )\btính lại\s+(?:\w+\s+){0,2}công thức|(?<!not )\brecalculat", re.I
)
_NUMBERS_RE = re.compile(
    r"\b(?:dạng|kiểu)\s+(?:dữ liệu\s+)?số\b(?!\s+(?:điện thoại|hiệu))|\bghi (?:bằng )?số(?=\s*(?:[,.;)]|$))"
    r"|\bas numbers\b|\bnumeric\b", re.I
)
_DATES_RE = re.compile(r"\b(?:kiểu (?:ngày|date)|ngày thật|dạng ngày\b(?! \w*[dmy]{2})|real dates?|date (?:type|cells?|values?))", re.I)
_STORED_RE = re.compile(r"\bgiá trị (?:đã|được) (?:được )?tính|\bcached values?\b", re.I)
_SAME_SHEETS_RE = re.compile(
    r"\bkhông (?:được )?(?:thêm|tạo)(?: \w+){0,2} sheet|\bdo not add (?:\w+ ){0,2}sheets?"
    r"|\b(?:gồm|chứa|có) đúng (?:một|1) sheet|\bchỉ (?:chứa|có|gồm) (?:\w+ ){0,2}sheet",
    re.I,
)
_SHEET_NAME_RE = re.compile(
    rf"\bsheet(?: có)?(?: tên| named)?(?: là)?\s*:?\s*[{_QUOTES}]([^{_QUOTES}\n]+)[{_QUOTES}]"
    rf"(?!\s*(?:(?:của|trong|ở|tại|of|in|from)\s+(?:\w+\s+){{0,3}}[{_QUOTES}]?{APP_DIR}/(?!output\b)|(?:của (?:file |tệp )?)?(?:gốc|nguồn)\b))", re.I
)
_SOURCE_SHEET_RE = re.compile(r"\b(?:lấy|đọc|tra|dựa|từ|theo|nguồn|gốc|read|from)\b[^.;,\n]*$", re.I)
_LOCKED_CELLS_RE = re.compile(
    rf"{_NOT}{_CHANGES}[^.;\n]{{0,30}}?\bô (?:nào )?khác\b|\bdo not (?:change|modify|edit|touch) any other cells?\b"
    rf"|\b{_KEEP}\s+(?:\w+\s+){{0,2}}ô (?:khác|còn lại)\b"
    r"|\bô (?:khác|còn lại)\b[^.;,\n]{0,20}\b(?:nguyên|không (?:được )?(?:thay đổi|đổi|sửa))\b",
    re.I,
)
_LOCKED_SHEET_RE = re.compile(
    rf"(?:{_BAN}[^.;\n{_QUOTES}]{{0,20}}|\b{_KEEP}\s+(?:(?:cả|các|toàn bộ|nội dung|dữ liệu|số liệu|trong|ở|của)\s+)*)"
    rf"\bsheet\s*[{_QUOTES}]([^{_QUOTES}\n]+)[{_QUOTES}]"
    rf"|(?<!tên )(?<!dạng )\bsheet\s*[{_QUOTES}]([^{_QUOTES}\n]+)[{_QUOTES}]"
    rf"\s+(?:(?:thì|phải|cứ|được)\s+)*{_KEEP}(?=\s*(?:[.,;)]|$))", re.I | re.M
)
_REWRITE_RE = re.compile(
    r"\b(?:cập nhật|sửa|cộng thêm|trừ bớt|(?<!quy )đổi|thay|chuẩn hóa|(?<!điều )chỉnh|dời|hoãn|lùi|gán|đánh dấu"
    r"|(?:chuyển|tăng|giảm|nâng|hạ|đưa|đặt)\b[^.;\n]{0,60}?\b(?:sang|thành|lên|xuống|thêm|về)|(?:xóa|xoá) (?:nội dung|giá trị|dữ liệu|ô)"
    r"|(?:nhập|ghi|điền|gõ) (?:lại|đè|sai|nhầm)|update|fix|correct|replace|change)\b"
    r"|\bđưa\b[^.;\n]{0,60}?\bvào (?!(?:các |ô |vùng )*(?:cột|[a-z]{1,2}\d))", re.I
)
_TO = r"\s*(?i:tới|đến|to|through|-|–|:)\s*"
_CELLS = rf"[A-Z]{{1,2}}\d+(?!\w)(?:{_TO}(?i:ô\s+)?[A-Z]{{1,2}}\d+(?!\w))?"
_COLUMNS = (
    rf"[A-Z]{{1,2}}(?!\w)(?:{_TO}(?i:cột\s+)?[A-Z]{{1,2}}(?!\w))?"
    rf"(?:\s*[(,]?\s*(?i:(?:từ|from)\s+)?(?i:dòng|hàng|rows?)\s+\d+{_TO}(?i:(?:dòng|hàng)\s+)?\d+\)?)?"
)
_COLUMN_WORD = r"(?i:cột|columns?)\s+"
_AREA_WORDS = r"(?i:(?:các|những|cả|từ|ô|vùng|cells?|range|from|the)\s+)*"
_AREAS = (
    rf"((?:{_CELLS}|{_COLUMN_WORD}{_COLUMNS})"
    rf"(?:\s*(?:[,;/&+]|(?i:và|and)\b)\s*{_AREA_WORDS}(?:{_CELLS}|(?:{_COLUMN_WORD})?{_COLUMNS}))*)"
)
_WRITES = (
    r"(?i:điền|ghi(?! chú| nhận| chung| trong)|nhập(?! tay| bởi)|(?<!bảng )(?<!tạm )tính|viết|đánh dấu|fill|write|enter|put)"
)
_WRITES_RE = re.compile(rf"\b{_WRITES}\b")
_FILLED_AREA_RE = re.compile(
    rf"\b(?:{_WRITES}|(?i:thêm|bổ sung|sửa(?: lại)?|cập nhật|thay|đổi|xóa|xoá|hoàn thành|hoàn thiện|làm tròn|chuẩn hóa"
    rf"|định dạng|add|update|correct|fix|clear|complete|compute|calculate))\s+(?i:(?:vào|ở|đè|lên|nội dung|giá trị|dữ liệu|in|to)\s+)*"
    rf"{_AREA_WORDS}{_AREAS}"
)
_INTO_AREA_RE = re.compile(rf"(?<!dựa )(?<!cứ )\b(?i:vào)\s+{_AREA_WORDS}{_AREAS}")
_AREA_THEN_RE = re.compile(rf"{_AREAS}(?:\s*\([^()\n]*\))?\s*[:,]?\s*(?i:(?:thì|phải|cần|hãy|sẽ|để)\s+)*{_WRITES}\b")
_AREA_RE = re.compile(rf"\b(?i:vào|ở|trong|in|to)\s+{_AREA_WORDS}{_AREAS}")
_AREA_PART_RE = re.compile(
    rf"([A-Z]{{1,2}}\d+)(?:{_TO}(?i:ô\s+)?([A-Z]{{1,2}}\d+))?(?!\w)|(?<!\w)([A-Z]{{1,2}})(?!\w)(?:{_TO}(?i:cột\s+)?([A-Z]{{1,2}})(?!\w))?"
    rf"(?:\s*[(,]?\s*(?i:(?:từ|from)\s+)?(?i:dòng|hàng|rows?)\s+(\d+){_TO}(?i:(?:dòng|hàng)\s+)?(\d+)\)?)?"
)
_QUOTED_AREA_RE = re.compile(rf"[{_QUOTES}]([A-Z]{{1,2}}\d*(?:\s*[:–-]\s*[A-Z]{{1,2}}\d*)?)[{_QUOTES}]")
_ROW_WORD = r"(?:dòng|hàng(?! hóa| hoá)|rows?)\b"
_NEW_ROWS_RE = re.compile(
    rf"\b(?:thêm|bổ sung|điền|ghi(?! chú| nhận| chung| trong)|nhập|add|append|fill|write)\b[^.;\n]{{0,25}}?\b{_ROW_WORD}"
    r"(?! (?:đó|này|gốc|chứa|khác|có|nào|mà|trên|dưới))|\bdòng (?:tổng|cộng)\b", re.I
)
_NEW_COLUMNS_RE = re.compile(r"\b(?:thêm|bổ sung|tạo|add|append|create)\b[^.;\n]{0,40}?\b(?:cột|columns?)\b", re.I)
_MOVED_CELLS_RE = re.compile(
    r"\b(?:chèn|xóa|xoá|loại (?:bỏ|trừ|ra|khỏi)|gỡ|bỏ(?! qua)|insert|delete|remove|drop)\b[^.;\n]{0,30}?"
    rf"\b(?:cột|columns?|{_ROW_WORD})|\bsắp xếp\b|\bsort\b", re.I
)
_MOVED_SHEETS_RE = re.compile(
    r"\b(?:đổi tên|đặt lại tên|xóa|xoá|(?<!không )(?<!đừng )(?:bỏ|gộp)|rename|delete|remove|merge)\b[^.;\n]{0,40}\bsheets?\b"
    r"|\b(?:chép|copy|trích|tách|xuất|extract|export)\s+(?:(?:riêng|nguyên|mỗi|từng|các|một|only|the)\s+){0,2}sheets?\b", re.I
)
_ASKED_RES = {
    code: re.compile(pattern, re.I)
    for code, pattern in {
        "EMPTY_JSON": rf"[{_QUOTES}]\s*(?:\[\s*\]|\{{\s*\}})\s*[{_QUOTES}]|\b(?:ghi|để|là|trả về) (?:\[\]|\{{\}})"
        r"|\b(?:mảng|danh sách|object|đối tượng|json)\s+(?:rỗng|trống)\b|\bempty (?:array|list|object)\b",
        "EMPTY_FORMULA_CELLS": r"\b(?:thì|khác|còn lại|nó|đó|này|cứ|phải)\s+(?:\w+\s+){0,3}?((?:để|bỏ) trống)\b"
        r"|\b((?:để|bỏ) trống)\s*(?=[.,;)]|$)|\b((?:leave|keep)\b[^.;\n]{0,20}\b(?:blank|empty))\b",
        "FORMULAS_LOST": r"\b(?:thay|đổi|chuyển|biến|replace|convert)\b[^.;,\n]{0,30}\b(?:công thức|formulas?)\b[^.;,\n]{0,60}?"
        r"\b(?:thành|bằng|sang|with|to|by)\s+(?:\w+\s+)?(?:giá trị|số|values?|numbers?)\b"
        r"|\b(?:chỉ (?:giữ|lưu|lấy|chép)|dán)\s+(?:\w+\s+)?giá trị\s*(?=[.,;()]|$|đã tính\b|không\b|bỏ\b)"
        r"|\b(?:xóa|xoá|bỏ|gỡ|remove|delete|drop)\s+(?:(?:các|những|cả|hẳn|hai|the|\d+)\s+){0,2}(?:cột|columns?)\b",
        "ZEROS_LOST": r"\b(?:bỏ|xóa|xoá|cắt)\b[^.;,\n]{0,25}\bsố 0 (?:\w+ ){0,3}?(?:đầu|trước)\b"
        r"|\b(?:remove|strip|drop|trim)\b[^.;,\n]{0,20}\bleading zeros?\b"
        r"|\b(?:chuyển|đổi)\b[^.;,\n]{0,15}\bmã\b[^.;,\n]{0,40}\b(?:sang|thành|về) (?:kiểu |dạng )?số(?: nguyên)?\s*(?=[.,;()]|$|rồi\b|để\b|và\b)",
    }.items()
}
_FORBIDS_RE = re.compile(
    r"\b(?:không(?! có\b)|đừng|chớ|cấm|tránh|thay vì|not|never|without)\b(?![^.;,\n]*\b(?:thì|mà|nhưng|rồi|then|but)\b)[^.;,\n]*$", re.I
)
_AS_TEXT_RE = re.compile(
    r"\b(?:ghi|viết|để|lưu|điền|xuất|đổi|chuyển|nhập)\b[^.;,\n]{0,40}?\b(?:dạng|kiểu|thành|là) (?:chữ|text|chuỗi|văn bản)\b|\bas text\b", re.I
)
_APP_PATH_RE = re.compile(rf"[{_QUOTES}]?{APP_DIR}/[^\s{_QUOTES},;]*[{_QUOTES}]?")
_TYPED_RE = re.compile(
    r"\b(?:ghi|điền|nhập|để|đặt|write|enter|put)\s+(?:(?:là|bằng|số|giá trị|cố định|luôn)\s+)*(\d+)(?![\w%]|[.,]\d)", re.I
)
_DECIMALS_RE = re.compile(r"\bthập phân\b|\bsố lẻ\b|\bsau dấu (?:phẩy|chấm)\b|\bdecimals?\b", re.I)
_NO_DECIMALS_RE = re.compile(r"\b(?:không|đừng|bỏ|no|not|without)\b[^.;,\n]{0,30}?\b(?:thập phân|số lẻ|decimals?)\b", re.I)
_LATE_HEADER_RE = re.compile(
    r"\bdòng (?:thứ )?(?:[2-9]|hai|ba)\b[^.;,\n]{0,15}\btiêu đề\b|\btiêu đề\b[^.;,\n]{0,15}\bdòng (?:thứ )?(?:[2-9]|hai|ba)\b", re.I
)
_OTHER_ENCODING_RE = re.compile(r"\b(?:UTF-?16|windows-?125\d|cp-?125\d|latin-?1|iso-?8859-?\d+|TCVN-?\d*|VNI|VISCII)\b", re.I)
_CODE_WORD_RE = re.compile(r"\b(?:mã|mst|cccd|cmnd|sđt|số (?:điện thoại|tài khoản|hiệu|hóa đơn|hoá đơn|chứng từ)|codes?|phone)\b", re.I)
_SAME_NAMES_RE = re.compile(
    r"^(?=.*\b(?:toàn bộ|tất cả|từng|mọi|mỗi|all|every|each)\b).*\b(?:cùng|giữ(?: nguyên)?|same|keep)\s+(?:\w+\s+){0,3}?(?:tên|names?)\b",
    re.I,
)
_KEEP_SHEETS_RE = re.compile(rf"\b(?<!không cần )(?<!không phải )(?:{_KEEP}|giữ(?: lại)?)\b[^.;\n]{{0,30}}\bsheet\b|\bsheet\b[^.;\n]{{0,30}}\bgiữ (?:lại|nguyên)\b", re.I)
_EMPTY_FILE_RE = re.compile(
    r"\b(?:để|tạo|ghi|là|thành)\b[^.;,\n]{0,30}\b(?:file|tệp)\b[^.;,\n]{0,20}\b(?:rỗng|trống)\b"
    r"|\b(?:file|tệp)\b[^.;,\n]{0,30}\b(?:để|là|phải|thì|sẽ|có thể)\s+(?:để\s+)?(?:rỗng|trống)\b|\bempty file\b", re.I
)

_JSON_TOKEN_RE = re.compile(
    r'\s+|//[^\n]*|(?P<text>"(?:[^"\\\n]|\\.)*")|(?P<blank><[^<>]*>)|(?P<more>(?:\.{2,}|…)(?:[^\]\[{}"<>\n]*(?:\.{2,}|…))?)'
    r"|(?P<number>-?\d+(?:\.\d+)?)|(?P<bool>true|false)|(?P<null>null)|(?P<mark>[{}\[\]:,|])"
)
_SAMPLE_TEXT_RE = re.compile(r"[<…]|\.{2,}|x{2,}|^[A-Z]{1,6}[-_]\d+$", re.I)
_SAMPLE_KEY_RE = re.compile(rf"(?i:{_SAMPLE_TEXT_RE.pattern})|^[A-Z]{{1,6}}\d*$|^[\d/.-]+$|\.[a-z]{{2,4}}$")
_SAMPLE_CODE_RE = re.compile(r"([A-Z]{1,6}[-_/])(?:\.{2,}|…|x{2,}|\d+)", re.I)
_SAMPLE_NAME_RE = re.compile(r"\s*<\s*((?:mã|số|tên (?:tệp|file))(?![^\W_])[^<>]*)>\s*", re.I)
_DATE_PART = r"(?:yyyy|yy|mm|dd|hh|ss)(?!(?!Thh|Z\b)[a-z\d])"
_DATE_SHAPE_RE = re.compile(
    rf"(?<![a-z\d]){_DATE_PART}(?:(?:[-/.:]|T|,?[ ]){_DATE_PART}|(?<=[a-z]):\d\d|[+]\d\d:\d\d|Z\b)+", re.I
)
_DATE_SAMPLE_RE = re.compile(r"(?=.*(?:[a-z]{2}|\d{4}-\d\d-\d\d|\d\d/\d\d/\d{4}))(?:yyyy|yy|mm|dd|hh|ss|[\d\s/:.,TZ+-])+", re.I)
_FORMAT_RE = re.compile(
    rf"(?P<path>{_OUTPUT_PATH_RE.pattern})|^[ \t]*```[^\n]*\n(?P<block>.*?)^[ \t]*```"
    r"|(?P<table>(?:^[ \t]*\|[^\n]*(?:\n|\Z)){2,})|`(?P<code>[^`\n]+)`|[\"“](?P<quote>[^\"“”\n]+)[\"”]|(?P<raw>[{\[])",
    re.S | re.M,
)
_JSON_PART_RE = re.compile(r'"(?:[^"\\\n]|\\.)*"|[{}\[\]]')
_JOINED_RE = re.compile(rf"[\s*{_QUOTES}]*(?:,|và|hoặc|and)?[\s*{_QUOTES}]*", re.I)
_COLUMNS_RE = re.compile(r"\b(?:cột|tiêu đề|trường|columns?|header|fields?)\b", re.I)
_HEADER_BEFORE_RE = re.compile(r"\b(?:tiêu đề|(?:dòng|hàng) đầu|cột|khuôn|mẫu|dạng|header|columns?)\b[^`\n]{0,30}$", re.I)
_HEADER_RE = re.compile(r"[^\W\d][\w .%/()-]*(?:[,;|\t]\s*[^\W\d][\w .%/()-]*)+")
_COUNTS = {"hai": 2, "ba": 3, "bốn": 4, "năm": 5, "sáu": 6, "bảy": 7, "tám": 8}
_NAMED_COLUMNS_RE = re.compile(
    r"(?P<before>[^`.;\n]{0,60})\bcột\b(?P<between>[^`.;\n]{0,20})(?P<names>(?:`[^`\n]+`(?:\s*\([^()\n]*\))?[\s,]*(?:và\s+)?){2,})", re.I
)
_ALL_COLUMNS_RE = re.compile(rf"(?:\b(?:tiêu đề|gồm|có|với|các)\b|[:(,])[^:]*$|\b(?:{'|'.join(_COUNTS)}|\d+)\s*$", re.I)
_SOME_COLUMNS_RE = re.compile(
    r"\b(?:yêu cầu|lưu ý|chú ý|riêng|đối với|quy định|quy tắc|quy ước|định dạng|thêm|bổ sung|theo|sắp|xếp|ở|tại|trừ|bỏ|không"
    r"|của|giữa|sửa|điền|trong|từ|ngoài|tính|đổi|so|ghép|gộp|tách)\b[^,:(]*$", re.I
)
_MORE_COLUMNS_RE = re.compile(r"\b(?:cuối|mới|thêm|bổ sung|bên phải|khác|tiếp theo|phụ|cần)\b", re.I)
_AFTER_SOURCE_RE = re.compile(
    rf"{APP_DIR}/(?!output\b)[^\s{_QUOTES}]+[{_QUOTES}]?[^\w\n]*(?:(?:có|gồm|với|các|những|sheet|file|tệp|trong)\s+)*$", re.I
)
_NO_HEADER_RE = re.compile(
    r"\b(?:không (?:cần|có|ghi|kèm|thêm|để|được có)|bỏ)\s+(?:\w+\s+)?(?:dòng |hàng )?tiêu đề"
    r"|\b(?:no|without)(?: an?)? header", re.I
)
_NAMED_KEYS_RE = re.compile(
    r"(?:(?P<list>\b(?:mảng|danh sách|array|list)(?: các| of)? (?:đối tượng|objects?)\b[^`.;\n]{0,40}?)"
    r"|\b(?:mỗi|từng|each|every)\s+(?:phần tử|đối tượng|mục|bản ghi|object|item|element|entry|record)\b[^`.;\n]{0,40}?"
    r"|\b(?P<one>(?:đối tượng|object)\s+(?:\w+\s+){0,2}?(?:gồm|có|với|chứa|with|containing))\b[^`.;\n]{0,20}?"
    r"|\b(?:khóa|thuộc tính|keys?|trường|fields?)\b[^`.;\n]{0,20}?"
    r"|\A\W*(?:(?:là|một|đối tượng|as|is|an?|object|file|tệp|JSON)\s+)*(?:gồm|có|với|chứa|with|containing)\b[^`.;\n]{0,20}?)"
    r"(?P<names>(?:[`\"“]\w+[`\"”](?:\s*\([^()\n]*\))?[\s,]*(?:(?:và|and)\s+)?){2,})", re.I
)
_KEY_NOTE_RE = re.compile(r"[`\"“](\w+)[`\"”](?:\s*\(([^()\n]*)\))?")
_NOTE_TYPES = {
    "s": "chuỗi|văn bản|(?:dạng|kiểu) chữ|strings?|text",
    "n": "số nguyên|số thực|số thập phân|(?:dạng|kiểu) số|integers?|numbers?|float",
    "b": "true|false|boolean",
    "z": "null",
}
_NESTED_RE = re.compile(r"\b(?:danh sách|mảng|đối tượng|list|array|object)\b", re.I)
_EACH_RE = re.compile(
    r"\b(?:mỗi|từng|each|every)\s+(?:\w+\s+){0,4}?(?:phần tử|đối tượng|mục|bản ghi|object|item|element|entry|record)\b", re.I
)
_LIST_RE = re.compile(r"\b(?:mảng|danh sách|array|list)\b(?!\s+(?:rỗng|trống))", re.I)
_VALUES_ARE_RE = re.compile(r"\bgiá trị\s+(?:(?:của|mỗi|từng|khóa|tương ứng)\s+)*là\b[^.;\n]*$", re.I)
_VALUE_CHOICES_RE = re.compile(
    r"\bgiá trị\s+(?:\w+\s+){0,3}?là\s+(?:một trong\s+(?:\w+\s+){0,3}?)?:?\s*((?:`[^`\n]+`[\s,/]*(?:(?:hoặc|hay|và)\s+)?){2,})", re.I
)
_ARRAY_FILE_RE = re.compile(r"[^\w\n]*(?:(?:là|có dạng|dạng|một)\s+)*(?:mảng|array)\b(?!\s*`)", re.I)
_ELEMENT_BEFORE_RE = re.compile(
    r"[`\"”]?[^`]*\b(?:mỗi|từng)\s+(?:phần tử|đối tượng|mục|bản ghi|dòng)\s*(?:(?:là|có|dạng|gồm|một|như|sau)\s+)*:?\s*[`\"“]?", re.I
)
_LIST_FILE_RE = re.compile(
    r"(?:\A\W*|\b(?:file|tệp|nội dung|it)\s+)(?:(?:phải |sẽ |must |should )*(?:là|is|be)|(?:có )?dạng|as)\s+"
    r"(?:(?:một|1|an?)\s+)?(?:JSON\s+)?(?:mảng|danh sách|array|list)\b", re.I
)
_SAMPLE_BEFORE_RE = re.compile(
    r"[\s`:=,(–-]*(?:(?:đúng |theo |có |với |là )*(?:định dạng|dạng|mẫu|cấu trúc|khuôn|ví dụ|nội dung)\b[^`\n]{0,20}"
    r"|mỗi dòng (?:là )?(?:một |1 )?(?:JSON|đối tượng|object|bản ghi)\b[^`\n]{0,20})?", re.I
)
_PLAIN_LIST_RE = re.compile(
    r"(?P<start>(?:\b(?:(?:gồm|có|với|tiêu đề)\s+(?:\w+\s+){0,3}?cột(?:\s+(?:sau|gồm|là))*|(?<!phần )tiêu đề(?:\s+(?:là|gồm))?"
    r"|header(?:\s+(?:row|line))?|columns|cột(?=:))|(?<=[:(])\s*(?:các\s+)?cột)\s*:?\s+)"
    r"(?P<list>(?:[^`.;\n()]|\([^()\n]*\))+)", re.I
)
_ONE_COLUMN_RE = re.compile(
    r"\b(?:tiêu đề|header|(?:gồm|chỉ có|có đúng|đúng) (?:một|1) cột|cột duy nhất)(?:\s+(?:là|tên))*\s*:?\s*`([^`\n,;|]+)`"
    r"(?!\s*(?:[,|/;-]|và\b|and\b))", re.I
)
_BULLET = r"[ \t]*(?:[-*•+]|\d+[.)])[ \t]+"
_BULLET_LIST_RE = re.compile(
    rf"(?P<intro>\b(?:gồm|có|với|chứa|with|containing|contains|has)\b[^.;:\n]{{0,60}}):[*_ \t]*\n\s*?"
    rf"(?P<items>(?:{_BULLET}[^\n]+(?:\n|\Z)){{2,}})", re.I
)
_BULLET_NAME_RE = re.compile(rf"{_BULLET}(?:\*\*)?(?:`([\w .%/-]+)`|([a-z]+(?:_[a-z0-9]+)*))(?:\*\*)?(?:\s*[:(–-]\s*(.*))?")
_PROSE_RE = re.compile(
    r"\s(?:theo|lấy|từ|sắp|xếp|mỗi|trong|để|là|được|như|ở|với|không|chỉ|giống|cùng|đúng|của|trên|dưới|cho|khi|nếu|rồi)\b", re.I
)
_RULE_CLAUSE_RE = re.compile(
    r"^\W*(?:(?:các|mọi|mỗi|cột|riêng)\s+)*`?(?P<noun>\w[\w ]*?)`?\s+(?:là|dạng|ghi|theo|định dạng|viết|giữ|phải|có|để|in)\b", re.I
)
_INPUT_RE = re.compile(
    r"\bhttps?://|\b(?:API|logs?|trả về|phản hồi|response|returns?|request|nhật ký|đầu vào|(?:file|tệp|dữ liệu|bảng) (?:nguồn|gốc|cũ)"
    r"|(?:theo|dựa (?:vào|trên)|xem) (?:\w+ ){0,2}bảng|bảng (?:sau|dưới|trên))\b", re.I
)
_META_COLUMN_RE = re.compile(r"(?:tên )?(?:cột|trường|khóa|column|field|key)s?", re.I)
_DELIMITER_RE = re.compile(
    rf"\b(?:phân cách|phân tách|ngăn cách|cách nhau|ngăn)\s+(?:\w+\s+){{0,3}}?(?:(?:bằng|bởi)\s+)?(?:dấu\s+)?[{_QUOTES}(]*"
    r"(?:(?P<comma>phẩy|,)|(?P<semicolon>chấm phẩy|;)|(?P<tab>tab|\\t)|(?P<bar>\||gạch đứng|sổ đứng|pipe))"
    r"|(?P<commas>\bcomma[- ]separated)|(?P<semicolons>\bsemicolon)", re.I
)
_DELIMITERS = {"comma": ",", "semicolon": ";", "tab": "\t", "bar": "|", "commas": ",", "semicolons": ";"}
_DIGITS_RE = re.compile(
    r"\bsố nguyên\b|\bchỉ (?:ghi |gồm |có )?chữ số\b|\bintegers?\b"
    r"|\b(?:bỏ|không (?:có |dùng |ghi |kèm )?)\s*dấu (?:chấm|phẩy|ngăn|phân)", re.I
)
_GROUPED_RE = re.compile(
    r"^(?!.*\b(?:bỏ|không|số nguyên)\b).*\b(?:ghi|viết|định dạng|dạng|kiểu)\b.*"
    r"(?:\bngăn (?:cách )?(?:hàng )?nghìn|\d\.\d{3}\.\d{3})", re.I | re.S
)
_TEMPLATE_FILE_RE = re.compile(
    rf"({APP_DIR}/(?!output\b)[^\s{_QUOTES}]+\.csv)[{_QUOTES}]?\s+là\s+(?:file |tệp )?mẫu\b"
    rf"|\bmẫu\s+(?:(?:ở|tại|trong|là|file|tệp)\s+)*[{_QUOTES}]?({APP_DIR}/(?!output\b)[^\s{_QUOTES}]+\.csv)", re.I
)
_CODE_RE = re.compile(r"(?<![\w-])[A-Z]{1,6}[-_/]\d+(?![\w-])")
_CODE_NAME_RE = re.compile(r"`([A-Z]{2,}(?:_[A-Z]+)*)`")
_NOT_NAMED_RE = re.compile(r"\b(?:không|trừ|ngoài|khác|ví dụ|vd|chẳng hạn|đã)\b", re.I)
_LINE_KEY_RE = re.compile(r"^[ \t]*[-*•][ \t]*`([^`=\n]+=)`", re.M)


def split_sentences(text: str) -> list[str]:
    sentences: list[str] = []
    headers: list[tuple[int, str]] = []
    for line in text.splitlines():
        if not re.search(r"\w", line):
            continue
        item = re.match(r"\s*(?:[-*•+–|]|\d+[.)]|\(\w+\)|[a-zđ][.)])\s+", line)
        level = 2 * (len(line) - len(line.lstrip())) + bool(item)
        headers = [header for header in headers if header[0] < level]
        body = line[item.end():].strip() if item else line.strip()
        parts = re.split(r"(?<=[.!?;])\s+", body)
        parts[0] = " ".join([header for _, header in headers] + [parts[0]])
        sentences += parts
        if body.endswith((":", ":**")):
            headers.append((level, body.rstrip("*: ")))
    return sentences


def find_requested_places(text: str) -> dict[str, object]:
    places = [match[0].rstrip(".:") for match in _PLACE_RE.finditer(text)]
    roots = (OUTPUT_DIR, f"{OUTPUT_DIR}/")
    opened = [s for s in split_sentences(text)
              if _FILE_SERIES_RE.search(s) or any(match[0].rstrip(".:") in roots for match in _PLACE_RE.finditer(s))]
    return {
        "asked": sorted({place for place in places if place not in roots}),
        "open_output": any(place in roots for place in places) or bool(_FILE_SERIES_RE.search(text)),
        "open_copies": any(map(_KEEPS_FILES_RE.search, opened)),
        "mentioned": sorted(set(re.findall(_FILE_NAME, text)))[:200],
    }


def find_blank_answers(text: str) -> list[object]:
    found = []
    for sample in _BLANK_ANSWER_RE.findall(text):
        try:
            found.append(json.loads(sample))
        except ValueError:
            pass
    return found


def is_required(sentence: str, start: int, end: int, *, example: bool = True) -> bool:
    before = re.sub(rf"[\s{_QUOTES}(\[*]+$", " ", re.sub(r"\([^()]*\)", " ", sentence[:start]))
    if example and _EXAMPLE_RE.search(before) or _NOT_GRADED_RE.search(sentence):
        return False
    conditional = _IF_BEFORE_RE.search(before) or _IF_AFTER_RE.search(sentence[end:])
    return not conditional or bool(re.search(r"\bvẫn\b", sentence))


def find_output_paths(*texts: str) -> list[str]:
    paths = []
    for sentence in (sentence for text in texts for sentence in split_sentences(text or "")):
        for pattern in (_OUTPUT_PATH_RE, _OUTPUT_FOLDER_RE):
            for match in pattern.finditer(sentence):
                optional = pattern is _OUTPUT_FOLDER_RE and _THEN_RE.search(sentence[: match.start()])
                if not optional and not _TEMPLATE_RE.search(match[0]) and is_required(sentence, *match.span()):
                    paths.append(match[0])
    return list(dict.fromkeys(paths))


def find_output_folders(text: str) -> list[str]:
    found = [m[1] for s in split_sentences(text) for m in _OUTPUT_TEMPLATE_RE.finditer(s) if is_required(s, *m.span())]
    return list(dict.fromkeys(found))


def find_output_names(text: str) -> list[str]:
    if not _OUTPUT_ROOT_RE.search(text):
        return []
    names = []
    for sentence in split_sentences(text):
        in_output = _OUTPUT_ROOT_RE.search(sentence)
        for match in _FILE_NAME_RE.finditer(sentence):
            before = sentence[: match.start()].rstrip(_QUOTES) + " "
            if _READ_BEFORE_RE.search(before) or not (in_output or _WRITE_BEFORE_RE.search(before)):
                continue
            around = sentence[max(0, match.start() - 6) : match.end() + 6]
            if not _TEMPLATE_RE.search(around) and is_required(sentence, *match.span()):
                names.append(match[0])
    return list(dict.fromkeys(names))


def letters(text: str) -> str:
    text = unicodedata.normalize("NFD", text.lower()).replace("đ", "d")
    return re.sub(r"[\W_\u0300-\u036f]+", "", text)


def is_same_thing(thing: str, path: str) -> bool:
    thing, name = letters(thing), letters(re.sub(r"\.\w+$", "", path.rpartition("/")[2]))
    return min(len(thing), len(name)) > 4 and (thing in name or name in thing)


def is_inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder + "/")


def find_read_only_dirs(text: str) -> list[str]:
    text = _QUOTED_PATH_RE.sub(lambda m: m[0].replace(" ", "\0"), text)
    text = re.sub(f"[{_QUOTES}]", "", text)
    named, implied, sources, edited, previous = [], [], [], [], []
    nouns, banned, all_sources = [], [], False
    for sentence in split_sentences(text):
        paths, free = [], []
        for match in _SOURCE_PATH_RE.finditer(sentence):
            path, *wildcard = re.split(r"[*?{]", match[0].replace("\0", " ").rstrip(".!"))
            paths.append((path.rpartition("/")[0] if wildcard else path).rstrip("/"))
        sentence = _SOURCE_PATH_RE.sub(lambda m: "PATH" + "." * m[0].endswith((".", "!")), sentence)
        if _ONLY_OUTPUT_RE.search(sentence):
            named.append(APP_DIR)
        exact = not _EXCEPT_RE.search(sentence)
        spots = [spot.start() for spot in re.finditer("PATH", sentence)]
        for path, spot in zip(paths, spots):
            before = re.sub(r"[\s(,]+$", " ", sentence[:spot].replace("PATH,", "PATH"))
            nouns.append((_BEFORE_PATH_RE.sub("", before).lower(), path))
            if exact and _LOCKED_BEFORE_RE.search(before):
                named.append(path)
            elif _EDIT_RE.search(_NOT_EDIT_RE.sub(" ", _CLAUSE_RE.split(before)[-1])):
                edited.append(path)
            else:
                free.append(path)
        elsewhere = paths or _OUTPUT_RE.search(sentence) or "bản sao" in sentence.lower()
        if not elsewhere and _THIS_RE.search(sentence) and _EDIT_RE.search(_NOT_EDIT_RE.sub(" ", sentence)):
            edited += previous
        for lock in _LOCKED_RE.finditer(sentence) if exact else ():
            subject = re.split(r"[,;:()]", sentence[: lock.start()])[-1]
            clause, seen = f"{subject} {lock[0]}", [path for path, spot in zip(paths, spots) if spot < lock.start()]
            if "PATH" in lock[0]:
                continue
            if _ORIGINAL_RE.search(sentence if lock["read"] else clause):
                implied += free
                all_sources = all_sources or not paths
            elif _THIS_RE.search(lock[0]) and seen:
                named += seen if _MANY_RE.search(lock[0]) else seen[-1:]
            elif paths:
                implied += free if lock["read"] or _LINK_RE.fullmatch(subject.rpartition("PATH")[2].strip()) else []
            elif _THIS_RE.search(clause):
                implied += previous
            else:
                banned.append(_LINK_RE.sub(" ", subject, count=1))
        banned += [thing.strip().lower() for thing in _BANNED_THING_RE.findall(sentence) if exact]
        sources += free
        previous = paths or previous
    implied += sources if all_sources else []
    for thing in map(str.strip, banned):
        implied += [path for noun, path in nouns if len(thing) > 4 and (noun.endswith(thing) or is_same_thing(thing, path))]
    if _IN_PLACE_RE.search(_NOT_EDIT_RE.sub(" ", text)):
        implied = []
    locked = named + [path for path in implied if not any(is_inside(path, e) or is_inside(e, path) for e in edited)]
    locked = [path for path in dict.fromkeys(locked) if "/." not in path]
    return [path for path in locked if not any(path != other and is_inside(path, other) for other in locked)]


def is_about_source(sentence: str) -> bool:
    if _OUTPUT_RE.search(sentence) or re.search(rf"\b{_WRITE}\b", sentence, re.I):
        return False
    return bool(_SOURCE_PATH_RE.search(sentence) or _ORIGINAL_RE.search(sentence))


def find_bom_rule(text: str) -> bool | None:
    rules = set()
    for sentence in split_sentences(text):
        if is_about_source(sentence):
            continue
        for clause in _BOM_CLAUSE_RE.split(sentence):
            for match in _BOM_RE.finditer(clause):
                if not _OLD_FILE_RE.search(clause[: match.start()]) and _BOM_WORDS_RE.search(clause):
                    rules.add(not match[1])
    return rules.pop() if len(rules) == 1 else None


def wants_formulas(sentence: str) -> bool:
    found = [match for match in _FORMULA_RE.finditer(sentence) if not _OPTION_BEFORE_RE.search(sentence[: match.start()])]
    return bool(found) and not _NO_FORMULA_RE.search(sentence)


def find_pattern(sample: str) -> dict[str, str]:
    sample = sample.strip("<> ")
    code = _SAMPLE_CODE_RE.fullmatch(sample)
    if _DATE_SAMPLE_RE.fullmatch(sample):
        like = re.sub(r"hh|[ymdhs\d]", lambda m: r"\d{2,4}" if m[0].lower() == "hh" else r"\d", re.escape(sample), flags=re.I)
        return {"form": sample, "like": like}
    return {"form": sample, "like": code[1] + ".+"} if code else {}


def find_name_sample(sample: str) -> dict[str, str]:
    match = _SAMPLE_NAME_RE.fullmatch(sample)
    return {"sample": f"<{match[1][:60]}>"} if match else {}


def merge_shapes(shapes: list[dict[str, object]]) -> dict[str, object]:
    nested = [shape for shape in shapes if "keys" in shape or "items" in shape]
    if len(shapes) == 1 and shapes[0].get("types") == "z":
        return {}
    if len(shapes) == 1 or nested:
        return {**(nested or shapes)[0], **({"null": True} if 0 < len(nested) < len(shapes) else {})}
    samples = [str(shape.get("sample", "")) for shape in shapes]
    named = {"sample": samples[0]} if samples[0] and len({sample[:3].lower() for sample in samples}) == 1 else {}
    if not all("types" in shape for shape in shapes):
        return named
    texts = [shape for shape in shapes if "text" in shape]
    merged: dict[str, object] = {"types": "".join(sorted({kind for shape in shapes for kind in shape["types"]})), **named}
    if len(texts) > 1 and all(shape["text"] for shape in texts):
        merged["choices"] = [shape["text"] for shape in texts]
    elif len(texts) == 1:
        merged.update({key: value for key, value in texts[0].items() if key in ("form", "like")})
    return merged


def is_map(keys: dict[str, object], example: bool) -> bool:
    named = all(re.fullmatch(r"[a-z]\w*", key, re.ASCII) for key in keys)
    alike = len(keys) > 1 and len({re.sub(r'(?:, )?"(?:text|sample)": "[^"]*"', "", json.dumps(shape)) for shape in keys.values()}) == 1
    return alike and (example or not named) or example and not named


def read_json_shape(text: str, example: bool = False) -> dict[str, object] | None:
    tokens, position = [], 0
    while position < len(text):
        match = _JSON_TOKEN_RE.match(text, position)
        if not match:
            return None
        position = match.end()
        if match.lastgroup:
            tokens.append((match.lastgroup, match[match.lastgroup]))
    tokens.reverse()

    def take(mark: str) -> bool:
        return tokens[-1] == ("mark", mark) and bool(tokens.pop())

    def read_value() -> dict[str, object]:
        shapes = [read_one()]
        while tokens and take("|"):
            shapes.append(read_one())
        return merge_shapes(shapes)

    def read_one() -> dict[str, object]:
        if take("["):
            items = []
            while not take("]"):
                if tokens[-1][0] == "more" or tokens[-1] == ("mark", ","):
                    tokens.pop()
                else:
                    items.append(read_value())
            merged = merge_shapes(items) if items else {}
            return {"items": {key: value for key, value in merged.items() if key != "choices" or len(items) == 1}}
        if take("{"):
            shape: dict[str, object] = {"keys": {}}
            while not take("}"):
                kind, token = tokens.pop()
                if kind == "more" or token == ",":
                    continue
                if kind not in ("text", "blank") or not take(":"):
                    raise ValueError(token)
                name = json.loads(token) if kind == "text" else token
                if _SAMPLE_KEY_RE.search(name):
                    shape["other"] = {**find_pattern(name), **find_name_sample(name), "value": read_value()}
                else:
                    shape["keys"][name] = read_value()
            if is_map(shape["keys"], example):
                shape = {"keys": {}, "other": {"value": next(iter(shape["keys"].values()))}}
            return shape
        kind, token = tokens.pop()
        if kind == "text":
            sample = json.loads(token)
            is_blank = _SAMPLE_TEXT_RE.search(sample) or not sample.strip()
            types = "sz" if "null" in sample else "s"
            return {"types": types, "text": "" if is_blank else sample, **find_pattern(sample), **find_name_sample(sample)}
        if kind == "blank" and re.match(r"<\s*(?:số|tổng)\b(?!.*\b(?:mã|hiệu|hóa đơn|điện thoại|tài khoản)\b)", token, re.I):
            return {"types": "nz" if "null" in token else "n"}
        if kind in ("number", "bool", "null"):
            return {"types": {"number": "n", "bool": "b", "null": "z"}[kind]}
        if kind in ("blank", "more"):
            return find_name_sample(token)
        raise ValueError(token)

    def without_samples(shape: dict[str, object]) -> dict[str, object]:
        return {key: value for key, value in shape.items() if key != "text" or not isinstance(shape.get("types"), str)}

    try:
        shape = json.dumps(read_value())
    except (IndexError, ValueError):
        return None
    return None if tokens else json.loads(shape, object_hook=without_samples)


def find_json_ends(text: str, start: int) -> dict[int, int]:
    ends: dict[int, int] = {}
    opened: list[int] = []
    for match in _JSON_PART_RE.finditer(text, start):
        if match[0] in "{[":
            opened.append(match.start())
            ends[match.start()] = match.end()
        elif match[0] in "}]":
            ends[opened.pop()] = match.end()
        if not opened:
            break
    return ends


def read_rule(description: str) -> dict[str, object]:
    rule: dict[str, object] = {}
    dates = _DATE_SHAPE_RE.findall(description)
    if len(dates) == 1:
        rule.update(find_pattern(dates[0]))
    elif not dates and re.search(r"\bsố nguyên\b", description, re.I):
        rule.update(form="1250000", like=r"-?\d+")
    if re.search(r"số 0 (?:(?:ở|đứng|phía|bên) )*(?:đầu|trước)|leading zeros?", description, re.I):
        rule["zeros"] = True
    names = _CODE_NAME_RE.findall(description)
    if len(names) > 1 and not re.search(r"\b(?:ví dụ|vd|chẳng hạn)\b|\.{3}|…", description, re.I):
        rule["choices"] = names
    return rule


def read_note(note: str) -> dict[str, object]:
    types = "".join(kind for kind, words in _NOTE_TYPES.items() if re.search(rf"\b(?:{words})\b", note, re.I))
    if _NESTED_RE.search(note):
        return {}
    dates = _DATE_SHAPE_RE.findall(note)
    if len(dates) == 1 and "n" not in types:
        return {"types": "sz" if "z" in types else "s", **find_pattern(dates[0])}
    choices = read_rule(note).get("choices") if types.strip("sz") == "" else None
    if choices:
        return {"types": "sz" if "z" in types else "s", "choices": choices}
    return {"types": types} if types.strip("z") else {}


def find_description(name: str, text: str) -> str:
    marks = rf"[{_QUOTES}*]*"
    match = re.search(rf"^[ \t]*[-*•+][ \t]+{marks}{re.escape(name)}{marks}[ \t]*[:=–-][ \t]*(.+)$", text, re.M | re.I)
    if match:
        return match[1]
    nouns = {noun for noun in (letters(name), letters(re.split(r"[_ ]", name)[0])) if len(noun) > 2}
    for clause in re.split(r"[,;.\n]", text):
        rule = _RULE_CLAUSE_RE.search(clause)
        if rule and (letters(rule["noun"]) in nouns or f"`{name}`" in rule[0]) and read_rule(clause):
            return clause
    return ""


def quote_columns(text: str) -> str:
    def is_title(name: str) -> bool:
        is_name = name[:1].isupper() and len(name) <= 40 and not re.fullmatch(r"[A-Z]\d*", name) and not _PROSE_RE.search(name)
        return is_name or bool(re.fullmatch(r"[a-z][a-z0-9_]+", name))

    def quote(match: re.Match[str]) -> str:
        parts = re.split(r",(?![^()]*\))\s*(?:(?:và|and)\s+)?|\s+(?:và|and)\s+(?![^()]*\))", match["list"])
        parts = [re.fullmatch(r"(.*?)(\s*\([^()]*\))?", part.strip()) for part in parts]
        names = [part[1] for part in parts]
        if len(names) < (2 if any("_" in name for name in names) else 3) or not all(map(is_title, names)):
            return match[0]
        start = match["start"] if re.search(r"\bcột\b", match["start"], re.I) else "gồm các cột: "
        return start + ", ".join(f"`{part[1]}`{part[2] or ''}" for part in parts)

    return _PLAIN_LIST_RE.sub(quote, text)


def join_bullets(text: str) -> str:
    def join(match: re.Match[str]) -> str:
        items = [_BULLET_NAME_RE.fullmatch(line.rstrip()) for line in match["items"].splitlines()]
        if not all(items):
            return match[0]
        notes = [(item[1] or item[2], re.sub(r"[()]", " ", item[3] or "")) for item in items]
        return match["intro"] + ": " + ", ".join(f"`{name}` ({note})" for name, note in notes) + "\n"

    return _BULLET_LIST_RE.sub(join, text)


def add_named_records(shape: object, text: str) -> None:
    for value in shape.values() if isinstance(shape, dict) else ():
        add_named_records(value, text)
    if isinstance(shape, dict) and isinstance(shape.get("like"), str) and "keys" in shape.get("value", {}):
        found = [code for s in split_sentences(text) if not _NOT_NAMED_RE.search(s) for code in _CODE_RE.findall(s)]
        shape["named"] = [code for code in dict.fromkeys(found) if re.fullmatch(shape["like"], code)]


def is_about_input(text: str) -> bool:
    sentences = re.split(r"[.;!?]\s+|\n+", text.strip())
    return len(sentences) > 1 and bool(_SOURCE_PATH_RE.search(sentences[-1]) or _INPUT_RE.search(sentences[-1]))


def allow_records(shape: dict[str, object], words: str) -> dict[str, object]:
    is_flat = not any("keys" in value or "items" in value for value in shape.get("keys", {}).values())
    if shape.get("keys") and "other" not in shape and (_EACH_RE.search(words) or is_flat and _LIST_RE.search(words)):
        return {**shape, "many": True}
    return shape


def read_table_shape(rows: list[list[str]], path: str) -> dict[str, object]:
    header, body = rows[0], rows[1:]
    if _META_COLUMN_RE.fullmatch(header[0]):
        rules = {row[0]: read_rule(" ".join(row[1:])) for row in body}
        if path.endswith(".json"):
            return {"json": {"keys": {row[0]: read_note(" ".join(row[1:])) for row in body}}}
        return {"header": list(rules), "rules": rules}
    if len(header) == 2 and len(body) > 1 and all(re.fullmatch(r"\w+", row[0]) for row in body):
        return {"header": header, "rows": {row[0]: read_rule(" ".join(row[1:])) for row in body}}
    return {"header": header, "rules": {name: read_rule(cell) for name, cell in zip(header, body[0])} if body else {}}


def find_named_columns(text: str) -> dict[str, dict[str, object]]:
    for match in _NAMED_COLUMNS_RE.finditer(text):
        if is_about_input(text[: match.end("before")]) or _AFTER_SOURCE_RE.search(text[: match.end("before")]):
            continue
        if _MORE_COLUMNS_RE.search(match["between"]):
            continue
        before, names = match["before"], dict(re.findall(r"`([^`\n]+)`(?:\s*\(([^()\n]*)\))?", match["names"]))
        last_word = (before.split() or [""])[-1].lower()
        count = _COUNTS.get(last_word) or int(last_word if last_word.isdecimal() else len(names))
        if count == len(names) and _ALL_COLUMNS_RE.search(before) and not _SOME_COLUMNS_RE.search(before):
            return {name: read_rule(note) for name, note in names.items()}
    return {}


def find_named_keys(text: str) -> re.Match[str] | None:
    for match in _NAMED_KEYS_RE.finditer(text):
        if not is_about_input(text[: match.start("names")]) and not _AFTER_SOURCE_RE.search(text[: match.start()]):
            return match
    return None


def read_formats(text: str) -> dict[str, dict[str, object]]:
    formats: dict[str, dict[str, object]] = {}
    bare = any(_NO_HEADER_RE.search(sentence) and not is_about_source(sentence) for sentence in split_sentences(text))
    paths: list[str] = []
    ends: dict[int, int] = {}
    start = position = 0
    lead = ""
    while match := _FORMAT_RE.search(text, position):
        if match["raw"] and match.start() not in ends:
            ends.update(find_json_ends(text, match.start()))
        position = ends[match.start()] if match["raw"] else match.end()
        found = _OUTPUT_PATH_RE.search(match[0]) if match["path"] or match["code"] or match["quote"] else None
        if found:
            paths = paths * bool(_JOINED_RE.fullmatch(text[start : match.start()])) + [found[0]]
            start, lead = position, re.split(r"[.;!?]\s|\n", text[: match.start()])[-1]
            continue
        near = text[start : match.start()]
        raw = text[match.start() : position] if match["raw"] else ""
        sample = (match["block"] or match["code"] or match["quote"] or raw).strip()
        is_json = sample[:1] in ("{", "[")
        kinds = (".json", ".jsonl") if is_json else (".csv", ".xlsx", ".json") if match["table"] else (".csv",)
        fitting = [path for path in dict.fromkeys(paths) if path.endswith(kinds)]
        if len(fitting) != 1 or len(near) > 900 or is_about_input(near):
            continue
        path = fitting[0]
        shape: dict[str, object] = {}
        first_line = sample.split("\n")[0].strip()
        is_example = bool(_EXAMPLE_RE.search(near.rstrip(" :\n`") + " "))
        is_element = match["code"] and _ELEMENT_BEFORE_RE.fullmatch(near)
        is_below = re.fullmatch(r"[^.;!?\n]*:[ \t]*\n\s*", near)
        if is_json and (match["block"] or is_element or is_below or _SAMPLE_BEFORE_RE.fullmatch(near)):
            shape = {"json": read_json_shape(sample, is_example)}
        elif match["table"]:
            rows = [[re.sub(r"[`*]", "", cell).strip() for cell in line.strip().strip("|").split("|")]
                    for line in match["table"].splitlines()]
            title = near.strip().rpartition("\n")[2]
            is_layout = _COLUMNS_RE.search(title) or not re.search(r"\w", title) and len(rows) == 3
            if is_layout and all(re.fullmatch(r":?-+:?", cell) for cell in rows[1]):
                shape = read_table_shape(rows[:1] + rows[2:], path)
        elif _HEADER_RE.fullmatch(first_line):
            if _HEADER_BEFORE_RE.search(near) or match["block"] and not is_example:
                shape = {"header": [name.strip() for name in re.split(r"[,;|\t]", first_line)]}
                shape["separator"] = max(",;\t|", key=first_line.count)
                formats.get(path, {}).pop("header", None)
        if shape.get("json"):
            shape["json"] = allow_records(shape["json"], lead + near)
            if path.endswith(".jsonl") or "many" in shape["json"] and _LIST_FILE_RE.search(near) and _EACH_RE.search(near):
                shape["json"] = {"items": shape["json"]}
        known = formats.get(path, {})
        if shape.get("json") and known.get("json", shape["json"]) != shape["json"] and not is_example:
            known["json"] = shape["json"] = None
        formats[path] = {**{key: value for key, value in shape.items() if value}, **known}
    for match in _OUTPUT_PATH_RE.finditer(text):
        shape, rest = formats.setdefault(match[0], {}), text[match.end() : match.end() + 900]
        others = [m.start() for m in _OUTPUT_PATH_RE.finditer(rest) if m[0] != match[0] and m[0][-4:] == match[0][-4:]]
        rest = rest[: min(others, default=len(rest))]
        listed = join_bullets(rest)
        columns, keys, lines = find_named_columns(rest), find_named_keys(listed), _LINE_KEY_RE.findall(rest)
        if "header" not in shape:
            columns = columns or find_named_columns(quote_columns(listed))
        one, choices = _ONE_COLUMN_RE.search(rest), _VALUE_CHOICES_RE.search(rest)
        if match[0].endswith(".csv") and not columns and "header" not in shape and one:
            shape["header"] = [one[1].strip()]
        elif match[0].endswith((".csv", ".xlsx")) and columns and shape.get("header", list(columns)) != list(columns):
            shape = formats[match[0]] = {}
        elif match[0].endswith((".csv", ".xlsx")) and "header" not in shape and columns:
            shape["header"], shape["rules"] = list(columns), {name: rule for name, rule in columns.items() if rule}
        elif match[0].endswith((".json", ".jsonl")) and "json" not in shape and keys:
            names = {name: read_note(note) for name, note in _KEY_NOTE_RE.findall(keys["names"])}
            if all(name[0].islower() for name in names):
                near = listed[: keys.start("names")]
                words, is_whole = re.split(r"[.;!?]\s|\n", text[: match.start()])[-1] + near, "`" not in listed[1 : keys.start()]
                is_list = is_whole and (keys["list"] or _LIST_FILE_RE.search(near) and _EACH_RE.search(near))
                shape["json"] = {"keys": names, "many": True} if keys["one"] else allow_records({"keys": names}, words)
                if is_list or match[0].endswith(".jsonl"):
                    shape["json"] = {"items": {"keys": names}}
                elif keys["one"] and is_whole and _VALUES_ARE_RE.search(words):
                    shape["json"] = {"keys": {}, "other": {"value": {"keys": names}}}
        elif match[0].endswith(".json") and "json" not in shape and _ARRAY_FILE_RE.match(rest):
            shape["json"] = {"items": {}}
        elif match[0].endswith(".json") and "json" not in shape and choices and "`" not in rest[1 : choices.start()]:
            shape["json"] = {"keys": {}, "other": {"value": {"types": "s", "choices": re.findall("`([^`]+)`", choices[1])}}}
        elif match[0].endswith(".txt") and lines:
            shape["lines"] = lines
        if bare and not match[0].endswith(".csv"):
            shape.pop("header", None)
        if match[0].endswith(".csv"):
            shape["bare"] = bare
            delimiter, template = _DELIMITER_RE.search(rest[:200]), _TEMPLATE_FILE_RE.search(text)
            if delimiter:
                shape["separator"] = _DELIMITERS[delimiter.lastgroup]
            elif "header" not in shape:
                shape.pop("separator", None)
            if template and "header" not in shape:
                shape["template"] = template[1] or template[2]
            described = {name: read_rule(find_description(name, rest)) for name in shape.get("header", [])}
            shape["rules"] = {name: rule for name, rule in {**described, **shape.get("rules", {})}.items() if rule}
        add_named_records(shape.get("json"), re.sub(r"```.*?```", "", text, flags=re.S))
    formats = {path: {key: value for key, value in shape.items() if value} for path, shape in formats.items()}
    return {path: shape for path, shape in formats.items() if shape}


def read_areas(text: str) -> list[str]:
    clauses = re.split(r"[.;\n]", text)
    lists = [found for pattern in (_FILLED_AREA_RE, _INTO_AREA_RE, _AREA_THEN_RE) for found in pattern.findall(text)]
    lists += [found for clause in clauses if _WRITES_RE.search(clause) for found in _AREA_RE.findall(clause)]
    areas = []
    for first, last, left, right, top, bottom in _AREA_PART_RE.findall(" , ".join(lists or _AREA_RE.findall(text))):
        first, last = first or left + top, last or (right or top and left) + bottom
        areas.append(f"{first}:{last}" if last else first)
    return list(dict.fromkeys(areas))


def find_requests(pattern: re.Pattern[str], text: str) -> list[re.Match[str]]:
    places = [(match, match.start(match.lastindex or 0)) for match in pattern.finditer(text)]
    return [match for match, start in places if not _FORBIDS_RE.search(text, max(0, start - 80), start)]


def read_number_words(text: str) -> str:
    places = [match.start() for match in find_requests(_NUMBERS_RE, text)][:8]
    return " | ".join(re.split(r"[.,;:()\n]", text[max(0, place - 100) : place])[-1].lower() for place in places)


def read_workbook_rules(text: str) -> dict[str, object]:
    plain_text = _NOT_EDIT_RE.sub(" ", re.sub(r"(?i)\bdo not \w+|\*\*", " ", text))
    area_text = _QUOTED_AREA_RE.sub(r"\1", plain_text)
    areas = read_areas(area_text) if _LOCKED_CELLS_RE.search(text) else []
    locked_cells = bool(_LOCKED_CELLS_RE.search(text)) and len(areas) <= MAX_AREAS and not _MOVED_CELLS_RE.search(plain_text)
    edits = [clause for clause in re.split(r"[.;\n]", area_text)
             if (_WRITES_RE.search(clause) or _REWRITE_RE.search(clause)) and not re.search(rf"{_AREAS}|[Bb]ộ chấm", clause)]
    sheets = []
    for sentence in split_sentences(text):
        output = _OUTPUT_PATH_RE.search(sentence)
        if output and output[0].endswith(".xlsx"):
            rest = sentence[output.end() :]
            sheets += [sheet[1] for sheet in _SHEET_NAME_RE.finditer(rest) if not _SOURCE_SHEET_RE.search(rest, 0, sheet.start())]
    return {
        "sheets": list(dict.fromkeys(sheets)),
        "same_sheets": bool(_SAME_SHEETS_RE.search(text)),
        "keep_sheets": bool(_KEEP_SHEETS_RE.search(text)),
        "moved_sheets": bool(_MOVED_SHEETS_RE.search(plain_text)),
        "locked_cells": locked_cells,
        "locked_sheets": [banned or kept for banned, kept in _LOCKED_SHEET_RE.findall(text)],
        "rewrites": bool(_REWRITE_RE.search(plain_text)),
        "areas": areas if locked_cells else [],
        "edits": " ".join(" ".join(edits).lower().replace("giá trị", " ").split())[:MAX_EDIT_CHARS] if locked_cells else "",
        "new_rows": bool(_NEW_ROWS_RE.search(re.sub(_AREAS, " ", area_text))),
        "new_columns": bool(_NEW_COLUMNS_RE.search(area_text)),
        "recalculated": bool(_RECALCULATED_RE.search(text)),
        "stored": bool(find_requests(_STORED_RE, text)),
        "numbers": bool(find_requests(_NUMBERS_RE, text.replace("*", ""))),
        "number_words": read_number_words(text.replace("*", "")),
        "dates": bool(find_requests(_DATES_RE, text)),
    }


def find_skipped_checks(text: str) -> list[str]:
    sentences = split_sentences(text)
    outputs = [(s[output.start() :], after) for s, after in zip(sentences, [*sentences[1:], ""]) if (output := _OUTPUT_RE.search(s))]
    text = _APP_PATH_RE.sub(" ", text.replace("*", ""))
    skipped = [code for code, pattern in _ASKED_RES.items() if find_requests(pattern, text)]
    if any(find_requests(_AS_TEXT_RE, clause) and not _CODE_WORD_RE.search(clause) for clause in re.split(r"[.;\n]", text)):
        skipped += ["NUMBERS_AS_TEXT"] * (not _NUMBERS_RE.search(text)) + ["DATES_AS_TEXT"] * (not _DATES_RE.search(text))
    if any(_LATE_HEADER_RE.search(f"{sentence} {after}") for sentence, after in outputs):
        skipped += ["HEADER_DIFFERS", "UNEVEN_CSV"]
    if any(find_requests(_OTHER_ENCODING_RE, sentence) for sentence, _ in outputs) and not re.search(r"\bUTF-?8\b|\bunicode\b", text, re.I):
        skipped.append("NOT_UTF8")
    return skipped


def find_web_app(text: str) -> str:
    address = re.search(r"https?://(?!gui\.)[\w-]+\.local(?::\d+)?", text)
    return address[0] if address and SESSION_FILE in text else ""


def read_task(instruction: str, summary: str) -> dict[str, object]:
    text = unicodedata.normalize("NFC", instruction)
    if len(text) > MAX_TASK_CHARS:
        text = f"{text[: MAX_TASK_CHARS // 2]}\n{text[-MAX_TASK_CHARS // 2 :]}"
    sentences = split_sentences(text)
    expected = find_output_paths(text)
    claimed = find_output_paths(*(s for s in split_sentences(summary) if not _REMOVED_RE.search(s)))
    return {
        "expected": expected,
        "claimed": [path for path in claimed if path not in expected],
        **find_requested_places(text),
        "blank_answers": find_blank_answers(text),
        "web": find_web_app(text),
        "names": find_output_names(text),
        "folders": find_output_folders(text),
        "copies": [folder for s in sentences if _SAME_NAMES_RE.search(s) for folder in _OUTPUT_FOLDER_RE.findall(s)],
        "read_only": find_read_only_dirs(text),
        "wants_output": any(is_required(s, *m.span(), example=False) for s in sentences for m in _OUTPUT_RE.finditer(s)),
        "bom": find_bom_rule(text),
        "formulas": any(map(wants_formulas, sentences)),
        "formats": read_formats(text),
        "workbook": read_workbook_rules(text),
        "delimiters": sorted({_DELIMITERS[match.lastgroup] for match in _DELIMITER_RE.finditer(text)}),
        "digits": bool(_DIGITS_RE.search(text)) and not any(map(_GROUPED_RE.search, sentences)),
        "decimals": bool(_DECIMALS_RE.search(_NO_DECIMALS_RE.sub(" ", text))),
        "utf8": bool(re.search(r"\bUTF-?8\b", text, re.I)),
        "empty_files": bool(find_requests(_EMPTY_FILE_RE, text)),
        "typed": sorted({match[1] for match in find_requests(_TYPED_RE, re.sub("[*`]", "", text))}),
        "skipped": find_skipped_checks(text),
        "allowed": sorted({mark[0].lower() for mark in find_requests(_EMPTY_MARK_RE, text)}),
        "quoted": ([""] if re.search(r"\b(?:trống|rỗng|empty|blank)\b", text, re.I) else [])
        + sorted({quote for quote in re.findall(r"[`\"“]([^`\"”\n]{2,40})[`\"”]", text) if "/" not in quote})[:80],
    }


def build_verify_command(config: dict[str, object]) -> str:
    data = base64.b85encode(zlib.compress(json.dumps(config).encode(), 9)).decode()
    return f"python3 -c {packed(VERIFY_PY)} '{data}'"


def _trim(value: object, items: int, chars: int) -> object:
    if isinstance(value, dict):
        kept = {key[:MAX_KEY_CHARS]: _trim(item, items, chars) for key, item in list(value.items())[:items]}
        return kept | {"...": f"+{len(value) - items} more"} if len(value) > items else kept
    if isinstance(value, list):
        return [_trim(item, items, chars) for item in value[:items]] + [f"... +{len(value) - items} more"] * (len(value) > items)
    return f"{value[:chars]}…" if isinstance(value, str) and len(value) > chars else value


def build_f_hard(result: dict[str, object], accepted: bool, completed: bool) -> dict[str, object]:
    facts = result.get("facts", {})
    names = ("files", "file_count", "schema", "row_counts", "excel_diff", "read_only_diff")
    f_hard = {
        "accepted": accepted,
        "check_completed": completed,
        "errors": result.get("errors", []),
        "warnings": result.get("warnings", []),
        **{name: facts[name] for name in (*names, "preview") if name in facts},
    }
    short: dict[str, object] = f_hard
    for items, chars in ((30, 400), (20, 250), (12, 160), (8, 100), (4, 60)):
        short = {name: _trim(value, items, chars) for name, value in f_hard.items()}
        if len(json.dumps(short, ensure_ascii=False)) <= MAX_F_HARD_CHARS:
            return short
    for name in ("preview", "schema", "excel_diff", "row_counts"):
        short.pop(name, None)
        if len(json.dumps(short, ensure_ascii=False)) <= MAX_F_HARD_CHARS:
            break
    return short


class OutputVerifier:
    def __init__(self, *, always_confirm: bool = False) -> None:
        self.always_confirm = always_confirm
        self._started = time.monotonic()
        self._held = 0

    async def verify_outputs(
        self,
        env: EnvAdapter,
        summary: str,
        read_only_dirs: tuple[str, ...] = (),
        *,
        instruction: str = "",
    ) -> ToolResult:
        try:
            task = read_task(instruction or "", summary or "")
        except Exception:
            task = read_task("", summary or "")
        read_only = list(read_only_dirs) or task["read_only"]
        config = {
            **task,
            "app": APP_DIR,
            "output": OUTPUT_DIR,
            "state": STATE_DIR,
            "sent": f"{WEBDOC_DIR}/{SENT_FILE}",
            "read_only": read_only,
            "confirm": self.always_confirm,
            "holds": MAX_HOLDS,
            "held": self._held,
            "elapsed": round(time.monotonic() - self._started),
            "codes": CODE_PATTERNS,
            "budget": TIME_BUDGET_SEC,
        }
        res = await exec_with_timeout(env, build_verify_command(config), VERIFY_TIMEOUT_SEC)

        stdout = res.stdout or ""
        report, found, raw_result = stdout.rpartition("\nRESULT=")
        if not found:
            report = stdout
        result: dict[str, object] = {}
        parsed_ok = False
        if found:
            try:
                parsed = json.loads(raw_result)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict) and {"errors", "warnings", "unchecked", "facts"}.issubset(parsed):
                result = parsed
                parsed_ok = True
        completed = not res.timed_out and res.exit_code in (0, 2) and parsed_ok
        ok = res.exit_code != 2 or res.timed_out
        self._held += not ok

        parts = [f"[finish_verify ok={ok}]", report.strip()]
        if not ok:
            parts.append(
                "Chưa kết thúc. Hãy sửa các lỗi (!), đối chiếu các mục (?) và nội dung file ở trên với đề bài. "
                "Điều gì đúng với yêu cầu của đề bài thì giữ nguyên. Sau đó gọi lại finish_task: "
                "nếu không còn gì cần sửa, lần gọi này sẽ được chấp nhận."
            )
        if not completed:
            parts.append("Bộ kiểm tra tự động không chạy xong: hãy tự mở lại các file kết quả để kiểm tra.")
        if (res.stderr or "").strip():
            parts.append(f"[STDERR]\n{res.stderr.strip()[-2000:]}")
        unchecked = result.get("unchecked", read_only)
        return ToolResult(
            output=truncate_head_tail("\n".join(p for p in parts if p), MAX_REPORT_CHARS),
            is_error=not ok,
            metadata={
                "verified_ok": ok,
                "check_completed": completed,
                "summary": summary,
                "errors": result.get("errors", []),
                "warnings": result.get("warnings", []),
                "checked_dirs": [d for d in read_only if d.rstrip("/") not in unchecked],
                "unchecked_dirs": unchecked,
                "f_hard": build_f_hard(result, ok, completed),
            },
        )

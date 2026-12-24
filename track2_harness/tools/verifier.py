from __future__ import annotations

import json
import re
import shlex

from track2_harness.protocols import EnvAdapter, ToolResult, ToolSpec, truncate_head_tail
from track2_harness.tools.bootstrap import APP_DIR, OUTPUT_DIR, SCAN_PY, SOURCE_DIRS, STATE_DIR
from track2_harness.tools.shell import exec_with_timeout

VERIFY_TIMEOUT_SEC = 100
MAX_HOLDS = 2
TIME_BUDGET_SEC = 555
MAX_REPORT_CHARS = 10_000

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
    + r"""
import csv, filecmp, io, json, pathlib, posixpath, re, shutil, signal, subprocess, sys, tempfile, time, unicodedata
import xml.etree.ElementTree as ET
import zipfile

sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
csv.field_size_limit(2**31 - 1)
config = json.loads(sys.argv[1])
errors, warnings, notes, about = [], [], [], {}

MAX_ITEMS = 30
MAX_BYTES = 100 << 20
MAX_SOURCE_BYTES = 5 << 20
MAX_PREVIEW_CHARS = 3000
MIN_SECONDS_FOR_REVIEW = 90
TEXT_TYPES = {".txt", ".md", ".html", ".xml", ".log", ".sql", ".ini", ".cfg", ".conf", ".yaml", ".yml", ".toml"}
MAGIC = {
    ".pdf": b"%PDF", ".png": b"\x89PNG", ".jpg": b"\xff\xd8", ".jpeg": b"\xff\xd8", ".gz": b"\x1f\x8b",
    ".zip": b"PK", ".docx": b"PK", ".pptx": b"PK", ".xlsx": b"PK", ".xlsm": b"PK",
}
NUMBER = re.compile(r"[\s\d.,:/%+-]+")
TAIL = "\u0080-\u009f\u00a1-\u00bf\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192\u02c6\u02dc\u2013-\u203a\u20ac\u2122"
MOJIBAKE = re.compile("\u00e1[\u00ba\u00bb][" + TAIL + "]|[\u00c3\u00c4\u00c6][" + TAIL + "]")
COMBINING = re.compile("[\u0300-\u036f]")


def some(items, limit=8):
    items = [str(i) for i in items]
    return ", ".join(items[:limit]) + (f", ... +{len(items) - limit} more" if len(items) > limit else "")


def seconds_left():
    try:
        started = os.path.getmtime(os.path.join(config["state"], "snapshot.json"))
    except OSError:
        return config["budget"]
    return config["budget"] - (time.time() - started)


def ends(lines, head=3, tail=1):
    hidden = len(lines) - head - tail
    return lines if hidden < 2 else lines[:head] + [f"... {hidden} more ..."] + lines[-tail:]


def brief(value):
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key}: {brief(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        more = [f"... {len(value)} items"] if len(value) > 2 else []
        return "[" + ", ".join([brief(item) for item in value[:2]] + more) + "]"
    return json.dumps(value, ensure_ascii=False)


def check_text(path, text):
    if "\ufffd" in text:
        errors.append(f"BROKEN_TEXT: {path} has {text.count(chr(0xFFFD))} replacement characters (U+FFFD), "
                      "the source was decoded with the wrong encoding")
    broken = MOJIBAKE.findall(text)
    if len(broken) >= 3:
        errors.append(f"BROKEN_TEXT: {path} looks like UTF-8 decoded as cp1252/latin-1 (e.g. {some(broken[:3])})")
    if COMBINING.search(text) and unicodedata.normalize("NFC", text) != text:
        warnings.append(f"DECOMPOSED_TEXT: {path} stores accents as separate characters, "
                        "use unicodedata.normalize('NFC', text) unless the task wants this form")


def reject_constant(name):
    raise ValueError(f"{name} is not valid JSON")


def check_json(path):
    text = path.read_text(encoding="utf-8")
    check_text(path, text)
    if path.suffix.lower() != ".json":
        for number, line in enumerate(text.splitlines(), 1):
            if line.strip():
                try:
                    json.loads(line, parse_constant=reject_constant)
                except ValueError as exc:
                    raise ValueError(f"line {number}: {exc}")
        about[path] = ends(text.splitlines())
        return
    value = json.loads(text, parse_constant=reject_constant)
    about[path] = [brief(value)]
    if value in ({}, []):
        warnings.append(f"EMPTY_JSON: {path} contains no data")


def check_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        text = f.read()
    check_text(path, text)
    first_line = text.split("\n", 1)[0]
    delimiter = max(",;\t|", key=first_line.count)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows = [(reader.line_num, row) for row in reader if any(cell.strip() for cell in row)]
    if not rows:
        errors.append(f"EMPTY_CSV: {path}")
        return
    header = rows[0][1]
    names = [cell.strip() for cell in header]
    about[path] = [f"{len(rows) - 1} rows below the header"] + ends([" | ".join(row) for _, row in rows])
    if not first_line.strip():
        errors.append(f"NO_HEADER: {path} starts with a blank line")
    elif all(NUMBER.fullmatch(name) for name in names if name):
        errors.append(f"NO_HEADER: {path} first line has only numbers: {some(names)}")
    elif "" in names:
        errors.append(f"NO_HEADER: {path} column {names.index('') + 1} has no name (pandas needs index=False)")
    elif len(set(names)) < len(names):
        warnings.append(f"DUPLICATE_HEADER: {path} {some(sorted({n for n in names if names.count(n) > 1}))}")
    uneven = [f"line {line} has {len(row)}" for line, row in rows[1:] if len(row) != len(header)]
    if uneven:
        errors.append(f"UNEVEN_CSV: {path} header has {len(header)} columns but {some(uneven)} "
                      f"(quote values that contain {delimiter!r})")
    failed = [f"line {line}: {cell}" for line, row in rows for cell in row if CELL_ERROR.fullmatch(cell.strip())]
    if failed:
        errors.append(f"FORMULA_ERROR: {path} {len(failed)} cells: {some(failed)}")


MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
CELL_ERROR = re.compile(r"#(REF!|VALUE!|DIV/0!|NUM!|NULL!|NAME\?|N/A)|Err:\d{3}")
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


def read_workbook(path):
    sheets, cells = [], []
    with zipfile.ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            for item in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(MAIN + "si"):
                shared.append("".join(t.text or "" for t in item.iter(MAIN + "t")))
        rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
        for sheet in ET.fromstring(z.read("xl/workbook.xml")).iter(MAIN + "sheet"):
            sheets.append(sheet.get("name"))
            part = posixpath.normpath(posixpath.join("/xl", rels[sheet.get(REL_ID)])).lstrip("/")
            if not part.startswith("xl/worksheets/"):
                continue
            for c in ET.fromstring(z.read(part)).iter(MAIN + "c"):
                kind, text, formula = c.get("t"), c.findtext(MAIN + "v") or "", c.find(MAIN + "f")
                if kind == "s" and text:
                    text = shared[int(text)]
                elif kind == "inlineStr":
                    text = "".join(t.text or "" for t in c.iter(MAIN + "t"))
                if text or formula is not None:
                    cells.append((f"{sheets[-1]}!{c.get('r')}", kind, text,
                                  None if formula is None else formula.text or ""))
    return sheets, cells


def content(cell):
    _, kind, text, formula = cell
    if formula is not None:
        return "=" + re.sub(r"\s", "", formula)
    if kind in ("s", "str", "inlineStr"):
        return "'" + text
    try:
        return format(float(text), ".12g")
    except ValueError:
        return text


def same(old, new):
    shared_formula = "=" in (old, new) and new is not None and old[:1] == new[:1]
    return old == new or shared_formula


def read_sources():
    originals, budget, sources = pathlib.Path(config["state"], "originals"), MAX_SOURCE_BYTES, []
    for path in sorted(p for p in originals.rglob("*") if p.suffix.lower() in (".xlsx", ".xlsm")):
        budget -= path.stat().st_size
        if budget < 0:
            break
        try:
            sheets, cells = read_workbook(path)
        except Exception:
            continue
        name = os.path.join(config["app"], str(path.relative_to(originals)))
        sources.append((name, sheets, {cell[0]: content(cell) for cell in cells}))
    return sources


def compare_with_source(path, sheets, cells, sources):
    new, best, kept = {cell[0]: content(cell) for cell in cells}, None, 0
    for source in sources:
        unchanged = sum(same(value, new.get(cell)) for cell, value in source[2].items())
        if unchanged > kept and 2 * unchanged >= len(source[2]):
            best, kept = source, unchanged
    if not best:
        return
    name, old_sheets, old = best
    changed = [f"{cell}: {value} -> {new.get(cell, '(empty)')}" for cell, value in old.items()
               if not same(value, new.get(cell))]
    about[path].append(f"compared with {name}: {len(new.keys() - old.keys())} cells added, {len(changed)} changed"
                       + (f": {some(changed)}" if changed else ""))
    lost = [cell for cell, value in old.items()
            if value[:1] == "=" and new.get(cell, "")[:1] != "=" and cell.rsplit("!", 1)[0] in sheets]
    if lost:
        warnings.append(f"FORMULAS_LOST: {path} has no formula in {len(lost)} cells where {name} has one: "
                        f"{some(lost, 3)}")
    numbers = [cell for cell, value in old.items()
               if re.fullmatch("'0[0-9]+", value) and new.get(cell) == format(float(value[1:]), ".12g")]
    if numbers:
        warnings.append(f"ZEROS_LOST: {path} stores {len(numbers)} codes as numbers without the leading zeros "
                        f"they have in {name}: {some(numbers, 3)}")
    if new == old:
        warnings.append(f"UNCHANGED_COPY: {path} has the same content as {name}")
    missing = [sheet for sheet in old_sheets if sheet not in sheets]
    if missing:
        warnings.append(f"SHEETS_LOST: {path} does not have these sheets of {name}: {some(missing)}")


def recalculate(paths, tmp):
    office = shutil.which("libreoffice") or shutil.which("soffice")
    seconds = min(60, seconds_left())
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
            results[path] = read_workbook(target / (copy.stem + ".xlsx"))[1]
        except Exception:
            pass
    return results


def suspicious_formulas(sheets, cells):
    known = {name.casefold() for name in sheets}
    for cell, _, _, formula in cells:
        if not formula:
            continue
        code = re.sub(r'"[^"]*"', '""', formula)
        if "#REF!" in code:
            yield f"{cell} contains #REF!"
            code = code.replace("#REF!", "")
        for quoted, plain in re.findall(r"'((?:[^']|'')+)'!|([^\W\d][\w.]*)!", code):
            name = quoted.replace("''", "'") or plain
            if not re.search(r"[\[\]:]", name) and name.casefold() not in known:
                yield f"{cell} refers to missing sheet {name!r}"
        if ";" in re.sub(r"\{[^}]*\}|'[^']*'", "", code):
            yield f"{cell} separates arguments with ';' instead of ','"
        for name in re.findall(r"(?<![\w.])([A-Z][A-Z.]*)\(", code.upper()):
            if name in NEW_FUNCTIONS:
                prefix = "_xlfn._xlws." if name in ("FILTER", "SORT") else "_xlfn."
                yield f"{cell} must write {name} as {prefix}{name}"


def check_workbooks(paths, tmp):
    books = {}
    for path in paths:
        try:
            books[path] = read_workbook(path)
            check_text(path, "\n".join(text for _, _, text, _ in books[path][1]))
        except Exception as exc:
            errors.append(f"INVALID_XLSX: {path} ({type(exc).__name__}: {exc})")
    with_formulas = [p for p, (_, cells) in books.items() if any(c[3] is not None for c in cells)]
    recalculated = recalculate(with_formulas, tmp)
    sources = read_sources() if books else []
    for path, (sheets, cells) in books.items():
        about[path] = [f"{len(cells)} cells in sheets: {some(sheets)}"]
        results = [f"{cell}={text}" for cell, _, text, formula in recalculated.get(path, []) if formula is not None]
        if results:
            about[path].append(f"{len(results)} calculated cells: {', '.join(ends(results, 4, 4))}")
        compare_with_source(path, sheets, cells, sources)
        found = [f"{cell}={text or '?'}" for cell, kind, text, _ in recalculated.get(path, cells)
                 if kind == "e" or CELL_ERROR.fullmatch(text)]
        unverified = path in with_formulas and path not in recalculated
        if unverified:
            notes.append(f"NOT_RECALCULATED: {path} (no result from libreoffice, checked stored values and syntax)")
        if found or unverified:
            found = list(suspicious_formulas(sheets, cells)) + found
        if found:
            errors.append(f"FORMULA_ERROR: {path} {len(found)} problems: {some(found)}")


def check_sources():
    read_only = [d.rstrip("/\\") for d in config["read_only"]]
    try:
        with open(os.path.join(config["state"], "snapshot.json"), encoding="utf-8") as f:
            before = json.load(f)
    except (OSError, ValueError):
        notes.append("SOURCES_NOT_COMPARED: no snapshot from turn 0")
        return read_only, []
    after = scan(config["app"], config["output"])
    originals = os.path.join(config["state"], "originals")
    sources = tuple(d + os.sep for d in config["sources"])
    changes, edited, covered, restorable = {True: [], False: []}, [], (), False
    for path in sorted(before.keys() | after.keys()):
        old, new = before.get(path), after.get(path)
        locked = any((path + os.sep).startswith(d + os.sep) for d in read_only)
        if new is None and any(d.startswith(path + os.sep) for d in read_only):
            locked = True
        if path.startswith(covered):
            continue
        original = os.path.join(originals, os.path.relpath(path, config["app"]))
        has_original = os.path.isfile(original)
        if old == new:
            if not (
                locked
                and old
                and new
                and old[0] == "file"
                and has_original
                and not filecmp.cmp(path, original, shallow=False)
            ):
                continue
        elif old and new and old[:2] == new[:2] and has_original and filecmp.cmp(path, original, shallow=False):
            continue
        if old and new and old[0] == new[0] == "file" and path.startswith(sources):
            edited.append(pathlib.Path(path))
        action = "CREATED" if old is None else "DELETED" if new is None else "MODIFIED"
        if (new or old)[0] == "dir" and (
            locked
            or (
                (path + os.sep).startswith(sources)
                and not any(d.startswith(path + os.sep) for d in read_only)
            )
        ):
            covered += (path + os.sep,)
        if locked or (path + os.sep).startswith(sources):
            changes[locked].append(f"{action} {path}")
            restorable = restorable or action != "CREATED"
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


out = pathlib.Path(config["output"])
files = sorted(p for p in out.rglob("*") if p.is_file())
unchecked, edited = check_sources()
if not files:
    notes.append(f"NO_OUTPUT: {out} has no files (fine only if the task changes data in an application)")
for path in config["expected"]:
    if not os.path.exists(path):
        errors.append(f"MISSING_FILE: {path} is mentioned in the task or summary but does not exist")
workbooks = []
for p in files + edited:
    size, kind = p.stat().st_size, p.suffix.lower()
    if p.name.startswith((".~lock.", "~$")):
        warnings.append(f"LEFTOVER: {p} is an office lock file")
        continue
    if size == 0:
        errors.append(f"EMPTY_FILE: {p}")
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
            check_text(p, text)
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

report = {"problems": errors + warnings, "files": scan(config["output"], "")}
report_file = os.path.join(config["state"], "last_report.json")
holds, repeated = 0, False
try:
    with open(report_file, encoding="utf-8") as f:
        holds, last = json.load(f)
    repeated = last == report
except (OSError, ValueError):
    pass
review = (warnings or (config["confirm"] and files)) and seconds_left() > MIN_SECONDS_FOR_REVIEW
hold = bool(errors or review) and not repeated and holds < config["holds"]
try:
    os.makedirs(config["state"], mode=0o700, exist_ok=True)
    with open(report_file, "w", encoding="utf-8") as f:
        json.dump([holds + hold, report], f)
except OSError:
    hold = False

budget = MAX_PREVIEW_CHARS
for title, paths in [("OUTPUT_FILES", files)] + [("EDITED_SOURCE_FILES", edited)] * bool(edited):
    print(f"{title}={len(paths)}")
    for p in paths[:MAX_ITEMS]:
        print(f" - {p} ({p.stat().st_size} bytes)")
        for line in about.get(p, []):
            line = line[:400]
            budget -= len(line)
            if budget > 0:
                print("     " + line)
    if len(paths) > MAX_ITEMS:
        print(f" ... +{len(paths) - MAX_ITEMS} more files")
for title, mark, items in (("ERRORS", "!", errors), ("WARNINGS", "?", warnings), ("NOTES", "-", notes)):
    if items:
        print(title + ":")
        for item in items[:MAX_ITEMS]:
            print(f" {mark} {item}")
        if len(items) > MAX_ITEMS:
            print(f" ... +{len(items) - MAX_ITEMS} more")
if not hold:
    print("VERIFY_ACCEPTED" if errors else "VERIFY_OK")
print("RESULT=" + json.dumps({"errors": errors[:MAX_ITEMS], "warnings": warnings[:MAX_ITEMS], "unchecked": unchecked}))
sys.exit(2 if hold else 0)
"""
)

_OUTPUT_PATH_RE = re.compile(rf"{OUTPUT_DIR}/[^\s\"'`<>|*?{{}}\[\](),;:]+\.[A-Za-z0-9]{{1,5}}(?![\w/])")


def find_output_paths(*texts: str) -> list[str]:
    return list(dict.fromkeys(path for text in texts for path in _OUTPUT_PATH_RE.findall(text or "")))


def build_verify_command(config: dict[str, object]) -> str:
    return f"python3 - {shlex.quote(json.dumps(config))} <<'PY'\n{VERIFY_PY}\nPY\n"


class OutputVerifier:
    def __init__(self, *, always_confirm: bool = False) -> None:
        self.always_confirm = always_confirm

    async def verify_outputs(
        self,
        env: EnvAdapter,
        summary: str,
        read_only_dirs: tuple[str, ...] = (),
        *,
        instruction: str = "",
    ) -> ToolResult:
        config = {
            "app": APP_DIR,
            "output": OUTPUT_DIR,
            "state": STATE_DIR,
            "sources": SOURCE_DIRS,
            "read_only": list(read_only_dirs),
            "expected": find_output_paths(instruction, summary),
            "confirm": self.always_confirm,
            "holds": MAX_HOLDS,
            "budget": TIME_BUDGET_SEC,
        }
        res = await exec_with_timeout(env, build_verify_command(config), VERIFY_TIMEOUT_SEC)

        stdout = res.stdout or ""
        report, found, raw_result = stdout.rpartition("\nRESULT=")
        if not found:
            report = stdout
        try:
            result = json.loads(raw_result)
        except ValueError:
            result = {}
        completed = not res.timed_out and res.exit_code in (0, 2)
        ok = res.exit_code != 2 or res.timed_out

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
        unchecked = result.get("unchecked", list(read_only_dirs))
        return ToolResult(
            output=truncate_head_tail("\n".join(p for p in parts if p), MAX_REPORT_CHARS),
            is_error=not ok,
            metadata={
                "verified_ok": ok,
                "check_completed": completed,
                "summary": summary,
                "errors": result.get("errors", []),
                "warnings": result.get("warnings", []),
                "checked_dirs": [d for d in read_only_dirs if d.rstrip("/") not in unchecked],
                "unchecked_dirs": unchecked,
            },
        )

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import pathlib
import posixpath
import re
import shlex
import tempfile
import time
import unicodedata
from collections.abc import Awaitable, Callable, Iterable, Sequence
from typing import Any, NamedTuple

from PIL import Image, ImageChops

from track2_harness.page_series import Line, _VERDICT_RE, short_rows, short_rows_checked, write_pages, write_pages_checked

COPY_PATH = "/tmp/ban_chep_anh.txt"
COPIES_FROM_RE = re.compile(r"hệ thống tự chép chữ trong (/\S+) vào khối BẢN CHÉP ẢNH")
MAX_BLOCK_CHARS = 14_000
MAX_PAGE_CHARS = 4_000
MAX_CONSECUTIVE_DUPLICATE_LINES = 15
MAX_BATCH_PAGES = 12
MAX_BATCH_TOKENS = 8_000
MAX_TOTAL_TOKENS = 45_000
MAX_FAILURES = 3
MAX_LARGE_SIDE = 2_000
MAX_LARGE_PAGES = 4
MAX_SECOND_LOOKS = 24
EMPTY_BOX = "☐"
PARALLEL_CALLS = 4
PARALLEL_OPENS = 6
READ_SECONDS = 80.0
SECONDS_TO_KEEP = 90.0

READ_PROMPT = """Bạn là máy chép chữ. Chép lại nội dung từng ảnh tài liệu cho một kỹ sư không xem được ảnh.
Trước mỗi ảnh có dòng đánh số, ví dụ "=== ẢNH 3 ===". Với từng ảnh, theo đúng thứ tự, viết lại đúng dòng đánh số đó rồi chép nội dung ngay bên dưới. Không bỏ ảnh nào, kể cả ảnh chỉ có một dòng chữ.
- Chép nguyên văn, đủ dấu tiếng Việt: mã, tên file, tên người, chức danh, ngày, số, đơn vị, điều kiện, ghi chú nhỏ, chữ viết tay. Không sửa, không rút gọn, không dịch.
- Bảng: mỗi hàng một dòng, các ô cách nhau bằng " | ", chép cả hàng tiêu đề, không kẻ khung.
- Ô đánh dấu: nhìn kỹ bên trong từng ô. Có dấu tích (kể cả dấu tích nằm trong ô vuông ☑) thì ghi ✓, có dấu chéo (kể cả trong ô vuông ☒) thì ghi ✗. Chỉ ghi ☐ khi bên trong ô trống hẳn. Đặt đúng chỗ của nó.
- Chữ bị gạch ngang: ~~chữ~~. Con dấu: [dấu: chữ trong dấu]. Chữ ký: [chữ ký: tên nếu đọc được].
- Chỗ không đọc được: (không rõ). Không đoán. Ảnh không có chữ: [ảnh: tả ngắn trong một câu].
Chỉ viết bản chép, không nhận xét, không kết luận, không dùng markdown."""
LOOK_AGAIN = (
    "Đây là lần xem lại: các ảnh này có ô đánh dấu rất nhỏ, lần trước chép thành ô trống ☐ nhưng có thể bên trong có dấu. "
    "Với từng hàng, nhìn vào giữa ô: có nét tích thì ✓, có hai nét chéo nhau thì ✗, không có nét nào thì ☐."
)

LIST_PY = r"""
import concurrent.futures, json, os, re, subprocess, sys, unicodedata

PICTURES = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff")
wanted = set(sys.argv[2:])


def run(*command):
    done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=6, check=True)
    return unicodedata.normalize("NFC", done.stdout.decode("utf-8", "replace"))


def gap(match):
    before, after = match.string[match.start() - 1], match.string[match.end()]
    return " " if before.islower() and after.islower() else " | "


def pages(path):
    if path.lower().endswith(PICTURES):
        return {1: ""}, False
    texts = run("pdftotext", "-layout", "-enc", "UTF-8", "-l", "41", path, "-").split("\f")[:-1]
    over_40 = len(texts) > 40
    if over_40:
        texts = texts[:40]
    scans = {n: "" for n, text in enumerate(texts, 1) if len("".join(text.split())) < 5}
    letters = "".join("".join(texts).split())
    if not wanted or len(texts) > 3 or len(letters) > 6000 or len(scans) == len(texts):
        return scans, over_40
    has_vn_text = 40 * len(re.findall("[\u1ea0-\u1ef9]", letters)) > len(letters)
    try:
        few_images = len(run("pdfimages", "-list", path).splitlines()) < 3
    except Exception:
        few_images = True
    is_plain = has_vn_text and few_images
    return ({n: re.sub(r"(?<=\S) {2,}(?=\S)", gap, text) if is_plain else "" for n, text in enumerate(texts, 1)}, over_40)


explicit_wanted = [path for path in sorted(wanted) if path.startswith("/") and os.path.isfile(path)]
walked = []
for base, dirs, names in os.walk(sys.argv[1]):
    dirs[:] = [d for d in dirs if not d.startswith(".") and os.path.join(base, d) != "/app/output"]
    names = [n for n in names if n in wanted or not wanted and not n.startswith("_vnpt_")]
    walked += [os.path.join(base, n) for n in names if n.lower().endswith(PICTURES + (".pdf",))]
walked_sorted = sorted(dict.fromkeys(walked))
wanted_walked = [p for p in walked_sorted if os.path.basename(p) in wanted]
ordered = list(dict.fromkeys(explicit_wanted + wanted_walked + walked_sorted))
skipped_over_limit = max(0, len(ordered) - 300)
with concurrent.futures.ThreadPoolExecutor(6) as pool:
    jobs = [(path, pool.submit(pages, path)) for path in ordered[:300]]
out, long_pdfs, failed_files = {}, [], []
for path, job in jobs:
    if job.exception():
        failed_files.append(path)
    else:
        page_map, over_40 = job.result()
        out[path] = page_map
        if over_40:
            long_pdfs.append(path)
print(json.dumps(out))
if skipped_over_limit or long_pdfs or failed_files:
    print(json.dumps({"skipped_over_limit": skipped_over_limit, "long_pdfs": long_pdfs, "failed_files": failed_files}), file=sys.stderr)
"""

_MARK_RE = re.compile(r"^[ \t>*#=]*ẢNH[ \t]+(\d{1,3})\b[ \t=*:.]*$", re.IGNORECASE | re.MULTILINE)
_TABLE_EDGE_RE = re.compile(r"^\|\s*|\s*\|$|\*\*")
_TABLE_LINE_RE = re.compile(r"[\s|:-]+")
_SIGNS = str.maketrans(dict.fromkeys("☑✔✅√", "✓") | dict.fromkeys("☒✘❌❎✕✖", "✗") | dict.fromkeys("□▢", "☐") | {"\ufe0f": None})


class Page(NamedTuple):
    path: str
    number: int

    @property
    def ref(self) -> str:
        return f"{self.path}#page={self.number}" if self.path.lower().endswith(".pdf") else self.path


class View(NamedTuple):
    url: str
    rotation: str = "0"


class Picture(NamedTuple):
    url: str
    tokens: int
    kept: tuple[float, float, float, float] | None = None


def copies_note(folder: str) -> str:
    return (
        f"hệ thống tự chép chữ trong {folder} vào khối BẢN CHÉP ẢNH ở cuối tin nhắn này, đừng dùng pdftotext; "
        "chỉ khi chưa thấy khối đó mới mở 1 trang bằng inspect_image"
    )


def _natural(path: str) -> list[tuple[bool, int, str]]:
    return [(not part.isdigit(), int(part) if part.isdigit() else 0, part) for part in re.split(r"(\d+)", path) if part]


def trim(url: str) -> Picture | None:
    header, _, data = url.partition(",")
    with Image.open(io.BytesIO(base64.b64decode(data))) as opened:
        picture = opened.convert("RGB")
    paper = Image.new("RGB", picture.size, picture.getpixel((0, 0)))
    marks = ImageChops.difference(picture, paper).convert("L").point(lambda value: 255 if value > 24 else 0).getbbox()
    if marks is None:
        return None
    box = (max(0, marks[0] - 16), max(0, marks[1] - 16), min(picture.width, marks[2] + 16), min(picture.height, marks[3] + 16))
    kept = None
    if (box[2] - box[0]) * (box[3] - box[1]) < 0.85 * picture.width * picture.height:
        kept = (box[0] / picture.width, box[1] / picture.height, box[2] / picture.width, box[3] / picture.height)
        picture = picture.crop(box)
        buffer = io.BytesIO()
        if "jpeg" in header:
            picture.save(buffer, "JPEG", quality=95, subsampling=0)
        else:
            picture.save(buffer, "PNG")
        url = f"{header},{base64.b64encode(buffer.getvalue()).decode()}"
    return Picture(url, max(64, picture.width * picture.height // 1_024), kept)


def enlarge(picture: Picture) -> Picture:
    with Image.open(io.BytesIO(base64.b64decode(picture.url.partition(",")[2]))) as opened:
        scale = min(2.0, MAX_LARGE_SIDE / max(opened.size))
        if scale <= 1:
            return picture
        large = opened.convert("RGB").resize((round(opened.width * scale), round(opened.height * scale)), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    large.save(buffer, "PNG")
    return Picture(f"data:image/png;base64,{base64.b64encode(buffer.getvalue()).decode()}", max(64, large.width * large.height // 1_024))


def clean(text: str) -> str:
    """Clean OCR page text without hard char truncation; preserve legitimate repeated rows
    while collapsing extreme OCR repetition loops (> MAX_CONSECUTIVE_DUPLICATE_LINES).
    """
    lines: list[str] = []
    prev_line: str | None = None
    run_len = 0

    def _flush_run() -> None:
        if run_len > MAX_CONSECUTIVE_DUPLICATE_LINES:
            extra = run_len - MAX_CONSECUTIVE_DUPLICATE_LINES
            lines.append(f"[đã gộp {extra} dòng lặp liên tiếp]")

    for raw_line in text.translate(_SIGNS).splitlines():
        line = _TABLE_EDGE_RE.sub("", " ".join(raw_line.split()).strip("`"))
        if not line or _TABLE_LINE_RE.fullmatch(line):
            continue
        if line == prev_line:
            run_len += 1
            if run_len <= MAX_CONSECUTIVE_DUPLICATE_LINES:
                lines.append(line)
        else:
            _flush_run()
            prev_line = line
            run_len = 1
            lines.append(line)
    _flush_run()
    return "\n".join(lines)


def split_reply(reply: str, count: int) -> dict[int, str]:
    parts = _MARK_RE.split(unicodedata.normalize("NFC", reply))
    texts: dict[int, str] = {}
    for number, text in zip(map(int, parts[1::2]), map(clean, parts[2::2])):
        if text and 1 <= number <= count:
            texts.setdefault(number, text)
    if count == 1 and not texts and clean(reply):
        texts[1] = clean(reply)
    return texts


class PageReader:
    def __init__(
        self,
        env: Any,
        vision_tool: Any,
        ask: Callable[[str, list[dict[str, Any]], int], Awaitable[str]],
        deadline: float = float("inf"),
    ) -> None:
        self._env = env
        self._vision_tool = vision_tool
        self.ask = ask
        self.deadline = deadline
        self._calls = asyncio.Semaphore(PARALLEL_CALLS)
        self._opens = asyncio.Semaphore(PARALLEL_OPENS)
        self._folders: set[str] = set()
        self._waiting: dict[Page, None] = {}
        self._rotations: dict[Page, str] = {}
        self._fresh: dict[Page, None] = {}
        self._failures = 0
        self._second_looks = 0
        self.is_saved = False
        self.texts: dict[Page, str] = {}
        self.tokens = 0
        self.skipped_files_by_folder: dict[str, int] = {}
        self.long_pdfs: list[str] = []
        self.failed_files: list[str] = []
        self.failed_folders: set[str] = set()

    @property
    def skipped_files_count(self) -> int:
        return sum(self.skipped_files_by_folder.values())

    async def read(self, shown: dict[Page, View], downloaded: Sequence[str] = (), tried: Sequence[str] = ()) -> list[Page]:
        self._fresh = {}
        room = self.deadline - time.monotonic() - SECONDS_TO_KEEP
        wanted = {
            page: view
            for page, view in shown.items()
            if not page.path.startswith("/app/output/") and (page not in self.texts or self._rotations.get(page, "0") != view.rotation)
        }
        if room > 0 and self._failures < MAX_FAILURES and (wanted or downloaded or tried or self._waiting):
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(min(READ_SECONDS, room)):
                    paths = [*(page.path for page in wanted), *tried]
                    for folder in dict.fromkeys("/app" if path.startswith("/app/") else posixpath.dirname(path) for path in paths):
                        await self._list(folder)
                    if downloaded:
                        await self._list("/tmp", downloaded)
                    await self._read_all(wanted)
            if self._fresh:
                await self._save()
        return list(self._fresh)

    async def _list(self, folder: str, names: Sequence[str] = ()) -> None:
        if not names and folder in self._folders or not re.match(r"/(?:app|tmp)\b", folder):
            return
        try:
            listed = await self._env.exec(f"timeout 15 python3 -B -c {shlex.join([LIST_PY, folder, *names])}", timeout_sec=20)
            found = json.loads(listed.stdout)
        except Exception:
            self.failed_folders.add(folder)
            return
        self.failed_folders.discard(folder)
        if not names:
            self._folders.add(folder)
        with contextlib.suppress(Exception):
            meta = json.loads((getattr(listed, "stderr", "") or "").strip() or "{}")
            if isinstance(meta, dict):
                scope_key = folder if not names else f"{folder}:wanted"
                self.skipped_files_by_folder[scope_key] = int(meta.get("skipped_over_limit") or 0)
                for path in meta.get("long_pdfs") or ():
                    if path not in self.long_pdfs:
                        self.long_pdfs.append(path)
                for path in meta.get("failed_files") or ():
                    if path not in self.failed_files:
                        self.failed_files.append(path)
        for path in sorted(found, key=_natural):
            for number, text in found[path].items():
                page = Page(path, int(number))
                if page not in self.texts and text:
                    self._keep(page, clean(text))
                elif page not in self.texts:
                    self._waiting[page] = None

    async def _read_all(self, wanted: dict[Page, View]) -> None:
        left = [*wanted, *(page for page in self._waiting if page not in wanted)]
        async with asyncio.TaskGroup() as group:
            opening = [(page, group.create_task(self._open(page, wanted.get(page)))) for page in left]
            batch: list[tuple[Page, Picture]] = []
            for page, task in opening:
                picture = await task
                self._rotations[page] = wanted[page].rotation if page in wanted else "0"
                if picture is None:
                    self._waiting.pop(page, None)
                    continue
                if batch and (len(batch) >= MAX_BATCH_PAGES or sum(item.tokens for _, item in batch) + picture.tokens > MAX_BATCH_TOKENS):
                    group.create_task(self._copy(batch))
                    batch = []
                batch.append((page, picture))
                self.tokens += picture.tokens
                if self.tokens > MAX_TOTAL_TOKENS and page not in wanted:
                    self._waiting.clear()
                    for _, other in opening:
                        other.cancel()
                    break
            if batch:
                group.create_task(self._copy(batch))

    async def _open(self, page: Page, view: View | None) -> Picture | None:
        with contextlib.suppress(Exception):
            async with self._opens:
                url = view.url if view else ""
                if not url:
                    result = await self._vision_tool.inspect_image(self._env, page.path, page=page.number)
                    url = f"data:{result.images[0].media_type};base64,{result.images[0].base64_data}"
                picture = await asyncio.to_thread(trim, url)
            if picture is None:
                self._keep(page, "(trang trống)")
            return picture
        return None

    async def _ask_copy(self, batch: list[tuple[Page, Picture]], advice: str = "") -> tuple[str, dict[int, str]]:
        content: list[dict[str, Any]] = []
        for number, (_, picture) in enumerate(batch, 1):
            content.append({"type": "text", "text": f"=== ẢNH {number} ==="})
            content.append({"type": "image_url", "image_url": {"url": picture.url}})
        content.append({"type": "text", "text": f"Chép đủ {len(batch)} ảnh trên, mỗi ảnh mở đầu bằng dòng đánh số của nó. {advice}".strip()})
        reply = ""
        async with self._calls:
            try:
                reply = await self.ask(READ_PROMPT, content, min(6_000, 300 + sum(max(200, item.tokens) for _, item in batch)))
                self._failures = 0
            except Exception:
                self._failures += 1
        return reply, split_reply(reply, len(batch))

    async def _look_again(self, batch: list[tuple[Page, Picture]]) -> None:
        doubtful = [(page, picture) for page, picture in batch if EMPTY_BOX in self.texts.get(page, "")][: MAX_SECOND_LOOKS - self._second_looks]
        self._second_looks += len(doubtful)
        for start in range(0, len(doubtful), MAX_LARGE_PAGES):
            part = [(page, await asyncio.to_thread(enlarge, picture)) for page, picture in doubtful[start : start + MAX_LARGE_PAGES]]
            self.tokens += sum(picture.tokens for _, picture in part)
            for number, text in (await self._ask_copy(part, LOOK_AGAIN))[1].items():
                page = part[number - 1][0]
                if len(text.splitlines()) >= len(self.texts[page].splitlines()):
                    self._keep(page, text)

    async def _copy(self, batch: list[tuple[Page, Picture]], again: bool = True) -> None:
        reply, texts = await self._ask_copy(batch)
        for number, text in texts.items():
            self._keep(batch[number - 1][0], text)
        await self._look_again(batch)
        missing = [item for number, item in enumerate(batch, 1) if number not in texts]
        if reply and not again:
            for page, _ in missing:
                self._waiting.pop(page, None)
        if missing and again and self._failures < MAX_FAILURES:
            half = MAX_BATCH_PAGES // 2
            for part in (missing[:half], missing[half:]):
                if part:
                    await self._copy(part, again=False)

    def _keep(self, page: Page, text: str) -> None:
        self._waiting.pop(page, None)
        self.texts[page] = text
        self._fresh[page] = None

    async def _save(self) -> None:
        text = "\n\n".join(f"=== {page.ref} ===\n{self.texts[page]}" for page in self._sorted())
        self.is_saved = await self.save(COPY_PATH, text + "\n")

    async def save(self, path: str, text: str) -> bool:
        with contextlib.suppress(Exception), tempfile.TemporaryDirectory() as folder:
            copy = pathlib.Path(folder) / posixpath.basename(path)
            copy.write_text(text, encoding="utf-8", newline="\n")
            await asyncio.wait_for(self._env.upload_file(str(copy), path), timeout=10)
            return True
        return False

    def _sorted(self) -> list[Page]:
        return sorted(self.texts, key=lambda page: (_natural(page.path), page.number))

    def _incomplete_header(
        self,
        signs: str,
        *,
        has_display_truncated: bool,
        has_source_not_read: bool,
        is_old: bool = False,
    ) -> str:
        prefix = f"Bản rút gọn (lượt cũ) của {len(self.texts)} trang" if is_old else f"Bản rút gọn của {len(self.texts)} trang ảnh/scan/PDF dưới đây"
        notes: list[str] = [f"{prefix} CHƯA ĐỦ NỘI DUNG."]
        if has_display_truncated:
            if self.is_saved:
                notes.append(f"Các dòng bị ẩn do giới hạn hiển thị: đọc bản đầy đủ bằng `from doctext import docs` hoặc xem {COPY_PATH}.")
            else:
                notes.append(f"Các dòng bị ẩn do giới hạn hiển thị và bản đầy đủ chưa lưu được ra {COPY_PATH}: mở trực tiếp tài liệu/ảnh nguồn.")
        if has_source_not_read:
            notes.append(f"Có file/trang nguồn CHƯA ĐỌC ĐƯỢC (KHÔNG có trong {COPY_PATH} hay docs()): cần mở/đọc trực tiếp từ nguồn.")
        return " ".join(notes) + signs

    def _omitted_footer(self, omitted_by_file: dict[str, int]) -> str:
        sections: list[str] = []
        if omitted_by_file:
            items = [f"{name} (còn {cnt} dòng)" for name, cnt in list(omitted_by_file.items())[:8]]
            if len(omitted_by_file) > 8:
                items.append(f"+{len(omitted_by_file) - 8} file khác")
            total = sum(omitted_by_file.values())
            tail = f"đọc bằng docs() hoặc xem {COPY_PATH}" if self.is_saved else "bản đầy đủ chưa lưu được, mở trực tiếp file nguồn"
            sections.append(f"chưa hiện đủ {total} dòng: {', '.join(items)} — {tail}")
        source_gaps: list[str] = []
        if self.skipped_files_count > 0:
            source_gaps.append(f"bỏ qua {self.skipped_files_count} file vượt trần 300 file")
        if self.long_pdfs:
            names = ", ".join(posixpath.basename(p) for p in self.long_pdfs[:4])
            source_gaps.append(f"PDF >40 trang chưa đọc hết: {names}")
        if self.failed_files:
            names = ", ".join(posixpath.basename(p) for p in self.failed_files[:4])
            source_gaps.append(f"lỗi đọc PDF/Poppler: {names}")
        if self.failed_folders:
            folders = ", ".join(sorted(self.failed_folders)[:4])
            source_gaps.append(f"lỗi quét thư mục: {folders}")
        if source_gaps:
            sections.append(f"NGUỒN CHƯA ĐỌC ({'; '.join(source_gaps)}) — KHÔNG có trong {COPY_PATH}, mở trực tiếp file nguồn")
        return f"({' | '.join(sections)})" if sections else ""

    def _format_boilerplate_note(self, boilerplate_map: dict[str, list[str]], total_files: int) -> str:
        if not boilerplate_map:
            return ""
        lines: list[str] = []
        for sentence in sorted(boilerplate_map):
            files = boilerplate_map[sentence]
            if len(files) >= total_files:
                lines.append(f'(Câu chung tất cả {total_files} file: "{sentence}")')
            else:
                lines.append(f'(Câu lặp [áp dụng: {", ".join(files)}]: "{sentence}")')
        return "\n".join(lines) + "\n"

    def render(self, limit: int = MAX_BLOCK_CHARS, *, is_old: bool = False) -> str:
        if not self.texts:
            return ""
        saved = (
            f" Bản đủ nằm ở {COPY_PATH} (grep được); trong script Python thì gọi from doctext import docs, docs(thư_mục) là dict "
            "{đường dẫn: chữ} của mọi file, đừng tự tách bản chép."
        )
        marks = "".join(self.texts.values())
        signs = (
            " Ký hiệu trong bản chép: ✓ là có, đang có hiệu lực; ✗ là KHÔNG: dòng hay con dấu đó đã bị gạch, coi như không có trên "
            "trang; ☐ là để trống."
        )
        sign_note = signs * ("✓" in marks and "✗" in marks)
        full_header = (
            f"Máy đã đọc {len(self.texts)} trang ảnh, scan, PDF dưới đây thành chữ (có thể sai vài chữ). Đây là nội dung thật của các "
            "file đó: dùng luôn để làm bài, không mở từng trang nữa. Mã phải lấy đúng như chữ trong trang, số trong tên file không phải "
            "là mã. Phải phân loại hay nhận định từng file thì bạn tự đọc rồi ghi thẳng kết luận thành một bảng trong script, đừng viết "
            "regex để đoán: rất hay sai. Chỉ mở ảnh của trang có chỗ (không rõ) hay tự mâu thuẫn, mở gộp hết trong một lượt."
            f"{sign_note}{saved * self.is_saved}"
        )
        if is_old:
            full_header = (
                f"Bản rút gọn của {len(self.texts)} trang đã chép. Cần chi tiết thì lấy bản đủ ở {COPY_PATH} (grep theo tên file hay mã), trong "
                f"Python thì from doctext import docs.{sign_note}"
            )
        has_source_gaps = (
            self.skipped_files_count > 0
            or bool(self.long_pdfs)
            or bool(self.failed_files)
            or bool(self.failed_folders)
        )
        total_files = len({page.path for page in self.texts})

        # Pass 0: Try full render first; if it overflows `limit`, apply lossless 2-layer cross-file
        # prose boilerplate folding (always preserving exact file-list mapping for subsets, and only
        # folding when net-saving) BEFORE dropping any real content lines.
        boilerplate_map: dict[str, list[str]] = {}
        last_rows: list[tuple[str, str, int, int]] = []
        for strip_boilerplate in (False, True):
            if strip_boilerplate:
                boilerplate_map = self._find_cross_file_boilerplate()
                if not boilerplate_map:
                    continue
            skip_set = set(boilerplate_map)
            bp_note = self._format_boilerplate_note(boilerplate_map, total_files)
            caps = (MAX_PAGE_CHARS,) if not strip_boilerplate else (MAX_PAGE_CHARS, 1_500, 900, 600, 350, 220, 140, 90)
            for cap in caps:
                last_rows = list(self._rows_checked(cap, skip_lines=skip_set))
                omitted_by_file: dict[str, int] = {}
                for name, _text, omitted, _total_lines in last_rows:
                    if omitted > 0 and name:
                        omitted_by_file[name] = omitted_by_file.get(name, 0) + omitted
                has_display_truncated = bool(omitted_by_file)
                is_incomplete = has_display_truncated or has_source_gaps
                header = (
                    self._incomplete_header(
                        sign_note,
                        has_display_truncated=has_display_truncated,
                        has_source_not_read=has_source_gaps,
                        is_old=is_old,
                    )
                    if is_incomplete
                    else full_header
                )
                body = "\n".join(text for _name, text, _omitted, _total in last_rows)
                footer = self._omitted_footer(omitted_by_file) if is_incomplete else ""
                candidate = f"{header}\n{bp_note}{body}" + (f"\n{footer}" if footer else "")
                if len(candidate) < limit:
                    return candidate
            if not strip_boilerplate and not self._find_cross_file_boilerplate():
                for cap in (1_500, 900, 600, 350, 220, 140, 90):
                    last_rows = list(self._rows_checked(cap))
                    omitted_by_file = {}
                    for name, _text, omitted, _total_lines in last_rows:
                        if omitted > 0 and name:
                            omitted_by_file[name] = omitted_by_file.get(name, 0) + omitted
                    has_display_truncated = bool(omitted_by_file)
                    is_incomplete = has_display_truncated or has_source_gaps
                    header = (
                        self._incomplete_header(
                            sign_note,
                            has_display_truncated=has_display_truncated,
                            has_source_not_read=has_source_gaps,
                            is_old=is_old,
                        )
                        if is_incomplete
                        else full_header
                    )
                    body = "\n".join(text for _name, text, _omitted, _total in last_rows)
                    footer = self._omitted_footer(omitted_by_file) if is_incomplete else ""
                    candidate = f"{header}\n{body}" + (f"\n{footer}" if footer else "")
                    if len(candidate) < limit:
                        return candidate
                break

        # Layer 2: even at smallest cap, body still exceeds `limit` -> drop whole rows from the end
        header = self._incomplete_header(
            sign_note,
            has_display_truncated=True,
            has_source_not_read=has_source_gaps,
            is_old=is_old,
        )
        omitted_by_file = {}
        for name, _text, omitted, _total_lines in last_rows:
            if omitted > 0 and name:
                omitted_by_file[name] = omitted_by_file.get(name, 0) + omitted

        bp_note = self._format_boilerplate_note(boilerplate_map, total_files)
        est_footer_len = 240
        body_budget = max(80, limit - len(header) - len(bp_note) - est_footer_len - 2)
        kept_texts: list[str] = []
        used = 0
        cut_idx = len(last_rows)
        for idx, (name, text, _omitted, _total_lines) in enumerate(last_rows):
            added = len(text) + (1 if kept_texts else 0)
            if used + added <= body_budget:
                kept_texts.append(text)
                used += added
            else:
                cut_idx = idx
                break
        for name, _text, omitted, total_lines in last_rows[cut_idx:]:
            if name:
                omitted_by_file[name] = max(omitted_by_file.get(name, 0), total_lines)
        footer = self._omitted_footer(omitted_by_file)
        if not footer:
            footer = f"(còn dòng chưa hiện — {'đọc bằng docs() hoặc xem ' + COPY_PATH if self.is_saved else 'mở trực tiếp file nguồn'})"
        body = "\n".join(kept_texts)
        return f"{header}\n{bp_note}{body}\n{footer}" if body else f"{header}\n{bp_note}{footer}"

    def _find_cross_file_boilerplate(self) -> dict[str, list[str]]:
        """Two-layer lossless cross-file boilerplate folding:
        - Secondary visual guard: never fold table rows (`|`), key-value rows (`:`), mark rows,
          or verdict/negation rows (`_VERDICT_RE`) — keep those in-place inside each file.
        - Primary mathematical guard: for 100% common sentences, fold once; for subset sentences
          (4 <= k < N), keep explicit file-list mapping AND only fold when strictly net-saving.
        """
        by_file: dict[str, set[str]] = {}
        file_order: list[str] = []
        for page in self._sorted():
            if page.path not in by_file:
                by_file[page.path] = set()
                file_order.append(page.path)
            seen = by_file[page.path]
            for ln in self.texts[page].splitlines():
                if (
                    len(ln) >= 24
                    and "|" not in ln
                    and ":" not in ln
                    and not any(m in ln for m in ("✓", "✗", "☐"))
                    and not _VERDICT_RE.search(ln)
                ):
                    seen.add(ln)
        total_files = len(file_order)
        if total_files < 4:
            return {}
        files_by_line: dict[str, list[str]] = {}
        for path in file_order:
            base = posixpath.basename(path)
            for ln in by_file[path]:
                files_by_line.setdefault(ln, []).append(base)
        result: dict[str, list[str]] = {}
        for ln, names in files_by_line.items():
            if len(names) < 4:
                continue
            if len(names) >= total_files:
                result[ln] = names
            else:
                note_len = len(f'(Câu lặp [áp dụng: {", ".join(names)}]: "{ln}")\n')
                if note_len < len(ln) * len(names):
                    result[ln] = names
        return result

    def _rows_checked(self, cap: int, *, skip_lines: set[str] | None = None) -> Iterable[tuple[str, str, int, int]]:
        skip = skip_lines or set()
        series: dict[str, dict[str, list[Line]]] = {}
        for page in self._sorted():
            files = series.setdefault(re.sub(r"\d+", "#", page.path), {})
            page_lines = [Line(page.number, text) for text in self.texts[page].splitlines() if text not in skip]
            files.setdefault(posixpath.basename(page.path), []).extend(page_lines)
        folder = ""
        for form, files in sorted(series.items(), key=lambda item: (posixpath.dirname(item[0]), len(item[1]) > 3)):
            if posixpath.dirname(form) != folder:
                folder = posixpath.dirname(form)
                yield ("", f"[{folder}]", 0, 0)
            if len(files) > 3:
                for name, row_text, omitted in short_rows_checked(files, cap, is_saved=self.is_saved):
                    total_lines = len(files[name]) if name in files else 0
                    yield (name, row_text, omitted, total_lines)
            else:
                for name, lines in files.items():
                    page_text, omitted = write_pages_checked(
                        lines,
                        max(cap, 2_000),
                        lines[-1].page > 1 if lines else False,
                        folded=False,
                        is_saved=self.is_saved,
                    )
                    yield (name, f"{name}: {page_text}", omitted, len(lines))

    def _rows(self, cap: int) -> Iterable[str]:
        for _name, row_text, _omitted, _total in self._rows_checked(cap):
            yield row_text

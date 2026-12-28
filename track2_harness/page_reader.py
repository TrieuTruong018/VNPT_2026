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

from track2_harness.page_series import Line, SeriesShortener, series_labels

COPY_PATH = "/tmp/ban_chep_anh.txt"
MAX_BLOCK_CHARS = 24_000
MAX_PAGE_CHARS = 4_000
MAX_BATCH_PAGES = 12
MAX_BATCH_TOKENS = 8_000
MAX_TOTAL_TOKENS = 100_000
MAX_FAILURES = 3
PARALLEL_CALLS = 4
PARALLEL_OPENS = 6
READ_SECONDS = 80.0
SECONDS_TO_KEEP = 90.0

READ_PROMPT = """Bạn là máy chép chữ. Chép lại nội dung từng ảnh tài liệu cho một kỹ sư không xem được ảnh.
Trước mỗi ảnh có dòng đánh số, ví dụ "=== ẢNH 3 ===". Với từng ảnh, theo đúng thứ tự, viết lại đúng dòng đánh số đó rồi chép nội dung ngay bên dưới. Không bỏ ảnh nào, kể cả ảnh chỉ có một dòng chữ.
- Chép nguyên văn, đủ dấu tiếng Việt: mã, tên file, tên người, chức danh, ngày, số, đơn vị, điều kiện, ghi chú nhỏ, chữ viết tay. Không sửa, không rút gọn, không dịch.
- Bảng: mỗi hàng một dòng, các ô cách nhau bằng " | ", chép cả hàng tiêu đề, không kẻ khung.
- Ô đánh dấu: ✓ là dấu tích, ✗ là dấu chéo, ☐ là ô trống; đặt đúng chỗ của nó.
- Chữ bị gạch ngang: ~~chữ~~. Con dấu: [dấu: chữ trong dấu]. Chữ ký: [chữ ký: tên nếu đọc được].
- Chỗ không đọc được: (không rõ). Không đoán. Ảnh không có chữ: [ảnh: tả ngắn trong một câu].
Chỉ viết bản chép, không nhận xét, không kết luận, không dùng markdown."""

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
        return {1: ""}
    texts = run("pdftotext", "-layout", "-enc", "UTF-8", "-l", "40", path, "-").split("\f")[:-1]
    scans = {n: "" for n, text in enumerate(texts, 1) if len("".join(text.split())) < 5}
    letters = "".join("".join(texts).split())
    if not wanted or len(texts) > 3 or len(letters) > 6000 or len(scans) == len(texts):
        return scans
    is_plain = 40 * len(re.findall("[\u1ea0-\u1ef9]", letters)) > len(letters) and len(run("pdfimages", "-list", path).splitlines()) < 3
    return {n: re.sub(r"(?<=\S) {2,}(?=\S)", gap, text) if is_plain else "" for n, text in enumerate(texts, 1)}


found = []
for base, dirs, names in os.walk(sys.argv[1]):
    dirs[:] = [d for d in dirs if not d.startswith(".") and os.path.join(base, d) != "/app/output"]
    names = [n for n in names if n in wanted or not wanted and not n.startswith("_vnpt_")]
    found += [os.path.join(base, n) for n in names if n.lower().endswith(PICTURES + (".pdf",))]
found += [path for path in wanted if path.startswith("/") and os.path.isfile(path)]
with concurrent.futures.ThreadPoolExecutor(6) as pool:
    jobs = [(path, pool.submit(pages, path)) for path in sorted(found)[:300]]
print(json.dumps({path: job.result() for path, job in jobs if not job.exception()}))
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


def _clean(text: str) -> str:
    lines: list[str] = []
    for line in text.translate(_SIGNS).splitlines():
        line = _TABLE_EDGE_RE.sub("", " ".join(line.split()).strip("`"))
        if line and not _TABLE_LINE_RE.fullmatch(line) and lines[-3:] != [line] * 3:
            lines.append(line)
    return "\n".join(lines)[:MAX_PAGE_CHARS]


def split_reply(reply: str, count: int) -> dict[int, str]:
    parts = _MARK_RE.split(unicodedata.normalize("NFC", reply))
    texts: dict[int, str] = {}
    for number, text in zip(map(int, parts[1::2]), map(_clean, parts[2::2])):
        if text and 1 <= number <= count:
            texts.setdefault(number, text)
    if count == 1 and not texts and _clean(reply):
        texts[1] = _clean(reply)
    return texts


def _cut(text: str, cap: int) -> str:
    return text if len(text) <= cap else f"{text[: cap * 2 // 3]} … {text[-(cap // 3) :]}"


def _write_pages(lines: Iterable[Line], cap: int, many: bool, *, folded: bool = True) -> str:
    pages: dict[int, list[str]] = {}
    for line in lines:
        pages.setdefault(line.page, []).append(line.text)
    joints = {number: " / " if folded or len(texts) <= 8 else "\n  " for number, texts in pages.items()}
    return (" / " if folded else "\n  ").join(f"tr.{n} " * many + _cut(joints[n].join(texts), cap) for n, texts in pages.items())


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
        self._ask = ask
        self._deadline = deadline
        self._calls = asyncio.Semaphore(PARALLEL_CALLS)
        self._opens = asyncio.Semaphore(PARALLEL_OPENS)
        self._folders: set[str] = set()
        self._waiting: dict[Page, None] = {}
        self._rotations: dict[Page, str] = {}
        self._fresh: dict[Page, None] = {}
        self._failures = 0
        self._saved = False
        self.texts: dict[Page, str] = {}
        self.tokens = 0

    async def read(self, shown: dict[Page, View], downloaded: Sequence[str] = (), tried: Sequence[str] = ()) -> list[Page]:
        self._fresh = {}
        room = self._deadline - time.monotonic() - SECONDS_TO_KEEP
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
        self._folders.update(() if names else (folder,))
        with contextlib.suppress(Exception):
            listed = await self._env.exec(f"timeout 15 python3 -B -c {shlex.join([LIST_PY, folder, *names])}", timeout_sec=20)
            found = json.loads(listed.stdout)
            for path in sorted(found, key=_natural):
                for number, text in found[path].items():
                    page = Page(path, int(number))
                    if page not in self.texts and text:
                        self._keep(page, _clean(text))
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

    async def _copy(self, batch: list[tuple[Page, Picture]], again: bool = True) -> None:
        content: list[dict[str, Any]] = []
        for number, (_, picture) in enumerate(batch, 1):
            content.append({"type": "text", "text": f"=== ẢNH {number} ==="})
            content.append({"type": "image_url", "image_url": {"url": picture.url}})
        content.append({"type": "text", "text": f"Chép đủ {len(batch)} ảnh trên, mỗi ảnh mở đầu bằng dòng đánh số của nó."})
        reply = ""
        async with self._calls:
            try:
                reply = await self._ask(READ_PROMPT, content, min(6_000, 300 + sum(max(200, item.tokens) for _, item in batch)))
                self._failures = 0
            except Exception:
                self._failures += 1
        texts = split_reply(reply, len(batch))
        for number, text in texts.items():
            self._keep(batch[number - 1][0], text)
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
        self._saved = False
        with contextlib.suppress(Exception), tempfile.TemporaryDirectory() as folder:
            copy = pathlib.Path(folder) / "ban_chep_anh.txt"
            copy.write_text(text + "\n", encoding="utf-8", newline="\n")
            await asyncio.wait_for(self._env.upload_file(str(copy), COPY_PATH), timeout=10)
            self._saved = True

    def _sorted(self) -> list[Page]:
        return sorted(self.texts, key=lambda page: (_natural(page.path), page.number))

    def render(self, limit: int = MAX_BLOCK_CHARS) -> str:
        if not self.texts:
            return ""
        saved = f' Bản đủ nằm ở {COPY_PATH}, mỗi trang mở đầu bằng "=== đường dẫn#page=số ===", lọc được bằng python hoặc grep.' * self._saved
        header = (
            f"Máy đã đọc {len(self.texts)} trang ảnh, scan, PDF dưới đây thành chữ (có thể sai vài chữ). Đây là nội dung thật của các "
            "file đó: dùng luôn để làm bài, không mở từng trang nữa. Mã phải lấy đúng như chữ trong trang, số trong tên file không phải "
            "là mã. Trang nào quyết định đáp án thì mở gộp ảnh của chúng trong một lượt để soát mã, số, dấu ✓/✗."
            f"{saved}"
        )
        body = ""
        for cap in (MAX_PAGE_CHARS, 600, 350, 220, 140):
            body = "\n".join(self._rows(cap))
            if len(header) + len(body) < limit:
                return f"{header}\n{body}"
        cut = body[: limit - len(header)].rpartition("\n")[0]
        return f"{header}\n{cut}\n(còn nữa{f', xem {COPY_PATH}' * self._saved})"

    def _rows(self, cap: int) -> Iterable[str]:
        series: dict[str, dict[str, list[Line]]] = {}
        for page in self._sorted():
            files = series.setdefault(re.sub(r"\d+", "#", page.path), {})
            files.setdefault(posixpath.basename(page.path), []).extend(Line(page.number, text) for text in self.texts[page].splitlines())
        folder = ""
        for form, files in sorted(series.items(), key=lambda item: (posixpath.dirname(item[0]), len(item[1]) > 3)):
            if posixpath.dirname(form) != folder:
                folder = posixpath.dirname(form)
                yield f"[{folder}]"
            if len(files) > 3:
                yield from self._short_rows(files, cap)
            else:
                yield from (f"{name}: {_write_pages(lines, max(cap, 2_000), lines[-1].page > 1, folded=False)}" for name, lines in files.items())

    @staticmethod
    def _short_rows(files: dict[str, list[Line]], cap: int) -> Iterable[str]:
        names, lines = [*files], [*files.values()]
        shortener = SeriesShortener(series_labels(names), lines)
        own = [shortener.own_lines(number) for number in range(len(lines))]
        many = any(file[-1].page > 1 for file in lines)
        sample = shortener.sample
        if sum(map(len, own)) < 0.8 * sum(map(len, lines)):
            yield (
                f"({len(names)} file cùng mẫu dưới đây: {names[sample]} chép đủ, file khác chỉ ghi phần riêng, đã bỏ câu giống hệt "
                f"{names[sample]} và câu chỉ nhắc lại mã, tên, tiêu đề đã có trong cùng file.)"
            )
            own[sample] = lines[sample]
        else:
            own = lines
        for number, name in enumerate(names):
            missing = [_cut(text, 60) for text in shortener.missing(number)] if own is not lines else []
            note = f" (riêng file này không có câu: {'; '.join(missing[:3])}{'...' * (len(missing) > 3)})" * bool(missing)
            yield f"{name}: {_write_pages(own[number], cap, many)}{note}"

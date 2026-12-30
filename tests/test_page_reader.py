from __future__ import annotations

import asyncio
import base64
import io
import json
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest
from PIL import Image

from track2_harness import fact_compactor, page_reader
from track2_harness.agent import VNPTAgent
from track2_harness.fact_compactor import FactCompactor, _new_downloads, estimate_messages_tokens
from track2_harness.page_reader import COPIES_FROM_RE, COPY_PATH, LIST_PY, Page, PageReader, View, split_reply, trim
from track2_harness.pinned_facts import PinnedFacts
from track2_harness.protocols import BootstrapInfo, ExecResult, ImagePayload, ToolResult
from track2_harness.tools.bootstrap import describe_documents
from track2_harness.tools.webdigest import DIGEST_COPY, DIGEST_END, DIGEST_START, digest_in, shorten_digest

TASK = "=== NHIỆM VỤ ===\nLọc phiếu HS-201.\n\n=== ẢNH CHỤP MÔI TRƯỜNG (TURN 0) ===\ncwd=/app\n"
FORM = "/app/files/phieu_{:02}.pdf"
RULES = "/app/files/quy_che.pdf"
SCANS = "PDF chỉ là ảnh scan, không có lớp chữ (19 trang): /app/files/phieu_{01..06}.pdf (3 trang/file), /app/files/quy_che.pdf (1 trang/file)"


def picture(red, green, size=(640, 400), box=(100, 100, 300, 200)):
    page = Image.new("RGB", size, "white")
    page.paste((red, green, 50), box)
    buffer = io.BytesIO()
    page.save(buffer, "PNG")
    return base64.b64encode(buffer.getvalue()).decode()


def url_of(red, green, **options):
    return "data:image/png;base64," + picture(red, green, **options)


def text_of_page(file, page):
    if file == 99:
        return "QUY CHẾ\nChỉ nhận phiếu có dấu tích"
    return f"PHIẾU #{file:02} trang {page}\nMã HS-{200 + file}\nĐọc đủ cả ba trang rồi mới kết luận, không được bỏ sót trang nào."


class Office:
    def __init__(self, files=6, pages=3):
        self.listing = {FORM.format(n): dict.fromkeys(range(1, pages + 1), "") for n in range(1, files + 1)} | {RULES: {1: ""}}
        self.downloads = {}
        self.opened, self.saved, self.asked = [], {}, []
        self.broken = lambda number: False
        self.skip = lambda file, page: False
        self.delay = 0

    async def exec(self, command, timeout_sec=None):
        folder, *names = shlex.split(command)[6:]
        found = {path: pages for path, pages in self.downloads.items() if {path, path.rpartition("/")[2]} & {*names}} if names else self.listing
        assert "python3 -B -c" in command and folder == ("/tmp" if names else folder)
        return ExecResult(json.dumps(found), "", 0)

    async def upload_file(self, source, target):
        with open(source, encoding="utf-8") as copy:
            self.saved[target] = copy.read()

    async def inspect_image(self, env, path, page=1, crop_box=None, **options):
        self.opened.append((path, page))
        file = 99 if path == RULES else int(path[-6:-4])
        image = ImagePayload("image/png", picture(file, page), 640, 400, source_ref=f"{path}#page={page}")
        shown = f"(orig=640x400, sent=640x400, fmt=image/png, crop={crop_box}, rot={options.get('rotate_deg', 0)}, enhance=none, est_tokens~250)"
        return ToolResult(output=f"Loaded image {path}#page={page} {shown}", images=(image,))

    async def ask(self, prompt, content, max_tokens):
        assert "máy chép chữ" in prompt and 300 < max_tokens <= 6_000
        images = [part["image_url"]["url"] for part in content if part["type"] == "image_url"]
        self.asked.append(len(images))
        await asyncio.sleep(self.delay)
        if self.broken(len(self.asked)):
            raise RuntimeError("máy bận")
        rows = []
        for number, url in enumerate(images, 1):
            page = Image.open(io.BytesIO(base64.b64decode(url.partition(",")[2])))
            file, page_number, _ = page.getpixel((page.width // 2, page.height // 2))
            if not self.skip(file, page_number):
                rows.append(f"=== ẢNH {number} ===\n{text_of_page(file, page_number)}")
        return "\n\n".join(rows)

    def reader(self, **options):
        return PageReader(self, self, self.ask, **options)


def view(file, page):
    return {Page(RULES if file == 99 else FORM.format(file), page): View(url_of(file, page))}


async def test_one_opened_page_brings_every_page_of_the_folder():
    office = Office()
    reader = office.reader()
    fresh = await reader.read(view(2, 1))
    assert len(fresh) == len(reader.texts) == 19 and fresh[0] == Page(FORM.format(2), 1)
    assert reader.texts[Page(FORM.format(5), 3)].startswith("PHIẾU #05 trang 3\nMã HS-205")
    assert sorted(office.asked) == [7, 12] and (FORM.format(2), 1) not in office.opened
    assert office.saved[COPY_PATH].count("=== /app/files/") == 19 and f"=== {RULES}#page=1 ===\nQUY CHẾ" in office.saved[COPY_PATH]
    assert await reader.read(view(3, 1)) == [] and len(office.asked) == 2


async def test_a_page_left_out_is_asked_again_once():
    office = Office(files=2)
    office.skip = lambda file, page: page == 2 and len(office.asked) == 1 or (file, page) == (1, 3)
    reader = office.reader()
    await reader.read(view(1, 1))
    assert office.asked == [7, 3] and set(office.listing[FORM.format(1)]) - {page.number for page in reader.texts if page.path == FORM.format(1)} == {3}
    await reader.read(view(2, 1))
    assert len(office.asked) == 2


async def test_a_page_with_empty_boxes_gets_a_second_and_larger_look():
    office, sizes = Office(files=3, pages=1), []

    async def ask(prompt, content, max_tokens):
        looks_again = "Đây là lần xem lại" in content[-1]["text"]
        urls = [part["image_url"]["url"] for part in content if part["type"] == "image_url"]
        sizes.append((looks_again, [Image.open(io.BytesIO(base64.b64decode(url.partition(",")[2]))).width for url in urls]))
        reply = await office.ask(prompt, content, max_tokens)
        return reply.replace("Mã HS-201", f"Mã HS-201 | {'✓' if looks_again else '☐'}").replace("Mã HS-202", "Mã HS-202 | ☐")

    reader = PageReader(office, office, ask)
    await reader.read(view(3, 1))
    assert "Mã HS-201 | ✓" in reader.texts[Page(FORM.format(1), 1)] and "Mã HS-202 | ☐" in reader.texts[Page(FORM.format(2), 1)]
    usual, large = [widths for again, widths in sizes if not again], [widths for again, widths in sizes if again]
    assert len(large) == 1 and len(large[0]) == 2 and min(large[0]) == 2 * max(map(max, usual))
    assert "✓" in office.saved[COPY_PATH]


async def test_a_broken_model_is_left_alone_and_the_rest_is_read_later():
    office = Office(files=8)
    office.broken = lambda number: True
    reader = office.reader()
    assert await reader.read(view(1, 1)) == [] and not office.saved
    assert 3 <= len(office.asked) <= 6
    asked = len(office.asked)
    assert await reader.read(view(2, 1)) == [] and len(office.asked) == asked

    office = Office(files=8)
    office.broken = lambda number: number == 1
    reader = office.reader()
    assert len(await reader.read(view(1, 1))) == 25


async def test_slow_reading_stops_in_time_and_goes_on_at_the_next_view(monkeypatch):
    monkeypatch.setattr(page_reader, "READ_SECONDS", 0.6)
    office = Office(files=8)
    office.delay = 30
    reader = office.reader()
    assert await reader.read(view(1, 1)) == []
    office.delay = 0
    assert len(await reader.read(view(99, 1))) == 25

    office = Office()
    assert await office.reader(deadline=0.0).read(view(1, 1)) == [] and not office.asked


async def test_reading_stops_at_the_token_limit(monkeypatch):
    monkeypatch.setattr(page_reader, "MAX_TOTAL_TOKENS", 1_000)
    office = Office(files=9)
    reader = office.reader()
    await reader.read(view(1, 1))
    assert 10 <= len(reader.texts) <= 20
    await reader.read(view(9, 3))
    assert reader.texts[Page(FORM.format(9), 3)].startswith("PHIẾU #09 trang 3")


async def test_a_turned_page_is_copied_again_and_own_results_are_not():
    office = Office(files=1)
    reader = office.reader()
    await reader.read(view(1, 1))
    page = Page(FORM.format(1), 1)
    assert await reader.read({page: View(url_of(7, 1), "90")}) == [page] and "#07" in reader.texts[page]
    assert await reader.read({Page("/app/output/bieu_do.png", 1): View(url_of(1, 1))}) == []


async def test_downloads_are_copied_and_their_text_layer_costs_nothing():
    office = Office(files=2)
    office.downloads = {"/tmp/thu_01.pdf": {1: "THƯ MỜI | Mã HS-900", 2: ""}, "/tmp/thu_02.pdf": {1: "LÀM RÕ"}}
    reader = office.reader()
    fresh = await reader.read({}, ["thu_01.pdf", "la.png"])
    assert fresh == [Page("/tmp/thu_01.pdf", 1), Page("/tmp/thu_01.pdf", 2)] and office.asked == [1]
    assert reader.texts[fresh[0]] == "THƯ MỜI | Mã HS-900" and "trang 2" in reader.texts[fresh[1]]
    assert await reader.read({}, ["thu_01.pdf"]) == [] and await reader.read({}, []) == []
    assert await reader.read({}, ["thu_01.pdf", "thu_02.pdf"]) == [Page("/tmp/thu_02.pdf", 1)] and office.asked == [1]
    assert len(await reader.read(view(1, 1))) == 7


FAKE_POPPLER = """
import subprocess, types
def run(command, **options):
    name = command[-2] if command[0] == "pdftotext" else command[-1]
    pages = {"thu": ["Kính gửi quý công ty đã kiể    m toán,  mời dự thầu"], "dau": ["Kính gửi quý công ty đã duyệt"], "ma": ["Céng ty cæ phÇn"], "scan": ["", ""],
             "dai": ["Điều khoản đã ký kết"] * 4}[name.replace("\\\\", "/").rpartition("/")[2][:-4]]
    images = "page num\\n----\\n" + "1 0 image\\n" * ("dau" in name)
    return types.SimpleNamespace(stdout=("".join(page + "\\f" for page in pages) if command[0] == "pdftotext" else images).encode())
subprocess.run = run
"""


def test_the_list_script_trusts_only_a_clean_text_layer(tmp_path):
    for name in ("thu.pdf", "dau.pdf", "ma.pdf", "scan.pdf", "dai.pdf", "khac.png", "anh.png"):
        (tmp_path / name).write_bytes(b"x")

    def listed(*names):
        command = [sys.executable, "-X", "utf8", "-c", FAKE_POPPLER + LIST_PY, str(tmp_path), *names]
        done = subprocess.run(command, capture_output=True, text=True, check=True, encoding="utf-8")
        return {path.replace("\\", "/").rpartition("/")[2]: pages for path, pages in json.loads(done.stdout).items()}

    assert listed("thu.pdf", "dau.pdf", "ma.pdf", "scan.pdf", "dai.pdf", "anh.png") == {
        "thu.pdf": {"1": "Kính gửi quý công ty đã kiể m toán, | mời dự thầu"},
        "dau.pdf": {"1": ""},
        "ma.pdf": {"1": ""},
        "scan.pdf": {"1": "", "2": ""},
        "dai.pdf": {},
        "anh.png": {"1": ""},
    }
    assert {name for name, pages in listed().items() if pages} == {"scan.pdf", "khac.png", "anh.png"}
    assert listed("/khong/co.pdf") == {}


def test_the_list_script_finds_pictures_but_not_results(tmp_path):
    for name in ("anh_1.png", "con/anh_2.JPG", "ghi_chu.txt", ".an/anh_3.png", "_vnpt_pdf_p1.png", "hong.pdf"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(b"x")
    done = subprocess.run([sys.executable, "-c", LIST_PY, str(tmp_path)], capture_output=True, text=True, check=True)
    assert {path.replace("\\", "/").removeprefix(tmp_path.as_posix()): pages for path, pages in json.loads(done.stdout).items()} == {
        "/anh_1.png": {"1": ""},
        "/con/anh_2.JPG": {"1": ""},
    }


def test_blank_margins_are_cut_before_sending():
    small = trim(url_of(1, 1, size=(1300, 900), box=(100, 100, 400, 300)))
    assert small.tokens == 332 * 232 // 1024 and small.url.startswith("data:image/png;base64,")
    full = url_of(1, 1, size=(600, 400), box=(5, 5, 590, 390))
    assert trim(full).url == full
    assert trim(url_of(1, 1, box=(0, 0, 0, 0))) is None


@pytest.mark.parametrize(
    ("reply", "count", "texts"),
    [
        ("=== ẢNH 1 ===\nA\n\n=== ẢNH 2 ===\n| Mã | Hiệu lực |\n|---|---|\n| HS-1 | ☑ |", 2, {1: "A", 2: "Mã | Hiệu lực\nHS-1 | ✓"}),
        ("**ẢNH 1**\nA\nẢNH 3:\nC\n=== ẢNH 9 ===\nlạ", 3, {1: "A", 3: "C"}),
        ("=== ẢNH 1 ===\nKý | √ | ✔️\nDấu | ✖ | □\n4 đêm × 610.000 đ", 1, {1: "Ký | ✓ | ✓\nDấu | ✗ | ☐\n4 đêm × 610.000 đ"}),
        ("Chỉ một dòng", 1, {1: "Chỉ một dòng"}),
        ("Không đánh số", 2, {}),
        ("=== ẢNH 1 ===\n" + "lặp\n" * 500, 1, {1: "lặp\n" * 15 + "[đã gộp 485 dòng lặp liên tiếp]"}),
    ],
)
def test_the_reply_is_split_by_page(reply, count, texts):
    assert split_reply(reply, count) == texts


async def test_the_block_names_every_page_and_repeats_nothing():
    office = Office(files=20)
    reader = office.reader()
    await reader.read(view(1, 1))
    block = reader.render()
    assert block.count("không được bỏ sót trang nào") == 3 and "quy_che.pdf: QUY CHẾ / Chỉ nhận phiếu có dấu tích" in block
    pages = "tr.1 PHIẾU #{0:02} trang 1 / Mã HS-2{0:02} / tr.2 PHIẾU #{0:02} trang 2 / tr.3 PHIẾU #{0:02} trang 3"
    rows = [f"phieu_{n:02}.pdf: {pages.format(n)}" for n in range(2, 21)]
    assert "(20 file cùng mẫu dưới đây: phieu_01.pdf chép đủ" in block and set(rows) <= set(block.splitlines())
    reader.texts[Page(FORM.format(3), 2)] = "Dòng dài " * 400 + "| ✗"
    assert "| ✗ / tr.3 PHIẾU #03" in reader.render(6_000) and len(reader.render(6_000)) < 6_000
    assert len(reader.render(2_000)) < 2_100 and COPY_PATH in reader.render(2_000)


@pytest.mark.parametrize("row,told", [("Gói 1 | ✓\nGói 2 | ✗", True), ("Gói 1 | ✓", False), ("Gói 2 | ✗", False)])
def test_the_copies_say_what_a_crossed_out_row_means(row, told):
    reader = Office().reader()
    reader.texts[Page(FORM.format(1), 1)] = f"Gói | Chọn\n{row}"
    assert ("✗ là KHÔNG" in reader.render()) is told


def test_the_first_prompt_says_the_scans_are_copied():
    raw = json.dumps({"documents": [], "scans": [["/app/files/a.pdf", 3], ["/app/files/b.pdf", 1]], "hidden": 0})
    assert "mỗi lượt gọi 4 trang" in describe_documents(raw) and not COPIES_FROM_RE.search(describe_documents(raw))
    assert COPIES_FROM_RE.findall(describe_documents(raw, True)) == ["/app"]
    assert PinnedFacts(TASK + describe_documents(raw, True)).scan_pages == {"/app/files/a.pdf": 3, "/app/files/b.pdf": 1}


@pytest.mark.parametrize("pictures, files, told", [(2, 5, True), (0, 5, False), (5, 5, False)])
def test_pictures_next_to_other_files_are_copied_at_the_start(pictures, files, told):
    raw = json.dumps({"documents": [["/app/files/a.txt", 0, [], "a", 0]], "scans": [], "hidden": 0, "pictures": pictures, "files": files})
    assert COPIES_FROM_RE.findall(describe_documents(raw, True)) == ["/app"] * told and "file ảnh" not in describe_documents(raw)


def open_turn(call_id, *pages, crop=None, text=""):
    refs = [f"{path}#page={page}" for path, page in pages]
    calls = [
        {"id": f"{call_id}{n}", "type": "function", "function": {"name": "inspect_image", "arguments": json.dumps({"path": path, "page": page, "crop_box": crop})}}
        for n, (path, page) in enumerate(pages)
    ]
    shown = f"(orig=640x400, sent=640x400, fmt=image/png, crop={crop}, rot=0, enhance=none, est_tokens~250)"
    results = [{"role": "tool", "tool_call_id": call["id"], "content": f"Loaded image {ref} {shown}"} for call, ref in zip(calls, refs)]
    parts = []
    for ref, (path, page) in zip(refs, pages):
        parts.append({"type": "text", "text": f"[Image from inspect_image: {ref}]"})
        parts.append({"type": "image_url", "image_url": {"url": url_of(99 if path == RULES else int(path[-6:-4]), page)}})
    return [{"role": "assistant", "content": text, "tool_calls": calls}, *results, {"role": "user", "content": parts}]


def shell_turn(call_id, command, output, text=""):
    call = {"id": call_id, "type": "function", "function": {"name": "run_shell", "arguments": json.dumps({"command": command})}}
    return [{"role": "assistant", "content": text, "tool_calls": [call]}, {"role": "tool", "tool_call_id": call_id, "content": f"[exit_code=0]\n{output}"}]


def dump(messages):
    return json.dumps(messages, ensure_ascii=False)


async def play(compactor, turns, summarizer=None):
    messages = [{"role": "system", "content": "Quy tắc"}, {"role": "user", "content": TASK}]
    for turn in turns:
        messages = await compactor.compact_with_llm(messages, summarizer=summarizer)
        messages += turn
    return await compactor.compact_with_llm(messages, summarizer=summarizer)


async def test_every_page_is_copied_before_the_first_answer():
    office, compactor = Office(), FactCompactor()
    compactor.read_pages_with(office.reader())
    raw = json.dumps({"documents": [], "scans": [[FORM.format(1), 3]], "hidden": 0})
    task = [{"role": "system", "content": "Quy tắc"}, {"role": "user", "content": TASK + describe_documents(raw, True)}]
    first = await compactor.compact_with_llm(task)
    assert len(first) == 2 and "[BẢN CHÉP ẢNH]" in first[1]["content"] and "Mã HS-206" in first[1]["content"]
    assert first[1]["content"].endswith("[/LÀM NGAY LƯỢT NÀY]") and "data:image" not in dump(first)
    asked = len(office.asked)
    again = await compactor.compact_with_llm(first + shell_turn("a", "ls", "ok"))
    assert len(office.asked) == asked and again[1]["content"].count("Mã HS-206") == first[1]["content"].count("Mã HS-206")


async def test_a_picture_is_shown_once_and_its_text_stays():
    office = Office()
    compactor = FactCompactor()
    compactor.read_pages_with(office.reader())
    out = await play(compactor, [open_turn("a", (RULES, 1), (FORM.format(1), 1))])
    assert "[BẢN CHÉP ẢNH]" in out[1]["content"] and "HS-206" in out[1]["content"]
    note = out[-1]["content"][-1]["text"]
    assert dump(out).count("data:image") == 2 and "đã chép luôn 17 trang" in note and "chép dữ liệu thật" not in note
    event = compactor.take_events()[0]
    assert event[1]["event"] == "pages_copied" and event[1]["pages"] == 19 and f"=== {FORM.format(6)}#page=3 ===" in event[0]

    out = await compactor.compact_with_llm(out + shell_turn("b", "ls", "x"))
    assert "data:image" not in dump(out) and out[1]["content"].count("[BẢN CHÉP ẢNH]") == 1
    assert out[5]["content"] == [{"type": "text", "text": "[ảnh đã gỡ, nội dung có bằng chữ ở tin nhắn đầu tiên]"}]

    out = await compactor.compact_with_llm(out + open_turn("c", (FORM.format(1), 1)))
    assert "đang mở lại trang đã có bản chép: phieu_01.pdf#1" in out[-1]["content"][-1]["text"]
    assert len(office.asked) == 2 and dump(out).count("data:image") == 1


async def test_pages_given_as_text_are_not_copied_again():
    office = Office()
    compactor = FactCompactor()
    compactor.read_pages_with(office.reader())
    first, second = FORM.format(1), FORM.format(2)
    given = f"\n\n--- {first} (3 trang) ---\nPhiếu 1\n--- {second} (3 trang; trang 2, 3 là ảnh, xem bằng inspect_image) ---\nPhiếu 2"
    out = [{"role": "system", "content": "quy tắc"}, {"role": "user", "content": TASK + given}]
    out = await compactor.compact_with_llm(out + open_turn("a", (first, 1), (first, 3)))
    assert not office.asked and dump(out).count("data:image") == 2 and "đã có bằng chữ ở tin nhắn đầu tiên" in out[-1]["content"][-1]["text"]
    out = await compactor.compact_with_llm(out + shell_turn("b", "ls", "x"))
    assert "data:image" not in dump(out) and "nội dung có bằng chữ ở tin nhắn đầu tiên]" in dump(out[2:])
    out = await compactor.compact_with_llm(out + open_turn("c", (second, 2)))
    assert office.asked and "phieu_02.pdf: tr.1 PHIẾU #02" in out[1]["content"]


async def test_files_that_were_downloaded_are_copied_without_opening_them():
    office = Office()
    office.downloads = {"/tmp/thu_01.pdf": {1: "THƯ MỜI HS-900"}, "/tmp/anh_02.png": {1: ""}}
    compactor = FactCompactor()
    compactor.read_pages_with(office.reader())
    get = "curl -s http://mail.local/dinh-kem?ten={0} -o /tmp/{0}"
    out = await play(compactor, [shell_turn("a", f"{get.format('thu_01.pdf')} && {get.format('anh_02.png')}", "(no output)")])
    assert "thu_01.pdf: THƯ MỜI HS-900" in out[1]["content"] and "anh_02.png: PHIẾU #02" in out[1]["content"]
    assert out[-1]["content"].endswith("chép chữ trong thu_01.pdf, anh_02.png vào khối BẢN CHÉP ẢNH ở tin nhắn đầu tiên: đọc ở đó, không cần mở lại.]")
    assert office.asked == [1] and compactor.take_events()[0][1]["opened_by_model"] == 0
    before = dump(out)
    assert dump(await compactor.compact_with_llm(out)) == before
    office.downloads["/app/output/thu/thu_04.pdf"] = {1: "THƯ BỐN"}
    sent = shell_turn("s", "curl -s -d 'tep=thu_04.pdf' http://mail.local/gui -b /tmp/c > /tmp/kq.html", "đã gửi")
    assert _new_downloads(sent) == ["thu_04.pdf"]
    assert _new_downloads(shell_turn("p", "curl -s -b /tmp/c http://mail.local/thu", "<img src='/anh_02.png'>")) == []
    loop = "for f in a b; do curl -s http://mail.local/$f -o /tmp/$f; done; ls /tmp"
    assert _new_downloads(shell_turn("l", loop, "a_1.pdf  b_2.PNG  c.txt")) == ["a_1.pdf", "b_2.PNG"]
    saved = shell_turn("t", "curl -s http://mail.local/dinh-kem?ten=thu_04.pdf -o /app/output/thu/thu_04.pdf", "(no output)")
    assert _new_downloads(saved) == ["/app/output/thu/thu_04.pdf"]
    script = "python3 -c \"from webdoc import get; open('/app/output/ho_so/' + name, 'wb').write(get(url).body)\""
    listed = "a_1.pdf 38 KB\n\n[Đang có trong /app/output: ket_qua.json (9 byte), cu.pdf (9 byte); ho_so/ (2 file): a_1.pdf, b_2.pdf]"
    assert _new_downloads(shell_turn("w", script, listed)) == ["/app/output/ho_so/a_1.pdf"]
    assert _new_downloads(shell_turn("u", "ls /app/output", listed) + shell_turn("w", script, listed)) == []
    office.downloads["/app/output/ho_so/a_1.pdf"] = {1: "HỒ SƠ MỘT"}
    assert "a_1.pdf: HỒ SƠ MỘT" in (await compactor.compact_with_llm(out + shell_turn("w", script, listed)))[1]["content"]
    assert _new_downloads(shell_turn("w", script, "a_1.pdf 38 KB")) == _new_downloads(shell_turn("w", "ls /app/output/ho_so", listed)) == []
    out = await compactor.compact_with_llm(out + saved)
    assert "thu_04.pdf: THƯ BỐN" in out[1]["content"] and "đã chép chữ trong thu_04.pdf vào" in out[-1]["content"]
    office.downloads["/tmp/thu_03.pdf"] = {1: "THƯ BA"}
    failed = shell_turn("c", get.format("thu_03.pdf"), "x")
    failed[1]["content"] = "[exit_code=22]\nthu_03.pdf"
    for turn in (shell_turn("b", "ls /tmp", "thu_03.pdf"), failed, shell_turn("d", "curl -s http://mail.local/ | grep pdf", "thu_03.pdf")):
        out = await compactor.compact_with_llm(out + turn)
    assert "THƯ BA" not in dump(out) and dump(out).count("[đã chép ") == 2 and "đã chép chữ trong" not in dump(out)


async def test_a_scan_that_pdftotext_cannot_read_is_copied_at_once():
    office = Office()
    compactor = FactCompactor()
    compactor.read_pages_with(office.reader())
    loop = "for f in /app/files/*.pdf; do echo \"== $f\"; pdftotext $f - | head -50; done"
    out = [{"role": "system", "content": "quy tắc"}, {"role": "user", "content": f"{TASK}{SCANS}"}]
    out = await compactor.compact_with_llm(out + shell_turn("a", loop, "== /app/files/luat.pdf\nLuật có lớp chữ, đủ các điều khoản"))
    out = await compactor.compact_with_llm(out + shell_turn("d", "pdftotext /app/files/luat.pdf /tmp/luat.txt", "(no output)"))
    assert not office.asked and not office.opened
    out = await compactor.compact_with_llm(out + shell_turn("b", loop, f"== {FORM.format(1)}\n== {FORM.format(2)}\n"))
    assert sum(office.asked) == 19 and "chép chữ trong phieu_{01..06}.pdf, quy_che.pdf vào khối" in out[-1]["content"]
    asked = len(office.opened)
    out = await compactor.compact_with_llm(out + shell_turn("c", f"pdftotext {FORM.format(1)} -", "(no output)"))
    assert len(office.opened) == asked and "chép chữ trong" not in out[-1]["content"]


async def test_a_download_note_names_what_is_left_and_what_to_clean():
    office = Office()
    office.downloads = {"/tmp/thu_01.pdf": {1: "THƯ"}, "/app/output/thu_02.pdf": {1: "THƯ HAI"}}
    compactor = FactCompactor()
    compactor.read_pages_with(office.reader())
    out = [{"role": "system", "content": "quy tắc"}, {"role": "user", "content": f"{TASK}{SCANS}"}]
    out = await compactor.compact_with_llm(out + shell_turn("a", "curl -s http://mail.local/1 -o /tmp/thu_01.pdf", "(no output)"))
    assert "Chưa chép: /app/files/: phieu_{01..06}.pdf p1-3, quy_che.pdf p1; cần thì mở 1 trang" in out[-1]["content"]
    out = await compactor.compact_with_llm(out + open_turn("b", (FORM.format(1), 1)))
    assert out[3]["content"] == "[exit_code=0]\n(no output)\n[đã chép thu_01.pdf]"
    out = await compactor.compact_with_llm(out + shell_turn("c", "curl -s http://mail.local/2 -o /app/output/thu_02.pdf", "(no output)"))
    assert "Chưa chép" not in out[-1]["content"] and "GỢI Ý" not in out[-1]["content"]
    out = await compactor.compact_with_llm(out + shell_turn("d", "echo '{}' > /app/output/answer.json", "(no output)"))
    assert "nằm lẫn với kết quả: /app/output/: thu_02.pdf. Đề không yêu cầu nộp" in out[-1]["content"] and "chưa mở" not in out[-1]["content"]


async def test_an_old_long_analysis_is_cut_only_when_the_pages_are_copied():
    talk = {"role": "assistant", "content": "Phân tích: " + "từng phiếu " * 700 + "Kết luận: HS-201"}
    for opened, kept in ((open_turn("a", (FORM.format(1), 1)), False), (shell_turn("a", "ls", "x"), True)):
        office = Office()
        compactor = FactCompactor()
        compactor.read_pages_with(office.reader())
        out = await play(compactor, [opened, [dict(talk)], shell_turn("b", "ls", "x"), shell_turn("c", "ls", "x")])
        assert talk["content"] in [message.get("content") for message in out]
        out = await compactor.compact_with_llm(out + shell_turn("d", "ls", "x"))
        texts = [message["content"] for message in out if str(message.get("content")).startswith("Phân tích")]
        assert len(texts) == 1 and texts[0].endswith("Kết luận: HS-201") and (texts[0] == talk["content"]) == kept and (len(texts[0]) < 1_600) != kept


def sizes_of(message):
    urls = [part["image_url"]["url"] for part in message["content"] if part["type"] == "image_url"]
    return [Image.open(io.BytesIO(base64.b64decode(url.partition(",")[2]))).size for url in urls]


async def test_the_main_model_gets_pictures_without_blank_margins():
    office = Office()
    turn = open_turn("a", (RULES, 1), (FORM.format(1), 1))
    turn[1]["content"] = turn[1]["content"].replace("orig=640x400", "orig=1280x800")
    before = dump(turn)
    compactor = FactCompactor()
    compactor.read_pages_with(office.reader())
    out = await play(compactor, [turn])
    assert dump(turn) == before and sizes_of(turn[-1]) == [(640, 400)] * 2 and sizes_of(out[-1]) == [(232, 132)] * 2
    assert out[3]["content"].endswith("est_tokens~250) [đã cắt lề trắng, ảnh còn lại là vùng [168, 168, 632, 432] của trang]")
    assert out[4]["content"].endswith("vùng [84, 84, 316, 216] của trang]")
    again = await compactor.compact_with_llm(out)
    assert sizes_of(again[-1]) == [(232, 132)] * 2 and dump(again).count("đã cắt lề trắng") == 2
    assert "data:image" not in dump(await compactor.compact_with_llm(again + shell_turn("b", "ls", "x")))


async def test_opening_copied_pages_again_and_again_gets_a_stronger_warning():
    office = Office()
    compactor = FactCompactor()
    compactor.read_pages_with(office.reader())
    out = await play(compactor, [open_turn("a", (RULES, 1))])
    notes = []
    for n, page in enumerate([(FORM.format(1), 1), (FORM.format(2), 1), (FORM.format(3), 1), (FORM.format(3), 1)]):
        out = await compactor.compact_with_llm(out + open_turn(f"b{n}", page))
        notes.append(out[-1]["content"][-1]["text"])
        out = await compactor.compact_with_llm(out + shell_turn(f"c{n}", "ls", "x"))
    assert ["trong cùng một lượt tới" in note for note in notes] == [False, False, True, True]
    assert "lượt thứ 3 mở lại" in notes[2] and "lượt thứ 4 mở lại" in notes[3] and dump(out).count("lượt thứ") == 0
    out = await compactor.compact_with_llm(out + open_turn("d", (FORM.format(4), 1), crop=[0, 0, 9, 9]))
    assert "lượt thứ" not in dump(out)


async def test_only_whole_pages_are_cut_and_only_with_the_reader():
    office = Office()
    out = await play(FactCompactor(), [open_turn("a", (RULES, 1))])
    assert sizes_of(out[-1]) == [(640, 400)] and "cắt lề" not in dump(out)
    compactor = FactCompactor()
    compactor.read_pages_with(office.reader())
    out = await play(compactor, [open_turn("a", (RULES, 1), crop=[0, 0, 9, 9])])
    assert sizes_of(out[-1]) == [(640, 400)] and "cắt lề" not in dump(out)
    both = open_turn("b", (RULES, 1), (RULES, 1))
    both[2]["content"] = both[2]["content"].replace("crop=None", "crop=(0, 0, 9, 9)")
    out = await compactor.compact_with_llm(out + both)
    assert sizes_of(out[-1]) == [(640, 400)] * 2 and "cắt lề" not in dump(out)


@pytest.mark.parametrize("kind", ["PNG", "JPEG"])
def test_the_size_of_a_picture_is_read_from_its_header(kind):
    buffer = io.BytesIO()
    Image.effect_noise((800, 512), 60).convert("RGB").save(buffer, kind)
    url = f"data:image/{kind.lower()};base64,{base64.b64encode(buffer.getvalue()).decode()}"
    message = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}
    assert estimate_messages_tokens([message]) == 401


async def test_the_copied_text_outlives_a_summary():
    asked = []

    async def summarizer(text):
        asked.append(text)
        return "ĐÃ XONG: đã xem phiếu"

    office = Office()
    compactor = FactCompactor(summarize_threshold_tokens=5_000, min_threshold_tokens=5_000)
    compactor.read_pages_with(office.reader())
    turns = [open_turn("a", (FORM.format(1), 1)), *(shell_turn(f"s{n}", f"cat /app/so_{n}", "x", "suy luận " * 300) for n in range(9))]
    out = await play(compactor, turns, summarizer)
    text = out[1]["content"]
    assert asked and "BẢN CHÉP ẢNH giữ riêng" in asked[0] and "PHIẾU #05" not in asked[0].partition("=== NEWER TURNS")[0]
    assert text.index("[BẢN CHÉP ẢNH]") < text.index("[PINNED FACTS]") < text.index("[WORKING SCRATCHPAD]")
    assert "\nphieu_05.pdf: tr.1 PHIẾU #05" in text and "Ghi chú của bạn" not in text and "chưa xem" not in text


async def test_cropped_views_and_a_silent_reader_keep_the_old_reminder():
    office = Office()
    compactor = FactCompactor()
    compactor.read_pages_with(office.reader())
    out = await play(compactor, [open_turn("a", (FORM.format(1), 1), crop=[0, 0, 9, 9])])
    assert not office.asked and "chép dữ liệu thật" in out[-1]["content"][-1]["text"]

    office.broken = lambda number: True
    out = await compactor.compact_with_llm(out + open_turn("b", (FORM.format(1), 1)))
    assert office.asked and "BẢN CHÉP ẢNH" not in dump(out) and "chép dữ liệu thật" in out[-1]["content"][-1]["text"]

    async def crash(*_):
        raise ValueError

    compactor = FactCompactor()
    compactor.read_pages_with(SimpleNamespace(read=crash, texts={}, tokens=0, ask=office.ask, deadline=float("inf")))
    out = await play(compactor, [open_turn("a", (FORM.format(1), 1))])
    assert compactor.take_events()[0][1] == {"event": "page_reader_failed"} and dump(out).count("data:image") == 1


def test_codes_nobody_ever_saw_are_not_called_real():
    facts = PinnedFacts(TASK)
    page = Page(FORM.format(1), 1)
    for message in open_turn("a", page):
        facts.observe(message)
    facts.observe({"role": "assistant", "content": "Tôi thấy HS-202 và HS-915.", "tool_calls": []})
    assert "HS-915" in facts.render()
    facts.add_pages({page: "Phiếu HS-202"})
    assert "HS-915" not in facts.render() and "HS-202" in facts.render()


@pytest.mark.parametrize("enabled", [True, False])
async def test_the_agent_reads_every_scan_after_the_first_one(tmp_path, enabled):
    office = Office()

    class Model:
        registry = SimpleNamespace(flash="nhom/v-flash", swift="nhom/v-swift", pro="nhom/v-pro")
        prompts = []

        async def chat_completion(self, tier, messages, **options):
            calls, text = [], ""
            if tier == "flash":
                text = await office.ask(messages[0]["content"], messages[1]["content"], options["max_tokens"])
            else:
                self.prompts.append(json.loads(json.dumps(messages)))
                steps = [("inspect_image", {"path": FORM.format(1), "page": 1}), ("finish_task", {"summary": "xong"})]
                name, arguments = steps[min(len(self.prompts), 2) - 1]
                calls = [SimpleNamespace(id=f"c{len(self.prompts)}", function=SimpleNamespace(name=name, arguments=json.dumps(arguments)))]
            message = SimpleNamespace(content=text, tool_calls=calls, reasoning_content=None)
            usage = SimpleNamespace(prompt_tokens=100, completion_tokens=10, prompt_tokens_details=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=usage)

    class Tools:
        inspect_image = office.inspect_image

        async def verify_outputs(self, env, summary, read_only_dirs=()):
            return ToolResult(output="[finish_verify ok=True]\nVERIFY_OK")

        async def inspect(self, env):
            return BootstrapInfo("/app", "/app/files", False, False, False, "none", (), {}, "cwd=/app")

    model, tools = Model(), Tools()
    model.prompts = []
    context = SimpleNamespace(n_input_tokens=0, n_output_tokens=0, n_cache_tokens=0, metadata={})
    agent = VNPTAgent(logs_dir=tmp_path, llm_client=model, bootstrapper=tools, vision_tool=tools, verifier=tools, enable_scan_reader=enabled)
    await agent.run("Đọc phiếu", office, context)
    saved = json.loads((tmp_path / "trajectory.json").read_text(encoding="utf-8"))
    copied = [step for step in saved["steps"] if step.get("extra", {}).get("event") == "pages_copied"]
    assert len(copied) == enabled and ("PHIẾU #06 trang 3" in dump(model.prompts[1])) == enabled
    assert context.n_input_tokens == 200 + 200 * enabled


def test_pages_read_from_a_moved_file_are_not_called_unread():
    facts = PinnedFacts(TASK)
    facts.scan_pages = {"/app/files/a.pdf": 2, "/app/files/b.pdf": 1, "/app/files/c.png": 1, "/app/moi/a.pdf": 1}
    facts.add_pages({Page("/tmp/ho_so/b.pdf", 1): "Phiếu 2", Page("/tmp/ho_so/c.png", 1): "Bảng"})
    assert facts.unread() == "/app/files/: a.pdf p1-2, /app/moi/: a.pdf p1"
    facts.viewed = {"/tmp/ho_so/a.pdf": {2}}
    assert facts.unread() == "/app/files/: a.pdf p1, /app/moi/: a.pdf p1"
    facts.viewed = {"/app/files/a.pdf": {1, 2}}
    assert facts.unread() == "/app/moi/: a.pdf p1"


ROWS = "\n".join(f"PX-{n} | Khách {n} | {n}00 | " + "ghi chú dài " * 12 for n in range(1, 31))
SITE = (
    f"{DIGEST_START} (mở bằng GET) ===\nCách dùng: đọc phần dưới.\n--- Phiếu | http://kho.local/phieu | 30 dòng ---\n{ROWS}\n"
    "Form ngay trên trang này:\nLập phiếu: FORM POST /phieu/moi Mã {ma=}\n--- Thư | http://kho.local/thu | 1 dòng ---\nM-1 | Hỏi phiếu\n"
)


@pytest.mark.parametrize("can_save", [True, False])
async def test_the_start_material_gets_short_once_it_has_been_used(monkeypatch, can_save):
    monkeypatch.setattr(fact_compactor, "MAX_OLD_PAGES_CHARS", 900)
    office, compactor = Office(files=20), FactCompactor()
    compactor.read_pages_with(office.reader())
    if not can_save:
        monkeypatch.setattr(office, "upload_file", None)
    messages = [{"role": "system", "content": "Quy tắc"}, {"role": "user", "content": f"{TASK}{SITE}{DIGEST_END}\n"}]
    sizes = []
    turns = [open_turn("a", (RULES, 1)), *(shell_turn(f"s{n}", "ls", "x") for n in range(8)), open_turn("b", (FORM.format(2), 1))]
    for turn in turns:
        messages = await compactor.compact_with_llm(messages) + turn
        sizes.append(len(messages[1]["content"]))
    messages = await compactor.compact_with_llm(messages)
    start = messages[1]["content"]
    assert start.startswith("=== NHIỆM VỤ ===\nLọc phiếu HS-201.") and start.count("[BẢN CHÉP ẢNH]") == start.count(DIGEST_START) == 1
    assert sizes[1] == sizes[fact_compactor.FULL_START_TURNS - 1]
    assert (sizes[-1] < 0.5 * sizes[1]) is can_save and (COPY_PATH in start) is can_save
    assert (ROWS in start) is not can_save and "Lập phiếu: FORM POST /phieu/moi Mã {ma=}" in start
    if can_save:
        assert office.saved[DIGEST_COPY] == SITE and DIGEST_COPY in start and office.saved[COPY_PATH].count("=== /app/files/") == 61


def test_a_short_digest_keeps_every_address_and_form():
    short = shorten_digest(digest_in(f"đầu\n{SITE}{DIGEST_END}\ncuối"))
    lines = short.splitlines()
    assert digest_in("không có gì") == "" and lines[0] == SITE.splitlines()[0] and DIGEST_COPY in lines[1]
    assert {"--- Phiếu | http://kho.local/phieu | 30 dòng ---", "--- Thư | http://kho.local/thu | 1 dòng ---", "M-1 | Hỏi phiếu", "… (bớt 27 dòng)"} <= {*lines}
    assert "PX-4 |" in short and "PX-5 |" not in short and max(map(len, lines[2:])) <= 112 and "Lập phiếu: FORM POST /phieu/moi Mã {ma=}" in lines


async def test_no_summary_is_made_while_the_start_material_is_still_full():
    asked = []

    async def summarizer(prompt):
        asked.append(prompt)
        return "ĐÃ XONG: đọc phiếu."

    compactor = FactCompactor(summarize_threshold_tokens=9_000, min_threshold_tokens=9_000)
    compactor.read_pages_with(Office().reader())
    messages = [{"role": "system", "content": "Quy tắc"}, {"role": "user", "content": f"{TASK}{SITE * 4}{DIGEST_END}\n"}]
    counts, cuts = [], []
    for number in range(24):
        lines = "\n".join(f"dòng {number}-{n} " + "số liệu " * 9 for n in range(260))
        before, done = estimate_messages_tokens(messages), len(asked)
        messages = await compactor.compact_with_llm(messages, summarizer=summarizer)
        cuts += [1 - estimate_messages_tokens(messages) / before] if len(asked) > done else []
        messages = messages + shell_turn(f"s{number}", f"cat so_{number}.txt && echo {'xong ' * 120}", lines)
        counts.append(len(asked))
    assert counts[fact_compactor.FULL_START_TURNS - 1] == 0 and counts[-1] > 0
    assert min(cuts) > 0.25 and len(cuts) <= 4


def test_clean_keeps_full_page_beyond_4000_chars_and_preserves_legitimate_repeated_rows():
    from track2_harness.page_reader import clean

    long_lines = [f"Dòng nội dung thứ {i:03d}: mã hồ sơ AB-{1000 + i} giá trị {i * 1000}" for i in range(120)]
    legit_repeat = ["Hàng giống nhau | 100.000"] * 6
    ocr_loop = ["nhiễu_ocr"] * 50
    raw = "\n".join(long_lines + legit_repeat + ocr_loop + ["DÒNG CUỐI CÙNG: TỔNG 999.000 | ✓"])
    cleaned = clean(raw)
    assert len(cleaned) > 4_000
    assert "DÒNG CUỐI CÙNG: TỔNG 999.000 | ✓" in cleaned
    # 6 consecutive identical real rows MUST be preserved intact in full copy
    assert cleaned.count("Hàng giống nhau | 100.000") == 6
    # Extreme 50-line OCR loop is capped at 15 + explicit collapse note
    assert cleaned.count("nhiễu_ocr") == 15
    assert "[đã gộp 35 dòng lặp liên tiếp]" in cleaned


def test_render_incomplete_header_and_is_saved_false_for_both_truncation_layers():
    # Layer 1 truncation (per-file cap exceeded)
    reader = PageReader(None, None, None)
    reader.is_saved = True
    long_body = "\n".join(
        [f"Đoạn mô tả nền chung chung dài số {i:02d} dùng để thử nghiệm vượt giới hạn hiển thị" for i in range(45)]
        + ["Mục chốt quan trọng | ✗"]
    )
    reader.texts[Page("/app/files/tai_lieu_a.pdf", 1)] = long_body
    block_saved = reader.render(limit=4_000)
    assert "CHƯA ĐỦ NỘI DUNG" in block_saved
    assert "không mở từng trang nữa" not in block_saved
    assert "from doctext import docs" in block_saved
    assert "tai_lieu_a.pdf" in block_saved
    assert "Mục chốt quan trọng | ✗" in block_saved

    # Same truncation when is_saved=False MUST NOT recommend docs()
    reader.is_saved = False
    block_unsaved = reader.render(limit=4_000)
    assert "CHƯA ĐỦ NỘI DUNG" in block_unsaved
    assert "chưa lưu được" in block_unsaved
    assert "from doctext import docs" not in block_unsaved
    assert "docs()" not in block_unsaved

    # Layer 2 truncation (final limit drops whole files even at smallest cap)
    reader2 = PageReader(None, None, None)
    reader2.is_saved = True
    for i in range(1, 35):
        reader2.texts[Page(f"/app/files/ho_so_{i:02d}.pdf", 1)] = f"Hồ sơ độc lập số {i:02d} mã X-{i:03d}\nTrạng thái đạt | ✓"
    block_l2 = reader2.render(limit=1_200)
    assert "CHƯA ĐỦ NỘI DUNG" in block_l2
    assert "không mở từng trang nữa" not in block_l2
    assert "chưa hiện đủ" in block_l2 and COPY_PATH in block_l2
    assert "ho_so_34.pdf" in block_l2 or "file khác" in block_l2


def test_list_script_reports_over_40_pages_300_files_and_poppler_errors_on_stderr(tmp_path):
    # 1. Exact 40 pages vs 41 pages + corrupt PDF error
    fake_40_41 = """
import subprocess, types
def run(command, **options):
    name = command[-2] if command[0] == "pdftotext" else command[-1]
    base = name.replace("\\\\", "/").rpartition("/")[2]
    if base == "corrupt.pdf":
        raise subprocess.CalledProcessError(1, command, b"", b"Syntax Error")
    if base == "exact40.pdf":
        return types.SimpleNamespace(stdout=("\\f" * 40).encode())
    if base == "over41.pdf":
        return types.SimpleNamespace(stdout=("\\f" * 41).encode())
    return types.SimpleNamespace(stdout=b"")
subprocess.run = run
"""
    for fname in ("exact40.pdf", "over41.pdf", "corrupt.pdf"):
        (tmp_path / fname).write_bytes(b"x")
    done = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", fake_40_41 + LIST_PY, str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
    )
    out = {p.replace("\\", "/").rpartition("/")[2]: pages for p, pages in json.loads(done.stdout).items()}
    meta = json.loads(done.stderr)
    assert len(out["exact40.pdf"]) == 40
    assert len(out["over41.pdf"]) == 40
    assert "corrupt.pdf" not in out
    assert [p.replace("\\", "/").rpartition("/")[2] for p in meta["long_pdfs"]] == ["over41.pdf"]
    assert [p.replace("\\", "/").rpartition("/")[2] for p in meta["failed_files"]] == ["corrupt.pdf"]
    assert meta["skipped_over_limit"] == 0

    # 2. > 300 unique files -> capped at 300 and reports exact skipped_over_limit
    many_dir = tmp_path / "many"
    many_dir.mkdir()
    for i in range(305):
        (many_dir / f"img_{i:03d}.png").write_bytes(b"x")
    done_many = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", LIST_PY, str(many_dir)],
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
    )
    assert len(json.loads(done_many.stdout)) == 300
    assert json.loads(done_many.stderr)["skipped_over_limit"] == 5


def test_render_dedups_cross_file_prose_boilerplate_two_layer_lossless():
    reader = PageReader(None, None, None)
    reader.is_saved = True
    common_all = "Tài liệu lưu trữ nội bộ dài dùng chung cho mọi hồ sơ kiểm định trước khi đối chiếu dữ liệu."
    subset_prose = "Ghi chú quy trình kiểm tra chéo định kỳ cho nhóm hồ sơ lưu kho khu vực phía bắc năm hiện hành."
    verdict_subset = "Phiếu này đã bị hủy theo quyết định chính thức của hội đồng thẩm định."
    shared_table_row = "Mã ngoại lệ công khai | 99887766"
    folders = ("alpha", "beta", "gamma", "delta")
    for i in range(1, 13):
        lines = [common_all, shared_table_row, f"Mã hồ sơ độc lập | Z-{i:03d} | ✓"]
        if i <= 5:
            lines.append(subset_prose)
        if i <= 6:
            lines.append(verdict_subset)
        reader.texts[Page(f"/app/{folders[i % 4]}/hs_{i:02d}.pdf", 1)] = "\n".join(lines)

    block = reader.render(limit=3_200)
    # 100% common prose folded once
    assert 'Câu chung tất cả 12 file: "' + common_all + '"' in block
    assert block.count(common_all) == 1
    # Subset prose (5/12 files) MUST preserve explicit file-list mapping
    assert "Câu lặp [áp dụng:" in block and "hs_01.pdf" in block and "hs_05.pdf" in block
    assert block.count(subset_prose) == 1
    # Secondary guard: verdict/negation sentence MUST stay in-place inside all 6 files
    assert block.count(verdict_subset) == 6
    # Table rows with `|` MUST NEVER be folded
    assert block.count(shared_table_row) == 12
    assert "CHƯA ĐỦ NỘI DUNG" not in block


def test_source_not_read_never_recommends_docs_and_is_old_truncation_warns():
    # Source-not-read ONLY (no display truncation): MUST NOT point model to docs()
    reader = PageReader(None, None, None)
    reader.is_saved = True
    reader.texts[Page("/app/files/ok.pdf", 1)] = "Nội dung ngắn | ✓"
    reader.long_pdfs.append("/app/files/dai_50_trang.pdf")
    reader.failed_files.append("/app/files/hong.pdf")
    reader.skipped_files_by_folder["/app"] = 7
    block = reader.render(limit=4_000)
    assert "CHƯA ĐỦ NỘI DUNG" in block
    assert "NGUỒN CHƯA ĐỌC" in block
    assert "KHÔNG có trong /tmp/ban_chep_anh.txt" in block
    assert "dai_50_trang.pdf" in block and "hong.pdf" in block and "7 file" in block
    assert "chưa hiện đủ" not in block  # no display truncation

    # is_old=True with Layer 2 truncation MUST still warn CHƯA ĐỦ NỘI DUNG
    reader_old = PageReader(None, None, None)
    reader_old.is_saved = True
    for i in range(1, 30):
        reader_old.texts[Page(f"/app/files/old_{i:02d}.pdf", 1)] = f"Hồ sơ cũ số {i:02d} mã M-{i:03d}\nTrạng thái | ✓"
    old_block = reader_old.render(limit=1_000, is_old=True)
    assert "CHƯA ĐỦ NỘI DUNG" in old_block
    assert "chưa hiện đủ" in old_block


async def test_list_retries_after_failure_and_does_not_double_count_skipped():
    import types

    calls = 0

    class _FlakyEnv:
        async def exec(self, cmd, timeout_sec=20):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("transient exec timeout")
            return types.SimpleNamespace(
                stdout=json.dumps({"/app/files/a.png": {"1": "Nội dung A"}}),
                stderr=json.dumps({"skipped_over_limit": 4, "long_pdfs": [], "failed_files": []}),
            )

    reader = PageReader(_FlakyEnv(), None, None)
    await reader._list("/app")
    assert "/app" in reader.failed_folders and "/app" not in reader._folders
    reader.texts[Page("/app/files/seed.png", 1)] = "Seed"
    assert "lỗi quét thư mục: /app" in reader.render()

    # Retry succeeds: clears failed_folders and marks /app as listed
    await reader._list("/app")
    assert "/app" not in reader.failed_folders and "/app" in reader._folders
    assert reader.skipped_files_count == 4
    assert Page("/app/files/a.png", 1) in reader.texts


def test_list_script_prioritizes_wanted_over_300_and_isolates_pdfimages_error(tmp_path):
    # 1. pdfimages failure must NOT drop clean pdftotext text
    fake_pdfimages_fail = """
import subprocess, types
def run(command, **options):
    if command[0] == "pdfimages":
        raise subprocess.CalledProcessError(1, command, b"", b"pdfimages crashed")
    return types.SimpleNamespace(stdout="Kính gửi quý công ty đã kiểm định hồ sơ hợp lệ\\f".encode())
subprocess.run = run
"""
    (tmp_path / "clean.pdf").write_bytes(b"x")
    done = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", fake_pdfimages_fail + LIST_PY, str(tmp_path), "clean.pdf"],
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
    )
    out = {p.replace("\\", "/").rpartition("/")[2]: pages for p, pages in json.loads(done.stdout).items()}
    assert "Kính gửi quý công ty" in out["clean.pdf"]["1"]
    assert done.stderr.strip() == ""

    # 2. Wanted file zzz_target.png MUST be included before [:300] cap even when alphabetically last
    many_dir = tmp_path / "prio"
    many_dir.mkdir()
    for i in range(305):
        (many_dir / f"a_{i:03d}.png").write_bytes(b"x")
    (many_dir / "zzz_target.png").write_bytes(b"x")
    done_prio = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", LIST_PY, str(many_dir), "zzz_target.png"],
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
    )
    out_names = {p.replace("\\", "/").rpartition("/")[2] for p in json.loads(done_prio.stdout)}
    assert "zzz_target.png" in out_names

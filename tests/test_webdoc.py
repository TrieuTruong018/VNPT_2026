import csv
import http.server
import json
import os
import re
import subprocess
import sys
import threading
from collections import Counter
from html import escape
from urllib import parse

import pytest

from track2_harness.pinned_facts import PinnedFacts
from track2_harness.protocols import ExecResult
from track2_harness.tools import webdoc
from track2_harness.tools.bootstrap import WEBDOC_SECTION, Bootstrapper
from track2_harness.tools.shell import (
    MAX_WEB_HINTS,
    PAGE_LEGEND,
    SENT_IN_PART_NOTE,
    SHORTENED_MARK,
    WEBDOC_LEGEND,
    ShellTool,
    has_more,
    method_of,
    page_urls,
    shorten_output,
)
from track2_harness.tools.webdoc import list_forms, name_page, outline_script, view_page

STYLE = "<style>body{margin:0;color:#111}aside a:hover{background:#334155}</style>"


def page(title: str, body: str, frame: str = "") -> str:
    return f"<!doctype html><html lang='vi'><head><meta charset='utf-8'><title>{title}</title>{STYLE}</head><body>{frame}<main>{body}</main></body></html>"


def order_page(number: int, note: str = "") -> str:
    code = f"PX-{number}"
    choices = "<option value='CHO' selected>CHO</option><option value='OK'>OK</option><option value='BO'>BO</option>"
    return page(
        f"Phiếu {code}",
        f"<h1>Phiếu {code}</h1><dl><dt>Người lập</dt><dd>NV-{number}</dd><dt>Ghi chú</dt><dd>{note}</dd>"
        f"<dt>Tệp kèm</dt><dd><a href='/kho/tep?ten={code}.pdf'>{code}.pdf</a></dd></dl>"
        f"<table><tr><th>Dòng</th><th>Hàng</th><th>SL</th></tr><tr><td>1</td><td>Bút bi</td><td>{number}</td></tr></table>"
        f"<form method='post' action='/kho'><input type='hidden' name='m' value='xuat'><input type='hidden' name='id' value='{code}'>"
        f"<table><tr><th>TT</th><th>Lý do</th></tr><tr><td><select name='TT[{code}]' title='Chờ xử lý'>{choices}</select></td>"
        f"<td><input name='LD[{code}]' value='' placeholder='mã lý do'></td></tr></table><button>Lưu</button></form>",
        "<nav><a href='/kho?m=xuat'>Phiếu xuất</a></nav>",
    )


def confirm_page(path: str, sent: dict[str, str], extra: str) -> str:
    hidden = "".join(f"<input type='hidden' name='{name}' value='{escape(value, quote=True)}'>" for name, value in sent.items())
    form = f"<form method='post' action='{path}'>{hidden}{extra}<button>Xác nhận</button></form>"
    return page("Xác nhận thao tác", f"<h1>Xác nhận thao tác</h1><p>Kiểm tra lại trước khi xác nhận.</p>{form}")


def list_page(first: int, rows: int, waiting: tuple[int, ...] = ()) -> str:
    cells = "".join(
        f"<tr><td><a href='/kho?m=xuat&id=PX-{n}'>PX-{n}</a></td><td>Kho {n % 40}</td><td>{'Chờ duyệt' if n in waiting else 'Đã xuất'}</td></tr>"
        for n in range(first, first + rows)
    )
    return page("Danh sách phiếu", f"<h1>Danh sách</h1><table><thead><tr><th>Số</th><th>Kho</th><th>Trạng thái</th></tr></thead><tbody>{cells}</tbody></table>")


def test_a_page_becomes_text_with_every_link_field_and_choice():
    text, is_full = view_page(order_page(1201))
    assert is_full and "margin" not in text
    for line in (
        "<title> Phiếu PX-1201",
        "Phiếu xuất (/kho?m=xuat)",
        "# Phiếu PX-1201",
        "Người lập: NV-1201",
        "Tệp kèm: PX-1201.pdf (/kho/tep?ten=PX-1201.pdf)",
        "| 1 | Bút bi | 1201",
        "FORM POST /kho m=xuat id=PX-1201",
        "| {TT[PX-1201]=CHO; chọn: CHO / OK / BO} | {LD[PX-1201]=; mã lý do}",
        "{nút Lưu}",
        "Chú thích: CHO = Chờ xử lý",
    ):
        assert line in text.splitlines()


def test_several_pages_stay_apart_and_repeat_nothing_that_can_be_guessed():
    pages = "\n".join(f"=== PX-{n}\n{order_page(n, note='gấp' if n == 1202 else '')}" for n in (1201, 1202, 1203))
    text, is_full = view_page(pages)
    first, second, third = re.split(r"^=== PX-\d+$", text, flags=re.MULTILINE)[1:]
    assert is_full and "Ghi chú: gấp" in second and "gấp" not in first + third
    assert "FORM POST /kho m=xuat id=PX-1203" in third and "| {CHO} | {}" in third and "| 1 | Bút bi | 1203" in third
    assert text.count("/kho/tep?ten=") == text.count("chọn:") == text.count("/kho?m=xuat)") == 1


def test_a_link_that_cannot_be_guessed_is_always_written():
    links = "".join(f"<p><a href='/tep/{n}.pdf'>{name}</a></p>" for n, name in ((17, "Hợp đồng"), (45, "Phụ lục"), (45, "Phụ lục")))
    lines = view_page(page("Tệp", links))[0].splitlines()
    assert lines[1:] == ["Hợp đồng (/tep/17.pdf)", "Phụ lục (/tep/45.pdf)", "Phụ lục"]


def test_long_lists_are_counted_and_show_the_unusual_rows():
    text, is_full = view_page(list_page(1000, 900, waiting=(1333, 1777)))
    assert not is_full and len(text) < 2_000
    assert "Đếm 900 dòng theo cột: Trạng thái: Đã xuất ×898, Chờ duyệt ×2" in text
    assert "| PX-1333 | Kho 13 | Chờ duyệt" in text and "| PX-1777 | Kho 17 | Chờ duyệt" in text
    assert "894 dòng nữa" in text and "HTML của 1 dòng: <tr><td><a href='/kho?m=xuat&id=PX-1000'>" in text


def test_lists_split_over_pages_are_joined():
    pages = "".join(list_page(first, 50, waiting=(1120,)) for first in range(1000, 1300, 50))
    text, _ = view_page(pages)
    assert "Đếm 300 dòng theo cột: Trạng thái: Đã xuất ×299, Chờ duyệt ×1" in text and "| PX-1120 | Kho 0 | Chờ duyệt" in text
    assert text.count("| Số | Kho | Trạng thái") == 1 and len(text) < 2_000


def test_text_around_a_page_is_left_alone():
    layout = "TT   Tên       Số lượng\n1    Bút bi    20\nstdin: <stdin> và a < b"
    text, _ = view_page(f"HTTP/1.1 200 OK\nServer: x\n\n{order_page(7)}\n{layout}")
    assert text.startswith("HTTP/1.1 200 OK\nServer: x\n<title> Phiếu PX-7") and f"{{nút Lưu}}\n{layout}\n" in text


@pytest.mark.parametrize("cut", ["#111", "Phiếu PX", "NV-12", "TT[PX", "value='OK'", "value='BO'>B", "mã lý"])
def test_a_page_cut_in_the_middle_does_not_swallow_the_next_one(cut):
    first = order_page(1201)
    text, _ = view_page(f"{first[: first.index(cut) + len(cut)]}\n{order_page(1202)}")
    for line in ("<title> Phiếu PX-1202", "# Phiếu PX-1202", "Người lập: NV-1202", "| 1 | Bút bi | 1202", "FORM POST /kho m=xuat id=PX-1202"):
        assert line in text.splitlines()


def test_unusual_fields_are_kept():
    body = (
        "<form method='post' action='/gui' enctype='multipart/form-data'><label>Tệp <input type='file' name='tep'></label>"
        "<label><input type='radio' name='kq' value='dong_y' checked> Đồng ý</label><label><input type='radio' name='kq' value='tu_choi'> Từ chối</label>"
        "<label>Kho <select name='kho'><option value='1'>Hà Nội</option><option value='2'>Huế</option></select></label>"
        "<textarea name='noi_dung'>Kính gửi</textarea><button name='viec' value='nop'>Nộp</button></form><img src='/anh/7.png' alt=''>"
    )
    lines = view_page(page("Gửi", body))[0].splitlines()
    assert lines[1] == "FORM POST multipart/form-data /gui"
    assert lines[2] == (
        "Tệp {tep=; chọn file} {kq=dong_y ✓} Đồng ý {tu_choi} Từ chối Kho {kho=1; chọn: 1=Hà Nội / 2=Huế} {noi_dung=Kính gửi} {nút Nộp: viec=nop}"
    )
    assert "{ảnh: /anh/7.png}" in lines[3]


def test_forms_are_found_in_a_page_and_in_its_text():
    expected = {"POST /kho": "m=xuat id=PX-9 TT[PX-9] LD[PX-9]"}
    assert list_forms(order_page(9)) == list_forms(view_page(order_page(9))[0]) == expected
    assert name_page(order_page(9)) == "trang Phiếu PX-9; form POST /kho | m=xuat id=PX-9 TT[PX-9] LD[PX-9]"
    assert name_page("không phải trang web") == "" and list_forms('{"FORM": 1}') == {}
    facts = PinnedFacts("")
    facts._observe_web("curl -s http://kho.local/kho?id=PX-9", view_page(order_page(9))[0], True)
    assert "Form thật trên trang: POST /kho [m=xuat id=PX-9 TT[PX-9] LD[PX-9]]" in facts.render()


SCRIPT = """
async function goi(path, body) {
  const opts = { headers: { Accept: "application/json" } };
  if (body !== undefined) { opts.method = "POST"; opts.body = JSON.stringify(body); }
  return (await fetch(path, opts)).json();
}
const xem = (id) => goi(`/api/v1/phieu/${encodeURIComponent(id)}`);
const ds = () => goi("/api/v1/phieu");
const duyet = (id) => hop("Duyệt", [{ name: "soTien", label: "Số tiền" }, { name: "ghiChu" }], (v) => goi(`/api/v1/phieu/${id}/duyet`, v));
const huy = (id) => goi(`/api/v1/phieu/${id}/huy`, {});
"""


def test_a_script_is_reduced_to_its_server_calls():
    outline = outline_script(SCRIPT)
    assert 'opts.method = "POST"' in outline
    assert outline.splitlines()[-4:] == [
        "goi(/api/v1/phieu/{id})",
        "goi(/api/v1/phieu)",
        "goi(/api/v1/phieu/{id}/duyet, v) gửi: soTien, ghiChu",
        "goi(/api/v1/phieu/{id}/huy, {})",
    ]
    assert outline_script("const a = '/x'; const b = '/y'; const c = '/z';") is None
    kind, text = shorten_output(SCRIPT + "const tam = (x) => x + 1;\n" * 400, "/tmp/run_shell_3.txt")
    assert kind == "script" and "/api/v1/phieu/{id}/duyet" in text and "/tmp/run_shell_3.txt" in text and len(text) < 1_500


async def test_the_shell_shows_pages_as_text_and_the_source_on_request(mock_env):
    tool, source = ShellTool(), order_page(1201)
    mock_env.when("curl", ExecResult(stdout=source, stderr="", exit_code=0))
    mock_env.when("head", ExecResult(stdout=source, stderr="", exit_code=0))
    first, second = [await tool.run(mock_env, f"curl -s http://kho.local/kho?n={n}") for n in (1, 2)]
    assert first.metadata["output_kind"] == "html" and "đủ nội dung" in first.output and "| 1 | Bút bi | 1201" in first.output
    assert PAGE_LEGEND in first.output and PAGE_LEGEND not in second.output
    raw = await tool.run(mock_env, f"head -c 3000 {first.metadata['saved_path']}")
    assert source in raw.output


async def test_the_shell_says_when_a_page_is_cut(mock_env):
    source = order_page(1201).replace(STYLE, STYLE * 12)
    mock_env.when("head", ExecResult(stdout=source[:900], stderr="", exit_code=0))
    result = await ShellTool().run(mock_env, "curl -s http://kho.local/kho | head -c 900")
    assert "HTML bị cắt trước </html>" in result.output and "đủ nội dung" not in result.output and "margin" not in result.output


async def test_html_files_of_the_task_stay_as_they_are(mock_env):
    source = order_page(1201)
    mock_env.when("cat", ExecResult(stdout=source, stderr="", exit_code=0))
    result = await ShellTool().run(mock_env, "cat /app/web/phieu.html")
    assert source in result.output and result.metadata["output_kind"] == "text"


async def test_a_page_opened_again_is_shown_again_but_not_forever(mock_env):
    source = order_page(5).replace(STYLE, STYLE * 40)
    mock_env.when("curl", ExecResult(stdout=source, stderr="", exit_code=0))
    tool = ShellTool()
    runs = [await tool.run(mock_env, f"curl -s http://kho.local/kho?n={n}") for n in range(3)]
    assert ["# Phiếu PX-5" in run.output for run in runs] == [True, True, False]
    assert "[STOP:" in runs[2].output


@pytest.mark.parametrize("text", ["<td>1</td>" * 30, json.dumps({"html": "<html><b>x</b></html>" * 30}), "<html><p>ngắn</p></html>"])
def test_other_output_is_not_turned_into_a_page(text):
    assert shorten_output(text, "/tmp/x.txt") == ("text", text)


def stock_page() -> str:
    parts = []
    for place in ("Huế", "Hà Nội", "Đà Nẵng"):
        cells = "".join(f"<tr><td>SP-{n}</td><td>{n + len(place)}</td></tr>" for n in range(30))
        parts.append(f"<h2>Kho {place}</h2><table><tr><th>Mã</th><th>Tồn</th></tr>{cells}</table>")
    return page("Tồn kho", "<h1>Tồn kho</h1>" + "".join(parts))


def test_tables_with_the_same_columns_stay_with_their_heading():
    text, _ = view_page(stock_page())
    parts = re.split(r"^## Kho ", text, flags=re.MULTILINE)[1:]
    assert [part.splitlines()[:3] for part in parts] == [
        ["Huế", "| Mã | Tồn", "| SP-0 | 3"],
        ["Hà Nội", "| Mã | Tồn", "| SP-0 | 6"],
        ["Đà Nẵng", "| Mã | Tồn", "| SP-0 | 7"],
    ]
    doc = webdoc.Doc("http://kho.local/ton", stock_page())
    assert [len(table) for table in doc.tables] == [30, 30, 30]
    records = webdoc.records_of([doc])
    assert [record["Tồn"] for record in records if record["Mã"] == "SP-4" and record["mục"] == "Kho Hà Nội"] == ["10"]


def two_tables(first: int, rows: int) -> str:
    cells = "".join(f"<tr><td>PX-{n}</td><td>{n % 3}</td></tr>" for n in range(first, first + rows))
    codes = "".join(f"<tr><td>MA-{n}</td><td>{n % 2}</td></tr>" for n in range(25))
    return page(
        "Phiếu",
        f"<h1>Phiếu</h1><table><tr><th>Số</th><th>Loại</th></tr>{cells}<tr><td><input name='moi' value=''></td><td>dòng mới</td></tr></table>"
        f"<h2>Mã riêng</h2><table><tr><th>Mã</th><th>Lượt</th></tr>{codes}</table>",
    )


@pytest.mark.parametrize("sizes", [(50, 38), (50, 50, 38)])
def test_what_every_page_repeats_is_counted_once(sizes):
    pages = [two_tables(100 + 50 * n, size) for n, size in enumerate(sizes)]
    text, is_full = view_page("".join(pages))
    assert is_full and text.count("| MA-7 | 1") == text.count("dòng mới") == text.count("| Số | Loại") == 1 and text.count("| PX-") == sum(sizes)
    text, is_full = view_page("".join(pages), 1_500)
    assert not is_full and f"Đếm {sum(sizes) + 1} dòng theo cột" in text and "Đếm 25 dòng theo cột: Lượt: 0 ×13, 1 ×12" in text
    records = webdoc.records_of([webdoc.Doc("http://kho.local/phieu", html) for html in pages])
    assert len(records) == sum(sizes) + 1 and len({record["Số"] for record in records}) == len(records)


def test_long_tables_of_different_records_stay_apart():
    pages = []
    for number in (1201, 1202, 1203):
        cells = "".join(f"<tr><td>{n}</td><td>{number}{n:02}</td></tr>" for n in range(12))
        pages.append(order_page(number).replace("<h1>", f"<table><tr><th>Lô</th><th>Mã lô</th></tr>{cells}</table><h1>", 1))
    text, _ = view_page("".join(pages), 900)
    for number, part in zip((1201, 1202, 1203), re.split(r"^<title>", text, flags=re.MULTILINE)[1:]):
        assert f"Người lập: NV-{number}" in part and f"| 7 | {number}07" in part and f"| 1 | Bút bi | {number}" in part


def test_every_unusual_row_is_in_one_group():
    text, _ = view_page(list_page(1000, 200, waiting=(1001, 1090, 1198, 1199)))
    group = text.partition("Đủ 4 dòng có giá trị ít gặp (Trạng thái Chờ duyệt):\n")[2]
    assert re.findall(r"^\| (PX-\d+)", group, re.MULTILINE) == ["PX-1001", "PX-1090", "PX-1198", "PX-1199"]


TOKEN = "session=thu-nghiem"
ITEMS = [{"id": f"DN-{n}", "status": "Chờ duyệt" if n in (7, 88) else "Đã duyệt", "amount": n * 1000, "tags": ["a"]} for n in range(110)]


APP_PAGE = "<!doctype html><html><title>Kho</title><body><div id='app'></div><script src='https://cdn.vn/x.js'></script><script src='/app.js'></script></body></html>"
APP_SCRIPT = """
const goi = async (path, body) => {
  const opts = { headers: { Accept: "application/json" } };
  if (body !== undefined) { opts.method = "POST"; opts.body = JSON.stringify(body); }
  const res = await fetch(path, opts);
  return res.json();
};
const ds = () => goi("/api/phieu");
const toi = () => goi("/api/toi");
const tat = () => goi("/api/tat");
const guiTat = (v) => goi("/api/tat/gui", v);
const xem = (id) => goi(`/api/phieu/${encodeURIComponent(id)}`);
const duyet = (id) => hop("Duyệt", [{ name: "soTien", label: "Số tiền" }, { name: "ghiChu" }], (v) => goi(`/api/phieu/${id}/duyet`, v));
const huy = (id) => goi(`/api/phieu/${id}/huy`, {});
const huyNua = (ma) => goi(`/api/phieu/${ma}/huy`, {});
const ra = () => goi("/api/logout");
const xoa = () => goi("/api/xoa-het");
const ngoai = () => goi("https://ngoai.vn/api/thu");
"""
APP_ME = {"quyen": {"duyet": True}, "ly_do": ["Hàng lỗi", "Giao sai"]}


MAIL_TABLES = """<h2>Thư đến</h2><table><tr><th>Mã</th><th>Người gửi</th></tr><tr><td>T-404</td><td>Kho A</td></tr><tr><td>M-7</td><td>Kho B</td></tr></table>
<h2>Thư đã gửi</h2><table><tr><th>Mã</th><th>Người nhận</th><th>Trạng thái</th></tr><tr><td>M-9</td><td>Kho A</td><td>Đã nhận</td></tr></table>
<form method='post' action='/thu/tra-loi'><input name='toi'><textarea name='noi_dung'></textarea></form>"""


class Site(http.server.BaseHTTPRequestHandler):
    calls: list[tuple[str, ...]] = []

    def do_GET(self) -> None:
        self.calls.append((self.command, self.path))
        route, _, query = self.path.partition("?")
        values = dict(parse.parse_qsl(query))
        kind, status = "text/html; charset=utf-8", 200
        if self.headers.get("Cookie") != TOKEN:
            body, status = page("Chưa đăng nhập", "<p>Hãy đăng nhập</p>"), 401
        elif route == "/api/phieu":
            start, size = int(values.get("offset", 0)), int(values.get("limit", 25))
            found = [item for item in ITEMS if values.get("q", "") in item["status"]]
            following = start + size if start + size < len(found) else None
            body = json.dumps({"items": found[start : start + size], "total": len(found), "nextOffset": following}, ensure_ascii=False)
        elif route in ("/app", "/app.js"):
            body = APP_PAGE if route == "/app" else APP_SCRIPT
        elif route == "/api/toi":
            body = json.dumps(APP_ME, ensure_ascii=False)
        elif route == "/tep/anh.pdf":
            body = b"%PDF-1.4\0\xff<table><tr><td>1</td></tr></table>"
        elif "id" in values:
            body = order_page(int(values["id"].removeprefix("PX-")))
        elif route == "/thu":
            body = page("Hộp thư", MAIL_TABLES)
        elif route == "/trong":
            body = page("Trống", "<p>Chưa có gì</p><a href='/thu'>Hộp thư</a>")
        elif route == "/kho":
            number, pager = int(values.get("trang", 1)), values.get("kieu", "")
            shown = {"": range(1, 5), "loi": range(1, 5), "cua-so": range(max(1, number - 1), min(4, number + 1) + 1)}.get(pager, ())
            links = " ".join(f"<a href='/kho?m=xuat&kieu={pager}&trang={n}'>{n}</a>" for n in shown)
            if pager == "sau":
                links = f"<a href='/kho?m=xuat&kieu=sau&trang={min(4, number + 1)}'>Trang sau &rsaquo;</a>"
            body = list_page(1000 + 40 * number, 40, waiting=(1111, 1190)).replace("</main>", f"<p>Trang {links}</p></main>")
            status = 500 if pager == "loi" and number == 3 else 200
        else:
            body, status = page("Không tìm thấy", "<p>404</p>"), 404
        body = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_PUT = do_DELETE = do_GET

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        self.calls.append((self.path, self.headers["Content-Type"].rpartition("/")[2], body))
        sent = dict(parse.parse_qsl(body, keep_blank_values=True))
        status, reply = 200, page("Đã lưu", "<h1>Đã lưu phiếu</h1><p>Số phiếu: DC-9</p><p>Chưa xác nhận với kho</p>")
        if self.path.startswith("/api/"):
            reply = json.dumps({"ok": self.path != "/api/sai", "nhan": json.loads(body)}, ensure_ascii=False)
        elif self.path == "/gui/loi":
            reply = page("Phiếu", "<h1>Lỗi: chưa chọn lý do</h1>")
        elif self.path == "/gui/duyet":
            rows = "".join(f"<tr><td>DN-{n}</td><td>{n}.000 đ</td><td>NV-3</td></tr>" for n in range(41, 45))
            reply = page("Đề nghị", f"<h1>Danh sách</h1><table><tr><th>Mã</th><th>Tiền</th><th>Người duyệt</th></tr>{rows}</table>")
        elif self.path == "/gui/sai":
            status, reply = 400, page("Lỗi", "<h1>Không lưu được</h1><p>Mã lý do không có trong danh mục</p>")
        elif self.path == "/gui/hoi" and sent.get("xac_nhan") != "1":
            reply = confirm_page(self.path, sent, "<input type='hidden' name='xac_nhan' value='1'>")
        elif self.path == "/gui/mat-khau":
            reply = confirm_page(self.path, sent, "<input type='password' name='mat_khau'>")
        self.send_response(status)
        self.end_headers()
        self.wfile.write(reply.encode())

    def log_message(self, *_: object) -> None:
        return


@pytest.fixture
def site(tmp_path, monkeypatch):
    (tmp_path / "session").write_text(TOKEN + "\n", encoding="utf-8")
    monkeypatch.setattr(webdoc, "SESSION_FILE", str(tmp_path / "session"))
    monkeypatch.setattr(webdoc, "_own_file", lambda name: str(tmp_path / name))
    monkeypatch.setattr(webdoc, "_told", Counter())
    monkeypatch.setattr(webdoc, "_known_forms", set())
    monkeypatch.setattr(webdoc, "_looked_at", set())
    monkeypatch.setattr(Site, "calls", [])
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_scripts_get_labels_tables_forms_and_links(site):
    doc = webdoc.get(f"{site}/kho?m=xuat&id=PX-1201")
    assert doc.status == 200 and doc.labels["Người lập"] == "NV-1201"
    assert doc.tables[0] == [{"Dòng": "1", "Hàng": "Bút bi", "SL": "1201"}]
    assert doc.forms["POST /kho"] == {"m": "xuat", "id": "PX-1201", "TT[PX-1201]": "CHO", "LD[PX-1201]": ""}
    assert doc.links["PX-1201.pdf"] == doc.labels["Tệp kèm"].link == f"{site}/kho/tep?ten=PX-1201.pdf"
    assert doc.labels["Tệp kèm"] == "PX-1201.pdf" and f"'PX-1201.pdf' (link: {site}/kho/tep?ten=PX-1201.pdf)" in str(doc.labels)
    assert list(doc.links) == ["Phiếu xuất", "PX-1201.pdf"] and json.dumps(doc.labels, ensure_ascii=False).count("PX-1201.pdf") == 1
    assert webdoc.get(f"{site}/khong-co").status == 404
    file = webdoc.get(f"{site}/tep/anh.pdf")
    assert file.body.startswith(b"%PDF") and file.html == file.text == "" and file.tables == []
    assert file.headers.get("content-length") == str(len(file.body)) and webdoc.Doc(site, "x").headers.get("Content-Type", "N/A") == "N/A"


def test_a_wrong_name_is_answered_with_the_real_names(site):
    doc = webdoc.get(f"{site}/kho?m=xuat&id=PX-1201")
    for names, wrong, real in (
        (doc.labels, "Phòng", "Người lập, Ghi chú, Tệp kèm"),
        (doc.tables[0][0], "Số lượng", "Dòng, Hàng, SL"),
        (doc.forms, "POST /xuat", "POST /kho"),
        (doc.forms["POST /kho"], "TT", "m, id, TT\\[PX-1201\\], LD"),
        (webdoc.rows(f"{site}/api/phieu")[0], "Số", "id, status, amount, tags"),
    ):
        assert names.get(wrong) is None and wrong not in names
        with pytest.raises(KeyError, match=f"không có '{wrong}', ở đây chỉ có: {real}"):
            names[wrong]


def test_a_wrong_address_is_not_an_empty_list(site, tmp_path, monkeypatch, capsys):
    with pytest.raises(LookupError, match=r"trả 404, .*get\(trang chủ\)\.links"):
        webdoc.rows(f"{site}/phieu-xuat")
    monkeypatch.setattr(sys, "argv", ["webdoc.py", json.dumps({"url": f"{site}/kho?m=xuat", "csv": str(tmp_path / "bang.csv"), "limit": 900})])
    webdoc.main()
    with pytest.raises(LookupError, match=re.escape(f"Danh sách thật đã đọc được: {site}/kho?m=xuat")):
        webdoc.rows(f"{site}/phieu-xuat")
    capsys.readouterr()
    assert webdoc.rows(f"{site}/api/phieu?q=không có") == [] and "không có bảng nào" in capsys.readouterr().err
    assert webdoc.get(f"{site}/phieu-xuat").status == 404 and capsys.readouterr().err == f"[webdoc] {site}/phieu-xuat: 404, không có trang này\n"
    monkeypatch.setattr(webdoc, "_ask", lambda url: webdoc.Doc(url, "<title>Hết phiên</title>", 403))
    with pytest.raises(LookupError, match="trả 403, chưa đọc được trang này"):
        webdoc.rows(f"{site}/kho?m=xuat")
    assert webdoc.get(f"{site}/kho").status == 403 and capsys.readouterr().err == f"[webdoc] {site}/kho: 403\n"


def test_rows_names_what_it_leaves_out(site, monkeypatch, capsys):
    assert [record["Mã"] for record in webdoc.rows(f"{site}/thu")] == ["T-404", "M-7"]
    assert capsys.readouterr().err.splitlines() == [
        f"[webdoc] {site}/thu: rows() chỉ lấy bảng chính, trên trang còn:",
        'bảng "Thư đã gửi" 1 dòng: M-9 | Kho A | Đã nhận',
        "FORM POST /thu/tra-loi {toi=} {noi_dung=}",
    ]
    assert webdoc.rows(f"{site}/trong") == []
    assert capsys.readouterr().err == f"[webdoc] {site}/trong: trang này không có bảng nào, xem get(url).text. Link trên trang: Hộp thư ({site}/thu)\n"
    assert len(webdoc.rows(f"{site}/kho?m=xuat")) == 160 and capsys.readouterr().err == ""
    monkeypatch.setattr(webdoc, "MAX_PAGES", 2)
    assert [len(webdoc.rows(f"{site}/{name}")) for name in ["kho?m=xuat"] * 6 + ["thu"] * 6] == [80] * 6 + [2] * 6
    told = capsys.readouterr().err
    assert told.count("/kho?m=xuat: CHƯA ĐỦ, còn 2 trang chưa đọc được\n") == 6 and told.count("trên trang còn") == webdoc.MAX_TOLD - 2
    assert [webdoc.get(f"{site}/la").status for _ in range(9)] == [404] * 9 and capsys.readouterr().err.count("404") == webdoc.MAX_TOLD


def test_rows_are_read_from_every_page(site):
    records = webdoc.rows(f"{site}/kho?m=xuat")
    assert [record["Số"] for record in records] == [f"PX-{n}" for n in range(1040, 1200)]
    waiting = [record for record in records if record["Trạng thái"] == "Chờ duyệt"]
    assert [webdoc.get(record["link"]).labels["Người lập"] for record in waiting] == ["NV-1111", "NV-1190"]
    assert [item["id"] for item in webdoc.rows(f"{site}/api/phieu?q=Chờ duyệt")] == ["DN-7", "DN-88"]
    assert len(webdoc.rows(f"{site}/api/phieu")) == 110
    assert {method for method, _ in Site.calls} == {"GET"}


@pytest.mark.parametrize("address, rows, pages", [
    ("/kho?m=xuat", 160, 4),
    ("/kho?m=xuat&trang=3", 160, 4),
    ("/kho?m=xuat&kieu=cua-so", 160, 4),
    ("/kho?m=xuat&kieu=sau", 160, 4),
    ("/api/phieu?limit=50&offset=50", 110, 3),
])
def test_a_long_list_is_saved_and_described(site, tmp_path, address, rows, pages):
    path = tmp_path / "bang.csv"
    about, view = webdoc.survey(site + address, str(path), 3_000)
    link = "" if "api" in address else f"{site}/kho?m=xuat&id=PX-1040"
    kind = "json" if "api" in address else "html"
    assert about == {"pages": pages, "left": 0, "rows": rows, "csv": str(path), "kind": kind, "full": False, "link": link}
    with path.open(encoding="utf-8", newline="") as file:
        assert len(list(csv.DictReader(file))) == rows
    assert "Đủ 2 dòng có giá trị ít gặp" in view and len(view) < 1_500
    about, view = webdoc.survey(site + address, str(path), 9_000)
    assert about["full"] and view.count("\n| ") == rows + ("api" not in address) and "ít gặp" not in view


@pytest.mark.parametrize("address", ["/kho?m=xuat&id=PX-5", "/khong-co", "/tep/anh.pdf", "/api/phieu?q=Chờ duyệt"])
def test_other_addresses_are_not_long_lists(site, tmp_path, address):
    assert webdoc.survey(site + address, str(tmp_path / "bang.csv"), 9_000) == ({}, "") and not (tmp_path / "bang.csv").exists()


def test_a_page_that_fails_is_not_hidden(site, tmp_path):
    about, _ = webdoc.survey(f"{site}/kho?m=xuat&kieu=loi", str(tmp_path / "bang.csv"), 9_000)
    assert (about["pages"], about["left"], about["rows"]) == (3, 1, 120)


def test_a_slow_list_is_read_in_part_and_says_so(site, tmp_path, monkeypatch):
    monkeypatch.setattr(webdoc, "SURVEY_SEC", -1)
    about, _ = webdoc.survey(f"{site}/kho?m=xuat", str(tmp_path / "bang.csv"), 9_000)
    assert (about["pages"], about["left"], about["rows"]) == (1, 3, 40)


def test_a_page_built_by_a_script_shows_its_real_addresses(site):
    text = webdoc.survey_app(f"{site}/app")
    assert webdoc.list_api(text) == {
        site: [
            'Cách gọi trong script: const goi = async (path, body) => { const opts = { headers: { Accept: "application/json" } }; '
            'if (body !== undefined) { opts.method = "POST"; opts.body = JSON.stringify(body); } const res = await fetch(path, opts);',
            f"GET /api/phieu: {len(ITEMS)} dòng, cột {', '.join(ITEMS[0])}",
            f"Danh sách dài bị chia trang, một lần GET chỉ có phần đầu. Lấy đủ: from webdoc import rows; rows('{site}/api/phieu')",
            "goi(/api/phieu/{id})",
            "goi(/api/phieu/{id}/duyet, v) gửi: soTien, ghiChu",
            "goi(/api/phieu/{id}/huy, {})",
            "goi(/api/logout)",
            "goi(/api/xoa-het)",
            f"GET /api/toi: {json.dumps(APP_ME, ensure_ascii=False)}",
        ]
    }
    assert "HTML của trang này trống" in text and "đọc từ /app.js" in text and "/api/tat" not in text and "ngoai.vn" not in text
    assert Site.calls == [("GET", path) for path in ("/app", "/app.js", "/api/phieu", "/api/toi", "/api/tat", "/api/tat/gui")]


def test_ordinary_pages_have_no_hidden_addresses(site):
    assert webdoc.survey_app(f"{site}/kho?m=xuat") == webdoc.survey_app(f"{site}/khong-co") == ""


@pytest.mark.parametrize("data, text", [
    ([{"a": 1, "b": 2}], "1 dòng, cột a, b"),
    ({"items": [{"a": 1}], "total": 40, "nextOffset": 25}, "40 dòng, cột a"),
    ({"items": [{"a": 1}], "nextOffset": 25}, "1+ dòng, cột a"),
    ({"items": [], "total": 0}, "0 dòng"),
    ({"ten": "Kho", "quyen": {"gui": False}, "ds": [1]}, '{"ten": "Kho", "quyen": {"gui": False}, "ds": [1]}'.replace("False", "false")),
    ({"ten": "x" * 2_000, "ma": 1}, "có ten, ma"),
])
def test_an_answer_is_described_in_one_line(data, text):
    assert webdoc._describe(webdoc.Doc("http://kho.local/api", json.dumps(data))) == text


def test_a_long_survey_loses_whole_lines_only(monkeypatch, site):
    monkeypatch.setattr(webdoc, "MAX_API_CHARS", 520)
    lines = webdoc.list_api(webdoc.survey_app(f"{site}/app"))[site]
    assert lines[1] == f"GET /api/phieu: {len(ITEMS)} dòng" and lines[-1] == "… (+2 dòng nữa)" and sum(map(len, lines)) < 540


@pytest.mark.parametrize("call, reads", [
    ("goi(/api/phieu)", True), ("/api/phieu", True), ("fetch(/api/phieu, opts)", True), ("axios.get(/api/phieu, {params: x})", True),
    ("list(/api/phieu, cot)", True), ("goi(/api/phieu, {})", False), ("fetch(/api/phieu, {method: 'POST'})", False), ("axios.post(/api/phieu, v)", False),
    ("goi(/api/phieu/{id})", False), ("goi(/api/phieu?q=1)", False), ("goi(/api/phieu/xoa)", False), ("goi(/dang-xuat)", False), ("/tep/mau.pdf", False),
])
def test_only_addresses_that_read_are_tried(call, reads):
    path = re.search(r"/[^,)]*", call)[0]
    assert webdoc._only_reads(call, path, []) == reads and not webdoc._only_reads(call, path, ["soTien"])


NOTE = {"ma": "SP-1", "ghiChu": "dòng 1\ndòng  2", "so": -5, "trong": None}
NOTE_SENT = [("ma", "SP-1"), ("ghiChu", "dòng 1\ndòng  2"), ("so", "-5"), ("trong", "")]


def posts():
    return [call for call in Site.calls if len(call) == 3]


def test_a_form_is_sent_once_and_the_answer_is_printed(site, tmp_path, capsys):
    doc = webdoc.send(f"{site}/gui/luu", NOTE, method="post")
    assert doc.status == 200 and doc.labels["Số phiếu"] == "DC-9"
    assert [(path, kind, parse.parse_qsl(body, keep_blank_values=True)) for path, kind, body in posts()] == [("/gui/luu", "x-www-form-urlencoded", NOTE_SENT)]
    said = f"[send] POST {site}/gui/luu (ma=SP-1, ghiChu=dòng 1 dòng 2, so=-5, trong=): "
    assert capsys.readouterr().out == f"{said}ĐÃ LƯU, máy chủ trả 200. Trả lời: Đã lưu phiếu / Số phiếu: DC-9 / Chưa xác nhận với kho\n"
    again = webdoc.send(f"{site}/gui/luu", dict(NOTE), method="POST")
    assert again.labels == doc.labels and again.url == doc.url and len(posts()) == 1
    assert capsys.readouterr().out.startswith(f"{said}KHÔNG gửi lại, đúng dữ liệu này đã được lưu lúc ")
    webdoc.send(f"{site}/gui/luu", {"trong": "", **NOTE, "so": "-5"}, method="POST")
    assert len(posts()) == 1 and "KHÔNG gửi lại" in capsys.readouterr().out
    webdoc.send(f"{site}/gui/luu", NOTE, method="POST", again=True)
    webdoc.send(f"{site}/gui/luu", {**NOTE, "so": 5}, method="POST")
    webdoc.send(f"{site}/gui/duyet", NOTE, method="POST")
    assert len(posts()) == 4 and capsys.readouterr().out.count("ĐÃ LƯU, ") == 3
    (tmp_path / webdoc.SENT_FILE).write_text('hỏng\n[1]\n{}\n{"key": "x"}\n', encoding="utf-8")
    webdoc.send(f"{site}/gui/luu", NOTE, method="POST")
    assert len(posts()) == 5


def test_a_confirmation_page_is_answered_with_the_same_data(site, tmp_path, capsys):
    webdoc.send(f"{site}/gui/hoi", NOTE, method="POST")
    assert [parse.parse_qsl(body, keep_blank_values=True) for _, _, body in posts()] == [NOTE_SENT, [*NOTE_SENT, ("xac_nhan", "1")]]
    assert "máy chủ trả 200 sau khi bấm tiếp trang xác nhận. Trả lời: Đã lưu phiếu" in capsys.readouterr().out
    assert (tmp_path / webdoc.SENT_FILE).read_text(encoding="utf-8").count("\n") == 1


@pytest.mark.parametrize("path, told", [
    ("/gui/sai", "HTTP 400, KHÔNG được lưu. Trả lời: Không lưu được / Mã lý do không có trong danh mục"),
    ("/gui/loi", "HTTP 200, KHÔNG được lưu. Trả lời: Lỗi: chưa chọn lý do"),
    ("/api/sai", 'HTTP 200, KHÔNG được lưu. Trả lời: {"ok": false'),
    ("/gui/mat-khau", "CHƯA LƯU, máy chủ hỏi lại, phải gửi tiếp form trên trang trả về. Trả lời: Xác nhận thao tác"),
])
def test_a_refused_form_is_never_called_saved(site, tmp_path, capsys, path, told):
    for times in (1, 2):
        webdoc.send(f"{site}{path}", NOTE, method="POST")
        assert told in capsys.readouterr().out and len(posts()) == times and not (tmp_path / webdoc.SENT_FILE).exists()


@pytest.mark.parametrize("data, wrong", [({"toi": "a@b.vn", "noidung": "Đã nhận"}, "noidung"), ({"to": "a@b.vn", "body": "Đã nhận"}, "to, body")])
def test_a_misspelt_field_is_never_sent(site, data, wrong):
    with pytest.raises(ValueError, match=f"CHƯA GỬI GÌ: form gửi tới {site}/thu/tra-loi không có ô {wrong}. Tên ô thật: toi, noi_dung. Sửa"):
        webdoc.send(f"{site}/thu/tra-loi", data, method="POST")
    assert Site.calls == [("GET", "/thu")]


def test_fields_left_out_or_added_are_told(site, capsys):
    mail = {"toi": "a@b.vn", "noi_dung": "Đã nhận"}
    for data in (mail, {"toi": "a@b.vn"}, {**mail, "xac_nhan": 1}):
        webdoc.send(f"{site}/thu/tra-loi?lan=1", data, method="POST")
    told = [line.partition("với kho")[2] for line in capsys.readouterr().out.splitlines()]
    assert told == ["", ". Ô của form chưa được điền: noi_dung", ". Form không có ô xac_nhan, máy chủ có thể đã bỏ qua"]
    assert len(posts()) == 3 and Site.calls.count(("GET", "/thu")) == 1


def test_names_are_compared_with_the_right_form(site, capsys):
    webdoc.get(f"{site}/kho?m=xuat&id=PX-7")
    form = {"m": "xuat", "id": "PX-7"}
    with pytest.raises(ValueError, match=r"không có ô LYDO\[PX-7\]\. Tên ô thật: m, id, TT\[PX-7\], LD\[PX-7\]\."):
        webdoc.send(f"{site}/kho", {**form, "TT[PX-7]": "OK", "LYDO[PX-7]": "x"}, method="POST")
    for data in ({**form, "TT[PX-9]": "OK", "LD[PX-9]": "x"}, {"m": "nhap", "SL": 5}, {"m": "xuat", "id": "PX-8", "SL": 5}):
        webdoc.send(f"{site}/kho", data, method="POST")
    assert len(posts()) == 3 and "ô" not in capsys.readouterr().out.replace("không", "")
    page = "<form method='post' action='#'><input name='x'><input type='checkbox' name='dong_y'><input type='file' name='tep'><input type='submit' name='viec' value='luu'>"
    webdoc._remember_forms(webdoc.Doc(f"{site}/phieu", f"<html>{page}<button name='xoa' value='1'>Xoá</button></form></html>"))
    assert webdoc._compare_names(f"{site}/phieu", {"x": "1", "dong_y": "on", "tep": "a", "viec": "luu", "xoa": "1"}) == ""
    with pytest.raises(ValueError, match="không có ô dongy. Tên ô thật: x. "):
        webdoc._compare_names(f"{site}/phieu", {"dongy": "on"})


@pytest.mark.parametrize("data, row", [
    ({"id": "DN-43", "tien": 43000, "nguoi": "NV-3"}, "DN-43 | 43.000 đ | NV-3"), ({"id": "DN-42", "nguoi": "NV-3"}, "DN-42 | 42.000 đ | NV-3"),
    ({"id": "DN-50", "tien": 50000, "nguoi": "NV-3"}, ""), ({"viec": "duyet", "nguoi": "NV-3"}, ""), ({}, ""),
])
def test_the_saved_row_is_shown_as_proof(site, capsys, data, row):
    webdoc.send(f"{site}/gui/duyet", data, method="POST")
    assert capsys.readouterr().out.partition("ĐÃ LƯU, máy chủ trả 200. Trả lời: ")[2] == f"Danh sách{f'. Trên trang có dòng: {row}' if row else ''}\n"


@pytest.mark.parametrize("path, data", [("/api/phieu", {"soTien": 5}), ("/gui/luu", {"dong": [{"ma": "SP-1"}]}), ("/gui/luu", [1, "hai"])])
def test_an_api_gets_json(site, path, data):
    webdoc.send(f"{site}{path}", data, method="POST")
    webdoc.send(f"{site}{path}", data, method="POST")
    assert posts() == [(path, "json", json.dumps(data, ensure_ascii=False))]


def test_send_needs_a_full_address_and_a_method(site):
    webdoc.get(f"{site}/kho?m=xuat")
    with pytest.raises(ValueError, match="url phải đầy đủ"):
        webdoc.send("/gui/luu", NOTE, method="POST")
    with pytest.raises(TypeError):
        webdoc.send(f"{site}/gui/luu", NOTE)
    assert Site.calls == [("GET", "/kho?m=xuat")]


@pytest.mark.parametrize("change", [
    ("value='SP-1'", "value='SP-2'"), ("action='/gui'", "action='/khac'"), ("type='hidden' name='xac_nhan'", "name='xac_nhan'"),
    ("</form>", "</form><form method='post' action='/ra'></form>"), ("Xác nhận", "Kiểm tra"),
])
def test_only_a_repeated_form_counts_as_a_question(change):
    asked = "<h1>Xác nhận</h1><form method='post' action='/gui'><input type='hidden' name='ma' value='SP-1'><input type='hidden' name='xac_nhan' value='1'></form>"
    url, data = "http://kho.local/gui", {"ma": "SP-1"}
    assert webdoc._asks_again(webdoc.Doc(url, asked), url, data) == {"xac_nhan": "1"}
    assert webdoc._asks_again(webdoc.Doc(url, asked.replace(*change)), url, data) == webdoc._asks_again(webdoc.Doc(url, asked, 400), url, data) == {}


def test_the_copy_in_the_container_works_alone(site, tmp_path):
    folder = tmp_path / "web"
    folder.mkdir()
    source = open(webdoc.__file__, encoding="utf-8").read().replace('"/app/.session"', repr(str(tmp_path / "session")))
    (folder / "webdoc.py").write_text(source, encoding="utf-8")
    config = json.dumps({"url": f"{site}/kho?m=xuat", "csv": str(tmp_path / "bang.csv"), "limit": 9_000})
    run = subprocess.run([sys.executable, str(folder / "webdoc.py"), config], capture_output=True, timeout=60)
    about, _, view = run.stdout.decode("utf-8").partition("\n")
    assert json.loads(about)["rows"] == 160 and "| PX-1111 | Kho 31 | Chờ duyệt" in view
    run = subprocess.run([sys.executable, str(folder / "webdoc.py"), json.dumps({"url": f"{site}/app", "app": True})], capture_output=True, timeout=60)
    assert "goi(/api/phieu/{id}/duyet, v) gửi: soTien, ghiChu" in webdoc.list_api(run.stdout.decode("utf-8").replace("\r", ""))[site]
    script = "from webdoc import get, rows; print(len(rows('/kho?m=xuat')), get('/kho?id=PX-7').labels['Người lập'])"
    run = subprocess.run([sys.executable, "-c", script], capture_output=True, timeout=60, cwd=folder)
    assert run.stdout.decode().split() == ["160", "NV-7"]
    script = f"from webdoc import send; send('{site}/gui/hoi', {{'ma': 'SP-1'}}, method='POST')"
    run = subprocess.run([sys.executable, "-c", script], capture_output=True, timeout=60, cwd=folder, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert "sau khi bấm tiếp trang xác nhận" in run.stdout.decode("utf-8") and "/gui/hoi" in (folder / webdoc.SENT_FILE).read_text(encoding="utf-8")


SKILL_SCRIPT = """python3 - <<'EOF'
from urllib import parse, request
BASE = "http://erp.local:8080"
def get_html(path):
    with request.urlopen(request.Request(BASE + path), timeout=15) as r:
        return r.read().decode()
def post_form(path, data):
    req = request.Request(BASE + path, data=parse.urlencode(data).encode(), method="POST")
    return request.urlopen(req).status
for n in range(1, 9):
    print(len(get_html(f"/erp?m=ban&trang={n}")))
EOF"""


@pytest.mark.parametrize(
    "command, url",
    [
        ("curl -s -H 'Cookie: a=b' 'http://erp.local:8080/erp?m=ban&trang=3' | head -50", "http://erp.local:8080/erp?m=ban"),
        ('B=http://erp.local:8080/erp; for n in $(seq 9); do curl -s "$B?m=ban&trang=$n"; done', "http://erp.local:8080/erp?m=ban"),
        ("wget -qO- http://shop.local:8080/admin/orders | grep DH", "http://shop.local:8080/admin/orders"),
        ("curl -s 'http://erp.local:8080/api/v1/phieu?limit=50&offset=100'", "http://erp.local:8080/api/v1/phieu?limit=50"),
        ("import urllib.request\nu = 'http://erp.local:8080/erp'\nurllib.request.urlopen(u + '?trang=' + str(n))", "http://erp.local:8080/erp"),
        (SKILL_SCRIPT, "http://erp.local:8080/erp?m=ban"),
        (SKILL_SCRIPT.replace("print(len(", "post_form('/erp', {}); print(len("), ""),
        ("curl -s -X POST -d a=1 http://erp.local:8080/erp", ""),
        ("curl -s -o /tmp/a.pdf http://erp.local:8080/tep/a.pdf", ""),
        ("B=http://erp.local:8080; curl -s $B/erp?id=$id", ""),
        ("curl -s http://shop.local:8080/mail; curl -s http://erp.local:8080/erp", ""),
        ("curl -s 'http://erp.local:8080/erp?id=7'; curl -s 'http://erp.local:8080/erp?trang=2'", "http://erp.local:8080/erp"),
        ('for q in a b; do curl -s "http://erp.local:8080/erp?loc=$q&trang=2"; done', ""),
        ("curl -sG --data-urlencode 'loc=chờ duyệt' http://erp.local:8080/erp", ""),
        ("curl -s -XGET http://erp.local:8080/erp", "http://erp.local:8080/erp"),
        ("B='http://erp.local:8080'\nt = urlopen(B + '/erp?m=ban').read()\nre.findall(r'/erp\\?id=(\\d+)', t)", "http://erp.local:8080/erp?m=ban"),
        ("python3 -c \"from webdoc import rows; print(rows('http://erp.local:8080/erp'))\"", ""),
        ("cat /tmp/a.html", ""),
    ],
)
def test_the_address_of_the_list_behind_a_command(command, url):
    assert next(iter(page_urls(command)), "") == url
    assert bool(method_of(command)) == ("-X POST" in command or "post_form('/erp'" in command)


@pytest.mark.parametrize("pager, more", [
    ("<a href='/kho?trang=2'>2</a>", True), ("<a href='/kho?trang=2'>Trang sau &rsaquo;</a>", True), ("<a href='/kho?id=2'>Phiếu 2</a>", False), ("", False),
])
def test_a_short_page_says_when_the_list_goes_on(pager, more):
    assert has_more(list_page(1, 10).replace("</main>", f"{pager}</main>")) == more


LIST_URL = "http://kho.local/kho?m=xuat"
READ_BY_HAND = f"python3 - <<'EOF'\nimport re, urllib.request\nt = urllib.request.urlopen('{LIST_URL}').read().decode()\nprint(re.findall('CHO', t))\nEOF"


def long_list(mock_env, count=160, code=0):
    about = {"pages": 4, "left": 0, "rows": count, "csv": "/tmp/bang_1.csv", "kind": "html", "link": f"{LIST_URL}&id=PX-1000"}
    surveys = []

    def answer(command):
        surveys.append(command)
        return ExecResult(stdout=f"{json.dumps(about)}\n<title> Danh sách phiếu\n| Số\n| PX-{len(surveys)}\n", stderr="", exit_code=code)

    mock_env.when("/webdoc.py '", answer)
    links = " ".join(f"<a href='/kho?m=xuat&trang={n}'>{n}</a>" for n in range(1, 5))
    mock_env.when("urlopen", ExecResult(stdout="[]", stderr="", exit_code=0))
    mock_env.when("curl", ExecResult(stdout=list_page(1000, 40).replace("</main>", f"{links}</main>"), stderr="", exit_code=0))
    return surveys


async def test_the_shell_reads_a_long_list_to_the_end(mock_env):
    surveys, tool = long_list(mock_env), ShellTool()
    first = await tool.run(mock_env, f"curl -s '{LIST_URL}'")
    assert "Danh sách dài 4 trang" in first.output and "160 dòng, lưu đủ ở /tmp/bang_1.csv" in first.output and "| PX-1\n" in first.output + "\n"
    assert PAGE_LEGEND in first.output and WEBDOC_LEGEND in first.output and "KHÔNG phải HTML gốc" in first.output
    assert "PX-1039" not in first.output and len(surveys) == 1 and "b64decode" in surveys[0]
    again = await tool.run(mock_env, f"curl -s '{LIST_URL}&trang=3'")
    assert "đã có đủ 160 dòng ở /tmp/bang_1.csv" in again.output and WEBDOC_LEGEND not in again.output and len(surveys) == 1


async def test_a_script_that_reads_a_list_by_hand_gets_the_list_and_a_hint(mock_env):
    surveys, tool = long_list(mock_env), ShellTool()
    outputs = [(await tool.run(mock_env, READ_BY_HAND.replace("CHO", f"CHO{n}"))).output for n in range(6)]
    assert outputs[0].startswith("[exit_code=0]\n[]\n") and "160 dòng, lưu đủ ở /tmp/bang_1.csv" in outputs[0] and WEBDOC_LEGEND in outputs[0]
    assert ["bằng regex" in output for output in outputs] == [False] + [True] * MAX_WEB_HINTS + [False] * (5 - MAX_WEB_HINTS)
    assert all("đã có đủ 160 dòng" in output for output in outputs[1:]) and len(surveys) == 1


async def test_other_results_of_the_command_are_not_replaced_by_the_list(mock_env):
    surveys, detail = long_list(mock_env), order_page(1201)
    links = " ".join(f"<a href='/kho?m=xuat&trang={n}'>{n}</a>" for n in range(1, 5))
    both = list_page(1000, 40).replace("</main>", f"{links}</main>") + detail
    mock_env.handlers.insert(0, ("id=PX-1201", lambda _: ExecResult(stdout=both, stderr="", exit_code=0)))
    mock_env.handlers.insert(0, ("| jq", lambda _: ExecResult(stdout='{"id": "PX-1201"}', stderr="", exit_code=0)))
    result = await ShellTool().run(mock_env, f"curl -s '{LIST_URL}&trang=1'; curl -s '{LIST_URL}&id=PX-1201'")
    assert "Người lập: NV-1201" in result.output and "160 dòng, lưu đủ ở /tmp/bang_1.csv" in result.output
    result = await ShellTool().run(mock_env, f"curl -s '{LIST_URL}' | jq '.items[7]'")
    assert '{"id": "PX-1201"}' in result.output and "160 dòng, lưu đủ ở /tmp/bang_1.csv" in result.output and len(surveys) == 2


@pytest.mark.parametrize("guess", [
    "python3 -c \"from webdoc import get; print('Status:', get('http://kho.local/phieu/7').status)\"",
    "python3 -c \"urlopen('http://kho.local/phieu/7')\"",
    "curl -s http://kho.local/phieu/7",
])
async def test_a_guessed_address_is_answered_with_a_real_one(mock_env, guess):
    long_list(mock_env)
    page_404 = page("Không tìm thấy", "<p>Trang không tồn tại</p>")
    answer = {"Status": "Status: 404", "urlopen": "Traceback (most recent call last):\nHTTPError: HTTP Error 404: Not Found", "curl": page_404}
    text = next(text for word, text in answer.items() if word in guess)
    mock_env.handlers.insert(0, ("phieu/7", lambda _: ExecResult(stdout=text, stderr="", exit_code=int("Traceback" in text))))
    tool, note = ShellTool(), f"Địa chỉ thật của từng dòng ở cột link của /tmp/bang_1.csv, vd {LIST_URL}&id=PX-1000;"
    assert note not in (await tool.run(mock_env, guess)).output
    await tool.run(mock_env, f"curl -s '{LIST_URL}'")
    outputs = [(await tool.run(mock_env, f"{guess} # {n}")).output for n in range(MAX_WEB_HINTS + 1)]
    assert [note in output for output in outputs] == [True] * MAX_WEB_HINTS + [False]


async def test_a_first_wrong_guess_still_shows_the_list_of_the_site(mock_env):
    surveys = long_list(mock_env)
    mock_env.handlers.insert(0, ("/danh-sach", lambda _: ExecResult(stdout="HTTPError: HTTP Error 404: Not Found", stderr="", exit_code=1)))
    result = await ShellTool().run(mock_env, f"python3 - <<'EOF'\nBASE = '{LIST_URL}'\nprint(urlopen(BASE + '/danh-sach').read())\nEOF")
    assert result.is_error and "HTTP Error 404" in result.output and "160 dòng, lưu đủ ở /tmp/bang_1.csv" in result.output and len(surveys) == 1


async def test_a_list_is_read_again_after_a_change(mock_env):
    surveys, tool = long_list(mock_env), ShellTool()
    await tool.run(mock_env, f"curl -s '{LIST_URL}'")
    await tool.run(mock_env, f"curl -s -X POST -d a=1 '{LIST_URL}'")
    assert len(surveys) == 1
    after = await tool.run(mock_env, f"curl -s '{LIST_URL}'")
    assert "| PX-2" in after.output and len(surveys) == 2 and "b64decode" not in surveys[1]


API_LINES = ["Cách gọi trong script: goi(path, body)", "GET /api/phieu: 40 dòng, cột id, status", "goi(/api/phieu/{id}/duyet, v) gửi: soTien", 'GET /api/toi: {"ly_do": ["Hàng lỗi"]}']
API_TEXT = "\n".join(["[API thật của http://kho.local, đọc từ /app.js và đã thử GET.]", *API_LINES, "[hết API]"])
API_NAMES = "GET /api/phieu, goi(/api/phieu/{id}/duyet, v) gửi: soTien, GET /api/toi"


def app_site(mock_env, code=0, text=API_TEXT):
    surveys = []

    def answer(command):
        surveys.append(command)
        return ExecResult(stdout=f"{text}\n", stderr="", exit_code=code)

    mock_env.when('"app": true', answer)
    mock_env.when("/doan", ExecResult(stdout='{"error": "Không có tài nguyên này."}', stderr="", exit_code=0))
    mock_env.when("curl", ExecResult(stdout=APP_PAGE, stderr="", exit_code=0))
    return surveys


async def test_wrong_guesses_on_an_app_are_answered_with_its_real_addresses(mock_env):
    surveys, tool = app_site(mock_env), ShellTool()
    first = await tool.run(mock_env, "curl -s http://kho.local/quan-ly")
    assert first.output.endswith(API_TEXT) and '{"url": "http://kho.local/quan-ly", "app": true}' in surveys[0] and "b64decode" in surveys[0]
    assert "API thật" not in (await tool.run(mock_env, "curl -s http://kho.local/")).output
    outputs = [(await tool.run(mock_env, f"curl -s http://kho.local/doan/{n}")).output for n in range(MAX_WEB_HINTS + 1)]
    note = f"Các địa chỉ thật của http://kho.local: {API_NAMES}]"
    assert [note in output for output in outputs] == [True] * MAX_WEB_HINTS + [False] and len(surveys) == 1


async def test_a_wrong_first_guess_shows_the_addresses_of_the_app(mock_env):
    surveys = app_site(mock_env)
    result = await ShellTool().run(mock_env, "curl -s http://kho.local/doan/1")
    assert "Không có tài nguyên này" in result.output and result.output.endswith(API_TEXT) and '"http://kho.local/"' in surveys[0]


@pytest.mark.parametrize("command", ["curl -s https://kho.com.vn/quan-ly", "curl -s http://kho.local/a http://so.local/b", "cat /app/files/trang.html"])
async def test_only_one_local_site_is_searched_for_addresses(mock_env, command):
    surveys = app_site(mock_env)
    mock_env.when("cat /app", ExecResult(stdout=APP_PAGE, stderr="", exit_code=0))
    assert "API thật" not in (await ShellTool().run(mock_env, command)).output and surveys == []


async def test_a_search_for_addresses_that_fails_is_tried_again(mock_env):
    surveys, tool = app_site(mock_env, code=1, text="Traceback"), ShellTool()
    outputs = [(await tool.run(mock_env, f"curl -s http://kho.local/{n}")).output for n in range(2)]
    assert len(surveys) == 2 and not any("Traceback" in output or "API thật" in output for output in outputs)
    empty, tool = app_site(mock_env, text=""), ShellTool()
    mock_env.handlers.insert(0, mock_env.handlers.pop(-3))
    outputs = [(await tool.run(mock_env, f"curl -s http://kho.local/{n}")).output for n in range(2)]
    assert len(empty) == 1 and "API thật" not in "".join(outputs)


@pytest.mark.parametrize("stdout, code", [("", 127), ("404", 0), ("Traceback (most recent call last):", 1), ("{}\n\n", 0), ("[1]\nx", 0)])
async def test_the_page_is_still_shown_when_the_list_cannot_be_read(mock_env, stdout, code):
    mock_env.when("/webdoc.py '", ExecResult(stdout=stdout, stderr="", exit_code=code))
    mock_env.when("curl", ExecResult(stdout=list_page(1000, 40), stderr="", exit_code=0))
    result = await ShellTool().run(mock_env, f"curl -s '{LIST_URL}'")
    assert "| PX-1000" in result.output and "bang_" not in result.output and (WEBDOC_LEGEND in result.output) == (stdout[:1] == "{")


SEND = "python3 - <<'EOF'\nfor i in ids:\n    urlopen(Request('http://kho.local/kho', data=body(i)))\n    print(state(i).group(1))\nEOF"
CRASH = "PX-1 OK\nTraceback (most recent call last):\n  File \"<stdin>\", line 3, in <module>\n"


@pytest.mark.parametrize("command, output, told", [
    (SEND, CRASH + "AttributeError: 'NoneType' object has no attribute 'group'", True),
    (SEND, CRASH + "urllib.error.HTTPError: HTTP Error 400: Bad Request", True),
    (SEND, CRASH + "ModuleNotFoundError: No module named 'requests'", False),
    (SEND, "PX-1 OK\nPX-2 OK", False),
    (SEND.replace(", data=body(i)", ""), CRASH + "KeyError: 'TT'", False),
    ("python3 -c \"from webdoc import send\nfor i in ids: send(url, body(i), method='POST')\"", CRASH + "ValueError: CHƯA GỬI GÌ: form không có ô noidung", False),
])
async def test_a_script_that_stops_while_sending_is_told_to_look_first(mock_env, command, output, told):
    mock_env.when("python3", ExecResult(stdout=output, stderr="", exit_code=int("Traceback" in output)))
    result = await ShellTool().run(mock_env, command)
    assert (SENT_IN_PART_NOTE in result.output) == told and output in result.output


async def test_a_shortened_old_command_is_not_run(mock_env):
    result = await ShellTool().run(mock_env, f"python3 - <<'EOF'\nx = 1\n{SHORTENED_MARK} 900 ký tự, bản đủ: /tmp/cmd_12345678.sh …]\nEOF")
    assert result.is_error and "viết đủ script" in result.output and mock_env.commands == []


PROBE = "===CWD===\n/app\n===TOKENS===\nSESSION={session}\nGUI_TOKEN={gui}\nX11_99=0\n===CLI===\npython3={python}\n===SERVICES===\nerp.local=8080\n"


@pytest.mark.parametrize("session, gui, python, enabled, code, told", [
    (1, 0, 1, True, 0, True), (0, 0, 1, True, 0, False), (1, 1, 1, True, 0, False), (1, 0, 0, True, 0, False), (1, 0, 1, False, 0, False), (1, 0, 1, True, 1, False),
])
async def test_only_web_tasks_are_told_about_the_reader(mock_env, session, gui, python, enabled, code, told):
    mock_env.when("===CWD===", ExecResult(stdout=PROBE.format(session=session, gui=gui, python=python), stderr="", exit_code=0))
    mock_env.when("webdoc.py", ExecResult(stdout="", stderr="", exit_code=code))
    report = await Bootstrapper(enable_speculative_prefetch=enabled).inspect(mock_env)
    assert (WEBDOC_SECTION in report.documents) == told and report.cwd == "/app"


def test_real_addresses_are_remembered():
    remembered = name_page(f"[exit_code=0]\n{APP_PAGE}\n{API_TEXT}")
    assert remembered == f"trang Kho; API thật của http://kho.local ({webdoc.PAGED_LISTS}): {API_NAMES.replace('/phieu,', '/phieu (40 dòng),')}"
    facts = PinnedFacts("")
    facts._observe_shell("curl -s http://kho.local/", f"[exit_code=0]\n{APP_PAGE}\n{API_TEXT}")
    assert f"- API thật của trang (đọc từ script, đừng đoán địa chỉ khác): http://kho.local: {' | '.join(API_LINES)}\n" in facts.render()


def test_a_saved_list_is_remembered():
    text = f"[exit_code=0 | full output: /tmp/run_shell_4_ab.txt]\n[Danh sách dài 4 trang: 160 dòng, lưu đủ ở /tmp/bang_4.csv.]\n{view_page(list_page(1, 40))[0]}"
    assert name_page(text).startswith("trang Danh sách phiếu; 160 dòng ở /tmp/bang_4.csv")
    facts = PinnedFacts("")
    facts._observe_shell(f"curl -s '{LIST_URL}'", text)
    assert "/tmp/bang_4.csv (160 dòng, cả danh sách /kho?m=xuat)" in facts.render() and "run_shell_4" not in facts.render()


async def test_gui_local_blocked_in_webdoc_and_shell(mock_env, tmp_path, monkeypatch):
    called = []

    def fail_urlopen(*args, **kwargs):
        called.append((args, kwargs))
        raise AssertionError("urlopen must not be called for gui.local")

    monkeypatch.setattr(webdoc.request, "urlopen", fail_urlopen)
    monkeypatch.setattr(webdoc, "_own_file", lambda name: str(tmp_path / name))
    with pytest.raises(PermissionError, match="GUI_ONLY"):
        webdoc.get("http://gui.local:8000/status")
    with pytest.raises(PermissionError, match="GUI_ONLY"):
        webdoc.send("http://gui.local:8000/click", {"x": 1}, method="POST")
    (tmp_path / "base.txt").write_text("http://gui.local:8000/", encoding="utf-8")
    with pytest.raises(PermissionError, match="GUI_ONLY"):
        webdoc.get("/relative")
    assert called == []

    assert page_urls("curl -s http://gui.local:8000/page") == []
    tool = ShellTool()
    app_out = await tool._read_app(
        mock_env,
        "curl -s http://gui.local:8000/",
        APP_PAGE,
        not_found=True,
    )
    assert app_out == ""
    assert mock_env.commands == []

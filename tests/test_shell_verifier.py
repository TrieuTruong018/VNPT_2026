from __future__ import annotations

import ast
import asyncio
import base64
import io
import json
import os
import random
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from datetime import date
from xml.sax.saxutils import escape

import pytest

from track2_harness.protocols import (
    BootstrapperProtocol,
    ExecResult,
    ShellToolProtocol,
    VerifierToolProtocol,
)
from track2_harness.tools import results as results_module
from track2_harness.tools import shell as shell_module
from track2_harness.tools import verifier as verifier_module
from track2_harness.tools.bootstrap import (
    GIVEN_MARK,
    MONTH_NOTE,
    PROBE_COMMAND,
    PROBE_PY,
    Bootstrapper,
    build_probe_command,
    parse_bootstrap_output,
)
from track2_harness.tools.results import result_paths, show_results, split_results, take_results
from track2_harness.tools.shell import (
    NOT_SAVED,
    ShellTool,
    collapse_base64,
    collapse_repeats,
    command_path,
    expand_variables,
    find_values,
    looks_like_binary,
    looks_like_html,
    note_sent,
    sends_to_web,
    show_values,
    stops_at_confirmation,
    wrap_command,
)
from track2_harness.tools.verifier import VERIFY_PY, OutputVerifier, build_verify_command, find_output_paths, read_task
from track2_harness.tools.workbook import column_name
from track2_harness.tools.workbook_outline import outline


def run_py(script: str, *args: object, path: str = "") -> ExecResult:
    proc = subprocess.run(
        [sys.executable, "-", *map(str, args)],
        input=script.encode("utf-8"),
        capture_output=True,
        timeout=60,
        env={**os.environ, "PYTHONUTF8": "1", "PATH": path},
    )
    return ExecResult(proc.stdout.decode("utf-8"), proc.stderr.decode("utf-8"), proc.returncode)


def run_probe(root, hosts=(), ports=(), script: str = PROBE_PY, **options) -> ExecResult:
    app = root / "app"
    config = {
        "app": str(app),
        "output": str(app / "output"),
        "state": str(root / "state"),
        "hosts": hosts,
        "ports": ports,
        **options,
    }
    return run_py(script, json.dumps(config))


def raiser(exc: Exception):
    def handler(_command: str) -> ExecResult:
        raise exc

    return handler


def test_modules_match_shared_protocols():
    assert isinstance(Bootstrapper(), BootstrapperProtocol)
    assert isinstance(ShellTool(), ShellToolProtocol)
    assert isinstance(OutputVerifier(), VerifierToolProtocol)


def test_container_scripts_are_portable():
    verify = build_verify_command({"app": "/app"})
    for command in (PROBE_COMMAND, build_probe_command(named=["/app/files/quy_chế.pdf"] * 40), verify):
        assert len(command) + command.count('"') < 24_000
        assert command.isascii()
    for script in (PROBE_PY, VERIFY_PY):
        body = ast.parse(script).body
        names = [node.name for node in body if isinstance(node, (ast.FunctionDef, ast.ClassDef))]
        names += [name.id for node in body if isinstance(node, ast.Assign) for name in node.targets if isinstance(name, ast.Name)]
        assert len(names) == len(set(names))


BOOTSTRAP_SAMPLE = "\n".join(
    [
        "===CWD===",
        "/app",
        "===TREE===",
        "/app/files/quy_che.pdf",
        "===TOKENS===",
        "SESSION=1",
        "GUI_TOKEN=1",
        "X11_99=0",
        "===CLI===",
        "pdftotext=1",
        "libreoffice=1",
        "tesseract=0",
        "===PYLIBS===",
        "py:requests=0",
        "py:openpyxl=0",
        "===SERVICES===",
    ]
)
NO_GUI_SAMPLE = BOOTSTRAP_SAMPLE.replace("GUI_TOKEN=1", "GUI_TOKEN=0")


async def test_bootstrap_parses_http_x11_and_none(mock_env):
    mock_env.when("===CWD===", ExecResult(stdout=BOOTSTRAP_SAMPLE, stderr="", exit_code=0))
    info = await Bootstrapper().inspect(mock_env)
    assert len(mock_env.commands) == 1
    assert info.gui_mode == "http"
    assert info.has_session_cookie is True
    assert info.files_tree == "/app/files/quy_che.pdf"
    assert info.installed_tools == {
        "pdftotext": True,
        "libreoffice": True,
        "tesseract": False,
        "py:requests": False,
        "py:openpyxl": False,
    }
    assert "incomplete" not in info.raw_summary

    assert parse_bootstrap_output(NO_GUI_SAMPLE.replace("X11_99=0", "X11_99=1")).gui_mode == "x11"
    assert parse_bootstrap_output(NO_GUI_SAMPLE).gui_mode == "none"


def test_bootstrap_probe_requires_x99_socket_not_bare_display_env():
    from track2_harness.tools.bootstrap import PROBE_COMMAND

    assert "[ -e /tmp/.X11-unix/X99 ]" in PROBE_COMMAND
    assert "DISPLAY" not in PROBE_COMMAND
    assert parse_bootstrap_output(NO_GUI_SAMPLE).gui_mode == "none"


def test_bootstrap_reports_reachable_services():
    info = parse_bootstrap_output(NO_GUI_SAMPLE + "\nmail.local=80\nshop.local=80,8080\nerp.local=\nevil.example=80\n")
    assert info.reachable_services == ("shop.local", "mail.local")
    assert "['shop.local:80', 'shop.local:8080', 'mail.local:80']" in info.raw_summary
    assert "hosts_without_open_port=['erp.local']" in info.raw_summary
    assert info.gui_mode == "none"
    for ports in ("8000", ""):
        assert parse_bootstrap_output(f"{NO_GUI_SAMPLE}\ngui.local={ports}\n").gui_mode == "http"


@pytest.mark.parametrize(
    "result",
    [
        ExecResult("", "", 1),
        ExecResult("===CWD===\n", "boom", 124, timed_out=True),
        raiser(TimeoutError()),
        raiser(RuntimeError("Command timed out after 30 seconds")),
    ],
    ids=["empty", "cut-by-timeout", "timeout-error", "runtime-error"],
)
async def test_bootstrap_survives_failed_probe(mock_env, result):
    mock_env.when("===CWD===", result)
    info = await Bootstrapper().inspect(mock_env)
    assert (info.cwd, info.gui_mode, info.reachable_services) == ("/app", "none", ())
    assert "incomplete" in info.raw_summary


def test_probe_only_connects_and_never_sends_data(tmp_path):
    with socket.create_server(("127.0.0.1", 0)) as server, socket.create_server(("127.0.0.1", 0)) as unused:
        server.settimeout(5)
        port, closed_port = server.getsockname()[1], unused.getsockname()[1]
        unused.close()
        hosts = ["127.0.0.1", "127.0.0.2", "8.8.8.8", "khong-ton-tai.invalid"]
        res = run_probe(tmp_path, hosts, [closed_port, port])
        conn, _ = server.accept()
        with conn:
            conn.settimeout(5)
            assert conn.recv(100) == b""
    assert res.stdout.split("===SERVICES===")[1].split() == [f"127.0.0.1={port}", "127.0.0.2="]


def test_probe_waits_for_a_service_that_is_still_starting(tmp_path):
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]
        starting = threading.Timer(1, server.listen)
        starting.start()
        assert f"127.0.0.1={port}" in run_probe(tmp_path, ["127.0.0.1"], [port]).stdout
        starting.join()


def test_probe_tree_is_bounded_and_shows_every_directory(tmp_path):
    app = tmp_path / "app"
    for name, count in (("anh", 200), ("files", 2), ("output", 0)):
        (app / name).mkdir(parents=True)
        for i in range(count):
            (app / name / f"{i:03}.txt").write_bytes(b"x" * 2048)
    (app / "files" / ".an").write_bytes(b"")
    (app / "files" / "hai  cách.txt").write_bytes(b"")
    info = parse_bootstrap_output(run_probe(tmp_path).stdout)

    assert len(info.files_tree.splitlines()) < 40
    for expected in ("anh/ (200 files", "{000..199}.txt (200 files, 2 KB)", "000.txt (2 KB)", "output/ (0 files", ".an (0 B)"):
        assert expected in info.files_tree
    assert "'hai  cách.txt'" in info.files_tree
    assert {"py:requests", "py:openpyxl", "py:pypdf"} <= info.installed_tools.keys()


def test_probe_tree_never_hides_a_single_document_behind_a_long_series(tmp_path):
    folder = tmp_path / "app" / "files"
    folder.mkdir(parents=True)
    for n in range(1, 41):
        (folder / f"phieu_{n:02}.pdf").write_bytes(b"x" * (1_024 * (50 + n % 3)))
    for name in ("phieu_xac_nhan.png", "quy_che.pdf", "so_1.txt", "so_2.txt", "so_10.txt"):
        (folder / name).write_bytes(b"abc")
    for n in range(4):
        (folder / f"cu_{n}.csv").write_bytes("tiền".encode("utf-16"))
    lines = parse_bootstrap_output(run_probe(tmp_path).stdout).files_tree.splitlines()
    assert lines[-8:] == [
        f"{folder}/ (49 files, 0 dirs)", "  cu_{0..3}.csv (4 files, 10 B, UTF-16)", "  phieu_{01..40}.pdf (40 files, 50 KB - 52 KB)",
        "  phieu_xac_nhan.png (3 B)", "  quy_che.pdf (3 B)", "  so_1.txt (3 B)", "  so_10.txt (3 B)", "  so_2.txt (3 B)",
    ]


def test_probe_tree_drops_sizes_before_it_drops_names(tmp_path):
    folder = tmp_path / "app" / "files"
    folder.mkdir(parents=True)
    names = [f"{word}{'x' * 20}.pdf" for word in ("".join(chr(97 + n // 26 ** k % 26) for k in range(3)) for n in range(120))]
    for name in names:
        (folder / name).write_bytes(b"abc")
    tree = parse_bootstrap_output(run_probe(tmp_path).stdout).files_tree
    assert len(tree) <= 4_000 and all(name in tree for name in names)


@pytest.mark.parametrize(("folders", "files"), [(12, 25), (100, 0)], ids=["many-files", "many-folders"])
def test_probe_tree_fits_the_limit_of_the_agent_loop(tmp_path, folders, files):
    for d in range(folders):
        folder = tmp_path / "app" / "files" / f"{'x' * 40}{d}"
        folder.mkdir(parents=True)
        for i in range(files):
            (folder / f"tep_{i}.bin").write_bytes(b"")
    tree = parse_bootstrap_output(run_probe(tmp_path).stdout).files_tree
    shown, hidden = tree.count(" dirs)"), re.findall(r"\+(\d+) more directories", tree)
    assert len(tree) <= 4_000
    assert shown + sum(map(int, hidden)) == folders + 2
    assert bool(hidden) == (folders == 100)


def test_probe_tree_flags_files_that_are_not_utf8(tmp_path):
    files = tmp_path / "app" / "files"
    files.mkdir(parents=True)
    (files / "tcvn3.txt").write_bytes("Céng hßa".encode("latin-1"))
    (files / "excel.csv").write_bytes("Cộng hòa".encode("utf-16"))
    (files / "dai.txt").write_text("ab" + "ế" * 30_000, encoding="utf-8")
    (files / "anh.png").write_bytes(b"\x89PNG\xff")
    tree = parse_bootstrap_output(run_probe(tmp_path).stdout).files_tree
    for expected in ("tcvn3.txt (8 B, not UTF-8)", "excel.csv (18 B, UTF-16)", "dai.txt (88 KB)", "anh.png (5 B)"):
        assert expected in tree


def test_probe_leaves_no_half_written_copies(tmp_path):
    (tmp_path / "app/files").mkdir(parents=True)
    (tmp_path / "app/files/a.txt").write_text("đủ", encoding="utf-8")
    disk_full = "import shutil\n\ndef stop(source, copy):\n    open(copy, 'w').close()\n    raise OSError\n\nshutil.copy2 = stop\n"
    run_probe(tmp_path, script=disk_full + PROBE_PY)
    assert (tmp_path / "state/snapshot.json").is_file() and not list((tmp_path / "state/originals").rglob("*.txt"))
    shutil.rmtree(tmp_path / "state")
    run_probe(tmp_path)
    assert (tmp_path / "state/originals/files/a.txt").read_text(encoding="utf-8") == "đủ"


FAKE_PDFTOTEXT = """
import subprocess

def fake_pdftotext(command, **options):
    assert command[0] == "pdftotext" and command[-1] == "-" and options["timeout"] <= 5
    with open(command[-2], encoding="utf-8") as f:
        return subprocess.CompletedProcess(command, 0, f.read().encode("utf-8"))

subprocess.run = fake_pdftotext
"""


def prefetch(root, files, named=(), script=FAKE_PDFTOTEXT + PROBE_PY):
    app = root / "app"
    (app / "files").mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        (app / name).write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    raw = run_probe(root, script=script, named=[str(app / name) for name in named]).stdout
    return parse_bootstrap_output(raw).documents.replace(str(app), "/app").replace(os.sep, "/")


def test_prefetch_shows_small_documents_and_lists_scans(tmp_path):
    shown = prefetch(
        tmp_path,
        {
            "files/quy_che.pdf": "Điều 1.   Hạn mức   5.000.000\n\nĐiều 2\f",
            "files/hop_dong.pdf": "Trang đầu\f \n\f",
            "files/scan_01.pdf": "\f\f",
            "files/scan_02.pdf": "\f\f",
            "files/ghi_chu.txt": "\ufeffdòng 1  \ndòng 2\n",
            "files/anh.png": b"\x89PNG",
            "files/tcvn3.txt": "Céng hßa".encode("latin-1"),
            "files/la.txt": "a\x07b",
            "files/lon.csv": "x" * 3_001,
            "output/cu.txt": "bản nháp cũ",
            ".session": "session=bi_mat",
            ".gui_token_cu": "bi_mat",
        },
    )
    assert "--- /app/files/quy_che.pdf (1 trang) ---\nĐiều 1.  Hạn mức  5.000.000\nĐiều 2" in shown
    assert "--- /app/files/hop_dong.pdf (2 trang; trang 2 là ảnh, xem bằng inspect_image) ---\nTrang đầu" in shown
    assert "--- /app/files/ghi_chu.txt ---\ndòng 1\ndòng 2" in shown
    assert "(4 trang; đừng dùng pdftotext" in shown and "/app/files/scan_{01,02}.pdf (2 trang/file)" in shown
    for hidden in ("bi_mat", "bản nháp", "xxx", "anh.png", "tcvn3", "la.txt"):
        assert hidden not in shown


def test_prefetch_puts_files_of_the_task_first_and_stays_small(tmp_path):
    files = {f"files/a_{n:02}.txt": f"tệp {n} " + "x" * 900 for n in range(9)}
    shown = prefetch(tmp_path, {**files, "files/z.pdf": "dài " * 2_000 + "\f"}, named=["files/z.pdf"])
    assert re.findall(r"^--- (\S+)", shown, re.MULTILINE) == ["/app/files/z.pdf"]
    assert "ký tự nữa, đọc tiếp từ file" in shown and "Còn 9 file nhỏ khác" in shown
    assert len(shown) < 4_400
    shown = prefetch(tmp_path / "b", files)
    assert shown.count("--- /app/files/a_") + int(re.search(r"Còn (\d) file nhỏ khác", shown)[1]) == 9
    assert 2 <= shown.count("--- /app/files/a_") <= 4


def test_prefetch_changes_nothing_and_survives_broken_files(tmp_path):
    app = tmp_path / "app"
    files = {"files/a.txt": "một", "files/hong.pdf": b"\xff\xfe hong", "files/con/b.json": "{}"}
    prefetch(tmp_path, files)
    before = {path: path.stat().st_mtime_ns for path in app.rglob("*")}
    assert "một" in prefetch(tmp_path, {}) and "một" in prefetch(tmp_path, {}, script=PROBE_PY)
    assert {path: path.stat().st_mtime_ns for path in app.rglob("*")} == before


def test_prefetch_only_reads_named_files_when_the_task_has_a_screen(tmp_path):
    files = {"files/a.txt": "không nhắc tới", "files/b.txt": "đề có nhắc", ".gui_token": "bi_mat"}
    shown = prefetch(tmp_path, files, named=["files/b.txt"])
    assert "đề có nhắc" in shown and "không nhắc tới" not in shown and "bi_mat" not in shown


def test_outline_shows_every_sheet_and_the_kind_of_its_values(tmp_path):
    path = tmp_path / "so.xlsx"
    days = [["Mã", "Tên", *range(1, 32), "Muộn"], [None, None, *["T2", "T3"] * 15]]
    days += [[f"NV{n}", "Lan", *["X"] * 4, None, None, *["X"] * 25, n] for n in range(3, 41)]
    lists = [["Kỳ", "Tổng"], ["03/2026", "=SUM(B7:B9)"], ["04/2026", ("=B8", 12), ("=" + "B8+" * 30 + "1", 361)], None, None]
    lists += [["Ngày", "Tiền", "Ghi chú"], [date(2026, 3, 5), "1.250.000 đ", None], ["05/03/2026", 1250000.5, " đã hủy\nxem lại "]]
    lists += [["6-3-2026", 0.1 + 0.2, "x" * 90]] * 5
    write_book(
        path,
        {"Công": days, "Sổ": [row or [] for row in lists], "Quy ước": [["X", "có mặt " * 20]], "Cũ": [["KH\u00a001", "007"]], "Kết quả": []},
        states={"Cũ": "hidden"},
        merged={"Sổ": "A1:A2 " + " ".join(f"C{n}:D{n}" for n in range(6, 13))},
    )
    shown = outline(path, 2_400).splitlines()
    assert shown[0] == 'Sheet "Công" (A1:AH40)' and shown[1] == "1: A=Mã | B=Tên | C=1 | … | AG(33)=31 | AH(34)=Muộn"
    assert shown[2].startswith("2: C=T2 | T3 | T2") and shown[3].startswith("3: NV3 | Lan | X | X | X | X | I=X | X") and shown[3].endswith(" | 3")
    assert [line.partition(":")[0] for line in shown[1:5]] == ["1", "2", "3", "40"]
    assert shown[5:] == [
        'Sheet "Sổ" (A1:C13, gộp ô A1:A2, C6:D6, C7:D7, C8:D8, C9:D9, C10:D10 và 2 chỗ khác)',
        "1: A=Kỳ | B=Tổng",
        '2: "03/2026" | =SUM(B7:B9)',
        f'3: "04/2026" | =B8 → 12 | ={"B8+" * 17}B… → 361',
        "6: A=Ngày | B=Tiền | C=Ghi chú",
        '7: 2026-03-05 | "1.250.000 đ"',
        '8: "05/03/2026" | 1250000.5 | " đã hủy\\nxem lại "',
        f'13: "6-3-2026" | 0.3 | {"x" * 59}…',
        'Sheet "Quy ước" (A1:B1, đã hiện đủ)',
        f'1: A=X | B={json.dumps("có mặt " * 20, ensure_ascii=False)}',
        'Sheet "Cũ" (A1:B1, đang ẩn, đã hiện đủ)',
        '1: A="KH\\u00a001" | B="007"',
        'Sheet "Kết quả" (trống)',
    ]


def test_outline_fills_its_room_but_names_every_sheet(tmp_path):
    path = tmp_path / "lon.xlsx"
    write_book(path, {f"Tháng {n}": [[f"Cột {c}" for c in range(40)]] + [[f"dòng {r}"] * 40 for r in range(30)] for n in range(1, 13)})
    rooms = (30_000, 9_000, 6_000, 2_400, 300, 40)
    assert all(len(outline(path, room)) <= room for room in rooms)
    assert outline(path, 30_000).count("… tới cột AN") == 12 * 2
    shown = outline(path, 2_400).splitlines()
    assert [line for line in shown if line.startswith("Sheet")] == [f'Sheet "Tháng {n}" (A1:AN31)' for n in range(1, 13)]
    assert [line.partition(":")[0] for line in shown[:8]] == ['Sheet "Tháng 1" (A1', "1", "2", "31", 'Sheet "Tháng 2" (A1', "1", "31", 'Sheet "Tháng 3" (A1']


def test_outline_shows_the_few_rows_that_a_long_table_fills_differently(tmp_path):
    path, rows = tmp_path / "dai.xlsx", [["Mã", "Tiền", "Cao nhất"], *[[f"CN{n}", n] for n in range(2, 97)]]
    for n in (23, 56, 91):
        rows[n - 1].append(n * 10)
    write_book(path, {"Doanh thu": rows})
    shown = outline(path, 2_400).splitlines()
    assert [line.partition(":")[0] for line in shown[1:]] == ["1", "2", "3", "23", "56", "91", "96"] and shown[5] == "56: CN56 | 56 | 560"
    write_book(path, {"Doanh thu": rows[:1] + [[f"CN{n}", n, *[n] * (n % 3 == 0)] for n in range(2, 97)]})
    assert [line.partition(":")[0] for line in outline(path, 2_400).splitlines()[1:]] == ["1", "2", "3", "96"]
    write_book(path, {"Doanh thu": rows[:1] + [[f"CN{n}", n, *[n] * (n > 80)] for n in range(2, 97)]})
    assert [line.partition(":")[0] for line in outline(path, 2_400).splitlines()[4:]] == [*map(str, range(81, 93)), "96"]


@pytest.mark.parametrize(
    "month, told",
    [("05/2031", True), ("5/2031", True), ("T05/2031", True), ("Tháng 5/2031", True), ("15/05/2031", True), (date(2031, 5, 1), False), ("=B5/2031", False)],
)
def test_months_kept_as_text_come_with_a_warning(tmp_path, month, told):
    files = tmp_path / "app/files"
    files.mkdir(parents=True)
    write_book(files / "so.xlsx", {"Sổ": [["Mã", "Từ tháng"], ["CN01", month]]})
    shown = prefetch(tmp_path, {"files/doc.txt": "Từ 05/2031"}, named=["files/so.xlsx"])
    assert (MONTH_NOTE in shown) is told and "CN01" in shown


def test_prefetch_shows_the_structure_of_excel_files(tmp_path):
    files = tmp_path / "app/files"
    files.mkdir(parents=True)
    for n in range(8):
        write_book(files / f"thang_{n}.xlsx", {"Doanh thu": [["Mã", "Tiền"], *[[f"CN{r}", r] for r in range(20 + n)]]})
    (files / "hong.xlsx").write_bytes(b"PK hong")
    shown = prefetch(tmp_path, {"files/doc.txt": "ghi chú", "output/x.txt": ""}, named=["files/thang_7.xlsx", "files/hong.xlsx"])
    assert shown.index("=== TÀI LIỆU ĐÃ ĐỌC SẴN") < shown.index("--- /app/files/doc.txt") < shown.index("=== CẤU TRÚC FILE EXCEL")
    assert re.findall(r"--- (\S+\.xlsx) ---\n(.*)\n1: A=Mã \| B=Tiền\n2: CN0 \| 0", shown) == [
        (f"/app/files/thang_{n}.xlsx", f'Sheet "Doanh thu" (A1:B{21 + n})') for n in (7, 0, 1, 2, 3)
    ]
    assert shown.endswith("Còn 4 file Excel khác chưa xem trước.") and len(shown) < 3_000
    (tmp_path / "app/.gui_token").write_text("bi_mat", encoding="utf-8")
    only = prefetch(tmp_path, {}, named=["files/thang_7.xlsx"])
    assert only.startswith("=== CẤU TRÚC FILE EXCEL") and only.count("--- /app") == 1 and "thang_7.xlsx" in only and "Còn" not in only


def test_prefetch_reads_a_longer_text_when_the_task_names_it(tmp_path):
    long = "Điều 1. " + "đ" * 2_000
    files = {"files/quy_dinh.txt": long, "files/khac.txt": long, "files/bang.csv": "a,b\n" * 800, "files/dai.md": "đ" * 4_001}
    shown = prefetch(tmp_path, files, named=["files/quy_dinh.txt", "files/bang.csv", "files/dai.md"])
    assert re.findall(r"^--- (.*) ---$", shown, re.MULTILINE) == ["/app/files/quy_dinh.txt"] and long in shown


def test_prefetch_lists_many_scans_in_one_short_name():
    scans = [[f"/app/a_{n:02}.pdf", 5] for n in (3, 1, 2, 4)] + [["/app/b.pdf", 1], ["/app/c_9.pdf", 2], ["/app/c_11.pdf", 2]]
    raw = json.dumps({"documents": [], "scans": scans, "hidden": 0})
    shown = parse_bootstrap_output(f"{BOOTSTRAP_SAMPLE}\n===DOCUMENTS===\n{raw}").documents
    assert shown.endswith("/app/a_{01..04}.pdf (5 trang/file), /app/b.pdf (1 trang/file), /app/c_{9,11}.pdf (2 trang/file)")


def test_documents_given_in_full_are_marked_in_the_folder_tree():
    folder = "/app/files/ (4 files, 0 dirs)"
    documents = [["a (1).txt", "", [], "x", 0], ["luat.pdf", 2, [], "Điều 1", 0], ["dk.pdf", 2, [2], "Điều 2", 0], ["dai.txt", 0, [], "x", 900]]
    documents += [[f"tl_{n:02}_a.pdf", 1, [], "x", 0] for n in range(1, 8)] + [[f"hd_{n}.pdf", 1, [], "x", 0] for n in (1, 3)]
    raw = json.dumps({"documents": [[f"/app/files/{name}", *rest] for name, *rest in documents], "scans": [], "hidden": 0})
    names = ["  a (1).txt (12 B)", "  dai.txt (9 KB)", "  dk.pdf (9 KB)", "  luat.pdf (80 KB)", "  tl_{01..07}_a.pdf (7 files, 2 KB - 9 KB)", "  hd_{1..3}.pdf (3 files, 9 KB)"]
    sample = BOOTSTRAP_SAMPLE.replace("/app/files/quy_che.pdf", "\n".join([folder, *names]))
    marked = [f"  a (1).txt (12 B, {GIVEN_MARK})", *names[1:3], f"  luat.pdf (80 KB, {GIVEN_MARK})", f"{names[4][:-1]}, {GIVEN_MARK})", names[5]]
    assert parse_bootstrap_output(f"{sample}\n===DOCUMENTS===\n{raw}").files_tree.splitlines() == [folder, *marked]
    for damaged in ("", '{"documents": [1]}', "probe step failed: OSError"):
        assert parse_bootstrap_output(f"{sample}\n===DOCUMENTS===\n{damaged}").files_tree.splitlines() == [folder, *names]


def test_prefetch_can_be_missing_or_damaged():
    for raw in ("", "===DOCUMENTS===\n", "===DOCUMENTS===\nprobe step failed: OSError", '===DOCUMENTS===\n{"documents": [1]}'):
        assert parse_bootstrap_output(f"{BOOTSTRAP_SAMPLE}\n{raw}").documents == ""
    empty = json.dumps({"documents": [], "scans": [], "hidden": 0})
    assert parse_bootstrap_output(f"{BOOTSTRAP_SAMPLE}\n===DOCUMENTS===\n{empty}").documents == ""


async def test_prefetch_is_one_command_and_can_be_switched_off(mock_env):
    task = "Đọc `/app/files/quy_che.pdf`, /app/files/bang gia.xlsx rồi ghi /app/output/a.csv."
    await Bootstrapper(instruction=task).inspect(mock_env)
    await Bootstrapper(instruction=task, enable_speculative_prefetch=False).inspect(mock_env)
    (with_prefetch, _), (without, _) = mock_env.commands
    assert without == PROBE_COMMAND
    config = json.loads(re.search(r"'(\{.*\})' 2>/dev/null", with_prefetch)[1])
    assert config["named"] == ["/app/files/bang", "/app/files/quy_che.pdf", "/app/output/a.csv"]


async def test_shell_tool_truncates_and_marks_errors(mock_env):
    tool = ShellTool(max_output_chars=300)
    mock_env.when("huge", ExecResult(stdout="A" * 2000, stderr="", exit_code=0))
    res = await tool.run(mock_env, "echo huge")
    assert not res.is_error
    assert "truncated" in res.output

    mock_env.when("fail", ExecResult(stdout="", stderr="boom", exit_code=1))
    err = await tool.run(mock_env, "fail")
    assert err.is_error
    assert "boom" in err.output


@pytest.mark.parametrize(
    "command",
    ["", "   ", "\n\t", None, ["ls"], "echo \x00", "echo \ud800", "x" * 200_000, '"' * 70_000],
    ids=[
        "empty",
        "spaces",
        "whitespace",
        "none",
        "list",
        "nul",
        "surrogate",
        "too_long_x",
        "too_long_quotes",
    ],
)
async def test_shell_rejects_commands_that_cannot_start(mock_env, command):
    res = await ShellTool().run(mock_env, command)
    assert res.is_error and res.output.startswith("Error:")
    assert mock_env.commands == []


MAIL = "http://mail.local:8080/erp"


@pytest.mark.parametrize(
    "command",
    [
        rf'curl -s -X POST -d "m=thu&noi_dung=Kính gửi,\n\nSố: 4\nHết hạn: Không" "{MAIL}" > /tmp/r.html; grep -i "lỗi" /tmp/r.html',
        rf"curl --data-urlencode 'noi_dung=dòng 1\ndòng 2' {MAIL}",
        rf'curl -F "noi_dung=dòng 1\ndòng 2" {MAIL}',
        f'NOI_DUNG="dòng 1\\ndòng 2"\ncurl -s --data-urlencode "to=a" \\\n --data-urlencode "noi_dung=${{NOI_DUNG}}" {MAIL}',
    ],
    ids=["form", "encoded", "multipart", "variable"],
)
async def test_shell_does_not_send_line_breaks_as_text(mock_env, command):
    shell = ShellTool()
    res = await shell.run(mock_env, command)
    assert res.is_error and "CHƯA được chạy" in res.output and mock_env.commands == []
    assert not (await shell.run(mock_env, command)).is_error and len(mock_env.commands) == 1


@pytest.mark.parametrize(
    "command",
    [
        rf'curl -s -w "\n%{{http_code}}\n" -d "a=1&b=2" {MAIL}',
        rf"curl -s -d 'a=1' {MAIL} | tr -d '\n' | sed 's/=\n//'",
        rf"""curl -s -H 'Content-Type: application/json' -d '{{"a": "x=1\ny"}}' {MAIL}""",
        rf"""curl -s --data-urlencode 'du_lieu={{"a": "x\ny"}}' {MAIL}""",
        rf"curl -s -d $'a=x\nb' {MAIL}",
        rf'curl -s --data-urlencode "a=$(printf "x\ny")" {MAIL}',
        f'curl -s --data-urlencode "a=dòng 1\ndòng 2" {MAIL}',
        rf"""printf 'x\ny' > /tmp/a.txt; curl -s --data-urlencode "a@/tmp/a.txt" {MAIL}""",
        f"python3 - <<'EOF'\nfrom urllib.parse import urlencode\nprint(urlencode({{'a': 'x\\ny'}}))\nEOF",
    ],
    ids=["write-out", "other-tools", "json", "json-field", "ansi-quotes", "printf", "real-breaks", "from-file", "python"],
)
async def test_shell_runs_commands_whose_line_breaks_are_fine(mock_env, command):
    assert not (await ShellTool().run(mock_env, command)).is_error and len(mock_env.commands) == 1


async def test_shell_output_never_exceeds_limit(mock_env):
    text = "HEAD" + "x y " * 12_500 + "TAIL"
    mock_env.when("big", ExecResult(stdout=text, stderr="", exit_code=0))
    res = await ShellTool().run(mock_env, "big")
    assert len(res.output) <= 12_000
    assert "HEAD" in res.output and res.output.endswith("TAIL")
    assert res.metadata["original_chars"] == len(text)


async def test_shell_first_line_tells_where_long_output_is_kept(mock_env):
    mock_env.when("long", ExecResult(stdout="dòng\n" * 1000, stderr="", exit_code=0))
    res = await ShellTool().run(mock_env, "long")
    first_line = res.output.splitlines()[0]
    assert res.metadata["saved_path"] in first_line and len(first_line) <= 120

    mock_env.when("short", ExecResult(stdout="ok", stderr="", exit_code=0))
    res = await ShellTool().run(mock_env, "short")
    assert res.output == "[exit_code=0]\nok"
    assert res.metadata["saved_path"] is None


async def test_shell_does_not_name_a_file_that_was_not_saved(mock_env):
    for note, is_saved in ((NOT_SAVED, False), ("", True)):
        mock_env.handlers.clear()
        mock_env.when("in_ra", ExecResult(stdout=f"{note}\n" + "dòng khác nhau\n" * 60, stderr="", exit_code=0))
        res = await ShellTool().run(mock_env, "in_ra")
        assert ("full output" in res.output.splitlines()[0]) == bool(res.metadata["saved_path"]) == is_saved


async def test_shell_output_is_identical_in_every_run(mock_env):
    mock_env.when("seq", ExecResult(stdout="dòng\n" * 1000, stderr="", exit_code=0))
    runs = []
    for tool in (ShellTool(), ShellTool()):
        runs.append([(await tool.run(mock_env, command)).output for command in ("seq 1", "seq 1", "seq 2")])
    assert runs[0] == runs[1] and len(set(runs[0])) == 3


@pytest.mark.parametrize(
    "result",
    [
        ExecResult(stdout="partial", stderr="", exit_code=0, timed_out=True),
        raiser(TimeoutError()),
        raiser(RuntimeError("Command timed out after 75 seconds")),
    ],
    ids=["partial-output", "timeout-error", "runtime-error"],
)
async def test_shell_timeout_is_reported_not_raised(mock_env, result):
    mock_env.when("slow", result)
    res = await ShellTool().run(mock_env, "slow")
    assert res.is_error and res.metadata["timed_out"] is True
    assert "TIMEOUT" in res.output.splitlines()[0]


@pytest.mark.parametrize(
    "error", [ConnectionError("docker is gone"), RuntimeError("Docker compose command failed")],
    ids=["connection", "compose"],
)
async def test_shell_lets_infrastructure_errors_bubble(mock_env, error):
    mock_env.when("infra", raiser(error))
    with pytest.raises(type(error)):
        await ShellTool().run(mock_env, "infra")


@pytest.mark.parametrize(
    ("requested", "used"), [(0, 1), (-5, 1), (30, 30), (999, 180), ("45", 45), ("abc", 60), (None, 60)],
    ids=["zero", "negative", "allowed", "too-long", "number-as-text", "words", "missing"],
)
async def test_shell_clamps_timeout(mock_env, requested, used):
    await ShellTool().run(mock_env, "true", timeout_sec=requested)
    command, outer_timeout = mock_env.commands[-1]
    assert f"timeout -k 5 {used} bash" in command
    assert outer_timeout == used + 15


def html_page(rows: int) -> str:
    body = "".join(
        f"<tr><td>SP{i:04}</td><td>Hàng {i}</td></tr>" for i in range(rows)
    )
    return (
        "<!DOCTYPE html><html><head><title>Kho hàng</title><style>.x{color:red}</style>"
        "<script>var secret = 1;</script></head><body><h1>Danh sách sản phẩm</h1>"
        '<form action="/duyet" method="post"><input type="hidden" name="csrf" value="t0ken"><input name="ghi_chu"></form>'
        f"<table>{body}</table></body></html>"
    )


async def test_shell_condenses_long_html_but_keeps_short_html(mock_env):
    long_page, short_page = html_page(1000), html_page(30)
    mock_env.when("long", ExecResult(stdout=long_page, stderr="", exit_code=0))
    res = await ShellTool().run(mock_env, "curl long")
    assert res.metadata["output_kind"] == "html"
    assert len(res.output) < 5_000 < len(long_page)
    for expected in ("Kho hàng", "Danh sách sản phẩm", "SP0000", "FORM POST /duyet csrf=t0ken", "{ghi_chu=", "<tr><td>"):
        assert expected in res.output
    assert res.metadata["saved_path"] in res.output and "KHÔNG đủ dòng" in res.output
    assert "var secret" not in res.output

    mock_env.when("short", ExecResult(stdout=short_page, stderr="", exit_code=0))
    res = await ShellTool().run(mock_env, "curl short")
    assert res.metadata["output_kind"] == "html" and "đủ nội dung" in res.output and "var secret" not in res.output
    assert all(f"SP{number:04}" in res.output for number in range(30))
    mock_env.when("head", ExecResult(stdout=short_page, stderr="", exit_code=0))
    res = await ShellTool().run(mock_env, f"head -c 4000 {res.metadata['saved_path']}")
    assert res.metadata["output_kind"] == "text" and short_page in res.output


async def test_shell_survives_malformed_html(mock_env):
    page = html_page(500).replace("<h1>", "<![endif <h1>") + "<![khong hop le" * 5
    mock_env.when("bad", ExecResult(stdout=page, stderr="", exit_code=0))
    res = await ShellTool().run(mock_env, "curl bad")
    assert res.metadata["output_kind"] == "html" and "Kho hàng" in res.output


def test_html_detection_ignores_other_long_text():
    assert looks_like_html("<div><span>a</span></div>\n" * 500)
    assert not looks_like_html(json.dumps([{"id": i, "note": "<b>x</b>"} for i in range(1000)]))
    assert not looks_like_html("<row><c><v>1</v></c></row>\n" * 500)
    assert not looks_like_html("def render():\n    return '<div>' + value + '</div>'\n" * 200)


def test_binary_detection_keeps_legacy_vietnamese_text():
    noise = random.Random(0).randbytes(30_000)
    assert looks_like_binary(noise.decode("utf-8", errors="replace"))
    assert looks_like_binary(("Cộng hòa xã hội " * 100).encode("utf-16").decode("utf-8", errors="replace"))
    assert not looks_like_binary(("C\ufffdng h\ufffda x\ufffd h\ufffdi\t1.970.000\r\n") * 200)


def make_records(count: int) -> list[dict[str, object]]:
    return [
        {"id": i, "mã": f"SP{i:04}", "tên": f"Công ty {i} \"An, Phát\"", "tiền": i * 1000, "loại": ("chờ", "xong")[i % 5 == 0], "ghi chú": None}
        for i in range(1, count + 1)
    ]


async def run_with_output(mock_env, text: str):
    mock_env.handlers.clear()
    mock_env.when("in_ra", ExecResult(stdout=text, stderr="", exit_code=0))
    return await ShellTool().run(mock_env, "in_ra")


def read_shown_table(output: str) -> list[dict[str, object]]:
    lines = output.split("\n")
    start = next(number for number, line in enumerate(lines) if line.startswith("[bảng"))
    count = int(re.search(r": (\d+) dòng, cột: ", lines[start])[1])
    names = json.loads("[" + lines[start].split(" dòng, cột: ", 1)[1])
    return [dict(zip(names, json.loads(f"[{line}]"))) for line in lines[start + 1 : start + 1 + count]]


@pytest.mark.parametrize(
    "show",
    [
        lambda rows: json.dumps(rows, ensure_ascii=False, indent=2),
        lambda rows: json.dumps(rows, indent=2),
        lambda rows: "\n".join(json.dumps(row, ensure_ascii=False) for row in rows),
        lambda rows: "\n".join(map(str, rows)),
        lambda rows: "Trang 1\n" + json.dumps({"tổng": 40, "items": rows}, ensure_ascii=False, indent=1) + "\nhết",
    ],
    ids=["indented", "escaped", "json-lines", "python-dicts", "inside-other-text"],
)
async def test_shell_prints_json_compactly_without_losing_a_row(mock_env, show):
    rows = make_records(40)
    text = show(rows)
    res = await run_with_output(mock_env, text)
    assert res.metadata["output_kind"] == "json" and "KHÔNG thiếu dữ liệu" in res.output
    assert len(res.output) < 0.7 * len(text)
    assert read_shown_table(res.output) == rows
    assert res.metadata["saved_path"] in res.output.splitlines()[0]
    if text.startswith("Trang"):
        assert '\nTrang 1\n{"tổng":40,"items":"<bảng items>"}\n' in res.output and res.output.endswith("\nhết")


async def test_shell_outlines_json_that_does_not_fit(mock_env):
    rows = make_records(500)
    rows[7]["ghi chú"] = "gấp"
    rows[9]["riêng"] = [1, 2]
    res = await run_with_output(mock_env, json.dumps({"trang": 1, "items": rows}, ensure_ascii=False, indent=2))
    assert res.metadata["output_kind"] == "json" and len(res.output) < 2_500
    for expected in (
        "KHÔNG đầy đủ", "$.trang: 1", "$.items: 500 mục", "$.items[].id: 500 số khác nhau từ 1 đến 500",
        '$.items[].loại: "chờ" ×400, "xong" ×100', '$.items[].ghi chú: "gấp", trống ×499',
        "$.items[].riêng: 2 mục (chỉ có ở 1/500 mục)", 'mục 1: {"id":1,', 'mục 500: {"id":500,',
    ):
        assert expected in res.output, expected
    assert res.output.count(res.metadata["saved_path"]) == 2
    money = await run_with_output(mock_env, json.dumps(rows, indent=2).replace("000,", "000.00,"))
    assert "500 số khác nhau từ 1000.0 đến 500000.0" in money.output and "KHÔNG đầy đủ" in money.output


async def test_shell_outlines_many_different_keys_and_deep_values(mock_env):
    ledger = {f"KH{i:03}": {"dư": i, "sâu": [[[[[[i]]]]]]} for i in range(900)}
    res = await run_with_output(mock_env, json.dumps(ledger, ensure_ascii=False, indent=1))
    assert res.metadata["output_kind"] == "json" and len(res.output) < 2_500
    assert '$: 900 khóa, vd "KH000", "KH001", "KH002"' in res.output
    assert "$.*.dư: 900 số khác nhau từ 0 đến 899" in res.output


async def test_shell_outlines_large_dict_without_lists(mock_env):
    data = {f"KH{i:03}": {"ten": f"Khách hàng {i}", "so_du": i * 1000} for i in range(500)}
    text = json.dumps(data, ensure_ascii=False, indent=2)
    assert len(text) > 12_000
    res = await run_with_output(mock_env, text)
    assert res.metadata["output_kind"] == "json" and len(res.output) < 2_500
    assert "Cấu trúc:" in res.output
    assert "Mẫu:" in res.output
    assert '"KH000": {"ten":"Khách hàng 0","so_du":0}' in res.output
    assert '"KH001": {"ten":"Khách hàng 1","so_du":1000}' in res.output


@pytest.mark.parametrize(
    ("delimiter", "header", "extra"),
    [(",", True, 0), ("\t", True, 2), (" | ", False, 1), (";", True, 0)],
    ids=["csv", "tsv-with-title", "pipes-without-header", "semicolons"],
)
async def test_shell_outlines_tables_that_do_not_fit(mock_env, delimiter, header, extra):
    rows = [[f"{i:06}", f"Hàng {i % 4}", str(i * 100), "trùng"] for i in range(800)] + [["000001", "Hàng 1", "100", "trùng"]] * 50
    lines = [delimiter.join(row) for row in rows]
    names = delimiter.join(["mã", "tên hàng", "số tiền", "ghi chú"])
    text = "\n".join(["báo cáo kho"] * extra + [names] * header + lines)
    res = await run_with_output(mock_env, text)
    assert res.metadata["output_kind"] == "table" and len(res.output) < 2_500
    first, second, third = ("mã", "tên hàng", "số tiền") if header else ("cột 1", "cột 2", "cột 3")
    assert "Bảng dài 850 dòng × 4 cột" in res.output and "KHÔNG đầy đủ" in res.output
    assert f'{first}: 800 giá trị khác nhau, vd "000000", "000001"' in res.output
    assert f'{second}: "Hàng 1" ×250' in res.output
    assert f"{third}: 800 số khác nhau từ 0 đến 79900" in res.output
    assert ("dòng nằm ngoài bảng:\nbáo cáo kho" in res.output) == bool(extra)
    assert lines[0] in res.output and res.output.endswith(lines[-1])


async def test_shell_counts_repeated_lines_instead_of_printing_them(mock_env):
    trace = 'Traceback (most recent call last):\n  File "a.py", line 3, in <module>\n    int(x)\nValueError: abc\n'
    res = await run_with_output(mock_env, "bắt đầu\n" + trace * 30 + "đang chờ dịch vụ khởi động\n" * 25 + "xong")
    assert res.metadata["output_kind"] == "log"
    assert res.output.endswith(
        f"\nbắt đầu\n{trace}[4 dòng trên xuất hiện ×30 lần liên tiếp]\n"
        "đang chờ dịch vụ khởi động\n[dòng trên xuất hiện ×25 lần liên tiếp]\nxong"
    )


async def test_shell_groups_log_lines_that_only_differ_in_numbers(mock_env):
    lines = [f"2026-04-12 08:00:{i:04} INFO yêu cầu {i} mất {i % 90}ms" for i in range(2_000)]
    lines[700] = "2026-04-12 08:11:40 ERROR không ghi được hóa đơn HD-17"
    lines[1500:1502] = ["2026-04-12 08:25:00 WARN chậm 1", "2026-04-12 08:25:01 WARN chậm 2"]
    res = await run_with_output(mock_env, "\n".join(lines))
    assert res.metadata["output_kind"] == "log" and len(res.output) < 2_500
    assert "×1997 " + lines[0] in res.output and "×2 " + lines[1500] in res.output
    assert f"\n{lines[700]}\n" in res.output and res.output.endswith(lines[-1])


PLAIN_TEXTS = {
    "short-json": json.dumps(make_records(8), ensure_ascii=False, indent=2),
    "small-csv": "mã,tên\n" + "".join(f"SP{i},Hàng {i}\n" for i in range(400)),
    "python-code": "DATA = {\n" + "".join(f"    'k{i}': [{i}, 'giá trị'],\n" for i in range(200)) + "}\nprint(len(DATA))",
    "log-tags": "".join(f"[INFO] bước {i} {'-' * (i % 7)} xong\n" for i in range(300)),
    "duplicate-keys": '{"port": 80, "port": 443, "ds": [' + ", ".join('{"mã": 1, "tên": "An"}' for _ in range(200)) + "]}",
    "money-with-zeros": json.dumps(make_records(40), indent=2).replace("000,", "000.00,"),
    "one-long-string": json.dumps({"nội dung": "chữ thường " * 400}, ensure_ascii=False),
    "different-lines": "\n".join(f"{'abc xyz'[i % 7:]} {hash((i, 7)) % 97} {'z' * (i % 11)}" for i in range(500)),
}


@pytest.mark.parametrize("text", PLAIN_TEXTS.values(), ids=PLAIN_TEXTS)
async def test_shell_leaves_text_alone_when_shortening_gains_little(mock_env, text):
    text = text.strip("\n")
    assert 500 < len(text) < 11_000
    res = await run_with_output(mock_env, text)
    assert res.metadata["output_kind"] == "text"
    assert res.output.split("\n", 1)[1] == text


def test_compact_json_and_repeated_lines_can_be_read_back():
    rng = random.Random(5)
    words = ["", "0012", "a,b", 'nói "được"', "dòng 1\ndòng 2", "[bảng: 3 dòng", "\\", "1.250.000", None, True, 7, -2.5, 10**12]
    for _ in range(400):
        names = rng.sample(["id", "tên", "mã số", "x y", "z", "t"], rng.randint(1, 6))
        rows = [{name: rng.choice(words) for name in names} for _ in range(rng.randint(4, 30))]
        for shown in (repr(rows), json.dumps(rows, indent=1), "\n".join(map(repr, rows))):
            [(start, end, values)] = find_values(shown)
            assert shown[start:end] == shown and (values if len(values) > 1 else values[0]) == rows
            assert read_shown_table(show_values(values)) == rows
        lines = [rng.choice(["a" * 30, "b" * 45, "c"]) for _ in range(60)]
        restored: list[str] = []
        for line in collapse_repeats("\n".join(lines)).split("\n"):
            match = re.fullmatch(r"\[(?:(\d+) )?dòng trên xuất hiện ×(\d+) lần liên tiếp\]", line)
            restored += restored[-int(match[1] or 1) :] * (int(match[2]) - 1) if match else [line]
        assert restored == lines


@pytest.mark.parametrize(
    "text",
    ["[" * 50_000, '{"a": ' * 20_000, "{'a': " + "(" * 5_000, "[1, 2\n" * 9_000, '"' * 40_000, "{" + "'a': {1, 2}, " * 3_000 + "}", ",\n" * 20_000],
    ids=["brackets", "open-objects", "open-tuples", "open-lists", "quotes", "python-sets", "only-commas"],
)
async def test_shell_survives_text_that_only_looks_like_data(mock_env, text):
    started = time.monotonic()
    res = await run_with_output(mock_env, text)
    assert not res.is_error and len(res.output) <= 12_000
    assert time.monotonic() - started < 10


def test_base64_blocks_are_collapsed_but_hashes_are_kept():
    data = random.Random(1).randbytes(6_000)
    mail = f"Subject: Hóa đơn\n\n{base64.encodebytes(data).decode()}\n--boundary--"
    short = collapse_base64(mail)
    assert "Subject: Hóa đơn" in short and "--boundary--" in short and len(short) < 250
    inline = json.dumps({"image": base64.b64encode(data).decode(), "id": 7})
    assert len(collapse_base64(inline)) < 100 and '"id": 7' in collapse_base64(inline)
    hashes = "\n".join(f"{i:064x}" for i in range(50))
    assert collapse_base64(hashes) == hashes


def listing(path: str, files: dict[str, str | bytes]) -> str:
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as tar:
        for name, content in files.items():
            data = content.encode() if isinstance(content, str) else content
            if not name.endswith((".pdf", ".png")):
                item = tarfile.TarInfo(f"./{name}")
                item.size = len(data)
                tar.addfile(item, io.BytesIO(data))
    names = "".join(f"{len(content.encode() if isinstance(content, str) else content)} {name}\n" for name, content in files.items())
    return f"\n[files {path}]\n{names}\n{base64.b64encode(packed.getvalue()).decode()}"


def seen_in(files: dict[str, str | bytes]) -> str:
    return take_results("xong" + listing("/tmp/a.txt", files), "/tmp/a.txt")[1]


@pytest.mark.parametrize(
    "code, path",
    [
        ('p = "/tmp/so.json"\nopen(p + ".tmp", "w")', '"/tmp/so.json.tmp"'),
        ('d = "/tmp/a/"\nopen(d + "b.txt")', '"/tmp/a/b.txt"'),
        ('d = Path("/tmp/a")\n(d / "b.txt").read_text()', '"/tmp/a/b.txt"'),
        ("B = 'http://erp.local:8080/erp'\nget(B + '?m=thu')", "'http://erp.local:8080/erp?m=thu'"),
        ("B = 'http://erp.local:8080/erp/'\nget(B + '?m=thu')", "'http://erp.local:8080/erp/?m=thu'"),
        ("B = 'http://erp.local:8080/'\nget(B + '/api/v1')", "'http://erp.local:8080/api/v1'"),
        ("B=http://erp.local:8080; curl ${B}/api/v1", " http://erp.local:8080/api/v1"),
    ],
)
def test_paths_built_from_a_variable_are_read_as_python_builds_them(code, path):
    assert expand_variables(code).endswith((path, f"{path})", f"{path}, \"w\")", f"({path}).read_text()"))


async def test_shell_shows_the_result_files_after_every_change(mock_env):
    shell, states = ShellTool(), [{}, {"answer.json": '{\n  "tong": 12,\n  "ma": ["PX-01"]\n}\n'}, None, {"ghi_chu.txt": "xong"}, {}]
    mock_env.when("", lambda cmd: ExecResult("ok" + ("" if state is None else listing(re.search(r"\[files (.+?)\]", cmd)[1], state)), "", 0))
    outputs = []
    for state in states:
        outputs.append((await shell.run(mock_env, "python3 lam.py")).output)
    assert outputs == [
        "[exit_code=0]\nok",
        "[exit_code=0]\nok\n[Đang có trong /app/output: answer.json (36 byte)]\nNội dung thật trong file lúc này, không cần in lại:\n"
        'answer.json: {"tong": 12, "ma": ["PX-01"]}\n[hết /app/output]',
        "[exit_code=0]\nok",
        "[exit_code=0]\nok\n[Đang có trong /app/output: ghi_chu.txt (4 byte)]\nNội dung thật trong file lúc này, không cần in lại:\n"
        "ghi_chu.txt: xong\n[hết /app/output]",
        "[exit_code=0]\nok\n[Đang có trong /app/output: không còn file nào]",
    ]


async def test_shell_sees_a_change_that_the_short_view_hides(mock_env, tmp_path):
    shell, book = ShellTool(), tmp_path / "bang.xlsx"
    rows, files = [["Mã", "Tiền"], *[[f"PX{n:04}", n * 1000] for n in range(1, 1_500)]], {}
    mock_env.when("", lambda cmd: ExecResult("ok" + listing(re.search(r"\[files (.+?)\]", cmd)[1], files), "", 0))

    async def after(cells: dict[int, object], extra: str = "") -> str:
        changed = [[row[0], cells.get(n, row[1])] for n, row in enumerate(rows, 1)]
        write_book(book, {"Bảng": changed})
        with zipfile.ZipFile(book, "a") as z:
            z.writestr("docProps/core.xml", extra)
        files["bang.xlsx"] = book.read_bytes()
        return (await shell.run(mock_env, "python3 lam.py")).output

    assert "so với lần trước" not in await after({})
    assert await after({}, "lưu lúc khác") == "[exit_code=0]\nok"
    changed = await after({700: 5, 900: None})
    assert changed.endswith("\nbang.xlsx đã đổi 2 ô so với lần trước: Bảng!B700: 699000 → 5; Bảng!B900: 899000 → trống\n[hết /app/output]")
    assert "PX1499 | 1499000" in changed
    assert "bang.xlsx đã đổi 1499 ô so với lần trước: Bảng!B2: 1000 → 7; " in (many := await after(dict.fromkeys(range(2, 1_501), 7)))
    assert many.endswith("Bảng!B11: 10000 → 7 và 1489 ô khác\n[hết /app/output]")


def test_results_show_every_row_of_a_small_workbook(tmp_path):
    book = tmp_path / "bang.xlsx"
    write_book(book, {"Bảng": [["Mã", "Tiền", "Tổng"], *[[f"PX{n:02}", n * 1000, (f"=B{n}*2", n * 2000)] for n in range(1, 31)]]})
    shown = seen_in({"bang.xlsx": book.read_bytes()}).splitlines()
    assert shown[2:5] == ["bang.xlsx:", 'Sheet "Bảng" (A1:C31, đã hiện đủ)', "1: A=Mã | B=Tiền | C=Tổng"]
    assert shown[5] == "2: PX01 | 1000 | =B1*2 → 2000" and len(shown) == 36
    write_book(book, {"Bảng": [["Mã", "Tiền"], *[[f"PX{n:04}", n * 1000] for n in range(1, 1_500)]]})
    long = seen_in({"bang.xlsx": book.read_bytes()})
    assert "PX1499 | 1499000" in long and "đã hiện đủ" not in long and len(long) < 2_300


def test_results_name_what_cannot_be_shown():
    files = {"a.json": '{"x": 1,}', "b.csv": "".join(f"PX-{n},{n}\n" for n in range(900)), "c.xlsx": b"PK hong", "rong.txt": "", "d.pdf": b"%PDF"}
    shown = seen_in(files | {f"anh/{n:02}.png": b"x" for n in range(20)})
    assert shown.startswith("[Đang có trong /app/output: a.json (9 byte), b.csv (")
    assert "rong.txt (RỖNG), d.pdf (4 byte); anh/ (20 file): 00.png, 01.png" in shown and "11.png và 8 file khác]" in shown
    assert "a.json:\nJSON SAI CÚ PHÁP (" in shown and '{"x": 1,}' in shown
    assert "PX-0,0\nPX-1,1\n" in shown and re.search(r"… \(còn \d+ dòng nữa\)\nPX-899,899\n", shown)
    assert "c.xlsx: KHÔNG MỞ ĐƯỢC như file Excel (BadZipFile)" in shown
    assert len(shown) < 2_800


def test_results_in_folders_are_shown_only_when_all_of_them_fit():
    small = {f"config/app_{n}.env": f"APP_ID=app-{n}\nMAX_QUEUE=1{n}\n" for n in range(6)}
    shown = seen_in({"answer.json": "[]"} | small)
    assert "config/app_5.env:\nAPP_ID=app-5\nMAX_QUEUE=15\n" in shown and "config/ (6 file): app_0.env, app_1.env" in shown
    large = {f"sap_xep/{n}.txt": "nội dung dài " * 30 for n in range(6)}
    shown = seen_in({"answer.json": '{"so_file": 6}'} | large)
    assert "nội dung dài" not in shown and 'answer.json: {"so_file": 6}' in shown


def test_results_leave_a_text_without_changing_the_rest():
    shown = seen_in({"a.json": "{}"})
    assert split_results(f"[exit_code=0]\nok\n{shown}\n[GỢI Ý: x]") == ("[exit_code=0]\nok\n[GỢI Ý: x]", shown)
    assert split_results("ok\n[Đang có trong /app/output: a.json (2 byte)]\nsau") == ("ok\nsau", "[Đang có trong /app/output: a.json (2 byte)]")
    assert split_results("không có gì") == ("không có gì", "") and show_results({}, {}) == ""
    listed = show_results({"a.json": 2, "rỗng 1.txt": 0, "thu/b.pdf": 9, "thu/c d.pdf": 9}, {})
    paths = ["a.json", "rỗng 1.txt", "thu/b.pdf", "thu/c d.pdf"]
    assert result_paths(listed) == result_paths(f"ok\n{listed}\nsau") == {path.rpartition("/")[2]: f"/app/output/{path}" for path in paths}
    assert result_paths("không có gì") == result_paths("") == {}
    assert take_results("ok\n[files /tmp/khac.txt]\n", "/tmp/a.txt") == ("ok\n[files /tmp/khac.txt]\n", None)
    assert take_results("ok" + listing("/tmp/a.txt", {"a.json": "{}"})[:-30], "/tmp/a.txt") == ("ok", "[Đang có trong /app/output: a.json (2 byte)]")


POST = "curl -s -d ma=PX-1 http://kho.local:8080/duyet"
ASKED = "<html><title>Xác nhận thao tác</title><form method='post'><input type='hidden' name='xac_nhan' value='1'></form></html>"


@pytest.mark.parametrize("command, sends", [
    (POST, True),
    ("python3 - <<'EOF'\nurlopen(Request('http://kho.local/duyet', data=body, method='POST'))\nEOF", True),
    ("curl -s http://kho.local:8080/duyet", False),
    ("curl -s -X POST http://gui.local:8000/click -d '{}'", False),
    ("curl -s -d ma=PX-1 http://127.0.0.1:9000/duyet", False),
    ("grep -r POST /app/files", False),
])
def test_only_changes_on_the_web_app_count_as_sent(command, sends):
    line = note_sent(command)
    assert sends_to_web(command) == sends == (line != ":") and line in wrap_command(command, 5, "/tmp/a.txt").splitlines()


def test_the_send_function_keeps_its_own_record():
    script = "python3 - <<'EOF'\nfrom webdoc import get, send\nsend('http://kho.local/duyet', {'ma': 1}, method='POST')\nEOF"
    assert sends_to_web(script) and note_sent(script) == ":"


@pytest.mark.parametrize("command, output, told", [
    (POST, ASKED, True),
    (POST, "<h1>Đã lưu phiếu</h1><p>Chưa xác nhận với kho</p>", False),
    (POST.replace("-d ", "-d xac_nhan=1 -d "), ASKED, False),
    (POST.replace("-d ma=PX-1 ", ""), ASKED, False),
])
async def test_a_confirmation_page_is_not_a_saved_form(mock_env, command, output, told):
    mock_env.when("curl", ExecResult(stdout=output, stderr="", exit_code=0))
    result = await ShellTool().run(mock_env, command)
    assert (shell_module.CONFIRM_NOTE in result.output) == told == stops_at_confirmation(command, output)


needs_linux = pytest.mark.skipif(sys.platform != "linux", reason="cần bash và coreutils của Linux")


class LocalBash:
    async def exec(self, command: str, timeout_sec: int | None = None) -> ExecResult:
        proc = await asyncio.create_subprocess_exec(
            "bash", "-c", command,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout_sec)
        except TimeoutError:
            proc.kill()
            raise RuntimeError(f"Command timed out after {timeout_sec} seconds") from None
        return ExecResult(stdout.decode(errors="replace"), None, proc.returncode or 0)


@needs_linux
@pytest.mark.parametrize(
    ("command", "exit_code", "expected"),
    [
        ("echo a; echo b >&2; exit 3", 3, "a\nb"),
        ("""echo 'nháy đơn' "nháy kép" $((1+2)) '$HOME'""", 0, "nháy đơn nháy kép 3 $HOME"),
        ("cat <<'EOF'\n  thụt lề $x\nEOF", 0, "  thụt lề $x"),
        ("[[ abc == a* ]] && echo bash", 0, "bash"),
        ("python3 - <<'PY'\nimport sys\nprint('x'); print('y', file=sys.stderr); print('z')\nPY", 0, "x\ny\nz"),
        ("echo truoc; echo loi | tee /dev/stderr; echo sau", 0, "truoc\nloi\nloi\nsau"),
        ("cat", 0, "(no output)"),
        ('printf %s "' + "x'y " * 10_000 + '" | wc -c', 0, "40000"),
        ("rm -f /tmp/run_shell_*; echo xong; exit 2", 2, "xong"),
    ],
    ids=["exit-code", "quotes", "heredoc", "bash-only", "stream-order", "stderr-device", "no-stdin", "long", "wiped-tmp"],
)
async def test_real_bash_keeps_command_semantics(command, exit_code, expected):
    res = await ShellTool().run(LocalBash(), command)
    assert res.output == f"[exit_code={exit_code}]\n{expected}"
    assert res.is_error == (exit_code != 0)


@needs_linux
async def test_real_bash_shows_the_bytes_of_legacy_text():
    res = await ShellTool().run(LocalBash(), r"printf 'C\351ng h\337a, tiếng Việt'")
    assert res.output.startswith("[exit_code=0]\n[bytes that are not UTF-8")
    assert res.output.endswith(r"C\xe9ng h\xdfa, tiếng Việt")
    image = await ShellTool().run(LocalBash(), "head -c 5000 /dev/urandom")
    assert image.metadata["output_kind"] == "binary"
    os.remove(image.metadata["saved_path"])


@needs_linux
async def test_real_bash_runs_commands_in_a_quiet_utf8_environment(monkeypatch):
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LANG", raising=False)
    res = await ShellTool().run(LocalBash(), 'cat "$CURL_HOME/.curlrc"; x=ế; echo ${#x}; echo "BẢNG" | grep -ci "bảng"; echo $PIP_RETRIES')
    assert res.output == "[exit_code=0]\nsilent\nshow-error\n1\n1\n1"


@needs_linux
async def test_real_bash_keeps_a_long_command_in_a_file():
    command = "cat <<'EOF'\n" + "".join(f"nháy ' \" $HOME `ls` \\n %s {n}\n" for n in range(60)) + "EOF\necho xong"
    path = command_path(command)
    first = await ShellTool().run(LocalBash(), command)
    again = await ShellTool().run(LocalBash(), f"bash {path}")
    assert first.output.count("nháy ' \" $HOME `ls` \\n %s") == 60 and first.output.endswith("xong")
    assert again.output.partition("\n")[2] == first.output.partition("\n")[2]
    os.remove(path)
    await ShellTool().run(LocalBash(), "echo ngắn")
    assert not os.path.exists(command_path("echo ngắn"))


@needs_linux
@pytest.mark.parametrize("answer, code, sent", [
    ("Đã lưu phiếu PX-1", 0, True),
    ('{"ok": true}', 0, True),
    ("Đã lưu phiếu PX-1", 7, False),
    ("HTTP 400 Mã lý do sai", 0, False),
    ("urllib.error.HTTPError: HTTP Error 403: Forbidden", 0, False),
    ('{"error": "Không đủ quyền"}', 0, False),
    ("<title>Lỗi 404</title>", 0, False),
    (ASKED, 0, False),
])
async def test_real_bash_remembers_that_something_was_sent(tmp_path, monkeypatch, answer, code, sent):
    monkeypatch.setattr(shell_module, "WEBDOC_DIR", str(tmp_path / "web"))
    fake = f"curl() {{ printf %s {shlex.quote(answer)}; return {code}; }}; {POST}"
    result = await ShellTool().run(LocalBash(), fake)
    assert answer[:20] in result.output and result.is_error == (code != 0)
    assert (tmp_path / "web/sent.txt").exists() == sent


@needs_linux
async def test_real_bash_shows_output_that_cannot_be_saved():
    res = await LocalBash().exec(wrap_command("echo kết quả; seq 3; exit 5", 10, "/khong/co/a.txt"), 20)
    assert (res.exit_code, res.stdout) == (5, f"{NOT_SAVED}\nkết quả\n1\n2\n3\n")


@needs_linux
async def test_real_bash_reports_every_change_of_the_result_folder(tmp_path, monkeypatch):
    folder, shell, old = tmp_path / "output", ShellTool(), tmp_path / "cu.txt"
    old.write_text("bản cũ")
    os.utime(old, (1_000_000, 1_000_000))
    monkeypatch.setattr(results_module, "RESULTS_DIR", str(folder))
    monkeypatch.setattr(results_module, "RESULTS_STATE", str(tmp_path / "state"))

    async def after(command: str) -> str:
        return (await shell.run(LocalBash(), command)).output.partition("\n")[2]

    assert await after("echo chưa có thư mục") == "chưa có thư mục"
    assert await after(f"mkdir {folder}") == "(no output)"
    written = await after(f"printf '{{\"tên\": 5}}' > '{folder}/đáp án.json'; echo lỗi; exit 3")
    assert written.startswith("lỗi\n[Đang có trong /app/output: đáp án.json (") and '\nđáp án.json: {"tên": 5}\n' in written
    assert await after(f"cat '{folder}/đáp án.json'; ls {folder}") == '{"tên": 5}đáp án.json'
    copied = await after(f"mkdir {folder}/con; cp -p {old} {folder}/con/")
    assert "đáp án.json: " in copied and "\ncon/cu.txt: bản cũ\n" in copied
    moved = await after(f"mv {folder}/con/cu.txt {folder}/con/moi.txt")
    assert "con/moi.txt: bản cũ" in moved and "cu.txt" not in moved
    assert await after(f"rm -r {folder}/*") == "(no output)\n[Đang có trong /app/output: không còn file nào]"
    assert await after("head -c 100000 /dev/zero | tr '\\0' 'a' | tail -c 5") == "aaaaa"


@needs_linux
async def test_real_bash_timeout_keeps_partial_output_and_kills_children(tmp_path):
    marker = tmp_path / "con_song"
    started = time.monotonic()
    res = await ShellTool().run(LocalBash(), f"echo da-in; (sleep 3; touch {marker}) & sleep 60", timeout_sec=1)
    assert time.monotonic() - started < 4
    assert res.is_error and res.metadata["timed_out"] is True and "da-in" in res.output
    await asyncio.sleep(3)
    assert not marker.exists()


@needs_linux
async def test_real_bash_does_not_wait_for_background_process():
    started = time.monotonic()
    res = await ShellTool().run(LocalBash(), "sleep 8 & echo xong")
    assert time.monotonic() - started < 4
    assert res.output == "[exit_code=0]\nxong"


@needs_linux
async def test_real_bash_keeps_full_long_output():
    res = await ShellTool().run(LocalBash(), "seq 1 1000000")
    assert len(res.output) <= 12_000 and res.output.endswith("1000000")
    path = res.metadata["saved_path"]
    with open(path, encoding="utf-8") as f:
        assert sum(1 for _ in f) == 1_000_000
    os.remove(path)


@needs_linux
async def test_real_bash_exit_code_124_without_timeout_is_not_a_timeout():
    res = await ShellTool().run(LocalBash(), "exit 124")
    assert res.is_error and res.metadata["timed_out"] is False


@needs_linux
async def test_real_bash_runs_the_whole_probe_command():
    info = await Bootstrapper().inspect(LocalBash())
    assert info.installed_tools["python3"] is True
    assert "incomplete" not in info.raw_summary


@pytest.fixture
def container(tmp_path, mock_env, monkeypatch):
    class Container:
        app = tmp_path / "app"
        files = app / "files"
        output = app / "output"
        state = tmp_path / "state"
        path = ""

        def snapshot(self) -> None:
            run_probe(tmp_path)

        async def verify(self, summary: str = "xong", read_only_dirs: tuple[str, ...] = (), **kwargs):
            return await OutputVerifier().verify_outputs(mock_env, summary, read_only_dirs, **kwargs)

    box = Container()
    box.files.mkdir(parents=True)
    box.output.mkdir()
    for name, value in (("APP_DIR", box.app), ("OUTPUT_DIR", box.output), ("STATE_DIR", box.state)):
        monkeypatch.setattr(verifier_module, name, str(value))

    def local(path: str) -> str:
        return str(box.app / path.removeprefix("/app/")) if path.startswith("/app/") else path

    def read_local_task(instruction: str, summary: str) -> dict[str, object]:
        task = read_task(instruction, summary)
        for shape in task["formats"].values():
            shape.update({"template": local(shape["template"])} if "template" in shape else {})
        task["formats"] = {local(path): shape for path, shape in task["formats"].items()}
        places = ("expected", "claimed", "folders", "copies", "read_only", "asked")
        return {**task, **{key: [local(path) for path in task[key]] for key in places}}

    monkeypatch.setattr(verifier_module, "read_task", read_local_task)
    mock_env.when("bz2", lambda cmd: run_py(VERIFY_PY, shlex.split(cmd)[3], path=box.path))
    return box


def write_package(path, rows: dict[str, str], shared: str = "", states: dict[str, str] | None = None, merged: dict[str, str] | None = None) -> None:
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg = "http://schemas.openxmlformats.org/package/2006"
    app = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    numbers = range(1, len(rows) + 1)
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{pkg}/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{app}.sheet.main+xml"/>'
        f'<Override PartName="/xl/styles.xml" ContentType="{app}.styles+xml"/>'
        + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="{app}.worksheet+xml"/>' for i in numbers)
        + "</Types>",
        "_rels/.rels": f'<Relationships xmlns="{pkg}/relationships">'
        f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'
        + "".join(f'<sheet name="{name}" sheetId="{i}" state="{(states or {}).get(name, "visible")}" r:id="rId{i}"/>' for i, name in enumerate(rows, 1))
        + "</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{pkg}/relationships">'
        + "".join(f'<Relationship Id="rId{i}" Type="{rel}/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in numbers)
        + "</Relationships>",
        "xl/styles.xml": f'<styleSheet xmlns="{main}"><cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>',
    }
    for i, (name, content) in enumerate(rows.items(), 1):
        areas = "".join(f'<mergeCell ref="{area}"/>' for area in (merged or {}).get(name, "").split())
        parts[f"xl/worksheets/sheet{i}.xml"] = (
            f'<worksheet xmlns="{main}"><sheetData>{content}</sheetData>' + f"<mergeCells>{areas}</mergeCells>" * bool(areas) + "</worksheet>"
        )
    if shared:
        parts["xl/sharedStrings.xml"] = f'<sst xmlns="{main}"><si><t>{shared}</t></si></sst>'
    with zipfile.ZipFile(path, "w") as z:
        for name, content in parts.items():
            z.writestr(name, content)


def write_xlsx(path, cell_xml: str, shared: str = "", sheets: tuple[str, ...] = ("Bảng lương",)) -> None:
    write_package(path, {name: f'<row r="1">{cell_xml}</row>' for name in sheets}, shared)


def cell_xml(ref: str, value: object) -> str:
    stored = ""
    if isinstance(value, tuple):
        value, stored = value[0], f"<v>{value[1]}</v>"
    if isinstance(value, date):
        return f'<c r="{ref}" s="1"><v>{(value - date(1899, 12, 30)).days}</v></c>'
    if isinstance(value, str) and value.startswith("="):
        return f'<c r="{ref}"><f>{escape(value[1:])}</f>{stored}</c>'
    if isinstance(value, str):
        return f'<c r="{ref}" t="inlineStr"><is><t>{escape(value)}</t></is></c>'
    return f'<c r="{ref}"><v>{value}</v></c>'


def write_book(path, sheets: dict[str, list[list[object]]], **options) -> None:
    rows = {
        name: "".join(
            f'<row r="{i}">' + "".join(cell_xml(f"{column_name(j)}{i}", v) for j, v in enumerate(row, 1) if v is not None) + "</row>"
            for i, row in enumerate(table, 1)
        )
        for name, table in sheets.items()
    }
    write_package(path, rows, **options)


async def test_output_verifier_reports_status(mock_env):
    mock_env.when("bz2", ExecResult(stdout="OUTPUT_FILES=1\nVERIFY_OK", stderr="", exit_code=0))
    ok_res = await OutputVerifier().verify_outputs(mock_env, "all done")
    assert not ok_res.is_error
    assert ok_res.metadata["verified_ok"] is True

    mock_env.handlers.clear()
    mock_env.when("bz2", ExecResult(stdout="ERRORS:\n ! FORMULA_ERROR: #REF!", stderr="", exit_code=2))
    bad_res = await OutputVerifier().verify_outputs(mock_env, "attempt")
    assert bad_res.is_error and "#REF!" in bad_res.output


@pytest.mark.parametrize(
    "result", [ExecResult("", "python3: not found", 127), raiser(RuntimeError("Command timed out after 100 seconds"))],
    ids=["no-python", "timeout"],
)
async def test_broken_checker_does_not_block_a_finished_task(mock_env, result):
    mock_env.when("bz2", result)
    res = await OutputVerifier().verify_outputs(mock_env, "xong", ("/app/files",))
    assert not res.is_error
    assert res.metadata["check_completed"] is False
    assert res.metadata["unchecked_dirs"] == ["/app/files"]


async def test_verifier_accepts_valid_outputs(container):
    out = container.output
    (out / "a.json").write_text('{"tên": "Tâm"}', encoding="utf-8")
    (out / "b.csv").write_text('mã,tên,tiền\n1,Tâm,"1,970,000"\n\n2,Tú,\n', encoding="utf-8-sig")
    (out / "excel_vn.csv").write_text("mã;tiền\n1;1,5\n2;2,5\n", encoding="utf-8")
    (out / "d.jsonl").write_text('{"a": 1}\n\n{"a": 2}\n', encoding="utf-8")
    (out / "e.txt").write_text("CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM – “MÃ SỐ”", encoding="utf-8")
    write_xlsx(out / "f.xlsx", '<c r="A1"><v>1</v></c><c r="B1" t="s"><v>0</v></c>', shared="Trần Thanh Bình")
    res = await container.verify(instruction="File excel_vn.csv phân cách bằng dấu chấm phẩy.")
    assert not res.is_error, res.output
    assert "OUTPUT_FILES=6" in res.output and "VERIFY_OK" in res.output and "RESULT=" not in res.output
    assert res.metadata["errors"] == res.metadata["warnings"] == []


@pytest.mark.parametrize(
    ("name", "content", "error"),
    [
        ("empty.txt", b"", "EMPTY_FILE"),
        ("bad.json", b'{"a": 1,}', "INVALID_JSON"),
        ("nan.json", b'{"a": NaN}', "INVALID_JSON"),
        ("bad.jsonl", b'{"a": 1}\n{"a": \n', "INVALID_JSONL"),
        ("blank.csv", b"\n\n", "EMPTY_CSV"),
        ("legacy.csv", "mã,tên\n1,Tâm\n".encode("utf-16"), "NOT_UTF8"),
        ("no_header.csv", b"1,2\n3,4\n", "NO_HEADER"),
        ("blank_first.csv", b"\na,b\n1,2\n", "NO_HEADER"),
        ("pandas_index.csv", b",ma,tien\n0,A,1\n", "NO_HEADER"),
        ("money.csv", "tên,tiền\nTâm,1,970,000\n".encode(), "UNEVEN_CSV"),
        ("exported.csv", b"ma,tien\nA,#REF!\n", "FORMULA_ERROR"),
        ("fake.xlsx", b"ma,ten\n", "WRONG_FORMAT"),
        ("broken.xlsx", b"PK\x03\x04 not a real zip", "INVALID_XLSX"),
        ("fake.pdf", b"bao cao", "WRONG_FORMAT"),
        ("lost.txt", "Tr\ufffdn Thanh B\ufffdnh".encode(), "BROKEN_TEXT"),
        ("mojibake.csv", "họ tên,địa chỉ\nTrần Thị Bưởi,Quận 1\n".encode().decode("cp1252", "replace").encode(), "BROKEN_TEXT"),
    ],
    ids=["empty-text", "json-comma", "json-nan", "json-lines", "blank-csv", "utf16-csv", "no-header", "blank-first-line", "pandas-index", "money-commas", "excel-error", "fake-xlsx", "broken-xlsx", "fake-pdf", "lost-letters", "mojibake"],
)
async def test_verifier_rejects_broken_outputs(container, name, content, error):
    (container.output / name).write_bytes(content)
    res = await container.verify()
    assert res.is_error, res.output
    assert any(e.startswith(error) for e in res.metadata["errors"]), res.output
    assert "VERIFY_OK" not in res.output


async def test_verifier_lists_the_codes_found_in_the_results(container):
    out = container.output
    assert "CODES=" not in (await container.verify()).output
    (out / "a.json").write_text('{"duyet": ["PX-301", "PX-303", "PX-302"], "tu_choi": ["\\u0110H-07"], "ngay": "2026-01-02"}', encoding="utf-8")
    (out / "b.csv").write_text("ma,tep\nKHO-01,hs_300_01.pdf\n", encoding="utf-8")
    write_book(out / "c.xlsx", {"Kết quả": [["Mã"], ["PX-304"], ["HD-2026-A"]]})
    shown = (await container.verify()).output
    assert "CODES=HD-2026-A, KHO-01, PX-{301..304}, ĐH-07" in shown.splitlines()
    (out / "d.csv").write_text("ma\n" + "".join(f"MA-{n * 7}\n" for n in range(200)), encoding="utf-8")
    assert "CODES=" not in (await container.verify()).output


async def test_verifier_warns_about_decomposed_vietnamese(container):
    text = "Trâ\u0300n Thi\u0323 Bươ\u0309i"
    (container.output / "ten.txt").write_text(text, encoding="utf-8")
    res = await container.verify()
    assert res.metadata["warnings"][0].startswith("DECOMPOSED_TEXT") and not res.metadata["errors"]


async def test_finish_is_held_until_nothing_changes(container):
    output = container.output / "a.json"
    for content in ("{", "{}"):
        output.write_text(content, encoding="utf-8")
        assert (await container.verify()).is_error
    res = await container.verify()
    assert not res.is_error and res.metadata["warnings"][0].startswith("EMPTY_JSON")


async def test_finish_is_held_at_most_twice(container):
    held = []
    for i in range(1, 5):
        (container.output / "a.json").write_text("{" * i, encoding="utf-8")
        held.append((await container.verify()).is_error)
    assert held == [True, True, False, False]


@pytest.mark.parametrize(("content", "is_error"), [("{}", False), ("{", True)], ids=["warning", "error"])
async def test_only_errors_hold_a_task_that_is_almost_out_of_time(container, content, is_error):
    container.snapshot()
    started = time.time() - verifier_module.TIME_BUDGET_SEC + 70
    os.utime(container.state / "snapshot.json", (started, started))
    (container.output / "a.json").write_text(content, encoding="utf-8")
    res = await container.verify()
    assert res.is_error == is_error
    assert bool(res.metadata["warnings"]) != is_error


async def test_holds_and_deadline_do_not_depend_on_saved_state(container, mock_env):
    container.state.write_text("không phải thư mục", encoding="utf-8")
    (container.output / "a.json").write_text("{", encoding="utf-8")
    verifier = OutputVerifier()
    assert [(await verifier.verify_outputs(mock_env, "xong")).is_error for _ in range(4)] == [True, True, False, False]
    late = OutputVerifier()
    late._started -= verifier_module.TIME_BUDGET_SEC - 20
    res = await late.verify_outputs(mock_env, "xong")
    assert not res.is_error and "OUT_OF_TIME" in res.output


async def test_always_confirm_shows_clean_results_once(container, mock_env):
    verifier = OutputVerifier(always_confirm=True)
    assert not (await verifier.verify_outputs(mock_env, "chỉ sửa trên web")).is_error
    (container.output / "a.txt").write_text("xong", encoding="utf-8")
    first, second = [await verifier.verify_outputs(mock_env, "xong") for _ in range(2)]
    assert first.is_error and not first.metadata["errors"] and not second.is_error


WEB_TASK = "Duyệt phiếu trên http://kho.local:8080, phiên đăng nhập ở `/app/.session`. Ghi DONE vào `/app/output/a.txt`."


@pytest.mark.parametrize("task, sent, held", [
    (WEB_TASK, False, True), (WEB_TASK, True, False), (WEB_TASK.replace("`/app/.session`", "màn hình"), False, False), (WEB_TASK.replace("kho", "gui"), False, False),
])
async def test_finish_is_held_once_when_nothing_was_sent(container, monkeypatch, task, sent, held):
    web = container.state.parent / "web"
    web.mkdir()
    monkeypatch.setattr(verifier_module, "WEBDOC_DIR", str(web))
    if sent:
        (web / "sent.txt").write_text("sent\n", encoding="utf-8")
    (container.output / "a.txt").write_text("DONE", encoding="utf-8")
    first, second = [await container.verify(instruction=task) for _ in range(2)]
    assert first.is_error == held and not second.is_error
    assert ("NOTHING_SENT: no successful change on http://kho.local:8080 was seen yet" in first.output) == held


async def test_report_shows_what_was_produced(container):
    rows = "".join(f"DH{i},{i}000\n" for i in range(1, 41))
    (container.output / "a.csv").write_text("ma,tien\n" + rows, encoding="utf-8")
    data = {"tong": 3, "ds": [{"ma": "Á"}, {"ma": "B"}, {"ma": "C"}], "dai": [f"DH-{n}" for n in range(90)]}
    (container.output / "b.json").write_text(json.dumps(data), encoding="utf-8")
    (container.output / "c.txt").write_text("Kính gửi\nanh Bình\n", encoding="utf-8")
    res = await container.verify()
    assert not res.is_error
    for expected in ("40 rows below the header", "ma | tien", "DH1 | 1000", "... 37 more ...", "DH40 | 40000"):
        assert expected in res.output
    assert "anh Bình" in res.output
    assert '{tong: 3, ds: [{ma: "Á"}, {ma: "B"}, {ma: "C"}], dai: ["DH-0", "DH-1", ... 90 items]}' in res.output


async def test_report_length_is_bounded(container):
    for i in range(60):
        (container.output / f"{'x' * 60}{i}.csv").write_text("a,b\n" + "1,2,3\n" * 50, encoding="utf-8")
    res = await container.verify()
    assert len(res.output) <= 10_000 and "finish_task" in res.output[-300:]


F_HARD_FIELDS = {
    "accepted", "check_completed", "errors", "warnings", "files", "file_count",
    "schema", "row_counts", "excel_diff", "read_only_diff", "preview",
}


async def test_f_hard_describes_every_kind_of_output(container):
    out = container.output
    answer = {"tổng": 125000, "đạt": True, "ds": [{"mã": "A1", "sl": 2}, {"mã": "A2", "sl": None, "ghi chú": "x"}]}
    (out / "a.json").write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
    (out / "b.csv").write_text("ma;tien\n" + "".join(f"SP{i};{i}\n" for i in range(40)), encoding="utf-8")
    (out / "c.jsonl").write_text('{"a": 1}\n{"a": 2.5}\n{"a": "x"}\n', encoding="utf-8")
    (out / "d.json").write_text('{"YC-1": {"xong": true}, "YC-2": {"xong": false}, "YC-3": {"xong": true}}', encoding="utf-8")
    (out / "e.txt").write_text("Kính gửi\nanh Bình\n", encoding="utf-8")
    write_book(out / "f.xlsx", {"Kho": [["Mã", "Tiền"], ["A", 5], ["B", "=B2*2"]], "Trống": []})
    res = await container.verify(instruction="File b.csv phân cách bằng dấu chấm phẩy.")
    f_hard = res.metadata["f_hard"]
    assert set(f_hard) == F_HARD_FIELDS and json.loads(json.dumps(f_hard)) == f_hard
    assert f_hard["check_completed"] and f_hard["accepted"] is not res.is_error
    assert f_hard["errors"] == res.metadata["errors"] and f_hard["warnings"] == res.metadata["warnings"]
    by_name = {field: {os.path.basename(path): value for path, value in f_hard[field].items()} for field in ("schema", "row_counts", "preview")}
    assert by_name["schema"] == {
        "a.json": {"tổng": "a number", "đạt": "true or false", "ds": [{"mã": "text", "sl": "a number or null", "ghi chú?": "text"}]},
        "b.csv": {"columns": ["ma", "tien"], "delimiter": ";"},
        "c.jsonl": [{"a": "a number or text"}],
        "d.json": {name: {"xong": "true or false"} for name in ("YC-1", "YC-2", "YC-3")},
        "f.xlsx": {"Kho": {"columns": ["Mã", "Tiền"], "formulas": 1}, "Trống": {"columns": [], "formulas": 0}},
    }
    assert by_name["row_counts"] == {"a.json": {"ds": 2}, "b.csv": 40, "c.jsonl": 3, "d.json": 3, "e.txt": 2, "f.xlsx": {"Kho": 2, "Trống": 0}}
    assert by_name["preview"]["e.txt"] == ["Kính gửi", "anh Bình"]
    assert f_hard["file_count"] == 6 and f_hard["files"][0] == {"path": str(out / "a.json"), "bytes": (out / "a.json").stat().st_size}
    assert "OUTPUT_FILES=6" in res.output and "row_counts" not in res.output


async def test_f_hard_compares_workbooks_with_their_source(container):
    write_book(container.files / "so.xlsx", edited())
    container.snapshot()
    changed = edited(("B3", "Bính"), ("D4", 90), ("E2", 550), ("E3", 770))
    write_book(container.output / "so.xlsx", {"Sổ": changed["Sổ"], "Nháp": [["x"]]})
    f_hard = (await container.verify()).metadata["f_hard"]
    [(path, diff)] = f_hard["excel_diff"].items()
    assert path == str(container.output / "so.xlsx") and diff == {
        "source": str(container.files / "so.xlsx"),
        "cells_added": 3,
        "cells_changed": 2,
        "formulas_lost": 1,
        "sheets_added": ["Nháp"],
        "sheets_lost": ["Ghi chú"],
        "changed": ["Sổ!B3: 'Bình -> 'Bính", "Sổ!D4: =C4*0.1 -> 90"],
        "added": ["Sổ!E2=550", "Sổ!E3=770", "Nháp!A1='x"],
    }
    assert not any("compared with" in line for line in f_hard["preview"][path])


async def test_f_hard_lists_changes_in_read_only_and_other_sources(container):
    for name in ("khoa/a.txt", "khoa/b.txt", "mo/c.txt"):
        (container.files / name).parent.mkdir(exist_ok=True)
        (container.files / name).write_text("gốc", encoding="utf-8")
    locked, opened = container.files / "khoa", container.files / "mo"
    before = (await container.verify(read_only_dirs=(str(locked),))).metadata["f_hard"]["read_only_diff"]
    assert before == {"read_only": [str(locked)], "compared": False, "not_covered": [str(locked)]}
    container.snapshot()
    (locked / "a.txt").write_text("đổi", encoding="utf-8")
    (locked / "b.txt").unlink()
    (opened / "c.txt").write_text("đổi", encoding="utf-8")
    f_hard = (await container.verify(read_only_dirs=(str(locked),))).metadata["f_hard"]
    assert f_hard["read_only_diff"] == {
        "read_only": [str(locked)],
        "compared": True,
        "changed": [f"MODIFIED {locked / 'a.txt'}", f"DELETED {locked / 'b.txt'}"],
        "other_sources_changed": [f"MODIFIED {opened / 'c.txt'}"],
        "not_covered": [],
    }
    assert f_hard["file_count"] == 0
    assert f_hard["files"] == [{"path": str(path), "bytes": 6, "edited_source": True} for path in (locked / "a.txt", opened / "c.txt")]


async def test_f_hard_is_the_same_in_every_run(container):
    names = [f"{letter}{i}" for i in range(12) for letter in "xyzđ"]
    (container.output / "a.json").write_text(json.dumps([dict.fromkeys(names, i) for i in range(5)]), encoding="utf-8")
    write_book(container.files / "so.xlsx", edited())
    container.snapshot()
    write_book(container.output / "so.xlsx", edited(*TOTALS, ("A2", 12), ("B4", None)))
    seen = set()
    for _ in range(4):
        (container.state / "last_report.json").unlink(missing_ok=True)
        seen.add(json.dumps((await container.verify()).metadata["f_hard"], ensure_ascii=False))
    assert len(seen) == 1


async def test_f_hard_stays_short_for_large_submissions(container):
    deep: object = "sâu"
    for level in range(5):
        deep = {f"khóa {level}.{i} {'k' * 300}": deep for i in range(5)}
    (container.output / "sau.json").write_text(json.dumps(deep, ensure_ascii=False), encoding="utf-8")
    for i in range(60):
        (container.output / f"{'x' * 60}{i:02}.csv").write_text("a,b\n" + f"{'y' * 300},2,3\n" * 50, encoding="utf-8")
    res = await container.verify()
    f_hard = res.metadata["f_hard"]
    assert len(json.dumps(f_hard, ensure_ascii=False)) <= verifier_module.MAX_F_HARD_CHARS
    assert f_hard["file_count"] == 61 and f_hard["files"][-1].endswith("more") and f_hard["errors"]


@pytest.mark.parametrize(
    ("result", "accepted"),
    [
        (ExecResult("", "python3: not found", 127), True),
        (raiser(RuntimeError("Command timed out after 100 seconds")), True),
        (ExecResult("ERRORS:\n ! hỏng\nRESULT={cắt giữa", "", 2), False),
        (ExecResult("OK\nRESULT={cắt", "", 0), True),
    ],
    ids=["no-python", "timeout", "broken-report", "broken-report-exit0"],
)
async def test_f_hard_says_when_the_check_did_not_finish(mock_env, result, accepted):
    mock_env.when("bz2", result)
    res = await OutputVerifier().verify_outputs(mock_env, "xong")
    assert res.metadata["check_completed"] is False
    assert res.metadata["f_hard"] == {"accepted": accepted, "check_completed": False, "errors": [], "warnings": []}


async def test_files_edited_in_place_are_checked_too(container):
    for name in ("cau_hinh.json", "khong_sua.json"):
        (container.files / name).write_text('{"port": 1,}', encoding="utf-8")
    container.snapshot()
    (container.files / "cau_hinh.json").write_text('{"port": 22,}', encoding="utf-8")
    res = await container.verify()
    assert "EDITED_SOURCE_FILES=1" in res.output
    assert len(res.metadata["errors"]) == 1 and res.metadata["errors"][0].startswith("INVALID_JSON")


RECALCULATED = "Bộ chấm mở file bằng LibreOffice, tính lại mọi công thức."
SOURCE_CELLS = (
    '<c r="A1"><v>5.0</v></c><c r="B1"><f>A1 * 2</f></c>'
    '<c r="C1"><f t="shared" si="0"/></c><c r="D1" t="s"><v>0</v></c>'
)


@pytest.mark.parametrize(
    ("cells", "sheets", "expected", "warning"),
    [
        (
            SOURCE_CELLS.replace("5.0", "5").replace("A1 * 2", "A1*2").replace('<f t="shared" si="0"/>', "<f>B1*2</f>")
            + '<c r="E1"><v>1</v></c>',
            2,
            "2 cells added, 0 changed",
            None,
        ),
        (SOURCE_CELLS.replace("<f>A1 * 2</f>", "<v>10</v>"), 2, "Bảng lương!B1: =A1*2 -> 10", "FORMULAS_LOST"),
        (SOURCE_CELLS.replace("<f>A1 * 2</f>", ""), 2, "Bảng lương!B1: =A1*2 -> (empty)", "FORMULAS_LOST"),
        (SOURCE_CELLS.replace(' t="s"><v>0<', "><v>123<"), 2, "Bảng lương!D1: '00123 -> 123", "ZEROS_LOST"),
        (SOURCE_CELLS, 2, "0 cells added, 0 changed", "UNCHANGED_COPY"),
        (SOURCE_CELLS, 1, "0 cells added, 0 changed, sheets missing: Phụ lục", "SHEETS_LOST"),
        ('<c r="A1"><v>7</v></c>', 2, None, None),
    ],
    ids=["same-cells", "formula-typed-over", "formula-removed", "zeros-lost", "unchanged", "sheet-lost", "unrelated"],
)
async def test_workbook_is_compared_with_its_source(container, cells, sheets, expected, warning):
    names = ("Bảng lương", "Phụ lục")
    write_xlsx(container.files / "goc.xlsx", SOURCE_CELLS, shared="00123", sheets=names)
    container.snapshot()
    write_xlsx(container.output / "moi.xlsx", cells, shared="00123", sheets=names[:sheets])
    res = await container.verify(instruction=RECALCULATED)
    assert (expected or "OUTPUT_FILES=1") in res.output
    assert ("compared with" in res.output) == bool(expected)
    assert [w.split(":")[0] for w in res.metadata["warnings"]] == ([warning] if warning else [])


async def test_missing_sheet_does_not_hide_other_changes(container):
    source = {"Đơn": [[f"NV{i:02}", f"ĐH-{i}\n#{i + 1} (hủy)"] for i in range(40)], "Kết quả": [["Mã", "Số"], ["NV00", 1], ["NV01", 2]]}
    write_book(container.files / "data.xlsx", source)
    container.snapshot()
    write_book(container.output / "data.xlsx", {"Kết quả": [["Mã", "Số"], ["NV00", 1], ["NV01\nNV02", 5]]})
    res = await container.verify(instruction="Không thêm sheet. Lưu vào `/app/output/data.xlsx`.")
    [line] = [line for line in res.output.splitlines() if "compared with" in line]
    assert line.endswith("2 changed, sheets missing: Đơn: Kết quả!A3: 'NV01 -> 'NV01\\nNV02, Kết quả!B3: 2 -> 5")
    assert "Đơn!" not in res.output and res.metadata["errors"][0].startswith("SHEETS_DIFFER")
    [diff] = res.metadata["f_hard"]["excel_diff"].values()
    assert diff["sheets_lost"] == ["Đơn"] and diff["cells_changed"] == 2 and len(diff["changed"]) == 2


@pytest.mark.parametrize(
    "error", ["#REF!", "#NAME?", "#VALUE!", "#DIV/0!", "#N/A", "Err:508"],
    ids=["ref", "name", "value", "div0", "na", "libreoffice"],
)
async def test_verifier_finds_formula_errors(container, error):
    write_xlsx(container.output / "luong.xlsx", f'<c r="B2" t="e"><f>1/0</f><v>{error}</v></c>')
    res = await container.verify()
    assert res.is_error
    assert f"Bảng lương!B2={error}" in res.output
    assert "NOT_RECALCULATED" in res.output

    write_xlsx(container.output / "luong.xlsx", '<c r="C3" t="s"><v>0</v></c>', shared=error)
    assert f"Bảng lương!C3={error}" in (await container.verify()).output


@pytest.mark.parametrize(
    ("formula", "problem"),
    [
        ("#REF!+1", "contains #REF!"),
        ("'Tháng 1'!A1*2", "missing sheet 'Tháng 1'"),
        ("SUM(A1;A2)", "separates arguments with ';'"),
        ('TEXTJOIN(",",TRUE,B1:B3)', "must write TEXTJOIN as _xlfn.TEXTJOIN"),
        ("SUM(SORT(B1:B3))", "must write SORT as _xlfn._xlws.SORT"),
        ("_xlfn.STDEV.S(B1:B3)+_xlfn._xlws.SORT(B1:B3)", None),
        ("IFERROR(SUMIFS(B:B,A:A,1),0)", None),
        ("SUM('Bảng lương'!A1:A9,B2)", None),
        ('IF(A1="a;b!",SUM({1;2}),0)', None),
    ],
    ids=["broken-reference", "missing-sheet", "semicolons", "new-function", "array-function", "prefixed", "whole-columns", "quoted-sheet", "text-with-marks"],
)
async def test_verifier_checks_formula_syntax_without_libreoffice(container, formula, problem):
    formula = formula.replace('"', "&quot;")
    write_xlsx(container.output / "x.xlsx", f'<c r="A1"><f>{formula}</f></c>')
    res = await container.verify(instruction=RECALCULATED)
    assert res.is_error == bool(problem), res.output
    assert problem is None or problem in res.output


@pytest.mark.parametrize(
    ("recalculated", "is_error"), [('t="e"><f>1/0</f><v>#DIV/0!</v>', True), ("><f>1/1</f><v>1</v>", False)],
    ids=["error", "fine"],
)
async def test_verifier_trusts_libreoffice_over_stored_values(container, tmp_path, recalculated, is_error):
    fake = tmp_path / "bin"
    fake.mkdir()
    write_xlsx(fake / "result.xlsx", f'<c r="A1" {recalculated}</c>')
    (fake / "fake.py").write_text(
        "import pathlib, shutil, sys\n"
        "out = pathlib.Path(sys.argv[sys.argv.index('--outdir') + 1]); out.mkdir()\n"
        "for f in sys.argv[sys.argv.index('--outdir') + 2:]:\n"
        "    shutil.copy(pathlib.Path(__file__).with_name('result.xlsx'), out / (pathlib.Path(f).stem + '.xlsx'))\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        (fake / "libreoffice.bat").write_text(f'@"{sys.executable}" "{fake / "fake.py"}" %*\n', encoding="utf-8")
    else:
        (fake / "libreoffice").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake / "fake.py"}" "$@"\n')
        (fake / "libreoffice").chmod(0o755)
    container.path = str(fake)

    submitted = container.output / "a.xlsx"
    stored = "><f>IFS(1,2)</f><v>5</v>" if is_error else 't="e"><f>IFS(1,2)</f><v>#DIV/0!</v>'
    write_xlsx(submitted, f'<c r="A1" {stored}</c>')
    before = submitted.read_bytes()
    res = await container.verify(instruction=RECALCULATED)
    assert res.is_error == is_error, res.output
    assert "NOT_RECALCULATED" not in res.output and "1 calculated cells: Bảng lương!A1=" in res.output
    assert ("_xlfn.IFS" in res.output) == is_error
    assert submitted.read_bytes() == before and os.listdir(container.output) == ["a.xlsx"]


async def test_read_only_dirs_detect_every_kind_of_change(container):
    files, dirs = container.files, (str(container.files),)
    (files / "sub").mkdir()
    for name in ("giu.txt", "cham.txt", "sua.txt", "xoa.txt", "sub/con.txt"):
        (files / name).write_text("gốc", encoding="utf-8")
    container.snapshot()
    os.utime(files / "cham.txt", (1, 1))
    clean = await container.verify(read_only_dirs=dirs)
    assert not clean.is_error, clean.output
    assert clean.metadata["checked_dirs"] == list(dirs)

    (files / "sua.txt").write_text("đổi", encoding="utf-8")
    (files / "xoa.txt").unlink()
    (files / "moi.txt").write_text("mới", encoding="utf-8")
    (files / "sub" / "con.txt").unlink()
    (files / "sub").rmdir()
    dirty = await container.verify(read_only_dirs=dirs)
    assert dirty.is_error
    message = dirty.metadata["errors"][0]
    for expected in ("4 changes", "MODIFIED", "sua.txt", "DELETED", "xoa.txt", "CREATED", "moi.txt"):
        assert expected in message
    for unexpected in ("giu.txt", "cham.txt", "con.txt"):
        assert unexpected not in message

    assert "ORIGINALS" in dirty.output
    assert (container.state / "originals/files/xoa.txt").read_text(encoding="utf-8") == "gốc"


async def test_source_changes_are_shown_once_when_not_declared_read_only(container):
    (container.files / "log.txt").write_text("cũ", encoding="utf-8")
    app_data = container.app / "du_lieu_phan_mem.db"
    app_data.write_text("trước", encoding="utf-8")
    container.snapshot()
    (container.files / "log.txt").unlink()
    app_data.write_text("sau khi duyệt", encoding="utf-8")
    (container.output / "kq.txt").write_text("xong", encoding="utf-8")
    res = await container.verify()
    assert res.is_error and not res.metadata["errors"]
    assert res.metadata["warnings"][0].startswith("SOURCE_CHANGED: 1 source paths")
    assert app_data.name not in res.output
    assert not (await container.verify()).is_error


async def test_deleting_a_whole_read_only_dir_is_reported_once(container):
    for name in ("sub/a.txt", "sub-2/b.txt"):
        (container.files / name).parent.mkdir()
        (container.files / name).write_text("gốc", encoding="utf-8")
    container.snapshot()
    shutil.rmtree(container.files)
    res = await container.verify(read_only_dirs=(str(container.files / "sub"),))
    assert res.is_error
    assert res.metadata["errors"] == [
        f"READ_ONLY_CHANGED: 1 changes in read-only sources: DELETED {container.files}"
    ]


async def test_read_only_dir_inside_a_replaced_folder_is_reported(container):
    folder, locked = container.files / "du_an", container.files / "du_an" / "khoa"
    folder.write_text("chưa giải nén", encoding="utf-8")
    container.snapshot()
    folder.unlink()
    locked.mkdir(parents=True)
    for path in (locked / "a.txt", folder / "b.txt"):
        path.write_text("mới", encoding="utf-8")
    res = await container.verify(read_only_dirs=(str(locked),))
    assert res.is_error
    assert res.metadata["errors"] == [f"READ_ONLY_CHANGED: 1 changes in read-only sources: CREATED {locked}"]
    assert res.metadata["warnings"][0].startswith("SOURCE_CHANGED: 2 source paths")


@pytest.mark.parametrize(
    ("content", "is_error"),
    [("ten,so_luong\nAn,120\nBình,130\n", False), ("nhan_vien,ten\n120,An\n130,Bình\n", True), ("ma_nv,ten\n120,An\n", True)],
    ids=["quantities", "codes-under-a-new-title", "one-code"],
)
async def test_amounts_are_not_taken_for_codes_without_zeros(container, content, is_error):
    rows = [("00120", "An", 120), ("00130", "Bình", 130), ("00140", "Cúc", 90)] if not is_error else [("00120", "An", 5), ("00130", "Bình", 6)]
    source = "ma_nv,ten,so_luong\n" + "".join(f"{code},{name},{count}\n" for code, name, count in rows)
    (container.files / "kho.csv").write_text(source, encoding="utf-8")
    container.snapshot()
    (container.output / "a.csv").write_text(content, encoding="utf-8")
    res = await container.verify()
    assert ["ZEROS_LOST"] * is_error == [warning.split(":")[0] for warning in res.metadata["warnings"]], res.output


async def test_second_probe_keeps_the_original_snapshot(container):
    (container.files / "a.txt").write_text("gốc", encoding="utf-8")
    container.snapshot()
    (container.files / "a.txt").write_text("đã sửa", encoding="utf-8")
    container.snapshot()
    assert (await container.verify(read_only_dirs=(str(container.files),))).is_error


async def test_read_only_dirs_without_snapshot_are_reported_as_unchecked(container):
    dirs = (str(container.files),)
    res = await container.verify(read_only_dirs=dirs)
    assert not res.is_error
    assert res.metadata["checked_dirs"] == [] and res.metadata["unchecked_dirs"] == list(dirs)


def test_find_output_paths_ignores_patterns():
    text = (
        "Ghi vào /app/output/kết_quả.json. Bảng ở **/app/output/a.csv**, `/app/output/b/c.xlsx`; "
        "mỗi đơn một file /app/output/<mã>.json hoặc /app/output/{id}.txt, không tạo /app/output/*.tmp /app/output/"
    )
    assert find_output_paths(text, "đã ghi /app/output/a.csv") == [
        "/app/output/kết_quả.json",
        "/app/output/a.csv",
        "/app/output/b/c.xlsx",
    ]


async def test_verifier_reports_files_that_were_promised_but_not_written(container):
    (container.output / "co.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    assert not (await container.verify(summary="Đã ghi /app/output/co.csv")).is_error
    res = await container.verify(summary="", instruction="Lưu kết quả vào /app/output/thieu.csv.")
    assert res.is_error and res.metadata["errors"][0].startswith("MISSING_FILE")


@pytest.mark.parametrize(
    ("text", "folders"),
    [
        pytest.param("Không sửa file trong `/app/files/`.", ["/app/files"], id="ban"),
        pytest.param("Không sửa, xóa hay thêm tệp trong `/app/a/` hoặc `/app/b/`.", ["/app/a", "/app/b"], id="two-folders"),
        pytest.param("Đọc `/app/files/so.xlsx` (không chỉnh sửa tệp này).", ["/app/files/so.xlsx"], id="this-file"),
        pytest.param("Danh mục ở `/app/data/hang.csv` chỉ để tham khảo.", ["/app/data/hang.csv"], id="reference"),
        pytest.param("Dữ liệu ở `/app/data/`. Chỉ được ghi vào /app/output.", ["/app"], id="only-output"),
        pytest.param("Do not modify anything under `/app/files/`.", ["/app/files"], id="english"),
        pytest.param("Cập nhật giá trong `/app/files/gia.xlsx`.", [], id="edit"),
        pytest.param("Sửa `/app/cau_hinh/a.ini`, không đụng tới file khác trong `/app/cau_hinh/`.", [], id="other-files"),
        pytest.param("Nếu ảnh trong `/app/anh/` mờ thì không sửa số liệu.", [], id="other-ban"),
    ],
)
def test_read_only_folders_are_read_from_the_task(text, folders):
    assert read_task(text, "")["read_only"] == folders


@pytest.mark.parametrize(
    ("text", "expected", "folders", "wants_output"),
    [
        pytest.param("Ghi `/app/output/a.json`, chép ảnh vào `/app/output/anh/`.", ["/app/output/a.json", "/app/output/anh/"], [], True, id="file-and-folder"),
        pytest.param("Lưu vào `/app/output/khoi_phuc/<thu_muc>/...`.", [], ["/app/output/khoi_phuc"], True, id="template"),
        pytest.param("File không rõ phòng thì cho vào `/app/output/khac/`.", [], [], True, id="optional-folder"),
        pytest.param("Nếu có lỗi thì ghi `/app/output/loi.txt`.", [], [], False, id="condition"),
        pytest.param("Ghi `/app/output/a.csv` (nếu có dữ liệu thì xếp theo ngày).", ["/app/output/a.csv"], [], True, id="other-condition"),
        pytest.param("Duyệt phiếu trên web. Không cần ghi file nào vào /app/output/.", [], [], False, id="not-needed"),
        pytest.param("Ví dụ: /app/output/vi_du.csv. Ghi `/app/output/<mã>.csv` cho mỗi mã.", [], [], True, id="example"),
    ],
)
def test_expected_outputs_are_read_from_the_task(text, expected, folders, wants_output):
    task = read_task(text, "")
    assert (task["expected"], task["folders"], task["wants_output"]) == (expected, folders, wants_output)


@pytest.mark.parametrize(
    ("text", "header"),
    [
        pytest.param("Ghi `/app/output/a.csv`:\n\n```\nma,ten\n```", ["ma", "ten"], id="block"),
        pytest.param('Xuất /app/output/a.csv, tiêu đề là "Mã KH,Số tiền".', ["Mã KH", "Số tiền"], id="quotes"),
        pytest.param("Ghi `/app/output/a.csv` với hai cột `ma` và `ten`.", ["ma", "ten"], id="named"),
        pytest.param("Ghi `/app/output/a.csv` gồm các cột:\n\n| ma | ten |\n|---|---|\n| mã hàng | tên hàng |", ["ma", "ten"], id="table"),
        pytest.param("Ghi `/app/output/a.csv` với các cột ma_kh,ten,tong; tiền ghi số.", ["ma_kh", "ten", "tong"], id="plain-names"),
        pytest.param("Ghi `/app/output/a.csv` gồm các cột: Mã, Tên (có dấu) và Số dư.", ["Mã", "Tên", "Số dư"], id="plain-titles"),
        pytest.param("Ghi `/app/output/a.csv`, có các cột mã khách, tên khách, số dư.", None, id="plain-words"),
        pytest.param("Ghi `/app/output/a.csv` với các cột A, B, C.", None, id="column-letters"),
        pytest.param("Save /app/output/a.csv with the header row: id, name, total.", ["id", "name", "total"], id="english-names"),
        pytest.param("Ghi `/app/output/a.csv` có các cột: ma, ten, dat (`x` nếu đạt, trống nếu không).", ["ma", "ten", "dat"], id="notes"),
        pytest.param("Ghi `/app/output/a.csv` gồm các cột sau:\n\n- `ma`: mã hàng\n- `ten`: tên hàng", ["ma", "ten"], id="bullets"),
        pytest.param("Ghi `/app/output/a.csv` (cột: ho_ten, tong_gio).", ["ho_ten", "tong_gio"], id="two-plain-names"),
        pytest.param("Ghi `/app/output/a.csv` có tiêu đề là `email`.", ["email"], id="one-column"),
        pytest.param("Ghi `/app/output/a.csv`. Lưu ý với các cột:\n- `ngay`: dd/mm/yyyy\n- `tien`: số nguyên", None, id="bullet-rules"),
        pytest.param("Ghi `/app/output/a.csv` với các cột Mã, Tên, Số dư theo thứ tự trên.", None, id="titles-and-words"),
        pytest.param("Giữ các cột cũ và thêm hai cột `phi`, `tong`, lưu `/app/output/a.csv`.", None, id="extra-columns-before"),
        pytest.param("Lưu `/app/output/a.csv`, thêm hai cột `phi`, `tong` vào cuối.", None, id="extra-columns"),
        pytest.param("Lưu `/app/output/a.csv`, thêm một cột `ghi_chu` vào cuối.", None, id="extra-column"),
        pytest.param("Lưu `/app/output/a.csv` với các cột mới ở cuối:\n- `phi`: 5%\n- `tong`: tổng", None, id="extra-bullets"),
        pytest.param("Ghi `/app/output/a.csv` từ `/app/files/b.xlsx` (cột: Mã, Tên, Giá).", None, id="columns-of-the-source"),
        pytest.param("Lưu `/app/output/a.csv`, sắp xếp theo cột `ngay`, `ma`.", None, id="sorted-by"),
        pytest.param("Ghi `/app/output/a.csv`.\n\nFile `/app/files/b.csv` có dạng:\n\n```\nngay,ma\n```", None, id="input-sample"),
        pytest.param("Ghi `/app/output/a.csv`.\n\nTính thuế theo bảng sau:\n\n| Bậc | Thuế |\n|---|---|\n| 1 | 5% |", None, id="reference-table"),
        pytest.param("Ghi `/app/output/a.csv` và `/app/output/b.csv`, tiêu đề là `x,y` và `z,t`.", None, id="two-files"),
        pytest.param("Ghi `/app/output/a.csv` có hai cột `ma`, `ten`, `gia`.", None, id="wrong-count"),
    ],
)
def test_header_is_read_only_when_the_task_shows_it(text, header):
    assert read_task(text, "")["formats"].get("/app/output/a.csv", {}).get("header") == header


JSON_TASK = "Xử lý **YC-101**, **YC-102**. Ghi `/app/output/a.json`:\n\n```json\n%s\n```\n"
PER_REQUEST = '{"YC-...": {"status": "DONE" | "REFUSED", "so_tien": <số tiền, 0 nếu từ chối>, "ma": <mã lý do hoặc null>}}'
SUMMARY = '{"ngay": "YYYY-MM-DD", "loi": [{"tep": "<tên tệp>", "dong": <số dòng>}, ...], "tong": 0}'
CSV_TASK = (
    "Ghi `/app/output/a.csv` (UTF-8, phân cách bằng dấu phẩy):\n\n```\nMã,Quyết định,Số tiền\n```\n\n"
    "- Quyết định: `DUYET` hoặc `TU_CHOI`.\n- Số tiền: số nguyên đồng.\n"
)
ROWS_TASK = (
    "Ghi `/app/output/a.csv` có dòng tiêu đề `truong,gia_tri`, gồm hai dòng:\n\n"
    "| truong | gia_tri |\n|---|---|\n| ngay | dd/mm/yyyy |\n| tong | số nguyên đồng |\n"
)
CODES_TASK = "Ghi `/app/output/a.csv` có các cột:\n\n| so | ngay |\n|---|---|\n| giữ số 0 ở đầu | dạng dd/mm/yyyy |\n"
TIMES_TASK = "Ghi `/app/output/a.csv` có các cột:\n\n| the | luc |\n|---|---|\n| số thẻ | hh:mm dd/mm/yyyy, trống nếu chưa ra |\n"
PROSE_TASK = "Ghi `/app/output/a.csv`, tiêu đề `so,ngay,mst`; MST giữ nguyên số 0 ở đầu, ngày dạng yyyy-mm-dd."
LINES_TASK = 'Ghi `/app/output/a.jsonl`, mỗi dòng một JSON: `{"luc": "YYYY-MM-DD", "ip": "..."}`.'
TREE_TASK = 'Ghi `/app/output/a.json`: `{"ten": "...", "so": 1, "con": [ ... cùng cấu trúc ... ]}`.'


@pytest.mark.parametrize(
    ("instruction", "name", "good", "bad", "code"),
    [
        pytest.param(
            JSON_TASK % PER_REQUEST,
            "a.json",
            {"YC-101": {"status": "DONE", "so_tien": 5, "ma": None}, "YC-102": {"status": "REFUSED", "so_tien": 0, "ma": "QUA_HAN"}},
            bad,
            code,
            id=f"requests-{name}",
        )
        for name, code, bad in (
            ("missing-request", "JSON_SHAPE", {"YC-101": {"status": "DONE", "so_tien": 5, "ma": None}}),
            ("missing-key", "JSON_SHAPE", {f"YC-10{i}": {"status": "DONE", "ma": None} for i in (1, 2)}),
            ("list", "JSON_SHAPE", [{"id": "YC-101", "status": "DONE", "so_tien": 5, "ma": None}]),
            ("status", "JSON_VALUES", {f"YC-10{i}": {"status": "Done", "so_tien": 5, "ma": None} for i in (1, 2)}),
            ("amount", "JSON_VALUES", {f"YC-10{i}": {"status": "DONE", "so_tien": "5.000 đ", "ma": None} for i in (1, 2)}),
        )
    ]
    + [
        pytest.param(JSON_TASK % SUMMARY, "a.json", {"ngay": "2026-03-05", "loi": [], "tong": 0}, bad, code, id=f"summary-{name}")
        for name, code, bad in (
            ("renamed-key", "JSON_SHAPE", {"ngay": "2026-03-05", "ds_loi": [], "tong": 0}),
            ("object", "JSON_SHAPE", {"ngay": "2026-03-05", "loi": {"tep": "a"}, "tong": 0}),
            ("inner-key", "JSON_SHAPE", {"ngay": "2026-03-05", "loi": [{"tep": "a"}], "tong": 1}),
            ("date", "JSON_VALUES", {"ngay": "05/03/2026", "loi": [], "tong": 0}),
            ("placeholder", "EMPTY_MARKS", {"ngay": "2026-03-05", "loi": [{"tep": "...", "dong": 1}], "tong": 1}),
        )
    ]
    + [
        pytest.param(CSV_TASK, "a.csv", "Mã,Quyết định,Số tiền\nA1,DUYET,1250000\n", bad, code, id=f"csv-{name}")
        for name, code, bad in (
            ("header", "HEADER_DIFFERS", "ma,quyet_dinh,so_tien\nA1,DUYET,1250000\n"),
            ("no-header", "HEADER_DIFFERS", "A1,DUYET,1250000\n"),
            ("header-spaces", "HEADER_SPACES", "Mã, Quyết định, Số tiền\nA1,DUYET,1250000\n"),
            ("delimiter", "WRONG_DELIMITER", "Mã;Quyết định;Số tiền\nA1;DUYET;1250000\n"),
            ("choice", "VALUES_DIFFER", "Mã,Quyết định,Số tiền\nA1,Duyệt,1250000\n"),
            ("amount", "VALUES_DIFFER", "Mã,Quyết định,Số tiền\nA1,DUYET,1.250.000\n"),
            ("duplicate", "DUPLICATE_ROWS", "Mã,Quyết định,Số tiền\nA1,DUYET,5\nA2,DUYET,6\nA1,DUYET,5\n"),
            ("nan", "EMPTY_MARKS", "Mã,Quyết định,Số tiền\nA1,DUYET,5\nA2,TU_CHOI,nan\n"),
        )
    ]
    + [
        pytest.param(
            "Ghi `/app/output/a.csv`, tiêu đề: ma, ket_qua, ly_do. Cột `ket_qua` là `DAT` hoặc `HONG`.",
            "a.csv", "ma,ket_qua,ly_do\nA,DAT,\n", "ma,ket_qua,ly_do\nA,Đạt,\n", "VALUES_DIFFER", id="prose-choices",
        ),
    ]
    + [
        pytest.param(ROWS_TASK, "a.csv", "truong,gia_tri\nngay,05/03/2026\ntong,900\n", bad, code, id=f"rows-{name}")
        for name, code, bad in (
            ("missing", "ROWS_DIFFER", "truong,gia_tri\nngay,05/03/2026\n"),
            ("extra", "ROWS_DIFFER", "truong,gia_tri\nngay,05/03/2026\ntong,900\nghi_chu,ok\n"),
            ("date", "VALUES_DIFFER", "truong,gia_tri\nngay,2026-03-05\ntong,900\n"),
        )
    ]
    + [
        pytest.param(CODES_TASK, "a.csv", "so,ngay\n0012,05/03/2026\n", "so,ngay\n12,05/03/2026\n", "ZEROS_LOST", id="zeros-asked"),
        pytest.param(TIMES_TASK, "a.csv", "the,luc\n7,08:01 05/03/2026\n8,\n", "the,luc\n7,2026-03-05 08:01\n", "VALUES_DIFFER", id="time-and-date"),
        pytest.param(PROSE_TASK, "a.csv", "so,ngay,mst\n1,2026-03-05,01\n", "so,ngay,mst\n1,2026-03-05,1\n", "ZEROS_LOST", id="prose-zeros"),
        pytest.param(PROSE_TASK, "a.csv", "so,ngay,mst\n1,2026-03-05,01\n", "so,ngay,mst\n1,05/03/2026,01\n", "VALUES_DIFFER", id="prose-date"),
        pytest.param(LINES_TASK, "a.jsonl", '{"luc": "2026-03-05", "ip": "::1"}\n', '{"time": "2026-03-05"}\n', "JSON_SHAPE", id="json-lines"),
        pytest.param(TREE_TASK, "a.json", {"ten": "A", "so": 2, "con": []}, {"ten": "A", "con": []}, "JSON_SHAPE", id="nested-sample"),
        pytest.param("Ghi `/app/output/a.txt`, không có lỗi thì để file này rỗng.", "a.txt", "", "Tr\ufffdn", "BROKEN_TEXT", id="empty-file"),
        pytest.param(
            "Ghi `/app/output/a.csv` gồm `ma`, `gia`, cột `ma` và `gia`, không ghi dòng tiêu đề.",
            "a.csv", "A1,5\nA2,6\n", "ma,gia\nA1,5\n", "HEADER_NOT_WANTED", id="bare",
        ),
        pytest.param(
            "Ghi `/app/output/a.txt`, mỗi dòng một mục:\n- `so=` số văn bản\n- `ngay=` ngày ký\n",
            "a.txt", "so=12\nngay=05/03/2026\n", "so: 12\nngay=05/03/2026\n", "LINES_MISSING", id="lines",
        ),
        pytest.param(
            "Xuất `/app/output/a.csv` mã hóa UTF-8 có BOM để mở bằng Excel.",
            "a.csv", "\ufeffa,b\n1,x\n", "a,b\n1,x\n", "NO_BOM", id="bom-wanted",
        ),
        pytest.param(
            "Xuất `/app/output/a.csv` mã hóa UTF-8 không BOM.", "a.csv", "a,b\n1,x\n", "\ufeffa,b\n1,x\n", "HAS_BOM", id="bom-banned",
        ),
        pytest.param("Ghi `/app/output/a.csv`.", "a.csv", "a,b\nx,1.5\ny,2.0\n", "a,b\nx,1.0\ny,2.0\n", "DECIMAL_INTEGERS", id="pandas-float"),
        pytest.param(
            "Nối các file CSV thành `/app/output/a.csv`.", "a.csv", "a,b\n1,x\n", "a,b\n1,x\n\ufeffa,b\n2,y\n", "BOM_INSIDE", id="bom-inside",
        ),
    ],
)
async def test_output_is_compared_with_the_format_in_the_task(container, instruction, name, good, bad, code):
    held = []
    for content in (good, bad):
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        (container.output / name).write_text(text, encoding="utf-8")
        res = await container.verify(instruction=instruction)
        held.append(res.is_error)
        found = [problem.split(":")[0] for problem in res.metadata["errors"] + res.metadata["warnings"]]
    assert held == [False, True], res.output
    assert code in found


@pytest.mark.parametrize(
    ("text", "good", "bad"),
    [
        ("dạng dd/mm/yyyy, 10 ký tự", "05/03/2026", "2026-03-05"),
        ("hh:mm, có thể trên 24 giờ", "176:30", "8:30"),
        ("giờ dạng `YYYY-MM-DD HH:00`", "2026-03-05 08:00", "2026-03-05"),
        ("YYYY-MM-DDTHH:MM:SS+07:00", "2026-03-05T08:00:00+07:00", "2026-03-05 08:00:00"),
    ],
    ids=["date", "long-hours", "whole-hour", "time-zone"],
)
def test_date_shapes_are_read_whole(text, good, bad):
    like = verifier_module.read_rule(text)["like"]
    assert re.fullmatch(like, good) and not re.fullmatch(like, bad)
    assert not verifier_module.read_rule("dd/mm/yyyy hoặc mm/yyyy")


@pytest.mark.parametrize(
    ("instruction", "good", "bad"),
    [
        (
            'Ghi danh sách nợ vào `/app/output/a.json` theo mẫu:\n```json\n{"ma": "KH01", "no": 5}\n```',
            [{"ma": "KH02", "no": 7}, {"ma": "KH03", "no": 8}],
            [{"ma": "KH02", "no": "7 đồng"}],
        ),
        ("Ghi `/app/output/a.json`: mỗi mục gồm `ten`, `no`.", {"KH01": {"ten": "A", "no": 5}}, {"KH01": {"ten": "A"}}),
        ("Ghi `/app/output/a.json`: mỗi mục gồm `ten`, `no`.", {"ky": "3", "khach": [{"ten": "A", "no": 5}]}, {"khach": "A"}),
        ("Ghi `/app/output/a.json` là một mảng, mỗi phần tử gồm: `ma`, `so`.", [{"ma": "A", "so": 1}], {"ds": []}),
        ("Ghi `/app/output/a.json`: danh sách đối tượng có khóa `ma`, `so` (chuỗi).", [{"ma": "A", "so": "01"}], [{"ma": "A", "so": 1}]),
        ("Ghi `/app/output/a.json` gồm:\n- `so`: số nguyên\n- `ky` (dd/mm/yyyy)\n", {"so": 5, "ky": "05/03/2026"}, {"so": 5, "ky": "2026-03-05"}),
        ('Ghi `/app/output/a.json`, khóa là ngày:\n\n{"2026-03-09": ["N1", "N2"], ...}\n', {"2026-03-10": ["N7"]}, {"10/03": ["N7"]}),
        ('Ghi `/app/output/a.json`, ví dụ `["DH1", "DH2"]`.', ["DH7"], [{"ma": "DH7"}]),
        ("Ghi `/app/output/a.json`: mảng các nhóm, mỗi nhóm là mảng tên.", [["a", "b"]], {"nhom_1": ["a", "b"]}),
        ('Ghi `/app/output/a.json` dạng danh sách, mỗi phần tử `{"ma": "...", "so": ...}`.', [{"ma": "A", "so": 1.5}], {"A": 1.5}),
        (
            "Ghi `/app/output/a.json`: khóa là mã đơn, giá trị là object gồm `kq` (`DUYET`/`TU_CHOI`), `tien` (số nguyên).",
            {"D1": {"kq": "DUYET", "tien": 5}},
            {"D1": {"kq": "Duyệt", "tien": 5}},
        ),
        ("Ghi `/app/output/a.json`: khóa là mã đơn, giá trị là `DUYET` hoặc `HOAN`.", {"D1": "HOAN"}, {"HOAN": ["D1"]}),
    ],
    ids=[
        "sample-of-one", "map-of-records", "records-inside", "list-file", "key-notes", "bullets", "map-below", "list-items",
        "nested-lists", "element-inline", "map-of-objects", "map-of-choices",
    ],
)
async def test_sample_may_show_the_file_or_one_record(container, instruction, good, bad):
    (container.output / "a.json").write_text(json.dumps(good, ensure_ascii=False), encoding="utf-8")
    res = await container.verify(instruction=instruction)
    assert not res.is_error, res.output
    (container.output / "a.json").write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    res = await container.verify(instruction=instruction)
    assert res.is_error and "JSON_" in res.output


@pytest.mark.parametrize(
    ("instruction", "content"),
    [
        ("Ghi `/app/output/a.json` từ `/app/files/b.json` (khóa `id`, `tien`).", {"tong": 5}),
        ("Đếm đơn, ghi `/app/output/a.json`. API trả về các trường `id`, `status`.", {"moi": 5}),
        ('Ghi `/app/output/a.json`. Khách gửi theo mẫu:\n\n{"ten": "An", "diem": 5}\n', {"trung_binh": 4.5}),
        ("Ghi `/app/output/a.json` có mảng `loi` và số `tong`.", {"loi": [], "tong": 0}),
        ("Ghi `/app/output/a.json`: `khach` là object gồm `ten`, `sdt`; `don` là object gồm `ma`, `tien`.", {"khach": {"ten": "A", "sdt": "1"}, "don": {"ma": "B"}}),
        ("Ghi `/app/output/a.json`: `kq` có khóa là mã đơn, giá trị là `OK` hoặc `LOI`; `tong` là số đơn.", {"kq": {"D1": "OK"}, "tong": 1}),
        ('Ghi `/app/output/a.json` là danh sách tổng hợp:\n```json\n{"tong": 5, "loi": 2}\n```', {"tong": 7, "loi": 0}),
        ("Ghi `/app/output/a.json` gồm `tong` (số nguyên, `KHONG_RO` nếu mờ), `ngay` (dd/mm/yyyy, có thể trống).", {"tong": "KHONG_RO", "ngay": ""}),
    ],
    ids=["keys-of-the-source", "api", "other-sentence", "list-inside", "two-objects", "choices-inside", "flat-summary", "allowed-text"],
)
async def test_right_answers_pass_when_the_text_is_ambiguous(container, instruction, content):
    (container.output / "a.json").write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    res = await container.verify(instruction=instruction)
    assert not res.is_error, res.output


BIDS_TASK = (
    "Đối chiếu các tệp trong `/app/files/`. Ghi `/app/output/a.json` theo mẫu:\n\n```json\n"
    '{"hop_le": ["<mã>", ...], "trung_lap": [["<tên tệp gốc 1>", "<tên tệp gốc 2>"], ...], '
    '"tu_choi": {"<số phiếu, vd. PX-0417>": <mã lý do hoặc null>}}\n```\n'
)


@pytest.mark.parametrize(
    ("answer", "label"),
    [
        ({"hop_le": ["01", "11"]}, "hs_300_01.pdf"),
        ({"hop_le": ["GPXD", "hs_300_11"]}, "hs_300_11.pdf"),
        ({"hop_le": ["hs_300_11.pdf"]}, "hs_300_11.pdf"),
        ({"trung_lap": [["01", "11"]]}, "hs_300_01.pdf"),
        ({"trung_lap": [["hs_300_01.pdf", "hs_300_11"]]}, "hs_300_11.pdf"),
        ({"tu_choi": {"hs_300_11": None}}, "hs_300_11.pdf"),
        ({"tu_choi": {"PX-0417": "Sai biểu mẫu"}}, ""),
    ],
    ids=["number", "stem", "file-as-code", "number-as-file", "stem-as-file", "stem-as-key", "sentence"],
)
async def test_file_labels_are_not_codes(container, answer, label):
    for name in ("hs_300_01.pdf", "hs_300_11.pdf", "PX-0417.pdf"):
        (container.files / name).write_bytes(name.encode())
    container.snapshot()
    good = {"hop_le": ["GPXD", "PX-0417"], "trung_lap": [["hs_300_01.pdf", "hs_300_11.pdf"]], "tu_choi": {"PX-0417": "SAI_BIEU_MAU", "0011": None}}
    (container.output / "a.json").write_text(json.dumps(good), encoding="utf-8")
    res = await container.verify(instruction=BIDS_TASK)
    assert not res.is_error, res.output
    (container.output / "a.json").write_text(json.dumps({**good, **answer}), encoding="utf-8")
    res = await container.verify(instruction=BIDS_TASK)
    assert res.is_error and f"only a label of the file {label}" * bool(label) in res.output
    assert ("Write the code that the documents define" in res.output) == ("trung_lap" not in answer and "hs_300_11" not in answer.get("tu_choi", {}))


@pytest.mark.parametrize("words", ["`/app/files/mau.csv` là mẫu cột.", "Khuôn cột xem file mẫu `/app/files/mau.csv`."], ids=["is", "see"])
async def test_header_is_compared_with_a_template_file(container, words):
    (container.files / "mau.csv").write_text("ho_ten,ngay_sinh\n", encoding="utf-8-sig")
    container.snapshot()
    instruction = f"{words} Ghi `/app/output/a.csv` đúng mẫu."
    (container.output / "a.csv").write_text("ho_ten,ngay_sinh\nAn,2010-01-01\n", encoding="utf-8")
    assert not (await container.verify(instruction=instruction)).is_error
    (container.output / "a.csv").write_text("ten,ngay_sinh\nAn,2010-01-01\n", encoding="utf-8")
    assert "HEADER_DIFFERS" in (await container.verify(instruction=instruction)).output


SALES = [
    ["Mã", "Khách", "Tiền", "Thuế"],
    ["0012", "An", 500, "=C2*0.1"],
    ["0045", "Bình", 700, "=C3*0.1"],
    ["0101", "Cúc", 900, "=C4*0.1"],
    ["0102", "Dũng", 300, "=C5*0.1"],
]
SAVE = "Lưu `/app/output/so.xlsx`. " + RECALCULATED
LOCKED = "Không đổi ô nào khác. " + SAVE
FILL = "Điền cột E (dòng 2 tới 5) dạng số. Không đổi ô nào khác và không thêm sheet. " + SAVE
REVIEW = "Điền cột E (dòng 2 tới 5) dạng số và ghi nhận xét vào cột F. Không đổi ô nào khác. " + SAVE
RENAME = "Khách Bình đổi thành Bính, các ô khác giữ nguyên. " + SAVE
FIX = "Sửa cột `Khách` của mã 0045, các ô khác giữ nguyên. " + SAVE


def edited(*changes: tuple[str, object], sheet: str = "Sổ", **others: list[list[object]]) -> dict[str, list[list[object]]]:
    rows = [row + [None] * (6 - len(row)) for row in SALES] + [[None] * 6 for _ in range(2)]
    for ref, value in changes:
        rows[int(ref[1:]) - 1]["ABCDEF".index(ref[0])] = value
    return {sheet: rows, "Ghi chú": [["Kỳ", "03/2026"]], **others}


TOTALS = (("E2", 550), ("E3", 770), ("E4", 990), ("E5", 330))


@pytest.mark.parametrize(
    ("instruction", "changes", "code"),
    [
        pytest.param(FILL, edited(*TOTALS), None, id="filled"),
        pytest.param(FILL, edited(*((f"E{i}", f"=C{i}+D{i}") for i in range(2, 6))), None, id="filled-with-formulas"),
        pytest.param(FILL, edited(*TOTALS, ("B3", "Bình ")), None, id="spaces-only"),
        pytest.param(FILL, edited(*((ref, str(value)) for ref, value in TOTALS)), "NUMBERS_AS_TEXT", id="numbers-as-text"),
        pytest.param(FILL, edited(*TOTALS, ("B3", "Bính")), "CELLS_CHANGED", id="other-cell"),
        pytest.param(FILL, edited(*TOTALS, ("E1", "Tổng")), "CELLS_CHANGED", id="above-the-range"),
        pytest.param(FILL, edited(*TOTALS, ("F2", 1)), "CELLS_CHANGED", id="helper-column"),
        pytest.param(REVIEW, edited(*TOTALS, ("F2", "Đủ")), None, id="two-columns"),
        pytest.param(RENAME, edited(("B3", "Bính")), None, id="value-changed"),
        pytest.param(FIX, edited(("B3", "Bính")), None, id="named-column"),
        pytest.param(FIX, edited(("B3", "Bính"), ("C4", 901)), "CELLS_CHANGED", id="column-not-named"),
        pytest.param(f"Điền cột E và F. {LOCKED}", edited(*TOTALS, ("F2", "Đủ")), None, id="list-of-columns"),
        pytest.param(f"Điền các cột từ E đến F. {LOCKED}", edited(*TOTALS, ("F2", "Đủ"), ("C2", 5)), "CELLS_CHANGED", id="span-of-columns"),
        pytest.param(f"Điền vùng `E2:E5` và ô F1. {LOCKED}", edited(*TOTALS, ("F1", "Đủ")), None, id="range-and-cell"),
        pytest.param(f"Điền ô F1. {LOCKED}", edited(("F1", "Đủ"), ("F2", "Đủ")), "CELLS_CHANGED", id="one-cell"),
        pytest.param(f"Thêm cột `Tổng`. {LOCKED}", edited(("E1", "Tổng"), *TOTALS), None, id="new-column"),
        pytest.param(f"Điền cột E và thêm dòng tổng. {LOCKED}", edited(*TOTALS, ("A6", "Tổng"), ("C6", 2400)), None, id="new-row"),
        pytest.param(f"Sửa cột Tiền của mã 0045 thành 800. {LOCKED}", edited(("C3", 800)), None, id="title-without-quotes"),
        pytest.param(f"Điền cột E; sửa tiền của mã 0045 thành 800. {LOCKED}", edited(*TOTALS, ("C3", 800)), None, id="column-and-value"),
        pytest.param(f"Đưa tiền của mã 0045 về 0. {LOCKED}", edited(("C3", 0)), None, id="other-verb"),
        pytest.param(f"Xóa dòng của khách Bình. {LOCKED}", {"Sổ": [*SALES[:2], *SALES[3:]], "Ghi chú": [["Kỳ", "03/2026"]]}, None, id="row-removed"),
        pytest.param("Điền cột E. Sheet `Sổ` giữ nguyên. " + SAVE, edited(*TOTALS), "CELLS_CHANGED", id="locked-sheet"),
        pytest.param("Điền cột E. Tên sheet `Sổ` giữ nguyên. " + SAVE, edited(*TOTALS), None, id="locked-sheet-name"),
        pytest.param(FILL, edited(*TOTALS, Nháp=[[1]]), "SHEETS_DIFFER", id="extra-sheet"),
        pytest.param(FILL, edited(*TOTALS, sheet="Sheet1"), "SHEETS_DIFFER", id="renamed-sheet"),
        pytest.param(SAVE, {"Sổ": edited(*TOTALS)["Sổ"]}, "SHEETS_LOST", id="lost-sheet"),
        pytest.param("Đổi tên sheet `Sổ` thành `Sổ mới`. " + SAVE, edited(*TOTALS, sheet="Sổ mới"), None, id="sheet-renamed-as-asked"),
        pytest.param(SAVE, edited(("E2", 1), ("D2", 50), ("D3", 70), ("D4", 90), ("D5", 30)), "FORMULAS_LOST", id="formulas-typed-over"),
        pytest.param(SAVE, edited(("E2", 1), ("A2", 12), ("A3", 45), ("A4", 101), ("A5", 102)), "ZEROS_LOST", id="codes-as-numbers"),
        pytest.param("Bỏ số 0 ở đầu cột Mã. " + SAVE, edited(("A2", "12"), ("A3", "45"), ("A4", "101"), ("A5", "102")), None, id="zeros-as-asked"),
        pytest.param("Đổi mọi công thức thành giá trị. " + SAVE, edited(("D2", 50), ("D3", 70), ("D4", 90), ("D5", 30)), None, id="values-as-asked"),
        pytest.param("Chép sheet `Sổ` sang file mới, thêm cột E. " + SAVE, {"Sổ": edited(*TOTALS)["Sổ"]}, None, id="sheet-copied"),
        pytest.param("Thêm cột E bằng công thức. " + SAVE, edited(*TOTALS), "NO_NEW_FORMULAS", id="formulas-asked"),
        pytest.param("Cột D đã có công thức, không sửa. " + SAVE, edited(*TOTALS), None, id="formulas-already-there"),
        pytest.param(SAVE, edited(("E2", "=SUM(C2:C4)"), ("E3", 1)), "RANGE_TOO_SHORT", id="short-range"),
        pytest.param(SAVE, edited(("E2", "=C2+D2"), ("E3", "=C2+D2"), ("E4", "=C2+D2")), "SAME_FORMULA", id="same-formula"),
        pytest.param(SAVE, edited(("E2", "=C9/0"), ("E3", "=XLOOKUP(1,A1:A2,B1:B2)")), "FORMULA_ERROR", id="new-function"),
        pytest.param(SAVE, edited(), "UNCHANGED_COPY", id="nothing-done"),
    ],
)
async def test_workbook_edits_follow_the_task(container, instruction, changes, code):
    write_book(container.files / "so.xlsx", edited())
    container.snapshot()
    write_book(container.output / "so.xlsx", changes)
    res = await container.verify(instruction=instruction)
    assert res.is_error == bool(code), res.output
    assert code is None or code in [problem.split(":")[0] for problem in res.metadata["errors"] + res.metadata["warnings"]]


GROUPS = [["Nhóm", "Mã", "SL"], *(["A" if i < 4 else "B", f"00{i}", i * 5] for i in range(1, 8))]
DOUBLES = [["Gấp đôi"], *([f"=C{i}*2"] for i in range(2, 9))]
SUBTOTALS = [*GROUPS[:4], ["Cộng A", None, "=SUM(C2:C4)"], *GROUPS[4:], ["Cộng B", None, "=SUM(C6:C9)"]]
DOUBLE = "Thêm cột `Gấp đôi` bằng công thức. "


def doubled(value: object) -> list[list[object]]:
    return [row + ([value] if row[1] == "004" else cell) for row, cell in zip(GROUPS, DOUBLES)]


@pytest.mark.parametrize(
    ("instruction", "rows", "code"),
    [
        pytest.param(DOUBLE, doubled(None), "EMPTY_FORMULA_CELLS", id="blank"),
        pytest.param(DOUBLE + "Mã 004 thì để trống.", doubled(None), None, id="blank-as-asked"),
        pytest.param(DOUBLE, doubled(0), "TYPED_NUMBERS", id="number"),
        pytest.param(DOUBLE + "Mã 004 ghi 0.", doubled(0), None, id="number-as-asked"),
        pytest.param(DOUBLE + "Mã 004 ghi 0.", doubled(40), "TYPED_NUMBERS", id="another-number"),
        pytest.param("Thêm dòng cộng dưới mỗi nhóm bằng công thức.", SUBTOTALS, None, id="subtotals"),
        pytest.param("Thêm dòng cộng cuối bảng bằng công thức.", [*GROUPS, ["Cộng", None, "=SUM(C2:C7)"]], "RANGE_TOO_SHORT", id="short-total"),
    ],
)
async def test_formula_columns_follow_the_task(container, instruction, rows, code):
    write_book(container.files / "a.xlsx", {"S": GROUPS})
    container.snapshot()
    write_book(container.output / "a.xlsx", {"S": rows})
    res = await container.verify(instruction=f"{instruction} Lưu `/app/output/a.xlsx`. {RECALCULATED}")
    assert res.is_error == bool(code), res.output
    assert code is None or [problem.split(":")[0] for problem in res.metadata["warnings"]] == [code], res.output


async def test_cells_written_in_another_way_by_libreoffice_are_not_changes(container):
    before = (
        '<row r="1"><c r="A1" t="b"><v>1</v></c><c r="B1" t="e"><v>#N/A</v></c><c r="C1"><v>-0</v></c>'
        '<c r="D1"><f t="shared" ref="D1:D2" si="0">C1*0.10</f><v>0</v></c><c r="E1"><f>vlookup(C1,A1:D9,2,FALSE)</f><v>5</v></c></row>'
        '<row r="2"><c r="C2"><v>0.30000000000000004</v></c><c r="D2"><f t="shared" si="0"/><v>0</v></c></row>'
    )
    after = (
        '<row r="1"><c r="A1" t="b"><f>TRUE()</f><v>1</v></c><c r="B1" t="e"><f>#N/A</f></c><c r="C1"><v>0</v></c>'
        '<c r="D1"><f>C1*0.1</f><v>0</v></c><c r="E1"><f>VLOOKUP(C1,A1:D9,2,FALSE())</f><v>5</v></c></row>'
        '<row r="2"><c r="C2"><v>0.3</v></c><c r="D2"><f>C2*0.1</f><v>0</v></c></row>'
    )
    write_package(container.files / "so.xlsx", {"Sổ": before})
    container.snapshot()
    write_package(container.output / "so.xlsx", {"Sổ": after})
    res = await container.verify(instruction="Điền cột G. " + LOCKED)
    assert [problem.split(":")[0] for problem in res.metadata["errors"] + res.metadata["warnings"]] == ["UNCHANGED_COPY", "OLD_ERRORS"], res.output
    write_package(container.output / "so.xlsx", {"Sổ": after.replace("D9,2,", "D9,3,")})
    res = await container.verify(instruction="Điền cột G. " + LOCKED)
    assert res.metadata["errors"][0].startswith("CELLS_CHANGED") and " in 1 cells " in res.metadata["errors"][0]


async def test_sheets_to_keep_are_searched_in_a_file_with_a_new_name(container):
    write_book(container.files / "so.xlsx", edited())
    container.snapshot()
    write_book(container.output / "tong_hop.xlsx", {"Tổng hợp": [["Mã", "Tiền"], ["A1", 5]]})
    assert not (await container.verify(instruction="Lập `/app/output/tong_hop.xlsx`.")).is_error
    res = await container.verify(instruction="Lập `/app/output/tong_hop.xlsx`, giữ lại các sheet gốc.")
    assert [warning.split(":")[0] for warning in res.metadata["warnings"]] == ["SHEETS_LOST"], res.output


async def test_errors_of_the_source_are_told_apart_from_new_ones(container):
    rows = [["Mã", "Tiền", "Tỷ lệ"], ["A", 5, ("=B2/0", "#DIV/0!")], ["B", 6, ("=B3*2", 12)]]
    write_book(container.files / "a.xlsx", {"S": rows})
    container.snapshot()
    write_book(container.output / "a.xlsx", {"S": [*rows, ["C", 7, ("=B4*2", 14)]]})
    res = await container.verify(instruction=RECALCULATED)
    assert [w.split(":")[0] for w in res.metadata["warnings"]] == ["OLD_ERRORS"] and not res.metadata["errors"], res.output
    write_book(container.output / "a.xlsx", {"S": [*rows, ["C", 7, ("=B4/0", "#DIV/0!")]]})
    res = await container.verify(instruction=RECALCULATED)
    assert res.metadata["errors"][0].startswith("FORMULA_ERROR") and res.metadata["errors"][0].endswith("1 problems: S!C4=#DIV/0!")


@pytest.mark.parametrize(
    "rows",
    [
        [["Mã", "Tiền", "Thuế"], *([f"A{i}", i, "=B2*2"] for i in range(2, 7))],
        [["Mã", "Ngày", "Tiền"], ["A", 46086, 5], ["B", 46087, 6]],
    ],
    ids=["same-formula", "date-serials"],
)
async def test_habits_of_the_source_workbook_are_not_reported(container, rows):
    write_book(container.files / "a.xlsx", {"S": rows})
    container.snapshot()
    write_book(container.output / "a.xlsx", {"S": [*rows, ["C", rows[-1][1], 1]]})
    assert not (await container.verify(instruction=RECALCULATED)).is_error


async def test_rows_and_keys_are_compared_with_the_source(container):
    (container.files / "a.csv").write_text("ma,tien\n0012,5\n0012,5\n0013,6\n0014,7\n", encoding="utf-8")
    (container.files / "b.csv").write_text("ma,tien\n0014,7\n", encoding="utf-8")
    container.snapshot()
    (container.output / "a.csv").write_text("ma,tien\n0012,5\n0012,5\n", encoding="utf-8")
    assert not (await container.verify()).is_error
    (container.output / "a.csv").write_text("ma,tien\n0012,5\n0013,6\n0013,6\n", encoding="utf-8")
    assert "DUPLICATE_ROWS" in (await container.verify()).output
    (container.output / "a.csv").write_text("ma,tien\n0013,6\n0014,7\n0014,7\n", encoding="utf-8")
    assert not (await container.verify()).is_error
    (container.output / "a.csv").unlink()
    (container.output / "a.json").write_text('{"12": 10, "13": 6}', encoding="utf-8")
    assert "ZEROS_LOST" in (await container.verify()).output


@pytest.mark.parametrize("value", ["None", "5.0"], ids=["none", "decimal"])
async def test_text_copied_from_the_source_is_not_reported(container, value):
    rows = f"ten,ghi_chu\nAn,{value}\nBình,{value}\n"
    (container.files / "a.csv").write_text(rows + "Cúc,x\n", encoding="utf-8")
    container.snapshot()
    (container.output / "a.csv").write_text(rows, encoding="utf-8")
    res = await container.verify()
    assert not res.is_error, res.output


@pytest.mark.parametrize(
    ("instruction", "content", "is_error"),
    [
        ("Ghi `/app/output/a.csv`, không ghi dòng tiêu đề.", "1,5000\n2,7000\n", False),
        ("Ghi `/app/output/a.csv`, không ghi dòng tiêu đề.", "1,5000\n2,7,000\n", True),
        ("File nguồn không có dòng tiêu đề. Ghi `/app/output/a.csv` gồm hai cột `stt`, `tien`.", "stt,tien\n1,5000\n", False),
        ("File nguồn không có dòng tiêu đề. Ghi `/app/output/a.csv`.", "1,5000\n2,7000\n", True),
    ],
    ids=["not-wanted", "not-wanted-uneven", "source-without", "missing"],
)
async def test_header_is_needed_unless_the_task_says_otherwise(container, instruction, content, is_error):
    (container.output / "a.csv").write_text(content, encoding="utf-8")
    res = await container.verify(instruction=instruction)
    assert res.is_error == is_error, res.output


REPORT = "Báo cáo\nma,tien\nA,5\nB,6\n".encode()


@pytest.mark.parametrize(
    ("instruction", "content", "code"),
    [
        ("Ghi `/app/output/a.csv`, mã hóa UTF-16.", "ma,ten\n1,Tâm\n".encode("utf-16"), None),
        ("File nguồn dùng mã TCVN3. Đọc kỹ quy định. Ghi `/app/output/a.csv`.", "ma,ten\n1,Tâm\n".encode("utf-16"), "NOT_UTF8"),
        ("Ghi `/app/output/a.json`, không có mục nào thì ghi `[]`.", b"[]", None),
        ("Ghi `/app/output/a.json`.", b"[]", "EMPTY_JSON"),
        ("Ghi `/app/output/a.csv`, tiền có 2 số lẻ.", b"ma,tien\nA,5.00\nB,6.00\n", None),
        ("Ghi `/app/output/a.csv`.", b"ma,tien\nA,5.00\nB,6.00\n", "DECIMAL_INTEGERS"),
        ("Ghi `/app/output/a.csv`: dòng 1 là tên báo cáo, dòng 2 là tiêu đề `ma,tien`.", REPORT, None),
        ("Bảng nguồn có tiêu đề ở dòng 2. Đọc kỹ quy định. Ghi `/app/output/a.csv` có tiêu đề `ma,tien`.", REPORT, "HEADER_DIFFERS"),
    ],
    ids=["encoding-asked", "encoding", "empty-list-asked", "empty-list", "decimals-asked", "decimals", "title-line-asked", "title-line"],
)
async def test_unusual_files_are_accepted_when_the_task_asks_for_them(container, instruction, content, code):
    name = re.search(r"/app/output/([\w.]+)", instruction)[1]
    (container.output / name).write_bytes(content)
    res = await container.verify(instruction=instruction)
    assert res.is_error == bool(code), res.output
    assert code is None or code in res.output


@pytest.mark.parametrize(
    ("sentence", "code"),
    [
        ("Đổi mọi công thức thành giá trị.", "FORMULAS_LOST"),
        ("Không được thay công thức bằng giá trị.", None),
        ("Chỉ lấy giá trị lớn nhất của mỗi nhóm.", None),
        ("Bỏ cột `Gấp đôi`.", "FORMULAS_LOST"),
        ("Không thêm hay xóa cột.", None),
        ("Bỏ số 0 ở đầu mã.", "ZEROS_LOST"),
        ("Không làm mất hay cắt số 0 ở đầu mã.", None),
        ("Không có số liệu thì để trống.", "EMPTY_FORMULA_CELLS"),
        ("Các ô này không được để trống.", None),
        ("Tiền ghi dạng chữ.", "NUMBERS_AS_TEXT"),
        ("Tiền không được lưu dưới dạng chữ.", None),
        ("Mã NV lưu dạng chữ.", None),
    ],
    ids=["formulas-to-values", "keep-formulas", "largest-value", "drop-column", "keep-columns", "drop-zeros", "keep-zeros", "blank-allowed", "blank-banned", "text-asked", "text-banned", "codes-as-text"],
)
def test_checks_are_skipped_only_when_the_task_asks_for_it(sentence, code):
    skipped = read_task(f"Lưu `/app/output/a.xlsx`. {sentence}", "")["skipped"]
    assert code in skipped if code else skipped == []


def test_wishes_are_told_apart_from_bans_and_sources():
    def read(text: str) -> dict[str, object]:
        return read_task(f"Lưu `/app/output/a.xlsx`, {text}.", "")

    assert read("thiếu thì ghi 0")["typed"] == ["0"] and read("không ghi 0")["typed"] == []
    assert read("thiếu thì ghi null")["allowed"] == ["null"] and read("không được để null")["allowed"] == []
    assert read("không có gì thì để file rỗng")["empty_files"] and not read("không được để file rỗng")["empty_files"]
    assert read("phân cách bằng dấu `;`")["delimiters"] == [";"] and read("ngăn cách bằng dấu phẩy")["delimiters"] == [","]
    assert read("tiền có 2 số lẻ")["decimals"] and not read("tiền không có phần thập phân")["decimals"]
    assert read("kết quả đặt ở sheet `Tổng`")["workbook"]["sheets"] == ["Tổng"]
    assert read("giá lấy ở sheet `Giá`, số lượng ở sheet `Hàng` của `/app/files/a.xlsx`")["workbook"]["sheets"] == []
    for wish, ban, rule in (
        ("tách từng sheet ra file riêng", "xuất đủ các sheet", "moved_sheets"),
        ("giữ lại các sheet cũ", "không cần giữ các sheet cũ", "keep_sheets"),
        ("bộ chấm tính lại công thức", "phần mềm không tính lại công thức", "recalculated"),
        ("lưu kèm giá trị đã tính", "không cần lưu giá trị đã tính", "stored"),
        ("tiền ghi dạng số", "tiền không ghi dạng số", "numbers"),
    ):
        assert read(wish)["workbook"][rule] and not read(ban)["workbook"][rule], rule


DAY = date(2026, 3, 5)
STAFF = "Lập `/app/output/a.xlsx` gồm đúng một sheet tên `Lương`, tiêu đề là hai cột `Mã NV`, `Thực lĩnh`. "


@pytest.mark.parametrize(
    ("instruction", "sheets", "code"),
    [
        pytest.param(STAFF, {"Lương": [["Mã NV", "Thực lĩnh"], ["01", 5000], ["02", 6000]]}, None, id="new-book"),
        pytest.param(STAFF, {"Sheet1": [["Mã NV", "Thực lĩnh"], ["01", 5000]]}, "SHEETS_DIFFER", id="sheet-name"),
        pytest.param(STAFF, {"Lương": [["Mã NV", "Tổng"], ["01", 5000]]}, "COLUMNS_MISSING", id="column-name"),
        pytest.param(STAFF, {"Lương": [["Mã NV", "Thực lĩnh"], ["01", "5000"], ["02", "6000"]]}, "NUMBERS_AS_TEXT", id="text-amounts"),
        pytest.param(STAFF, {"Lương": [["Mã NV", "Thực lĩnh"], ["01", "5.000.000 đ"], ["02", 1]]}, "NUMBERS_AS_TEXT", id="money-text"),
        pytest.param("Tiền ghi dạng chữ.", {"S": [["Mã", "Tiền"], ["01", "5.000.000 đ"], ["02", "1 đ"]]}, None, id="money-text-as-asked"),
        pytest.param("Lập `/app/output/a.xlsx`, giá lấy ở sheet `Giá`.", {"S": [["Mã", "Tiền"], ["01", 5]]}, None, id="sheet-of-the-source"),
        pytest.param("Tiền ghi dạng số.", {"S": [["ma_vach", "tien"], ["8934", 5], ["8935", 6]]}, None, id="codes-may-be-text"),
        pytest.param(
            "Cột A là mã NV, cột B là **số hiệu** của đơn ghi **dạng số**.",
            {"S": [["Mã NV", "Số hiệu đơn"], ["101", "105"], ["102", "255"]]}, "NUMBERS_AS_TEXT", id="codes-wanted-as-numbers",
        ),
        pytest.param("", {"S": [["ma", "so_luong"], ["A", "5"], ["B", "6"]]}, "NUMBERS_AS_TEXT", id="text-quantities"),
        pytest.param("Cột ngay là ngày thật.", {"S": [["ngay", "x"], ["05/03/2026", 1], ["06/03/2026", 2]]}, "DATES_AS_TEXT", id="text-dates"),
        pytest.param("", {"S": [["Ngày", "Tiền"], [DAY, 5], [DAY, 6]]}, None, id="real-dates"),
        pytest.param("", {"S": [["Ngày", "Tiền"], [46086, 5], [46087, 6]]}, "DATES_AS_NUMBERS", id="date-serials"),
        pytest.param("", {"S": [["Tiền", "Thuế"], [5, "=A2*2"]]}, "NO_RESULTS", id="no-stored-result"),
        pytest.param("", {"S": [["Tiền", "Thuế"], [5, ("=A2*2", 10)]]}, None, id="stored-result"),
        pytest.param(
            "Ô phải chứa giá trị (nếu dùng công thức thì lưu kèm giá trị đã tính).",
            {"S": [["Tiền", "Thuế"], [5, "=A2*2"]]}, "NO_RESULTS", id="stored-result-asked",
        ),
    ],
)
async def test_new_workbooks_follow_the_task(container, instruction, sheets, code):
    write_book(container.output / "a.xlsx", sheets)
    res = await container.verify(instruction=instruction)
    assert res.is_error == bool(code), res.output
    assert code is None or code in [problem.split(":")[0] for problem in res.metadata["errors"] + res.metadata["warnings"]]


async def test_dates_must_not_become_text(container):
    write_book(container.files / "a.xlsx", {"S": [["Ngày", "Tiền"], [DAY, 5], [DAY, 6]]})
    container.snapshot()
    write_book(container.output / "a.xlsx", {"S": [["Ngày", "Tiền"], ["05/03/2026", 5], [DAY, 6]]})
    assert "DATES_AS_TEXT" in (await container.verify(instruction=RECALCULATED)).output


async def test_copied_folders_are_checked_as_copies(container):
    source, copy = container.app / "chia_se", container.output / "chia_se"
    source.mkdir()
    for name, content in (("a.csv", "Hòa Bình;\n".encode("utf-16")), ("b.json", b"{,}"), ("c.txt", b"x"), ("d.txt", b"")):
        (source / name).write_bytes(content)
    container.snapshot()
    shutil.copytree(source, copy)
    instruction = "Chép tài liệu sang `/app/output/chia_se/`."
    res = await container.verify(instruction=instruction)
    assert not res.metadata["warnings"] and [e.split(":")[0] for e in res.metadata["errors"]] == [], res.output
    (copy / "c.txt").unlink()
    assert "FILES_MISSING" in (await container.verify(instruction=instruction)).output


async def test_copies_with_a_new_type_are_checked(container):
    (container.files / "a.dat").write_bytes(b"%PDF-1.4")
    container.snapshot()
    (container.output / "tep").mkdir()
    (container.output / "tep" / "a.pdf").write_bytes(b"%PDF-1.4")
    assert not (await container.verify()).is_error
    (container.output / "tep" / "a.pdf").rename(container.output / "tep" / "a.png")
    assert "WRONG_FORMAT" in (await container.verify()).output


@pytest.mark.parametrize(("words", "is_error"), [("Chuyển toàn bộ", True), ("Chép người đạt", False)], ids=["all", "some"])
async def test_files_that_keep_their_names_are_counted(container, words, is_error):
    (container.files / "cu").mkdir()
    for name in ("a.txt", "b.txt"):
        (container.files / "cu" / name).write_text("x", encoding="utf-8")
    container.snapshot()
    (container.output / "moi").mkdir()
    (container.output / "moi" / "a.txt").write_text("y", encoding="utf-8")
    instruction = f"{words} trong `/app/files/cu/`, lưu vào `/app/output/moi/` với cùng tên file."
    res = await container.verify(instruction=instruction)
    assert res.is_error == is_error and ("FILES_MISSING" in res.output) == is_error, res.output


async def test_empty_folder_named_in_the_task_is_reported(container):
    (container.output / "a.json").write_text('{"x": 1}', encoding="utf-8")
    res = await container.verify(instruction="Khôi phục vào `/app/output/khoi_phuc/<thu_muc>/`, ghi `/app/output/a.json`.")
    assert [w.split(":")[0] for w in res.metadata["warnings"]] == ["EMPTY_FOLDER"]


async def test_changes_in_any_source_folder_are_shown(container):
    folder = container.app / "ho_so"
    folder.mkdir()
    (folder / "a.txt").write_text("gốc", encoding="utf-8")
    container.snapshot()
    (container.app / "nhap.py").write_text("print(1)", encoding="utf-8")
    assert not (await container.verify()).is_error
    (folder / "b.txt").write_text("thừa", encoding="utf-8")
    res = await container.verify()
    assert res.metadata["warnings"][0].startswith("SOURCE_CHANGED: 1 source paths") and "nhap.py" not in res.output


def test_reader_never_fails():
    pieces = ["`/app/output/a.json`", "`/app/output/b.csv`", "{", "}", "[", "]", '"', "|", "\n", "```", ":", ",", "cột", "`x`", "`y`", "<", ">", "...",
              "| a | b |\n|---|---|\n", "| c |\n", "không sửa", "/app/files/", "ví dụ", "null", "YC-1", "hai", "1", "tiêu đề", "sheet", " ",
              "điền", "cột E", "E2:F5", "(dòng 2 tới 5)", "không đổi ô nào khác", "và", "đến", "sửa"]
    shuffle = random.Random(7)
    for _ in range(1500):
        text = "".join(shuffle.choice(pieces) for _ in range(shuffle.randrange(1, 60)))
        build_verify_command(read_task(text, text))


async def test_unreadable_task_does_not_stop_the_check(container, monkeypatch):
    def fail_on_instruction(instruction: str, summary: str) -> dict[str, object]:
        return read_task("", summary) if not instruction else {}["loi"]

    monkeypatch.setattr(verifier_module, "read_task", fail_on_instruction)
    (container.output / "a.json").write_text("{", encoding="utf-8")
    assert "INVALID_JSON" in (await container.verify(instruction="Ghi /app/output/a.json")).output


async def test_verifier_detects_nested_read_only_under_new_dir_and_mtime_preserved_edit(container):
    ro_nested = container.app / "custom" / "ro"
    container.snapshot()
    ro_nested.mkdir(parents=True)
    (ro_nested / "secret.txt").write_text("bad", encoding="utf-8")
    res = await container.verify(read_only_dirs=(str(ro_nested),))
    assert res.is_error, res.output
    assert any("READ_ONLY_CHANGED" in e and "custom" in e for e in res.metadata["errors"])

    src = container.files / "orig.txt"
    src.write_text("AAAA", encoding="utf-8")
    orig_stat = src.stat()
    (container.state / "snapshot.json").unlink(missing_ok=True)
    container.snapshot()
    src.write_text("BBBB", encoding="utf-8")
    os.utime(src, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
    res2 = await container.verify(read_only_dirs=(str(container.files),))
    assert res2.is_error, res2.output
    assert any("READ_ONLY_CHANGED" in e and "orig.txt" in e for e in res2.metadata["errors"])


def test_bootstrap_session_cookie_formats_without_secret_leak():
    from track2_harness.tools.bootstrap import PROBE_COMMAND

    assert "$'\\t'" not in PROBE_COMMAND
    assert "printf '\\t'" in PROBE_COMMAND

    raw_netscape = NO_GUI_SAMPLE.replace("GUI_TOKEN=0", "GUI_TOKEN=0\nSESSION_FMT=netscape")
    info_ns = parse_bootstrap_output(raw_netscape)
    assert info_ns.has_session_cookie is True
    assert "SESSION_FMT" not in info_ns.installed_tools
    assert "netscape jar -> curl -b /app/.session" in info_ns.raw_summary

    raw_kv = NO_GUI_SAMPLE.replace("GUI_TOKEN=0", "GUI_TOKEN=0\nSESSION_FMT=kv")
    info_kv = parse_bootstrap_output(raw_kv)
    assert info_kv.has_session_cookie is True
    assert "SESSION_FMT" not in info_kv.installed_tools
    assert 'raw key=value -> use -H "Cookie: $(cat /app/.session)", NEVER curl -b /app/.session' in info_kv.raw_summary

    raw_plain = NO_GUI_SAMPLE.replace("GUI_TOKEN=0", "GUI_TOKEN=0\nSESSION_FMT=raw")
    info_raw = parse_bootstrap_output(raw_plain)
    assert "SESSION_FMT" not in info_raw.installed_tools
    assert "NEVER curl -b /app/.session" in info_raw.raw_summary

    raw_none = NO_GUI_SAMPLE.replace("SESSION=1", "SESSION=0")
    info_none = parse_bootstrap_output(raw_none)
    assert info_none.has_session_cookie is False
    assert "session_cookie=False" in info_none.raw_summary


async def test_shell_deduplicates_only_large_successful_identical_outputs(mock_env):
    tool = ShellTool()
    big_a = "HEADER_A_" + ("line data 123\n" * 300)
    big_b = "HEADER_B_" + ("line data 123\n" * 300)
    small = "short identical output\n" * 20

    mock_env.when("cmd_a", ExecResult(stdout=big_a, stderr="", exit_code=0))
    mock_env.when("cmd_b", ExecResult(stdout=big_b, stderr="", exit_code=0))
    mock_env.when("cmd_err", ExecResult(stdout=big_a, stderr="", exit_code=1))
    mock_env.when("cmd_small", ExecResult(stdout=small, stderr="", exit_code=0))

    r1 = await tool.run(mock_env, "cmd_a 1")
    r2 = await tool.run(mock_env, "cmd_a 2")
    assert "DUPLICATE OUTPUT" not in r1.output
    assert "DUPLICATE OUTPUT" in r2.output
    assert r2.metadata["dedup_of_call"] == 1
    assert r2.metadata["dedup_original_path"] == r1.metadata["saved_path"]
    assert r1.metadata["saved_path"] in r2.output
    assert r2.metadata["saved_path"] in r2.output
    assert r2.metadata["original_chars"] == len(big_a.strip("\n"))
    assert r2.metadata["exit_code"] == 0
    assert r2.metadata["timed_out"] is False
    assert r2.metadata["output_kind"] == "text"
    assert "HEADER_A_" in r2.output
    assert not r2.is_error

    r3 = await tool.run(mock_env, "cmd_b")
    assert "DUPLICATE OUTPUT" not in r3.output
    assert "dedup_of_call" not in r3.metadata

    r4 = await tool.run(mock_env, "cmd_err")
    assert r4.is_error
    assert "DUPLICATE OUTPUT" not in r4.output

    s1 = await tool.run(mock_env, "cmd_small 1")
    s2 = await tool.run(mock_env, "cmd_small 2")
    assert "DUPLICATE OUTPUT" not in s1.output
    assert "DUPLICATE OUTPUT" not in s2.output


async def test_shell_warns_harder_when_output_keeps_repeating(mock_env):
    tool = ShellTool()
    page = "HEADER " + "line data 123\n" * 300
    mock_env.when("page", ExecResult(stdout=page, stderr="", exit_code=0))
    mock_env.when("other", ExecResult(stdout="x" * 20, stderr="", exit_code=0))
    runs = [await tool.run(mock_env, f"page {i}") for i in range(4)]
    assert [run.metadata["dedup_streak"] for run in runs] == [0, 1, 2, 3]
    assert ["[STOP:" in run.output for run in runs] == [False, False, True, True]
    assert all(run.output.count("[DUPLICATE OUTPUT:") == 1 for run in runs[1:])
    assert "HEADER" in runs[1].output and "HEADER" not in runs[2].output
    assert runs[0].metadata["saved_path"] in runs[3].output and len(runs[3].output) < 700

    assert (await tool.run(mock_env, "other")).metadata["dedup_streak"] == 0
    again = await tool.run(mock_env, "page 9")
    assert again.metadata["dedup_streak"] == 1 and "[STOP:" in again.output


FAILED_REQUESTS = {
    "empty_reply": ExecResult("curl: (52) Empty reply from server", "", 52),
    "silent": ExecResult("", "", 52),
    "no_host": ExecResult("curl: (6) Could not resolve host: erp.local", "", 6),
    "not_found": ExecResult("HTTP/1.1 404 Not Found\nServer: x\n\nkhông có", "", 0),
    "json": ExecResult('{"ok": false, "status": 404}', "", 0),
    "title": ExecResult("<title> 404 Trang không có\nxem lại", "", 0),
    "code_only": ExecResult("404", "", 0),
    "python": ExecResult("urllib.error.HTTPError: HTTP Error 404: NOT FOUND", "", 1),
}


@pytest.mark.parametrize("result", FAILED_REQUESTS.values(), ids=FAILED_REQUESTS.keys())
async def test_shell_stops_guessing_urls_after_three_failures(mock_env, result):
    tool = ShellTool()
    mock_env.when("/thu", result)
    mock_env.when("ls", ExecResult("a.txt", "", 0))
    mock_env.when("/that", ExecResult("<h1>Danh sách</h1>", "", 0))
    runs = [await tool.run(mock_env, command) for command in ("curl http://a.local/thu/1", "curl http://a.local/thu/2", "ls")]
    assert not any("[STOP:" in run.output for run in runs)
    third = await tool.run(mock_env, "curl http://a.local/thu/3")
    assert third.metadata["failed_requests"] == 3
    assert "[STOP: 3 web requests in a row failed" in third.output.splitlines()[0]
    assert third.is_error == (result.exit_code != 0)
    assert (await tool.run(mock_env, "curl http://a.local/that")).metadata["failed_requests"] == 0
    assert "[STOP:" not in (await tool.run(mock_env, "curl http://a.local/thu/4")).output


@pytest.mark.parametrize(
    ("command", "output"),
    [
        ("curl http://shop.local/sp", "Sản phẩm 404 | giá 404.000"),
        ("curl http://shop.local/sp", "Không tìm thấy hóa đơn nào quá hạn"),
        ("curl http://mail.local/thu?id=T-404", "<title> Thư T-404 - Hộp thư\nNội dung"),
        ("python3 -c \"from webdoc import get; print('status:', get('http://a.local/b').status)\"", "404 không có\nstatus: 200"),
        ("python3 -c \"from webdoc import send; ...\" # http://a.local/b", "HTTP 404 Not Found\n[send] POST http://a.local/b (x=1): ĐÃ LƯU, máy chủ trả 200. Trả lời: ok"),
        ("for u in a b; do curl -w '%{http_code}\n' $u; done", "200\n404"),
        ("cat /app/files/ghi_chu.txt", "HTTP/1.1 404 Not Found"),
        ("curl http://shop.local/nhat-ky", "GET /a HTTP/1.1 404 Not Found\n" * 400),
    ],
    ids=["number", "no_rows", "code_in_title", "webdoc_works", "send_works", "one_works", "file", "long_log"],
)
async def test_shell_does_not_count_normal_answers_as_failures(mock_env, command, output):
    tool = ShellTool()
    mock_env.when("", ExecResult(output, "", 0))
    runs = [await tool.run(mock_env, f"{command} # {i}") for i in range(4)]
    assert all(run.metadata.get("failed_requests", 0) == 0 for run in runs)


@pytest.mark.parametrize(
    ("command", "exit_code", "is_noted"),
    [
        ("libreoffice --headless --convert-to csv a.xlsx --outdir /tmp", 0, True),
        ("soffice --convert-to 'csv' a.xlsx", 0, True),
        ("subprocess.run(['soffice', '--convert-to', 'csv', 'a.xlsx'])", 0, True),
        ("soffice --convert-to csv missing.xlsx", 1, False),
        ("soffice --convert-to 'csv:Text - txt - csv (StarCalc):44,34,76' a.xlsx", 0, False),
        ("soffice --convert-to xlsx a.csv", 0, False),
        ("cat /tmp/a.csv", 0, False),
    ],
    ids=["plain", "quoted", "python", "failed", "with_options", "other_type", "no_export"],
)
async def test_shell_tells_how_to_export_every_sheet_in_utf8(mock_env, command, exit_code, is_noted):
    mock_env.when("", ExecResult("NV01,?H-110", "", exit_code))
    res = await ShellTool().run(mock_env, command)
    assert res.output.endswith("\nNV01,?H-110") and ("--convert-to 'csv:Text - txt - csv" in res.output) == is_noted


def test_bootstrap_says_which_hosts_only_open_in_the_gui():
    gui = parse_bootstrap_output(f"{BOOTSTRAP_SAMPLE}\ngui.local=8000\nmail.local=8080\n").raw_summary
    assert "GUI_ONLY" in gui and "gui_action" in gui
    assert "['shop.local', 'erp.local'] and every other host" in gui
    starting = parse_bootstrap_output(f"{BOOTSTRAP_SAMPLE}\ngui.local=8000\nerp.local=\n").raw_summary
    assert "hosts_without_open_port=['erp.local']" in starting and "['shop.local', 'mail.local'] and every" in starting
    for sample in (NO_GUI_SAMPLE, NO_GUI_SAMPLE.replace("X11_99=0", "X11_99=1"), BOOTSTRAP_SAMPLE.replace("===SERVICES===", "")):
        assert "GUI_ONLY" not in parse_bootstrap_output(sample).raw_summary


@pytest.mark.parametrize(
    ("left", "held"), [(120, True), (55, True), (35, False), (-20, False)],
    ids=["two-minutes", "just-enough", "too-late", "over"],
)
async def test_errors_are_accepted_when_there_is_no_time_to_fix_them(container, left, held):
    container.snapshot()
    started = time.time() - verifier_module.TIME_BUDGET_SEC + left
    os.utime(container.state / "snapshot.json", (started, started))
    (container.output / "a.json").write_text("{", encoding="utf-8")
    res = await container.verify()
    assert res.is_error == held
    assert "ERRORS:" in res.output and res.metadata["errors"][0].startswith("INVALID_JSON")
    assert ("VERIFY_ACCEPTED" in res.output) == ("OUT_OF_TIME" in res.output) == (not held)


BID_TASK = (
    "Sao chép các tài liệu hợp lệ trong `/app/files/` vào `/app/output/ho_so/<tên tệp>`. "
    "Ghi báo cáo `/app/output/answer.json`."
)


async def test_files_the_task_does_not_ask_for_are_reported(container):
    for name in ("a.pdf", "b.pdf"):
        (container.files / name).write_bytes(b"%PDF-1.4 " + name.encode())
    container.snapshot()
    (container.output / "ho_so").mkdir()
    shutil.copy(container.files / "a.pdf", container.output / "ho_so" / "giay_phep.pdf")
    (container.output / "answer.json").write_text('{"hop_le": ["A"]}', encoding="utf-8")
    res = await container.verify(instruction=BID_TASK)
    assert not res.is_error, res.output

    shutil.copy(container.files / "b.pdf", container.output / "b.pdf")
    (container.output / "thu_moi.pdf").write_bytes(b"%PDF-1.4 tai ve tu thu")
    res = await container.verify("Đã lưu /app/output/b.pdf và /app/output/thu_moi.pdf", instruction=BID_TASK)
    codes = [warning.split(":")[0] for warning in res.metadata["warnings"]]
    assert res.is_error and codes == ["UNREQUESTED_SOURCE_COPY", "UNREQUESTED_FILE"], res.output
    assert "b.pdf (= " in res.metadata["warnings"][0] and "thu_moi.pdf" in res.metadata["warnings"][1]
    assert not (await container.verify(instruction=BID_TASK)).is_error


@pytest.mark.parametrize(
    ("summary", "again"),
    [
        ("Ghi /app/output/answer.json. Đã xóa các file thừa (/app/output/thu.pdf, /app/output/anh.png)", True),
        ("Đã dọn file tạm:\n- /app/output/thu.pdf\n- /app/output/anh.png", False),
        ("Tệp đính kèm: /app/output/thu.pdf, /app/output/anh.png", True),
    ],
    ids=["removed-after-the-first-report", "removed-before-it", "only-named"],
)
async def test_removed_files_named_in_the_summary_are_not_missing(container, summary, again):
    (container.output / "answer.json").write_text('{"hop_le": ["A"]}', encoding="utf-8")
    (container.output / "ho_so").mkdir()
    (container.output / "ho_so" / "giay_phep.pdf").write_bytes(b"%PDF-1.4 giay phep")
    if again:
        (container.output / "thu.pdf").write_bytes(b"%PDF-1.4 thu")
        (container.output / "anh.png").write_bytes(b"\x89PNG anh")
        assert (await container.verify(summary, instruction=BID_TASK)).is_error
        (container.output / "thu.pdf").unlink()
        (container.output / "anh.png").unlink()
    res = await container.verify(summary, instruction=BID_TASK)
    assert not res.is_error and not res.metadata["errors"], res.output
    res = await container.verify("Đã ghi /app/output/bang_ke.csv", instruction=BID_TASK)
    assert res.is_error and "bang_ke.csv is named in the summary" in res.metadata["errors"][0]


async def test_a_copy_names_every_source_with_the_same_content(container):
    for name in ("hs_01.pdf", "hs_04.pdf", "hs_05.pdf"):
        (container.files / name).write_bytes(b"%PDF-1.4 " + (b"khac!" if name == "hs_05.pdf" else b"giong"))
    container.snapshot()
    (container.output / "ho_so").mkdir()
    shutil.copy(container.files / "hs_01.pdf", container.output / "ho_so" / "giay_phep.pdf")
    output = (await container.verify(instruction=BID_TASK)).output.replace("\\", "/")
    assert re.search(r"exact copy of \S*/hs_01\.pdf, \S*/hs_04\.pdf \(same content\)", output) and "hs_05" not in output


@pytest.mark.parametrize(
    "instruction",
    [
        "Lưu các tệp hợp lệ vào thư mục `/app/output/`.",
        "Sao chép nguyên tệp sang `/app/output/b.pdf`.",
        "Chép tệp vào `/app/output/<mã>.pdf`, ghi `/app/output/answer.json`.",
        "Mỗi hồ sơ nộp một tệp, ví dụ `/app/output/a.pdf`.",
        "Không cần ghi file nào vào `/app/output/`.",
        "",
    ],
    ids=["root", "path", "pattern", "example", "no_file", "no_task"],
)
async def test_copies_that_may_be_wanted_are_not_reported(container, instruction):
    (container.files / "b.pdf").write_bytes(b"%PDF-1.4 b")
    container.snapshot()
    shutil.copy(container.files / "b.pdf", container.output / "b.pdf")
    res = await container.verify(instruction=instruction)
    assert not any("UNREQUESTED" in warning for warning in res.metadata["warnings"]), res.output


async def test_changed_lines_are_shown_next_to_the_original(container):
    config, copy = container.app / "config", container.output / "config"
    config.mkdir()
    (container.files / "web.conf").write_text("khác\n", encoding="utf-8")
    (config / "web.conf").write_text("server {\n  listen 127.0.0.1:7443;\n  proxy_pass 127.0.0.1:7070;\n}\n", encoding="utf-8")
    (config / "a.env").write_text("PORT=1\nPOOL=5\nOLD=1\n", encoding="utf-8")
    (config / "b.env").write_text("PORT=1\r\n", encoding="utf-8", newline="")
    (config / "c.csv").write_text("ma,ten,tien\n" + "".join(f"{n},{'x' * 90},{n}00\n" for n in range(1, 21)), encoding="utf-8")
    (config / "d.txt").write_text("".join(f"dòng {n}\n" for n in range(30)), encoding="utf-8")
    container.snapshot()
    shutil.copytree(config, copy)
    for name, old, new in (("web.conf", r"7070|7443", "7171"), ("a.env", r"POOL=5\nOLD=1", "POOL=9"), ("c.csv", r",700\n", ",750\n"), ("d.txt", "dòng", "hàng")):
        text = (copy / name).read_text(encoding="utf-8")
        (copy / name).write_text(re.sub(old, new, text), encoding="utf-8")
    (copy / "b.env").write_text("PORT=1\n", encoding="utf-8", newline="")
    output = (await container.verify(instruction=f"Ghi cấu hình mới vào `{copy}/`.")).output.replace(str(container.app), "/app").replace("\\", "/")
    assert "2 lines changed from /app/config/web.conf:" in output and output.count("CHANGED_LINES: check every changed line") == 1
    assert "line 2: listen 127.0.0.1:7443; -> listen 127.0.0.1:7171;" in output and "line 3: proxy_pass 127.0.0.1:7070; -> " in output
    assert "line 2: POOL=5 -> POOL=9" in output and "removed: OLD=1" in output and "same lines as /app/config/b.env" in output
    assert "1 line changed from /app/config/c.csv:" in output and "x,700 -> ...x" in output and output.count("x,750") == 1
    assert "/app/config/d.txt" not in output


async def test_a_source_edited_in_place_shows_what_changed(container):
    (container.files / "a.env").write_text("PORT=1\nPOOL=5\n", encoding="utf-8")
    container.snapshot()
    (container.files / "a.env").write_text("PORT=1\nPOOL=7\n", encoding="utf-8")
    output = (await container.verify(instruction="Sửa trực tiếp file trong /app/files.")).output
    assert "EDITED_SOURCE_FILES=1" in output and "line 2: POOL=5 -> POOL=7" in output


@pytest.mark.parametrize(
    ("answer", "is_empty"),
    [
        ({"trung_lap": [], "giu_lai": []}, True),
        ({"da_duyet": [], "tu_choi": {}, "tong_tien": 0, "ghi_chu": " ", "khac": None}, True),
        ({"khach_hang": {"KH-1": {"ket_qua": ""}}}, True),
        ({"trung_lap": [], "giu_lai": ["a.txt"]}, False),
        ({"co_loi": False}, False),
        ({"tong": 0, "so_don": 3}, False),
    ],
    ids=["empty-lists", "blank-values", "nested-blank", "one-value", "false", "one-number"],
)
async def test_answers_without_any_value_are_questioned(container, answer, is_empty):
    instruction = "Ghi `/app/output/answer.json`. Không có trường hợp nào thì ghi `[]`."
    (container.files / "a.txt").write_text("x", encoding="utf-8")
    container.snapshot()
    (container.output / "answer.json").write_text(json.dumps(answer), encoding="utf-8")
    res = await container.verify(instruction=instruction)
    assert [w.split(":")[0] for w in res.metadata["warnings"]] == ["SUSPICIOUSLY_EMPTY_JSON"] * is_empty, res.output
    assert res.is_error == is_empty
    assert not (await container.verify(instruction=instruction)).is_error


async def test_blank_answer_and_numbered_files_from_the_task_are_accepted(container):
    instruction = (
        "Tách ra `/app/output/thang_01.csv` … `/app/output/thang_12.csv`. Ghi dòng bị loại vào `/app/output/answer.json`, "
        'không có dòng bị loại thì ghi `{"dong_loai": []}`.'
    )
    (container.files / "a.csv").write_text("ma\nA\n", encoding="utf-8")
    container.snapshot()
    (container.output / "answer.json").write_text('{"dong_loai": []}', encoding="utf-8")
    for month in ("01", "05", "12"):
        (container.output / f"thang_{month}.csv").write_text(f"ma\nB{month}\n", encoding="utf-8")
    assert not (await container.verify(instruction=instruction)).is_error
    (container.output / "nhap.csv").write_text("ma\nC\n", encoding="utf-8")
    res = await container.verify(instruction=instruction.replace("` … `", "`, `"))
    assert [w.split(":")[0] for w in res.metadata["warnings"]] == ["UNREQUESTED_FILE"], res.output


@pytest.mark.parametrize("source", ["nothing", "folder", "application"], ids=["nothing", "folder", "application"])
async def test_empty_answer_needs_something_to_read(container, source):
    container.snapshot()
    if source == "folder":
        (container.output / "da_sap_xep").mkdir()
        (container.output / "da_sap_xep" / "a.txt").write_text("x", encoding="utf-8")
    if source == "application":
        (container.app / ".session").write_text("session=x", encoding="utf-8")
    (container.output / "answer.json").write_text('{"giu_lai": []}', encoding="utf-8")
    res = await container.verify()
    assert res.is_error == (source != "nothing"), res.output

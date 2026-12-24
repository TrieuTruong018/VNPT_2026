from __future__ import annotations

import asyncio
import base64
import json
import os
import random
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import zipfile

import pytest

from track2_harness.protocols import (
    BootstrapperProtocol,
    ExecResult,
    ShellToolProtocol,
    VerifierToolProtocol,
)
from track2_harness.tools import verifier as verifier_module
from track2_harness.tools.bootstrap import PROBE_COMMAND, PROBE_PY, Bootstrapper, parse_bootstrap_output
from track2_harness.tools.shell import ShellTool, collapse_base64, looks_like_binary, looks_like_html
from track2_harness.tools.verifier import VERIFY_PY, OutputVerifier, build_verify_command, find_output_paths


def run_py(script: str, *args: object, path: str = "") -> ExecResult:
    proc = subprocess.run(
        [sys.executable, "-", *map(str, args)],
        input=script.encode("utf-8"),
        capture_output=True,
        timeout=60,
        env={**os.environ, "PYTHONUTF8": "1", "PATH": path},
    )
    return ExecResult(proc.stdout.decode("utf-8"), proc.stderr.decode("utf-8"), proc.returncode)


def run_probe(root, hosts=(), ports=()) -> ExecResult:
    app = root / "app"
    config = {
        "app": str(app),
        "output": str(app / "output"),
        "state": str(root / "state"),
        "sources": [str(app / "files")],
        "hosts": hosts,
        "ports": ports,
    }
    return run_py(PROBE_PY, json.dumps(config))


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
    for command in (PROBE_COMMAND, verify):
        assert len(command) + command.count('"') < 24_000
        assert command.isascii()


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
    for expected in ("anh/ (200 files", "+175 more files", "000.txt (2 KB)", "output/ (0 files", ".an (0 B)"):
        assert expected in info.files_tree
    assert "'hai  cách.txt'" in info.files_tree
    assert {"py:requests", "py:openpyxl", "py:pypdf"} <= info.installed_tools.keys()


@pytest.mark.parametrize(("folders", "files"), [(12, 25), (100, 0)])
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


async def test_shell_output_never_exceeds_limit(mock_env):
    text = "HEAD" + "x y " * 12_500 + "TAIL"
    mock_env.when("big", ExecResult(stdout=text, stderr="", exit_code=0))
    res = await ShellTool().run(mock_env, "big")
    assert len(res.output) <= 24_000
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
)
async def test_shell_timeout_is_reported_not_raised(mock_env, result):
    mock_env.when("slow", result)
    res = await ShellTool().run(mock_env, "slow")
    assert res.is_error and res.metadata["timed_out"] is True
    assert "TIMEOUT" in res.output.splitlines()[0]


@pytest.mark.parametrize("error", [ConnectionError("docker is gone"), RuntimeError("Docker compose command failed")])
async def test_shell_lets_infrastructure_errors_bubble(mock_env, error):
    mock_env.when("infra", raiser(error))
    with pytest.raises(type(error)):
        await ShellTool().run(mock_env, "infra")


@pytest.mark.parametrize(
    ("requested", "used"), [(0, 1), (-5, 1), (30, 30), (999, 180), ("45", 45), ("abc", 60), (None, 60)]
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
    for expected in ("Kho hàng", "Danh sách sản phẩm", "SP0000", "POST /duyet | csrf=t0ken ghi_chu", "<table><tr><td>"):
        assert expected in res.output
    assert res.output.count(res.metadata["saved_path"]) == 2
    assert "var secret" not in res.output

    mock_env.when("short", ExecResult(stdout=short_page, stderr="", exit_code=0))
    res = await ShellTool().run(mock_env, "curl short")
    assert res.metadata["output_kind"] == "text"
    assert short_page in res.output


async def test_shell_survives_malformed_html(mock_env):
    page = html_page(500).replace("<h1>", "<![endif <h1>") + "<![khong hop le" * 5
    mock_env.when("bad", ExecResult(stdout=page, stderr="", exit_code=0))
    res = await ShellTool().run(mock_env, "curl bad")
    assert res.metadata["output_kind"] == "html" and "Kho hàng" in res.output


def test_html_detection_ignores_other_long_text():
    assert looks_like_html("<div><span>a</span></div>\n" * 500)
    assert not looks_like_html(json.dumps([{"id": i, "note": "<b>x</b>"} for i in range(1000)]))
    assert not looks_like_html("<row><c><v>1</v></c></row>\n" * 500)
    assert not looks_like_html("def render():\n    return '<div>' + value + '</div>'  # build a cell\n" * 200)


def test_binary_detection_keeps_legacy_vietnamese_text():
    noise = random.Random(0).randbytes(30_000)
    assert looks_like_binary(noise.decode("utf-8", errors="replace"))
    assert looks_like_binary(("Cộng hòa xã hội " * 100).encode("utf-16").decode("utf-8", errors="replace"))
    assert not looks_like_binary(("C\ufffdng h\ufffda x\ufffd h\ufffdi\t1.970.000\r\n") * 200)


def test_base64_blocks_are_collapsed_but_hashes_are_kept():
    data = random.Random(1).randbytes(6_000)
    mail = f"Subject: Hóa đơn\n\n{base64.encodebytes(data).decode()}\n--boundary--"
    short = collapse_base64(mail)
    assert "Subject: Hóa đơn" in short and "--boundary--" in short and len(short) < 250
    inline = json.dumps({"image": base64.b64encode(data).decode(), "id": 7})
    assert len(collapse_base64(inline)) < 100 and '"id": 7' in collapse_base64(inline)
    hashes = "\n".join(f"{i:064x}" for i in range(50))
    assert collapse_base64(hashes) == hashes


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
    ],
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
    res = await ShellTool().run(LocalBash(), 'cat "$CURL_HOME/.curlrc"; x=ế; echo ${#x}; echo "BẢNG" | grep -ci "bảng"')
    assert res.output == "[exit_code=0]\nsilent\nshow-error\n1\n1"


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
    assert len(res.output) <= 24_000 and res.output.endswith("1000000")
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
    monkeypatch.setattr(verifier_module, "SOURCE_DIRS", (str(box.files),))
    mock_env.when(
        "VERIFY_OK", lambda cmd: run_py(VERIFY_PY, shlex.split(cmd.split("<<'PY'")[0])[2], path=box.path)
    )
    return box


def write_xlsx(path, cell_xml: str, shared: str = "", sheets: tuple[str, ...] = ("Bảng lương",)) -> None:
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg = "http://schemas.openxmlformats.org/package/2006"
    app = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{pkg}/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{app}.sheet.main+xml"/>'
        f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{app}.worksheet+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{pkg}/relationships">'
        f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'
        + "".join(f'<sheet name="{name}" sheetId="{i}" r:id="rId1"/>' for i, name in enumerate(sheets, 1))
        + "</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{pkg}/relationships">'
        f'<Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{main}"><sheetData><row r="1">{cell_xml}</row>'
        "</sheetData></worksheet>",
    }
    if shared:
        parts["xl/sharedStrings.xml"] = f'<sst xmlns="{main}"><si><t>{shared}</t></si></sst>'
    with zipfile.ZipFile(path, "w") as z:
        for name, content in parts.items():
            z.writestr(name, content)


async def test_output_verifier_reports_status(mock_env):
    mock_env.when("OUTPUT_FILES", ExecResult(stdout="OUTPUT_FILES=1\nVERIFY_OK", stderr="", exit_code=0))
    ok_res = await OutputVerifier().verify_outputs(mock_env, "all done")
    assert not ok_res.is_error
    assert ok_res.metadata["verified_ok"] is True

    mock_env.handlers.clear()
    mock_env.when("OUTPUT_FILES", ExecResult(stdout="ERRORS:\n ! FORMULA_ERROR: #REF!", stderr="", exit_code=2))
    bad_res = await OutputVerifier().verify_outputs(mock_env, "attempt")
    assert bad_res.is_error and "#REF!" in bad_res.output


@pytest.mark.parametrize(
    "result", [ExecResult("", "python3: not found", 127), raiser(RuntimeError("Command timed out after 100 seconds"))]
)
async def test_broken_checker_does_not_block_a_finished_task(mock_env, result):
    mock_env.when("OUTPUT_FILES", result)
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
    res = await container.verify()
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
)
async def test_verifier_rejects_broken_outputs(container, name, content, error):
    (container.output / name).write_bytes(content)
    res = await container.verify()
    assert res.is_error, res.output
    assert any(e.startswith(error) for e in res.metadata["errors"]), res.output
    assert "VERIFY_OK" not in res.output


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


@pytest.mark.parametrize(("content", "is_error"), [("{}", False), ("{", True)])
async def test_only_errors_hold_a_task_that_is_almost_out_of_time(container, content, is_error):
    container.snapshot()
    started = time.time() - 500
    os.utime(container.state / "snapshot.json", (started, started))
    (container.output / "a.json").write_text(content, encoding="utf-8")
    res = await container.verify()
    assert res.is_error == is_error
    assert bool(res.metadata["warnings"]) != is_error


async def test_always_confirm_shows_clean_results_once(container, mock_env):
    verifier = OutputVerifier(always_confirm=True)
    assert not (await verifier.verify_outputs(mock_env, "chỉ sửa trên web")).is_error
    (container.output / "a.txt").write_text("xong", encoding="utf-8")
    first, second = [await verifier.verify_outputs(mock_env, "xong") for _ in range(2)]
    assert first.is_error and not first.metadata["errors"] and not second.is_error


async def test_report_shows_what_was_produced(container):
    rows = "".join(f"DH{i},{i}000\n" for i in range(1, 41))
    (container.output / "a.csv").write_text("ma,tien\n" + rows, encoding="utf-8")
    data = {"tong": 3, "ds": [{"ma": "Á"}, {"ma": "B"}, {"ma": "C"}]}
    (container.output / "b.json").write_text(json.dumps(data), encoding="utf-8")
    (container.output / "c.txt").write_text("Kính gửi\nanh Bình\n", encoding="utf-8")
    res = await container.verify()
    assert not res.is_error
    for expected in ("40 rows below the header", "ma | tien", "DH1 | 1000", "... 37 more ...", "DH40 | 40000"):
        assert expected in res.output
    assert "anh Bình" in res.output
    assert '{tong: 3, ds: [{ma: "Á"}, {ma: "B"}, ... 3 items]}' in res.output


async def test_report_length_is_bounded(container):
    for i in range(60):
        (container.output / f"{'x' * 60}{i}.csv").write_text("a,b\n" + "1,2,3\n" * 50, encoding="utf-8")
    res = await container.verify()
    assert len(res.output) <= 10_000 and "finish_task" in res.output[-300:]


async def test_files_edited_in_place_are_checked_too(container):
    for name in ("cau_hinh.json", "khong_sua.json"):
        (container.files / name).write_text('{"port": 1,}', encoding="utf-8")
    container.snapshot()
    (container.files / "cau_hinh.json").write_text('{"port": 22,}', encoding="utf-8")
    res = await container.verify()
    assert "EDITED_SOURCE_FILES=1" in res.output
    assert len(res.metadata["errors"]) == 1 and res.metadata["errors"][0].startswith("INVALID_JSON")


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
        (SOURCE_CELLS, 1, "Phụ lục!A1: 5 -> (empty)", "SHEETS_LOST"),
        ('<c r="A1"><v>7</v></c>', 2, None, None),
    ],
)
async def test_workbook_is_compared_with_its_source(container, cells, sheets, expected, warning):
    names = ("Bảng lương", "Phụ lục")
    write_xlsx(container.files / "goc.xlsx", SOURCE_CELLS, shared="00123", sheets=names)
    container.snapshot()
    write_xlsx(container.output / "moi.xlsx", cells, shared="00123", sheets=names[:sheets])
    res = await container.verify()
    assert (expected or "OUTPUT_FILES=1") in res.output
    assert ("compared with" in res.output) == bool(expected)
    assert [w.split(":")[0] for w in res.metadata["warnings"]] == ([warning] if warning else [])


@pytest.mark.parametrize("error", ["#REF!", "#NAME?", "#VALUE!", "#DIV/0!", "#N/A", "Err:508"])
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
)
async def test_verifier_checks_formula_syntax_without_libreoffice(container, formula, problem):
    formula = formula.replace('"', "&quot;")
    write_xlsx(container.output / "x.xlsx", f'<c r="A1"><f>{formula}</f></c>')
    res = await container.verify()
    assert res.is_error == bool(problem), res.output
    assert problem is None or problem in res.output


@pytest.mark.parametrize(
    ("recalculated", "is_error"), [('t="e"><f>1/0</f><v>#DIV/0!</v>', True), ("><f>1/1</f><v>1</v>", False)]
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
    res = await container.verify()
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


async def test_verifier_reports_files_that_were_promised_but_not_written(container, monkeypatch):
    present, missing = container.output / "co.csv", container.output / "thieu.csv"
    present.write_text("a,b\n1,2\n", encoding="utf-8")
    monkeypatch.setattr(verifier_module, "find_output_paths", lambda *texts: [t for t in texts if t])
    assert not (await container.verify(summary=str(present))).is_error
    res = await container.verify(summary="", instruction=str(missing))
    assert res.is_error and res.metadata["errors"][0].startswith("MISSING_FILE")


async def test_verifier_detects_nested_read_only_under_new_dir_and_mtime_preserved_edit(container):
    # (a) Creating /app/custom/ro/secret.txt when /app/custom didn't exist at Turn 0
    ro_nested = container.app / "custom" / "ro"
    container.snapshot()
    ro_nested.mkdir(parents=True)
    (ro_nested / "secret.txt").write_text("bad", encoding="utf-8")
    res = await container.verify(read_only_dirs=(str(ro_nested),))
    assert res.is_error, res.output
    assert any("READ_ONLY_CHANGED" in e and "custom" in e for e in res.metadata["errors"])

    # (b) mtime-preserved same-size overwrite of a read-only file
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

    # netscape jar format -> curl -b
    raw_netscape = NO_GUI_SAMPLE.replace("GUI_TOKEN=0", "GUI_TOKEN=0\nSESSION_FMT=netscape")
    info_ns = parse_bootstrap_output(raw_netscape)
    assert info_ns.has_session_cookie is True
    assert "SESSION_FMT" not in info_ns.installed_tools
    assert "netscape jar -> curl -b /app/.session" in info_ns.raw_summary

    # kv format -> -H "Cookie: $(cat /app/.session)", NEVER curl -b
    raw_kv = NO_GUI_SAMPLE.replace("GUI_TOKEN=0", "GUI_TOKEN=0\nSESSION_FMT=kv")
    info_kv = parse_bootstrap_output(raw_kv)
    assert info_kv.has_session_cookie is True
    assert "SESSION_FMT" not in info_kv.installed_tools
    assert 'raw key=value -> use -H "Cookie: $(cat /app/.session)", NEVER curl -b /app/.session' in info_kv.raw_summary

    # raw format -> also header hint
    raw_plain = NO_GUI_SAMPLE.replace("GUI_TOKEN=0", "GUI_TOKEN=0\nSESSION_FMT=raw")
    info_raw = parse_bootstrap_output(raw_plain)
    assert "SESSION_FMT" not in info_raw.installed_tools
    assert "NEVER curl -b /app/.session" in info_raw.raw_summary

    # absent cookie
    raw_none = NO_GUI_SAMPLE.replace("SESSION=1", "SESSION=0")
    info_none = parse_bootstrap_output(raw_none)
    assert info_none.has_session_cookie is False
    assert "session_cookie=False" in info_none.raw_summary


async def test_shell_deduplicates_only_large_successful_identical_outputs(mock_env):
    tool = ShellTool()
    big_a = "HEADER_A_" + ("line data 123\n" * 300)
    big_b = "HEADER_B_" + ("line data 123\n" * 300)
    small = "short identical output\n" * 20  # < 3000 chars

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

    # Modified large output -> NOT deduplicated
    r3 = await tool.run(mock_env, "cmd_b")
    assert "DUPLICATE OUTPUT" not in r3.output
    assert "dedup_of_call" not in r3.metadata

    # Error exit_code -> NOT deduplicated
    r4 = await tool.run(mock_env, "cmd_err")
    assert r4.is_error
    assert "DUPLICATE OUTPUT" not in r4.output

    # Small output -> NOT deduplicated
    s1 = await tool.run(mock_env, "cmd_small 1")
    s2 = await tool.run(mock_env, "cmd_small 2")
    assert "DUPLICATE OUTPUT" not in s1.output
    assert "DUPLICATE OUTPUT" not in s2.output

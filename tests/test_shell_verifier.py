"""Starter unit tests for Bootstrapper, ShellTool, and OutputVerifier (Thanh Tâm)."""

from __future__ import annotations

from track2_harness.protocols import ExecResult
from track2_harness.tools.bootstrap import Bootstrapper, parse_bootstrap_output
from track2_harness.tools.shell import ShellTool
from track2_harness.tools.verifier import OutputVerifier


async def test_bootstrap_parses_http_and_x11(mock_env):
    sample = "\n".join(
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
        ]
    )
    mock_env.when("===CWD===", ExecResult(stdout=sample, stderr="", exit_code=0))
    info = await Bootstrapper().inspect(mock_env)
    assert info.gui_mode == "http"
    assert info.has_session_cookie is True
    assert info.installed_tools["pdftotext"] is True
    assert info.installed_tools["py:requests"] is False

    x11 = parse_bootstrap_output(sample.replace("GUI_TOKEN=1", "GUI_TOKEN=0").replace("X11_99=0", "X11_99=1"))
    assert x11.gui_mode == "x11"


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

    empty = await tool.run(mock_env, "   ")
    assert empty.is_error


async def test_output_verifier_reports_status(mock_env):
    verifier = OutputVerifier()
    mock_env.when("OUTPUT_FILES", ExecResult(stdout="OUTPUT_FILES=1\n - /app/output/answer.json (42 bytes)\nVERIFY_OK", stderr="", exit_code=0))
    ok_res = await verifier.verify_outputs(mock_env, "all done")
    assert not ok_res.is_error
    assert ok_res.metadata["verified_ok"] is True

    mock_env.when("INVALID_JSON", ExecResult(stdout="ERRORS:\n ! INVALID_JSON", stderr="", exit_code=2))
    verifier_fail = OutputVerifier()
    mock_env.handlers.clear()
    mock_env.when("OUTPUT_FILES", ExecResult(stdout="ERRORS:\n ! INVALID_JSON", stderr="", exit_code=2))
    bad_res = await verifier_fail.verify_outputs(mock_env, "attempt")
    assert bad_res.is_error

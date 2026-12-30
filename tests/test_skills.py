"""Unit & runtime regression tests for Track 2 (2026) prompt and all 6 L3 skills (Phú Triệu)."""

from __future__ import annotations

import ast
import pathlib
import re
import subprocess
import sys
import types
import zipfile

import pytest

from track2_harness.prompts import BASE_SYSTEM_PROMPT, build_initial_user_prompt
from track2_harness.protocols import BootstrapInfo
from track2_harness.tools.skills import SkillStore, build_load_skill_spec

EXPECTED_SKILLS = [
    "excel_libreoffice",
    "gui_navigation",
    "handwriting_and_stamps",
    "pdf_vietnamese_legacy",
    "policy_compliance_audit",
    "web_cookie_erp",
]

_CODE_BLOCK_RE = re.compile(r"```([a-zA-Z0-9_-]*)\n(.*?)```", re.DOTALL)
_WINDOWS_PATH_RE = re.compile(r"[A-Za-z]:\\")
_FORBIDDEN_INSTALL_RE = re.compile(r"\b(?:pip3?\s+install|apt-get)\b", re.IGNORECASE)


def _extract_python_blocks(markdown: str) -> list[str]:
    return [code for lang, code in _CODE_BLOCK_RE.findall(markdown) if lang.lower() in ("python", "py")]


# 1. Skill Loader tests
def test_skill_store_lists_all_six_skills_and_rejects_traversal(tmp_path: pathlib.Path, monkeypatch):
    store = SkillStore()
    names = store.list_skills()
    assert names == EXPECTED_SKILLS

    spec = build_load_skill_spec(names)
    assert spec.name == "load_skill"
    assert spec.parameters["properties"]["name"]["enum"] == EXPECTED_SKILLS

    for bad_name in ("", "   ", "README", "../secret", "..\\secret", "sub/skill", r"sub\skill", "nonexistent_skill"):
        res = store.load_skill(bad_name)
        assert res.is_error, f"Expected error for invalid skill name: {bad_name}"

    # Symlink / resolved-path escape guard must block paths outside skills_dir
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    demo_file = skills_dir / "demo.md"
    demo_file.write_text("# Demo", encoding="utf-8")
    outside_file = tmp_path / "outside.md"
    outside_file.write_text("# Secret", encoding="utf-8")
    custom_store = SkillStore(skills_dir)

    orig_resolve = pathlib.Path.resolve

    def _escaped_resolve(self: pathlib.Path, *args, **kwargs):
        if self == demo_file:
            return orig_resolve(outside_file, *args, **kwargs)
        return orig_resolve(self, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(pathlib.Path, "resolve", _escaped_resolve)
        sym_res = custom_store.load_skill("demo")
        assert sym_res.is_error and "Invalid skill path" in sym_res.output

    # Read error (OSError) must return ToolResult(is_error=True) instead of crashing
    def _boom(self, *args, **kwargs):
        raise OSError("permission denied")

    monkeypatch.setattr(pathlib.Path, "read_text", _boom)
    err_res = custom_store.load_skill("demo")
    assert err_res.is_error and "Failed to read skill" in err_res.output


# 2. Skill Quality & AST syntax tests
@pytest.mark.parametrize(
    "skill_name,required_keyword",
    [
        ("web_cookie_erp", "in_reply_to"),
        ("excel_libreoffice", "libreoffice --headless"),
        ("pdf_vietnamese_legacy", "pdftotext"),
        ("handwriting_and_stamps", "red_stamp"),
        ("gui_navigation", "WARN: screen unchanged"),
        ("policy_compliance_audit", "NOT MET"),
    ],
)
def test_each_l3_skill_meets_skillsbench_and_syntax_rules(skill_name: str, required_keyword: str):
    store = SkillStore()
    res = store.load_skill(skill_name)
    assert not res.is_error
    text = res.output

    assert required_keyword in text
    if skill_name != "gui_navigation":
        assert len(text) < 2450, f"{skill_name} too long: {len(text)} chars"
        # Strict < 600-token budget (conservative 3.8 chars/token for Vietnamese + Python)
        assert len(text.split()) < 420, f"{skill_name} word count too high: {len(text.split())}"
    else:
        assert len(text) < 2600, f"{skill_name} too long: {len(text)} chars"
    assert len(text.splitlines()) <= 60, f"{skill_name} has too many lines"
    assert not _WINDOWS_PATH_RE.search(text), f"{skill_name} contains a Windows path"

    blocks = _CODE_BLOCK_RE.findall(text)
    assert len(blocks) >= 1, f"{skill_name} must contain at least one code block"
    for lang, code in blocks:
        assert not _FORBIDDEN_INSTALL_RE.search(code), (
            f"{skill_name} contains forbidden pip install / apt-get inside a fenced code block"
        )
        if lang.lower() in ("python", "py"):
            ast.parse(code, filename=f"{skill_name}.md")

    assert res.metadata["skill"] == skill_name
    assert res.metadata["chars"] == len(text)


# 3. PDF / Legacy Vietnamese runtime regression tests (Issue #6)
def test_pdf_vietnamese_legacy_runtime_decoders():
    res = SkillStore().load_skill("pdf_vietnamese_legacy")
    assert not res.is_error
    # Soft-hyphen must be escaped as \xad in source rather than raw U+00AD
    assert "\xad" not in res.output
    assert r"\xad" in res.output

    py_blocks = _extract_python_blocks(res.output)
    assert py_blocks
    ns: dict[str, object] = {}
    exec(compile(py_blocks[0], "pdf_vietnamese_legacy.md", "exec"), ns)
    decode_legacy = ns["decode_legacy"]
    assert callable(decode_legacy)

    # Full TCVN3 sample from Leader's Issue #6
    tcvn3_raw = "TiÕng ViÖt - C«ng ty Hµ Néi".encode("latin-1")
    assert decode_legacy(tcvn3_raw) == "Tiếng Việt - Công ty Hà Nội"
    assert decode_legacy(tcvn3_raw, encoding="tcvn3") == "Tiếng Việt - Công ty Hà Nội"

    # UTF-8 with BOM (utf-8-sig) & plain UTF-8
    assert decode_legacy("\ufeffTiếng Việt".encode("utf-8"), encoding="utf-8-sig") == "Tiếng Việt"
    assert decode_legacy("Tiếng Việt".encode("utf-8"), encoding="utf-8") == "Tiếng Việt"

    # Explicit CP1258 (combining tone marks -> NFC)
    cp1258_raw = "Ti\u00ea\u0301ng Vi\u00ea\u0323t".encode("cp1258")
    assert decode_legacy(cp1258_raw, encoding="cp1258") == "Tiếng Việt"

    # Custom hex_table mapping
    assert decode_legacy(b"\x01\x02", hex_table={1: "Ă", 2: "Đ"}) == "ĂĐ"

    # Unsupported encoding must raise ValueError
    with pytest.raises(ValueError):
        decode_legacy(b"abc", encoding="unknown")


# 4. Web Cookie ERP runtime regression tests (webdoc + crawl_json + anti-404)
def test_web_cookie_erp_webdoc_crawl_json_and_anti_404(monkeypatch):
    res = SkillStore().load_skill("web_cookie_erp")
    assert not res.is_error
    assert "from webdoc import get, rows, send" in res.output
    assert "404" in res.output and "401/403" in res.output
    assert "/assets/app.js" in res.output and "nextOffset" in res.output
    assert "KHONG_DU_DU_LIEU" in res.output and "g=0" in res.output and "in_reply_to" in res.output
    assert "t.forms" in res.output and "/tmp/" in res.output and "inspect_image" in res.output
    assert len(res.output) < 2200  # comfortably under 600 real tokens (~480-550 tok)

    # Mock webdoc module for runtime execution of crawl_json
    class _FakeResp:
        def __init__(self, status: int, data):
            self.status = status
            self.json = data

    pages = {
        "/api/orders?offset=0&limit=2": _FakeResp(
            200,
            {"warnings": ["rate_hint"], "orders": [{"id": 1}, {"id": 2}], "nextOffset": 2, "total": 5},
        ),
        "/api/orders?offset=2&limit=2": _FakeResp(200, {"orders": [{"id": 3}, {"id": 4}], "nextOffset": 4, "total": 5}),
        "/api/orders?offset=4&limit=2": _FakeResp(200, {"orders": [{"id": 5}], "nextOffset": None, "total": 5}),
        "/api/missing?offset=0&limit=50": _FakeResp(404, None),
        "/api/unauth?offset=0&limit=50": _FakeResp(401, {"error": "unauthorized"}),
        "/api/forbidden?offset=0&limit=50": _FakeResp(403, {"error": "forbidden"}),
        "/api/boom?offset=0&limit=50": _FakeResp(500, {"error": "server error"}),
        "/api/plain?offset=0&limit=50": _FakeResp(200, [{"a": 1}, {"a": 2}]),
    }
    calls: list[str] = []

    def _fake_get(url: str):
        calls.append(url)
        return pages.get(url, _FakeResp(404, None))

    fake_webdoc = types.SimpleNamespace(get=_fake_get, rows=lambda u: [], send=lambda *a, **kw: None)
    monkeypatch.setitem(sys.modules, "webdoc", fake_webdoc)

    py_blocks = _extract_python_blocks(res.output)
    assert py_blocks
    ns: dict[str, object] = {}
    exec(compile(py_blocks[0], "web_cookie_erp.md", "exec"), ns)
    crawl_json = ns["crawl_json"]
    assert callable(crawl_json)

    # Skips 'warnings' list automatically and also supports explicit items_key
    assert crawl_json("/api/orders", limit=2) == [{"id": 1}, {"id": 2}, {"id": 3}, {"id": 4}, {"id": 5}]
    assert crawl_json("/api/orders", limit=2, items_key="orders") == [
        {"id": 1},
        {"id": 2},
        {"id": 3},
        {"id": 4},
        {"id": 5},
    ]
    assert crawl_json("/api/plain") == [{"a": 1}, {"a": 2}]
    # 404 URL MUST stop immediately after 1 call (zero repeated 404 loops)
    calls.clear()
    assert crawl_json("/api/missing") == []
    assert calls == ["/api/missing?offset=0&limit=50"]
    # 401/403/500 MUST raise RuntimeError instead of silently reading error JSON
    for err_url, code in (("/api/unauth", "401"), ("/api/forbidden", "403"), ("/api/boom", "500")):
        with pytest.raises(RuntimeError, match=code):
            crawl_json(err_url)


# 5. Excel (openpyxl offline + LibreOffice all-sheet UTF-8 CSV) + GUI + Policy runtime tests
def test_excel_libreoffice_openpyxl_and_all_sheet_csv(tmp_path: pathlib.Path, monkeypatch):
    res = SkillStore().load_skill("excel_libreoffice")
    assert not res.is_error
    assert "openpyxl" in res.output and "workbook_outline" in res.output
    assert "StarCalc" in res.output and "/tmp/result-*.csv" in res.output
    assert "NAME\\?|N/A|NUM!|NULL!" in res.output
    assert "data_only=True" in res.output and "mọi sheet" in res.output
    assert len(res.output) < 1750  # comfortably under 600 tokens

    # Ensure openpyxl is importable (fallback to vendored offline wheels in track2_harness/vendor/wheels)
    try:
        import openpyxl  # type: ignore
    except ImportError:
        wheels_dir = pathlib.Path(__file__).resolve().parent.parent / "track2_harness" / "vendor" / "wheels"
        unpacked = tmp_path / "pylibs"
        unpacked.mkdir()
        for whl in wheels_dir.glob("*.whl"):
            with zipfile.ZipFile(whl) as zf:
                zf.extractall(unpacked)
        monkeypatch.syspath_prepend(str(unpacked))
        import openpyxl  # type: ignore

    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "TongHop"
    ws1.append(["Tên", "Số lượng"])
    ws1.append(["Nguyễn Văn A", 42])
    ws2 = wb.create_sheet("ChiTiet")
    ws2.append(["Tab 2 OK"])
    xlsx_path = tmp_path / "sample.xlsx"
    wb.save(xlsx_path)

    py_blocks = _extract_python_blocks(res.output)
    assert py_blocks
    ns: dict[str, object] = {}
    exec(compile(py_blocks[0], "excel_libreoffice.md", "exec"), ns)
    read_all_sheets = ns["read_all_sheets"]
    assert callable(read_all_sheets)
    sheets = read_all_sheets(str(xlsx_path))
    assert sheets["TongHop"] == [["Tên", "Số lượng"], ["Nguyễn Văn A", 42]]
    assert sheets["ChiTiet"] == [["Tab 2 OK"]]


def test_gui_handwriting_and_policy_skills_runtime_and_guardrails(monkeypatch):
    # gui_navigation.md is untouched (owned by Issue #39); verify existing guardrails still pass
    gui_text = SkillStore().load_skill("gui_navigation").output
    assert "crop_box" in gui_text and "pixel" in gui_text
    assert "WARN: screen unchanged" in gui_text
    assert "WARN: screen returned to state" in gui_text
    assert "WARN: oscillation loop" in gui_text
    assert "curl *.local" in gui_text and "curl http://gui.local:8000" in gui_text
    assert "BẮT BUỘC" in gui_text and "bypass" in gui_text
    assert "gỡ khỏi bảng kết quả" in gui_text
    assert "xdotool type" in gui_text
    assert "clear_and_type" in gui_text and "triple_click" in gui_text
    assert "<12K" in gui_text and "Working Memory" in gui_text

    # handwriting_and_stamps.md: PageReader + independent 2-pass digits vs words + Decimal ROUND_HALF_UP
    hw_text = SkillStore().load_skill("handwriting_and_stamps").output
    assert "PageReader" in hw_text and "SỬA THÀNH" in hw_text and "HỦY" in hw_text
    assert "pdftoppm" in hw_text and "red_stamp" in hw_text
    assert "2 lần đọc độc lập" in hw_text and "so_bang_so" in hw_text and "so_bang_chu" in hw_text
    assert "crop_box" in hw_text and "ROUND_HALF_UP" in hw_text
    hw_ns: dict[str, object] = {}
    exec(compile(_extract_python_blocks(hw_text)[0], "handwriting_and_stamps.md", "exec"), hw_ns)
    assert hw_ns["reconcile_invoice_total"]([(2, 10000), (3, 5000)], vat_rate=0.1) == 38500
    # Half-up check: 15 * 1.1 = 16.5 -> ROUND_HALF_UP must give 17 (not banker's round 16)
    assert hw_ns["reconcile_invoice_total"]([(1, 15)], vat_rate="0.1") == 17
    assert hw_ns["reconcile_invoice_total"]([(1, 25)], vat_rate="0.1") == 28

    # policy_compliance_audit.md: PinnedFacts + vnparse/doctext facade + ID->label->reason + 2-sided checks + zero/False require_fields + verify_write
    from track2_harness.tools import doctext as _doctext_mod

    policy_text = SkillStore().load_skill("policy_compliance_audit").output
    assert "RubricRefine" in policy_text and "Code-as-Auditor" in policy_text
    assert "PinnedFacts" in policy_text and "MET" in policy_text and "NOT MET" in policy_text
    assert "KHONG_DU_DU_LIEU" in policy_text
    assert "/tmp/facts.json" in policy_text and "SUSPICIOUSLY_EMPTY_JSON" in policy_text
    assert "vnparse" in policy_text and "doctext" in policy_text and "ID → nhãn → lý do" in policy_text
    assert "2 vế so sánh" in policy_text and "thứ tự ưu tiên" in policy_text
    assert "[:10]" not in policy_text  # P0 #3: no contradictory inline parse_date[:10]

    # Simulate container without top-level vnparse, falling back to doctext
    monkeypatch.setitem(sys.modules, "doctext", _doctext_mod)
    monkeypatch.delitem(sys.modules, "vnparse", raising=False)
    py_blocks = _extract_python_blocks(policy_text)
    ns: dict[str, object] = {}
    exec(compile(py_blocks[0], "policy_compliance_audit.md", "exec"), ns)
    require_fields = ns["require_fields"]
    has_overlap = ns["has_overlap"]
    evaluate_checks = ns["evaluate_checks"]
    assert_compliant = ns["assert_compliant"]
    verify_write = ns["verify_write"]
    assert ns["vnparse"].parse_date("31/12/2026").year == 2026

    # P0 #3: 0, 0.0, False are valid non-empty values and MUST NOT be flagged missing
    assert require_fields([{"id": "1", "amount": 0, "rate": 0.0, "active": False}], ["id", "amount", "rate", "active"]) == (True, [])
    assert require_fields([{"id": "1", "amount": "100"}], ["id", "amount"]) == (True, [])
    assert require_fields(
        [{"id": "R1", "amount": "100"}, {"id": "R2", "amount": ""}], ["id", "amount"]
    ) == (False, [("R2", ["amount"])])
    assert require_fields([{"id": "1", "amount": None}], ["id", "amount"]) == (False, [("1", ["amount"])])
    assert require_fields([{"id": "1"}], ["id", "discount"]) == (False, [("1", ["discount"])])
    assert require_fields([], ["id"]) == (False, [("*", ["id"])])
    assert has_overlap([("09:00", "10:00"), ("10:00", "11:00")]) is False
    assert has_overlap([("09:00", "10:30"), ("10:00", "11:00")]) is True
    assert evaluate_checks({"date": "MET", "stamp": "MET"}) == (True, [])
    assert_compliant({"date": "MET", "stamp": "MET"})
    ok, blockers = evaluate_checks({"date": "MET", "stamp": "NOT MET"})
    assert ok is False and "stamp=NOT MET" in blockers
    with pytest.raises(ValueError, match="stamp=NOT MET"):
        assert_compliant({"date": "MET", "stamp": "NOT MET"})

    opt_check = subprocess.run(
        [
            sys.executable,
            "-O",
            "-c",
            "import sys, types; sys.modules['vnparse']=types.SimpleNamespace()\n"
            + py_blocks[0]
            + '\nassert_compliant({"stamp": "NOT MET"})',
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert opt_check.returncode != 0 and "ValueError" in opt_check.stderr

    exp = {"to": "a@x.vn", "in_reply_to": "m1"}
    assert verify_write(lambda: {"to": "a@x.vn", "in_reply_to": "m1"}, exp) == []
    assert verify_write(lambda: {"to": "b@x.vn"}, exp) == ["to", "in_reply_to"]
    assert verify_write(lambda: None, {"id": 1}) == ["id"]
    # P0 #3: fetch() returning None with exp={} MUST report failure, never []
    assert verify_write(lambda: None, {}) == ["<fetch_failed>"]
    assert verify_write(lambda: {}, {"err": None}) == ["err"]
    assert verify_write(lambda: {"err": None}, {"err": None}) == []


def test_pdf_batch_extract_dir_and_web_anti_hallucination_rules(tmp_path: pathlib.Path, monkeypatch):
    web_text = SkillStore().load_skill("web_cookie_erp").output
    assert "khớp 100%" in web_text and "KHONG_DU_DU_LIEU" in web_text

    pdf_text = SkillStore().load_skill("pdf_vietnamese_legacy").output
    assert "PageReader" in pdf_text
    py_blocks = _extract_python_blocks(pdf_text)
    ns: dict[str, object] = {}
    exec(compile(py_blocks[0], "pdf_vietnamese_legacy.md", "exec"), ns)
    batch_extract_dir = ns["batch_extract_dir"]
    assert callable(batch_extract_dir)

    src, out = tmp_path / "src", tmp_path / "out"
    (src / "a").mkdir(parents=True)
    (src / "note.txt").write_text("Quy chế kiểm kho 2026", encoding="utf-8")
    (src / "a" / "b.txt").write_text("File trong thu muc a", encoding="utf-8")
    (src / "a__b.txt").write_text("File ten a__b o goc", encoding="utf-8")
    (src / "hang.pdf").write_bytes(b"%PDF-1.4")
    (src / "bad.pdf").write_bytes(b"%PDF-1.4")
    (src / "corrupt.docx").write_bytes(b"not-a-zip")
    # Pre-seed stale .txt outputs to verify P1 #3 removes stale files on extraction failure
    out.mkdir(parents=True, exist_ok=True)
    stale_pdf_txt = out / "bad.pdf.txt"
    stale_pdf_txt.write_text("STALE_OLD_CONTENT", encoding="utf-8")
    stale_docx_txt = out / "corrupt.docx.txt"
    stale_docx_txt.write_text("STALE_DOCX_CONTENT", encoding="utf-8")
    docx_path = src / "report.docx"
    with zipfile.ZipFile(docx_path, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:t>Hồ sơ dự thầu A</w:t></w:p></w:body></w:document>',
        )

    def _fake_pdf_run(cmd, capture_output=True, text=True, timeout=20):
        if cmd[2].endswith("hang.pdf"):
            raise subprocess.TimeoutExpired(cmd, timeout)
        return subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr="corrupt")

    monkeypatch.setattr(ns["subprocess"], "run", _fake_pdf_run)

    extracted = batch_extract_dir(str(src), str(out), timeout=5)
    by_rel = {pathlib.Path(r["path"]).relative_to(src).as_posix(): r for r in extracted}
    assert by_rel["note.txt"]["needs_vision"] is False and by_rel["note.txt"]["extraction_failed"] is False
    assert by_rel["report.docx"]["needs_vision"] is False and by_rel["report.docx"]["extraction_failed"] is False
    assert pathlib.Path(by_rel["note.txt"]["txt"]).read_text(encoding="utf-8") == "Quy chế kiểm kho 2026"
    assert "Hồ sơ dự thầu A" in pathlib.Path(by_rel["report.docx"]["txt"]).read_text(encoding="utf-8")
    # Zero collision between a/b.txt and a__b.txt
    assert by_rel["a/b.txt"]["txt"] != by_rel["a__b.txt"]["txt"]
    assert pathlib.Path(by_rel["a/b.txt"]["txt"]).read_text(encoding="utf-8") == "File trong thu muc a"
    assert pathlib.Path(by_rel["a__b.txt"]["txt"]).read_text(encoding="utf-8") == "File ten a__b o goc"
    # Timeout & non-zero returncode isolated per file; stale .txt removed & txt=""
    assert by_rel["hang.pdf"]["rc"] == -1 and "TimeoutExpired" in by_rel["hang.pdf"]["err"]
    assert by_rel["hang.pdf"]["extraction_failed"] is True and by_rel["hang.pdf"]["needs_vision"] is True
    assert by_rel["hang.pdf"]["txt"] == ""
    assert by_rel["bad.pdf"]["rc"] == 1 and by_rel["bad.pdf"]["extraction_failed"] is True
    assert by_rel["bad.pdf"]["needs_vision"] is True and by_rel["bad.pdf"]["txt"] == ""
    assert not stale_pdf_txt.exists()
    # Corrupt DOCX: extraction_failed=True, needs_vision=False, stale .txt removed
    assert by_rel["corrupt.docx"]["extraction_failed"] is True
    assert by_rel["corrupt.docx"]["needs_vision"] is False
    assert by_rel["corrupt.docx"]["txt"] == ""
    assert not stale_docx_txt.exists()


def test_initial_prompt_includes_coding_first_bootstrap_and_all_skills():
    info = BootstrapInfo(
        cwd="/app",
        files_tree="/app/files/policy.pdf",
        has_session_cookie=True,
        has_gui_token=False,
        has_x11_display=False,
        gui_mode="none",
        reachable_services=("shop.local",),
        installed_tools={"pdftotext": True},
        raw_summary="cwd=/app | gui_mode=none",
    )
    prompt = build_initial_user_prompt("Đọc báo cáo", info, EXPECTED_SKILLS)
    assert "Coding-First" in BASE_SYSTEM_PROMPT
    assert "0..1000" in BASE_SYSTEM_PROMPT
    assert "load_skill" in BASE_SYSTEM_PROMPT
    assert "finish_task" in BASE_SYSTEM_PROMPT
    assert "pip install" in BASE_SYSTEM_PROMPT and "apt-get" in BASE_SYSTEM_PROMPT
    assert "TUYỆT ĐỐI KHÔNG" in BASE_SYSTEM_PROMPT
    # PR #36 alignment: webdoc, PageReader, PinnedFacts, workbook_outline, anti-404, supersede, early output
    assert "from webdoc import get, rows, send" in BASE_SYSTEM_PROMPT
    assert "404" in BASE_SYSTEM_PROMPT and "401/403" in BASE_SYSTEM_PROMPT
    assert "PageReader" in BASE_SYSTEM_PROMPT and "PinnedFacts" in BASE_SYSTEM_PROMPT
    assert "workbook_outline" in BASE_SYSTEM_PROMPT
    assert "SỬA THÀNH" in BASE_SYSTEM_PROMPT and "HỦY" in BASE_SYSTEM_PROMPT
    assert "Ghi sớm kết quả hợp lệ" in BASE_SYSTEM_PROMPT
    # Wave 2 (#62): no hardcoded step cap; wrap-up driven by harness remaining time
    assert "~20 bước" not in BASE_SYSTEM_PROMPT
    assert not re.search(r"~?\b\d{2,}\s*bước\b", BASE_SYSTEM_PROMPT)
    assert "thời gian còn lại" in BASE_SYSTEM_PROMPT
    # Wave 2 (#62): Tâm's 3 web rules inside Rule 3
    assert "thiếu ô ẩn" in BASE_SYSTEM_PROMPT
    assert "1 bản ghi thật" in BASE_SYSTEM_PROMPT
    assert "thư gốc" in BASE_SYSTEM_PROMPT and "mở đầu" in BASE_SYSTEM_PROMPT
    assert "1 script Python duy nhất" in BASE_SYSTEM_PROMPT
    assert "/tmp/work_notes.json" in BASE_SYSTEM_PROMPT and "os.replace" in BASE_SYSTEM_PROMPT
    assert "KHÔNG lưu Cookie" in BASE_SYSTEM_PROMPT
    assert 'load_skill("web_cookie_erp")' in BASE_SYSTEM_PROMPT and "thực sự yêu cầu" in BASE_SYSTEM_PROMPT
    assert ".docx" in BASE_SYSTEM_PROMPT and "word/media/" in BASE_SYSTEM_PROMPT
    assert "KHONG_DU_DU_LIEU" in BASE_SYSTEM_PROMPT and "tự bịa" in BASE_SYSTEM_PROMPT
    assert "hàm Python" in BASE_SYSTEM_PROMPT
    assert "Tách riêng thao tác ghi/mutate" in BASE_SYSTEM_PROMPT
    assert "g=0" in BASE_SYSTEM_PROMPT and "re-POST" in BASE_SYSTEM_PROMPT
    assert "pdftoppm" in BASE_SYSTEM_PROMPT and "/tmp/solve.py" in BASE_SYSTEM_PROMPT
    assert "libreoffice --headless" in BASE_SYSTEM_PROMPT and ".docx" in BASE_SYSTEM_PROMPT
    assert "TUYỆT ĐỐI KHÔNG `rm` file trong `/tmp`" in BASE_SYSTEM_PROMPT
    assert "load_skill('gui_navigation')" in BASE_SYSTEM_PROMPT
    assert "không nạp chỉ vì môi trường có sẵn GUI" in BASE_SYSTEM_PROMPT
    assert "BẮT BUỘC" in BASE_SYSTEM_PROMPT and "bypass" in BASE_SYSTEM_PROMPT
    assert "gỡ khỏi bảng kết quả" in BASE_SYSTEM_PROMPT
    assert "dừng lặp và đổi chiến lược" in BASE_SYSTEM_PROMPT
    assert "sắp hết thời gian" in BASE_SYSTEM_PROMPT and "deadline" in BASE_SYSTEM_PROMPT
    assert "kiểm tra định dạng" in BASE_SYSTEM_PROMPT
    assert "policy_compliance_audit" in BASE_SYSTEM_PROMPT and "pdf_vietnamese_legacy" in BASE_SYSTEM_PROMPT
    assert "excel_libreoffice" in BASE_SYSTEM_PROMPT and "handwriting_and_stamps" in BASE_SYSTEM_PROMPT
    assert len(BASE_SYSTEM_PROMPT) <= 3750, f"BASE_SYSTEM_PROMPT grew past 3750: {len(BASE_SYSTEM_PROMPT)}"
    assert "policy.pdf" in prompt
    assert "Skills có thể nạp qua `load_skill`:" in prompt
    for name in EXPECTED_SKILLS:
        assert f"- {name}:" in prompt
    empty_prompt = build_initial_user_prompt("Đọc báo cáo", info, [])
    assert "(none)" in empty_prompt

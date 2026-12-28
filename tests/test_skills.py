"""Unit & runtime regression tests for Track 2 (2026) prompt and all 6 L3 skills (Phú Triệu)."""

from __future__ import annotations

import ast
import io
import json
import pathlib
import re
import subprocess
import sys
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


# 4. Web Cookie ERP runtime regression tests (PageParser + crawl_unique)
def test_web_cookie_erp_runtime_parser_and_crawl_unique():
    res = SkillStore().load_skill("web_cookie_erp")
    assert not res.is_error
    assert "PageParser" in res.output and "crawl_unique" in res.output
    assert "seen" in res.output and "next_link" in res.output and "g=0" in res.output

    py_blocks = _extract_python_blocks(res.output)
    assert py_blocks
    ns: dict[str, object] = {"open": lambda *a, **kw: io.StringIO("session=mock_cookie")}
    exec(compile(py_blocks[0], "web_cookie_erp.md", "exec"), ns)
    PageParser = ns["PageParser"]
    crawl_unique = ns["crawl_unique"]
    assert callable(PageParser) and callable(crawl_unique)

    sample_html = (
        '<html><body>'
        '<a href="/orders?page=2">Next</a>'
        '<form method="post" action="/orders/approve"></form>'
        '<table>'
        '<thead><tr><th>ID</th><th>Total</th></tr></thead>'
        '<tbody>'
        '<tr><th scope="row">ORD-01</th><td>100</td></tr>'
        '<tr><td>ORD-02</td><td>200</td></tr>'
        '</tbody></table></body></html>'
    )
    parser = PageParser()
    parser.feed(sample_html)
    assert parser.next_link == "/orders?page=2"
    assert parser.headers == [["ID", "Total"]]
    assert parser.rows == [["ORD-01", "100"], ["ORD-02", "200"]]

    # Table without <thead> + page 2 has ONLY duplicate rows BUT has a Next link -> MUST follow Next to page 3!
    pages = {
        "/orders?page=1": (
            '<table><tr><th>ID</th><th>Total</th></tr>'
            '<tr><th scope="row">ORD-01</th><td>100</td></tr>'
            '<tr><td>ORD-02</td><td>200</td></tr></table>'
            '<a href="/orders?page=2">Next</a>'
        ),
        "/orders?page=2": (
            '<table><tr><th>ID</th><th>Total</th></tr>'
            '<tr><td>ORD-01</td><td>100</td></tr>'
            '<tr><td>ORD-02</td><td>200</td></tr></table>'
            '<a href="/orders?page=3">Tiếp »</a>'
        ),
        "/orders?page=3": (
            '<table><tr><th>ID</th><th>Total</th></tr>'
            '<tr><td>ORD-03</td><td>300</td></tr></table>'
        ),
    }
    ns["get_html"] = lambda path: pages.get(path, "")
    rows = crawl_unique("/orders?page={page}", key_col=0, max_pages=10)
    assert rows == [["ORD-01", "100"], ["ORD-02", "200"], ["ORD-03", "300"]]
    # Short/empty rows with key_col >= 2 must NEVER raise IndexError
    ns["get_html"] = lambda path: (
        '<table><tr><td>only_one</td></tr><tr><td>a</td><td>b</td><td>K3</td></tr></table>'
    )
    assert crawl_unique("/short", key_col=2, max_pages=2) == [["a", "b", "K3"]]
    assert "/assets/app.js" in res.output and "nextOffset" in res.output


def test_web_post_once_redirect_and_crawl_json(tmp_path: pathlib.Path, monkeypatch):
    text = SkillStore().load_skill("web_cookie_erp").output
    real_open = open
    ns: dict[str, object] = {
        "open": lambda p, *a, **kw: io.StringIO("session=x") if p == "/app/.session" else real_open(p, *a, **kw)
    }
    exec(compile(_extract_python_blocks(text)[0], "web_cookie_erp.md", "exec"), ns)
    post_once = ns["post_once"]
    crawl_json = ns["crawl_json"]
    get_html = ns["get_html"]
    no_x = ns["_NoX"]()

    # 1. Cross-origin redirect handler MUST reject different host or different port
    base_req = ns["rq"].Request("http://shop.local:8080/orders", headers={"Cookie": "session=x"})
    same_redir = no_x.redirect_request(base_req, None, 302, "Found", {}, "http://shop.local:8080/orders?p=2")
    assert same_redir is not None and same_redir.full_url == "http://shop.local:8080/orders?p=2"
    with pytest.raises(ValueError):
        no_x.redirect_request(base_req, None, 302, "Found", {}, "http://evil.local:8080/steal")
    with pytest.raises(ValueError):
        no_x.redirect_request(base_req, None, 302, "Found", {}, "http://shop.local:9090/steal")

    # 2. Atomic post_once: pending -> ok -> SKIP_DUP; server-commit-then-timeout -> unknown -> CHECK_GET (NO blind retry!)
    calls: list[tuple[str, bytes, str]] = []

    class _Resp:
        status = 200

    def _fake_open(req, timeout=0):
        calls.append((req.full_url, req.data, req.get_method()))
        return _Resp()

    monkeypatch.setattr(ns["OP"], "open", _fake_open)
    store = str(tmp_path / "posted.json")

    assert post_once("/orders/approve", {"id": "1"}, store) == 200
    assert post_once("/orders/approve", {"id": "1"}, store) == "SKIP_DUP"
    assert post_once("/orders/approve", {"id": "2"}, store) == 200
    assert len(calls) == 2 and calls[0] == ("http://shop.local:8080/orders/approve", b"id=1", "POST")

    # Simulate timeout AFTER request left client: must record "unknown" and return CHECK_GET on retry (0 extra POSTs)
    def _timeout(req, timeout=0):
        calls.append((req.full_url, req.data, req.get_method()))
        raise TimeoutError("read timed out")

    monkeypatch.setattr(ns["OP"], "open", _timeout)
    with pytest.raises(TimeoutError):
        post_once("/orders/approve", {"id": "3"}, store)
    persisted = json.loads(pathlib.Path(store).read_text(encoding="utf-8"))
    assert persisted['/orders/approve{"id": "3"}'] == "unknown"
    monkeypatch.setattr(ns["OP"], "open", _fake_open)
    assert post_once("/orders/approve", {"id": "3"}, store) == "CHECK_GET"
    assert len(calls) == 3  # NO duplicate POST sent on retry!

    # 3. Origin guard in get_html: Cookie sent ONLY to same (scheme, netloc) as BASE
    sent_headers: list[tuple[str, dict[str, str]]] = []

    class _HtmlResp:
        def read(self) -> bytes:
            return b"ok"

    def _capture_get(req, timeout=0):
        sent_headers.append((req.full_url, dict(req.header_items())))
        return _HtmlResp()

    monkeypatch.setattr(ns["OP"], "open", _capture_get)
    assert get_html("/orders?page=1") == "ok"
    assert get_html("http://shop.local:8080/api/items") == "ok"
    assert get_html("http://evil.local:8080/leak") == "ok"
    assert get_html("http://shop.local:9090/other-port") == "ok"
    assert sent_headers[0][1].get("Cookie") == "session=x"
    assert sent_headers[1][1].get("Cookie") == "session=x"
    assert "Cookie" not in sent_headers[2][1]
    assert "Cookie" not in sent_headers[3][1]

    # 4. JSON pagination helper crawl_json: nextOffset + non-hardcoded list key ("orders") + total + plain list
    json_pages = {
        "/api/orders?offset=0&limit=2": json.dumps({"orders": [{"id": 1}, {"id": 2}], "nextOffset": 2, "total": 5}),
        "/api/orders?offset=2&limit=2": json.dumps({"orders": [{"id": 3}, {"id": 4}], "nextOffset": 4, "total": 5}),
        "/api/orders?offset=4&limit=2": json.dumps({"orders": [{"id": 5}], "nextOffset": None, "total": 5}),
        "/api/plain?offset=0&limit=50": json.dumps([{"k": "a"}, {"k": "b"}]),
    }
    ns["get_html"] = lambda url: json_pages[url]
    assert crawl_json("/api/orders", lim=2) == [{"id": 1}, {"id": 2}, {"id": 3}, {"id": 4}, {"id": 5}]
    assert crawl_json("/api/plain") == [{"k": "a"}, {"k": "b"}]


# 5. Excel OOXML multi-sheet + inlineStr + GUI + Policy runtime & content regression tests
def test_excel_libreoffice_reads_inline_shared_and_numeric_cells(tmp_path: pathlib.Path):
    res = SkillStore().load_skill("excel_libreoffice")
    assert not res.is_error
    assert "python3 -m pip install" not in res.output
    assert "openpyxl" in res.output
    assert "NAME\\?|N/A|NUM!|NULL!" in res.output

    py_blocks = _extract_python_blocks(res.output)
    assert py_blocks
    ns: dict[str, object] = {}
    exec(compile(py_blocks[0], "excel_libreoffice.md", "exec"), ns)
    read_xlsx_sheet = ns["read_xlsx_sheet"]
    assert callable(read_xlsx_sheet)

    # Workbook where tab 1 maps to sheet3.xml and tab 2 maps to sheet1.xml (OOXML rels)
    xlsx_path = tmp_path / "sample.xlsx"
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets>'
        '<sheet name="TongHop" sheetId="1" r:id="rIdTab1"/>'
        '<sheet name="ChiTiet" sheetId="2" r:id="rIdTab2"/>'
        '</sheets></workbook>'
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rIdTab1" Target="worksheets/sheet3.xml"/>'
        '<Relationship Id="rIdTab2" Target="/xl/worksheets/sheet1.xml"/>'
        '</Relationships>'
    )
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<si><t>Ca sáng</t></si>"
        "</sst>"
    )
    sheet3_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData><row r=\"1\">"
        '<c r="A1" t="inlineStr"><is><t>Nguyễn Văn A</t></is></c>'
        '<c r="B1" t="s"><v>0</v></c>'
        '<c r="C1"><v>42</v></c>'
        "</row></sheetData></worksheet>"
    )
    sheet1_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData><row r=\"1\">"
        '<c r="A1" t="inlineStr"><is><t>Tab 2 OK</t></is></c>'
        "</row></sheetData></worksheet>"
    )
    with zipfile.ZipFile(xlsx_path, "w") as zf:
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/sharedStrings.xml", shared_xml)
        zf.writestr("xl/worksheets/sheet3.xml", sheet3_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet1_xml)

    assert read_xlsx_sheet(str(xlsx_path), sheet_index=1) == [["Nguyễn Văn A", "Ca sáng", "42"]]
    assert read_xlsx_sheet(str(xlsx_path), sheet_index=2) == [["Tab 2 OK"]]
    with pytest.raises(IndexError):
        read_xlsx_sheet(str(xlsx_path), sheet_index=3)

    # Fallback when workbook.xml / rels are absent
    minimal_path = tmp_path / "minimal.xlsx"
    with zipfile.ZipFile(minimal_path, "w") as zf:
        zf.writestr("xl/worksheets/sheet1.xml", sheet1_xml)
    assert read_xlsx_sheet(str(minimal_path)) == [["Tab 2 OK"]]

    # Sparse columns (A1 + C1 with B1 missing, blank row 2, AA3 at column index 26)
    sparse_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData>'
        '<row r="1">'
        '<c r="A1" t="inlineStr"><is><t>H1</t></is></c>'
        '<c r="C1" t="inlineStr"><is><t>H3</t></is></c>'
        '</row>'
        '<row r="3">'
        '<c r="AA3" t="inlineStr"><is><t>Col27</t></is></c>'
        '</row>'
        '</sheetData></worksheet>'
    )
    sparse_path = tmp_path / "sparse.xlsx"
    with zipfile.ZipFile(sparse_path, "w") as zf:
        zf.writestr("xl/worksheets/sheet1.xml", sparse_xml)
    sparse_rows = read_xlsx_sheet(str(sparse_path))
    assert sparse_rows[0] == ["H1", "", "H3"]
    assert sparse_rows[1] == []
    assert len(sparse_rows[2]) == 27 and sparse_rows[2][26] == "Col27" and sparse_rows[2][0] == ""


def test_gui_and_policy_skills_runtime_and_guardrails():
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
    assert '"batch"' in gui_text and '"actions"' in gui_text
    assert "<12K" in gui_text and "Working Memory" in gui_text

    policy_text = SkillStore().load_skill("policy_compliance_audit").output
    assert "RubricRefine" in policy_text and "Code-as-Auditor" in policy_text
    assert "MET" in policy_text and "NOT MET" in policy_text
    assert "KHONG_DU_DU_LIEU" in policy_text
    py_blocks = _extract_python_blocks(policy_text)
    ns: dict[str, object] = {}
    exec(compile(py_blocks[0], "policy_compliance_audit.md", "exec"), ns)
    require_fields = ns["require_fields"]
    has_overlap = ns["has_overlap"]
    evaluate_checks = ns["evaluate_checks"]
    assert_compliant = ns["assert_compliant"]
    assert require_fields([{"id": "1", "amount": "100"}], ["id", "amount"]) == (True, [])
    # Per-record check: record #2 missing 'amount' MUST NOT false-pass just because record #1 has it
    assert require_fields(
        [{"id": "R1", "amount": "100"}, {"id": "R2", "amount": ""}], ["id", "amount"]
    ) == (False, [("R2", ["amount"])])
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

    # assert_compliant MUST still raise under python -O (assertions stripped)
    opt_check = subprocess.run(
        [
            sys.executable,
            "-O",
            "-c",
            py_blocks[0] + '\nassert_compliant({"stamp": "NOT MET"})',
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert opt_check.returncode != 0 and "ValueError" in opt_check.stderr

    # Post-write verification: missing key with expect=None MUST fail (no false-pass)
    verify_write = ns["verify_write"]
    exp = {"to": "a@x.vn", "in_reply_to": "m1"}
    assert verify_write(lambda: {"to": "a@x.vn", "in_reply_to": "m1"}, exp) == []
    assert verify_write(lambda: {"to": "b@x.vn"}, exp) == ["to", "in_reply_to"]
    assert verify_write(lambda: None, {"id": 1}) == ["id"]
    assert verify_write(lambda: {}, {"err": None}) == ["err"]
    assert verify_write(lambda: {"err": None}, {"err": None}) == []


def test_pdf_batch_extract_dir_and_web_anti_hallucination_rules(tmp_path: pathlib.Path, monkeypatch):
    # Verify web_cookie_erp checks total count parity & anti-hallucination
    web_text = SkillStore().load_skill("web_cookie_erp").output
    assert "khớp 100%" in web_text and "KHONG_DU_DU_LIEU" in web_text

    # Runtime test batch_extract_dir on synthetic .txt + .docx + colliding a/b.txt vs a__b.txt + failing PDFs
    pdf_text = SkillStore().load_skill("pdf_vietnamese_legacy").output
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
    docx_path = src / "report.docx"
    with zipfile.ZipFile(docx_path, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:t>Hồ sơ dự thầu A</w:t></w:p></w:body></w:document>',
        )

    def _fake_pdf_run(cmd, capture_output=True, text=True, timeout=20):
        target = cmd[2]
        if target.endswith("hang.pdf"):
            raise subprocess.TimeoutExpired(cmd, timeout)
        return subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr="corrupt")

    monkeypatch.setattr(ns["subprocess"], "run", _fake_pdf_run)

    extracted = batch_extract_dir(str(src), str(out), timeout=5)
    by_rel = {pathlib.Path(r["path"]).relative_to(src).as_posix(): r for r in extracted}
    assert "note.txt" in by_rel and "Quy chế kiểm kho 2026" in by_rel["note.txt"]["preview"]
    assert "report.docx" in by_rel and "Hồ sơ dự thầu A" in by_rel["report.docx"]["preview"]
    assert by_rel["note.txt"]["needs_vision"] is False and by_rel["note.txt"]["rc"] == 0
    assert by_rel["report.docx"]["needs_vision"] is False
    # Zero cache collision between a/b.txt and a__b.txt
    assert by_rel["a/b.txt"]["txt"] != by_rel["a__b.txt"]["txt"]
    assert pathlib.Path(by_rel["a/b.txt"]["txt"]).read_text(encoding="utf-8") == "File trong thu muc a"
    assert pathlib.Path(by_rel["a__b.txt"]["txt"]).read_text(encoding="utf-8") == "File ten a__b o goc"
    # Timeout & non-zero returncode isolated per file (batch continues, flags needs_vision=True)
    assert by_rel["hang.pdf"]["rc"] == -1 and "TimeoutExpired" in by_rel["hang.pdf"]["err"]
    assert by_rel["hang.pdf"]["needs_vision"] is True
    assert by_rel["bad.pdf"]["rc"] == 1 and by_rel["bad.pdf"]["needs_vision"] is True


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
    # Round 2 offline guardrail: explicitly forbid pip install & apt-get
    assert "pip install" in BASE_SYSTEM_PROMPT and "apt-get" in BASE_SYSTEM_PROMPT
    assert "TUYỆT ĐỐI KHÔNG" in BASE_SYSTEM_PROMPT
    # Sprint Round 2: 1-script batch read, rule-function separation, anti-hallucination, separate write/mutate, g=0 dedup
    assert "1 script Python duy nhất" in BASE_SYSTEM_PROMPT
    assert "/tmp/work_notes.json" in BASE_SYSTEM_PROMPT and "os.replace" in BASE_SYSTEM_PROMPT
    assert "KHÔNG lưu Cookie" in BASE_SYSTEM_PROMPT
    assert 'load_skill("web_cookie_erp")' in BASE_SYSTEM_PROMPT and "thực sự yêu cầu" in BASE_SYSTEM_PROMPT
    assert ".docx" in BASE_SYSTEM_PROMPT and "word/media/" in BASE_SYSTEM_PROMPT
    assert "KHONG_DU_DU_LIEU" in BASE_SYSTEM_PROMPT and "tự bịa" in BASE_SYSTEM_PROMPT
    assert "hàm Python" in BASE_SYSTEM_PROMPT
    assert "Tách riêng thao tác ghi/mutate" in BASE_SYSTEM_PROMPT
    assert "g=0" in BASE_SYSTEM_PROMPT and "re-POST" in BASE_SYSTEM_PROMPT
    # Round 2 GUI-only guardrail: conditional gui_navigation load, forbid bypass, stop loops
    assert "load_skill('gui_navigation')" in BASE_SYSTEM_PROMPT
    assert "không nạp chỉ vì môi trường có sẵn GUI" in BASE_SYSTEM_PROMPT
    assert "BẮT BUỘC" in BASE_SYSTEM_PROMPT and "bypass" in BASE_SYSTEM_PROMPT
    assert "gỡ khỏi bảng kết quả" in BASE_SYSTEM_PROMPT
    assert "dừng lặp và đổi chiến lược" in BASE_SYSTEM_PROMPT
    # Conditional deadline handling rule with output verification
    assert "sắp hết thời gian" in BASE_SYSTEM_PROMPT and "deadline" in BASE_SYSTEM_PROMPT
    assert "kiểm tra định dạng" in BASE_SYSTEM_PROMPT
    assert "pdftoppm" in BASE_SYSTEM_PROMPT and "/tmp/solve.py" in BASE_SYSTEM_PROMPT
    assert "TUYỆT ĐỐI KHÔNG `rm` file trong `/tmp`" in BASE_SYSTEM_PROMPT
    assert len(BASE_SYSTEM_PROMPT) < 4000, f"BASE_SYSTEM_PROMPT grew too large: {len(BASE_SYSTEM_PROMPT)}"
    assert "policy.pdf" in prompt
    for name in EXPECTED_SKILLS:
        assert name in prompt

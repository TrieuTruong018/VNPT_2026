"""Unit tests for Track 2 (2026) system prompt and all 6 L3 skills (Phú Triệu)."""

from __future__ import annotations

import ast
import re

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


def test_skill_store_lists_all_six_skills_and_rejects_traversal():
    store = SkillStore()
    names = store.list_skills()
    assert names == EXPECTED_SKILLS

    spec = build_load_skill_spec(names)
    assert spec.name == "load_skill"
    assert spec.parameters["properties"]["name"]["enum"] == EXPECTED_SKILLS

    for bad_name in ("../secret", "..\\secret", "sub/skill", r"sub\skill", "nonexistent_skill"):
        res = store.load_skill(bad_name)
        assert res.is_error, f"Expected error for invalid skill name: {bad_name}"


@pytest.mark.parametrize(
    "skill_name,required_keyword",
    [
        ("web_cookie_erp", "in_reply_to"),
        ("excel_libreoffice", "libreoffice --headless"),
        ("pdf_vietnamese_legacy", "pdftotext"),
        ("handwriting_and_stamps", "red_stamp"),
        ("gui_navigation", "WARN: screen unchanged"),
        ("policy_compliance_audit", "finish_task"),
    ],
)
def test_each_l3_skill_meets_skillsbench_and_syntax_rules(skill_name: str, required_keyword: str):
    store = SkillStore()
    res = store.load_skill(skill_name)
    assert not res.is_error
    text = res.output

    assert required_keyword in text
    # SkillsBench concise budget: strictly < 2600 chars (~600 tokens) & <= 60 lines
    assert len(text) < 2600, f"{skill_name} too long: {len(text)} chars"
    assert len(text.splitlines()) <= 60, f"{skill_name} has too many lines"
    # No hardcoded Windows paths
    assert not _WINDOWS_PATH_RE.search(text), f"{skill_name} contains a Windows path"

    # Must include at least 1 fenced code block
    blocks = _CODE_BLOCK_RE.findall(text)
    assert len(blocks) >= 1, f"{skill_name} must contain at least one code block"

    # Every Python snippet must parse cleanly with ast.parse()
    for lang, code in blocks:
        if lang.lower() in ("python", "py"):
            ast.parse(code, filename=f"{skill_name}.md")

    assert res.metadata["skill"] == skill_name
    assert res.metadata["chars"] == len(text)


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
    assert "policy.pdf" in prompt
    for name in EXPECTED_SKILLS:
        assert name in prompt


def test_pdf_vietnamese_legacy_tcvn3_round_trip_and_minor_skill_checks():
    store = SkillStore()

    legacy_res = store.load_skill("pdf_vietnamese_legacy")
    assert not legacy_res.is_error
    assert "\u00ad" not in legacy_res.output, "soft hyphen U+00AD should be escaped as \\xad"
    assert r"\xad" in legacy_res.output
    py_blocks = [code for lang, code in _CODE_BLOCK_RE.findall(legacy_res.output) if lang == "python"]
    assert len(py_blocks) == 1
    ns: dict = {}
    exec(compile(py_blocks[0], "pdf_vietnamese_legacy.md", "exec"), ns)
    assert len(ns["TCVN3_SRC"]) == len(ns["TCVN3_DST"])
    tcvn3_bytes = "TiÕng ViÖt - C«ng ty Hµ Néi".encode("latin-1")
    assert ns["decode_legacy"](tcvn3_bytes) == "Tiếng Việt - Công ty Hà Nội"
    assert ns["decode_legacy"]("Hà Nội".encode("utf-8"), encoding="utf-8-sig") == "Hà Nội"
    # cp1258 encodes precomposed 'ô' (0xf4) + combining tone marks grave (0xcc) / dot-below (0xf2)
    cp1258_bytes = b"Ha\xcc N\xf4\xf2i"
    assert ns["decode_legacy"](cp1258_bytes, encoding="cp1258") == "Hà Nội"
    with pytest.raises(ValueError):
        ns["decode_legacy"](b"abc", encoding="unknown")

    excel_res = store.load_skill("excel_libreoffice")
    assert not excel_res.is_error
    assert r"#(REF!|DIV/0!|VALUE!|NAME\?|N/A|NUM!|NULL!)" in excel_res.output
    assert "python3 -m pip install -q openpyxl" in excel_res.output

    gui_res = store.load_skill("gui_navigation")
    assert not gui_res.is_error
    assert "WARN: screen returned to state" in gui_res.output
    assert "pixel màn hình" in gui_res.output


def test_excel_libreoffice_read_xlsx_sheet1_supports_inlinestr(tmp_path):
    import zipfile

    store = SkillStore()
    excel_res = store.load_skill("excel_libreoffice")
    assert not excel_res.is_error
    py_blocks = [code for lang, code in _CODE_BLOCK_RE.findall(excel_res.output) if lang == "python"]
    assert len(py_blocks) == 1
    ns: dict = {}
    exec(compile(py_blocks[0], "excel_libreoffice.md", "exec"), ns)

    xlsx = tmp_path / "lich_trong.xlsx"
    with zipfile.ZipFile(xlsx, "w") as z:
        z.writestr(
            "xl/sharedStrings.xml",
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<si><t>Ca sáng</t></si></sst>",
        )
        z.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<sheetData><row r=\"1\">"
            '<c r="A1" t="inlineStr"><is><t>Nguyễn Văn A</t></is></c>'
            '<c r="B1" t="s"><v>0</v></c>'
            '<c r="C1"><v>42</v></c>'
            "</row></sheetData></worksheet>",
        )
    assert ns["read_xlsx_sheet1"](str(xlsx)) == [["Nguyễn Văn A", "Ca sáng", "42"]]


def test_v11_prompt_pre_commit_rule_and_pdf_skill_note4():
    assert "POST/PUT/PATCH/DELETE" in BASE_SYSTEM_PROMPT
    assert "nháp/từng phần" in BASE_SYSTEM_PROMPT

    legacy_res = SkillStore().load_skill("pdf_vietnamese_legacy")
    assert not legacy_res.is_error
    assert "/tmp/*.txt" in legacy_res.output
    assert "`cat`/`head`/`tail`" in legacy_res.output
    assert len(legacy_res.output) < 2600
    assert len(legacy_res.output.splitlines()) <= 60

    gui_res = SkillStore().load_skill("gui_navigation")
    assert not gui_res.is_error
    assert "KHÔNG tự gọi `curl http://gui.local:8000`" in gui_res.output
    assert len(gui_res.output) < 2600
    assert len(gui_res.output.splitlines()) <= 60

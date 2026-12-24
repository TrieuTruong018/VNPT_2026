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

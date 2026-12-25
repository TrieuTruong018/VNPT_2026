"""On-demand L3 executable skill loader (SkillsBench pattern: concise, <600 tokens/skill).

Owner: Trương Phú Triệu (@TrieuTruong018) — branch: feat/prompts-skills
"""

from __future__ import annotations

import pathlib

from track2_harness.protocols import ToolResult, ToolSpec

DEFAULT_SKILLS_DIR = pathlib.Path(__file__).resolve().parent.parent / "skills"


def build_load_skill_spec(skill_names: list[str]) -> ToolSpec:
    return ToolSpec(
        name="load_skill",
        description=(
            "Nạp playbook kỹ thuật ngắn gọn (<600 token) kèm code mẫu chạy được ngay "
            "khi gặp nghiệp vụ chuyên biệt (web cookie, Excel/LibreOffice, bảng mã Việt cũ, chữ viết tay, GUI, quy chế)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "enum": sorted(skill_names) if skill_names else ["web_cookie_erp"],
                }
            },
            "required": ["name"],
        },
    )


class SkillStore:
    """Reads Markdown L3 skills from `track2_harness/skills/*.md` on demand."""

    def __init__(self, skills_dir: pathlib.Path | None = None) -> None:
        self.skills_dir = pathlib.Path(skills_dir) if skills_dir else DEFAULT_SKILLS_DIR

    def list_skills(self) -> list[str]:
        if not self.skills_dir.is_dir():
            return []
        return sorted(
            p.stem for p in self.skills_dir.glob("*.md") if p.name.upper() != "README.MD"
        )

    def load_skill(self, name: str) -> ToolResult:
        safe_name = name.strip().removesuffix(".md")
        if not safe_name or "/" in safe_name or "\\" in safe_name or ".." in safe_name:
            return ToolResult(output=f"Invalid skill name: {name!r}", is_error=True)
        allowed = self.list_skills()
        if safe_name not in allowed:
            avail = ", ".join(allowed)
            return ToolResult(
                output=f"Skill {safe_name!r} not found. Available: [{avail}]",
                is_error=True,
            )
        base_dir = self.skills_dir.resolve()
        path = (self.skills_dir / f"{safe_name}.md").resolve()
        if not path.is_relative_to(base_dir) or not path.is_file():
            return ToolResult(output=f"Invalid skill path: {name!r}", is_error=True)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            return ToolResult(output=f"Failed to read skill {safe_name!r}: {exc}", is_error=True)
        return ToolResult(
            output=text,
            metadata={"skill": safe_name, "chars": len(text)},
        )

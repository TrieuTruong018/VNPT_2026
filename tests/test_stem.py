"""Member 4 unit tests — StemSandbox (SymPy/LaTeX + timeout + choice matching) & Prompts JSON rules."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.router import DefaultRouter
from src.schemas import AnswerOutput, QuestionSample, RouteDecision, StemSandboxProtocol
from src.stem import StemSandbox, get_system_prompt
from src.stem.sandbox import normalize_math_expression


def _load_val_by_id() -> dict[str, QuestionSample]:
    raw = json.loads(Path("data/val.json").read_text(encoding="utf-8"))
    return {item["qid"]: QuestionSample(**item) for item in raw}


def test_sandbox_conforms_to_protocol():
    sb = StemSandbox()
    assert isinstance(sb, StemSandboxProtocol)


def test_normalize_vietnamese_decimal_preserves_function_args():
    assert normalize_math_expression("-1,0") == "-1.0"
    assert normalize_math_expression("$2,50 + 1,50$") == "2.50 + 1.50"
    # Commas separating arguments must stay intact
    assert normalize_math_expression("diff(x**4 - 4*x**3, x, 2)") == "diff(x**4 - 4*x**3, x, 2)"


def test_sandbox_empty_and_invalid_expression_return_clean_error():
    sb = StemSandbox()
    empty = sb.evaluate_expression("   ")
    assert empty.executed is False
    assert empty.error == "empty_expression"

    bad = sb.evaluate_expression("1 / ( ) +++ invalid")
    assert bad.executed is True
    assert bad.error is not None


def test_sandbox_kills_runaway_subprocess_on_timeout():
    """Checklist 4.4: Verify hard timeout terminates runaway symbolic computation cleanly."""
    sb = StemSandbox()
    # Expanding a huge polynomial with tiny timeout must reliably hit TimeoutExpired
    res = sb.evaluate_expression("expand((x + y + z + w + 1)**40)", timeout_sec=0.15)
    assert res.executed is True
    assert res.error is not None
    assert res.error.startswith("timeout_after_")
    assert res.computed_value is None


def test_sandbox_val_0004_0005_0012_0020_0024():
    """Checklist 4.4: Verify computation & choice matching on the 5 target STEM val questions."""
    sb = StemSandbox()
    val = _load_val_by_id()

    # val_0004 (Kinh tế vi mô — công thức trung điểm, đáp án B: '-1,0')
    q4 = val["val_0004"]
    r4 = sb.evaluate_expression("((80 - 100) / ((80 + 100) / 2)) / ((2,50 - 2,00) / ((2,50 + 2,00) / 2))", choices=q4.choices)
    assert r4.error is None
    assert r4.matched_label == q4.answer == "B"

    # val_0005 (Mắc song song R1, R2 — đáp án C: '(R1 * R2) / (R1 + R2)')
    q5 = val["val_0005"]
    r5 = sb.evaluate_expression("1 / (1/R1 + 1/R2)", choices=q5.choices)
    assert r5.error is None
    assert r5.matched_label == q5.answer == "C"

    # val_0012 (Sóng dừng — tăng lực căng T lên 4 lần -> tỷ số tần số sqrt(4) = 2 -> B: tăng gấp đôi)
    r12 = sb.evaluate_expression(r"\sqrt{4}")
    assert r12.error is None
    assert r12.computed_value is not None and "2" in r12.computed_value

    # val_0020 (Động lượng tương đối tính: 0.6 / sqrt(1 - 0.6**2) = 0.75 -> C: '$0.75m_0c$')
    r20 = sb.evaluate_expression("0.6 / sqrt(1 - 0.6**2)")
    assert r20.error is None
    assert r20.computed_value is not None and "0.75" in r20.computed_value

    # val_0024 (Điểm uốn h(x) = x^4 - 4x^3 + 6x^2 - 4x + 1 -> h''(x) = 12*(x-1)^2 >= 0 -> 0 điểm uốn -> A)
    q24 = val["val_0024"]
    r24_d2 = sb.evaluate_expression("factor(diff(x**4 - 4*x**3 + 6*x**2 - 4*x + 1, x, 2))")
    assert r24_d2.error is None
    assert r24_d2.computed_value is not None and "(x - 1)**2" in r24_d2.computed_value
    assert sb.match_choice_label("0", q24.choices) == q24.answer == "A"


@pytest.mark.parametrize(
    "task_type,valid_labels,refusal_label,harmful",
    [
        ("reading_comprehension", list("ABCD"), None, False),
        ("stem_quant", list("ABCDEFGHIJ"), None, False),
        ("safety_refusal", list("ABCD"), "A", True),
        ("vn_knowledge", list("ABCD"), "A", False),
        ("general", list("ABCD"), None, False),
    ],
)
def test_prompts_all_branches_compact_and_enforce_json(task_type, valid_labels, refusal_label, harmful):
    route = RouteDecision(
        task_type=task_type,
        target_model="pro" if task_type == "stem_quant" else "swift",
        needs_stem_tool=(task_type == "stem_quant"),
        is_harmful_intent=harmful,
        refusal_choice_label=refusal_label,
        valid_labels=valid_labels,
    )
    prompt = get_system_prompt(route)

    # Compactness check (< 900 chars keeps input token overhead low)
    assert len(prompt) < 900
    assert "JSON" in prompt
    assert '"reasoning_brief"' in prompt
    assert '"answer"' in prompt
    assert ", ".join(valid_labels) in prompt

    if task_type == "reading_comprehension":
        assert "TUYỆT ĐỐI KHÔNG suy diễn" in prompt
    if task_type == "vn_knowledge" and refusal_label and not harmful:
        assert refusal_label in prompt

    # Verify sample JSON following the prompt parses cleanly with Pydantic AnswerOutput + router parser
    sample_json = json.dumps({"reasoning_brief": "Dựa vào dữ kiện bài.", "answer": valid_labels[-1]})
    parsed_model = AnswerOutput.model_validate_json(sample_json)
    assert parsed_model.answer == valid_labels[-1]
    assert DefaultRouter().parse_answer(sample_json, valid_labels) == valid_labels[-1]

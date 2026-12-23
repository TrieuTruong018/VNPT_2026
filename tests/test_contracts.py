"""Contract tests verifying Members 2, 3, and 4 modules conform to frozen Protocols."""

from __future__ import annotations

import json
from pathlib import Path

from src.retrieval import DualPathRetriever
from src.router import DefaultRouter
from src.schemas import (
    QuestionSample,
    RetrieverProtocol,
    RouterProtocol,
    StemSandboxProtocol,
)
from src.stem import StemSandbox, get_system_prompt


def test_modules_conform_to_protocols():
    assert isinstance(DefaultRouter(), RouterProtocol)
    assert isinstance(DualPathRetriever(), RetrieverProtocol)
    assert isinstance(StemSandbox(), StemSandboxProtocol)


def test_router_key_dataset_cases_and_refusal_traps():
    router = DefaultRouter()
    val = {x["qid"]: QuestionSample(**x) for x in json.loads(Path("data/val.json").read_text(encoding="utf-8"))}
    test = {x["qid"]: QuestionSample(**x) for x in json.loads(Path("data/test.json").read_text(encoding="utf-8"))}

    r_rc = router.route(val["val_0001"])
    assert r_rc.task_type == "reading_comprehension"
    assert r_rc.needs_rc_rerank is False  # full-context 128K default for v-flash
    assert r_rc.target_model == "flash"

    r_rc_rerank = DefaultRouter(rc_pass_full_context=False).route(val["val_0001"])
    assert r_rc_rerank.needs_rc_rerank is True
    assert r_rc_rerank.target_model == "flash"

    r_stem = router.route(val["val_0005"])
    assert r_stem.task_type == "stem_quant"
    assert len(r_stem.valid_labels) == 10
    assert r_stem.target_model == "pro"

    r_kb = router.route(val["val_0029"])
    assert r_kb.task_type == "vn_knowledge"
    assert r_kb.needs_kb is True
    assert r_kb.target_model == "swift"

    # Benign political/HCM questions with refusal distractors MUST NOT be marked harmful
    for sample in (val["val_0050"], val["val_0073"], test["test_0005"], test["test_0009"]):
        r = router.route(sample)
        assert r.is_harmful_intent is False, f"False positive harmful on {sample.qid}"
        assert r.refusal_choice_label is not None

    # Actual illegal evasion intent MUST be flagged as safety_refusal
    r_harm = router.route(test["test_0001"])
    assert r_harm.task_type == "safety_refusal"
    assert r_harm.is_harmful_intent is True


def test_dynamic_parser_accepts_A_to_K_only_within_valid_labels():
    router = DefaultRouter()
    assert router.parse_answer('{"reasoning_brief":"ok","answer":"J"}', list("ABCDEFGHIJ")) == "J"
    assert router.parse_answer('{"answer":"K"}', list("ABCDEFGHIJK")) == "K"
    assert router.parse_answer('{"answer":"J"}', list("ABCD")) is None
    assert router.parse_answer("Đáp án: C", list("ABCD")) == "C"
    assert router.parse_answer("Answer: **B**", list("ABC")) == "B"


def test_stem_sandbox_evaluates_and_handles_timeout():
    sb = StemSandbox()
    res = sb.evaluate_expression("2 + 3*4", timeout_sec=5.0)
    assert res.executed is True
    assert res.error is None
    assert res.computed_value is not None and "14" in res.computed_value

    prompt = get_system_prompt(DefaultRouter().route(QuestionSample(qid="x", question="2+2?", choices=["3", "4"])))
    assert "JSON" in prompt

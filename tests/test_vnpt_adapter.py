"""Unit tests for VNPT httpx adapter, auth modes, URL rewrite, tracing off & logprobs."""

from __future__ import annotations

import json
import os

import httpx
import pytest

from src.config import Settings
from src.schemas import QuestionSample
from src.vnpt_client import (
    LAST_CALL_LOGPROBS,
    MockVNPTTransport,
    VNPTTransport,
    extract_answer_logprob_margin,
)


@pytest.mark.asyncio
async def test_2026_openai_compatible_gateway_default():
    settings = Settings(
        vnptai_api_key="sk-2026-test",
        vnptai_base_url="https://api.genai.vnpt.vn/llm/v1",
        vnpt_auth_mode="virtual_key",
        vnpt_path_rewrite=False,
    )
    assert settings.effective_api_key() == "sk-2026-test"
    assert settings.resolved_chat_base_url() == "https://api.genai.vnpt.vn/llm/v1"

    mock = MockVNPTTransport()
    transport = VNPTTransport(settings=settings, inner=mock)
    async with httpx.AsyncClient(transport=transport) as client:
        for model in ("vnptai-hackathon-2026/v-swift", "vnptai-hackathon-2026/v-pro"):
            resp = await client.post(
                f"{settings.resolved_chat_base_url()}/chat/completions",
                json={"model": model, "messages": [{"role": "user", "content": "hi"}]},
            )
            assert resp.status_code == 200

    assert mock.requests[0]["path"] == "/llm/v1/chat/completions"
    assert mock.requests[0]["model"] == "vnptai-hackathon-2026/v-swift"
    assert mock.requests[1]["model"] == "vnptai-hackathon-2026/v-pro"
    assert mock.requests[0]["headers"]["authorization"] == "Bearer sk-2026-test"
    assert "token-id" not in mock.requests[0]["headers"]
    assert os.environ.get("OPENAI_AGENTS_DISABLE_TRACING") == "1"


@pytest.mark.asyncio
async def test_virtual_key_and_path_rewrite_small_large():
    settings = Settings(
        vnptai_api_key="",
        vnptai_base_url="",
        vnpt_llm_virtual_key="sk-test-virtual",
        vnpt_auth_mode="virtual_key",
        vnpt_api_base_url="https://api.idg.vnpt.vn/data-service",
        vnpt_path_rewrite=True,
        vnpt_small_model="vnptai_hackathon_small",
        vnpt_large_model="vnptai_hackathon_large",
    )
    assert settings.resolved_chat_base_url() == "https://api.idg.vnpt.vn/data-service/v1"

    mock = MockVNPTTransport()
    transport = VNPTTransport(settings=settings, inner=mock)
    async with httpx.AsyncClient(transport=transport) as client:
        for model in ("vnptai_hackathon_small", "vnptai_hackathon_large"):
            resp = await client.post(
                f"{settings.resolved_chat_base_url()}/chat/completions",
                json={"model": model, "messages": [{"role": "user", "content": "hi"}]},
            )
            assert resp.status_code == 200

    assert mock.requests[0]["path"] == "/data-service/v1/chat/completions/vnptai-hackathon-small"
    assert mock.requests[1]["path"] == "/data-service/v1/chat/completions/vnptai-hackathon-large"
    assert mock.requests[0]["headers"]["authorization"] == "Bearer sk-test-virtual"
    assert "token-id" not in mock.requests[0]["headers"]
    assert os.environ.get("OPENAI_AGENTS_DISABLE_TRACING") == "1"


@pytest.mark.asyncio
async def test_legacy_headers_and_no_path_rewrite():
    settings = Settings(
        vnptai_api_key="",
        vnptai_base_url="",
        vnpt_llm_virtual_key="access-tok",
        vnpt_auth_mode="legacy_headers",
        vnpt_token_id="tid-123",
        vnpt_token_key="tkey-456",
        vnpt_api_base_url="https://custom.gateway.example/v1",
        vnpt_path_rewrite=False,
    )
    mock = MockVNPTTransport()
    transport = VNPTTransport(settings=settings, inner=mock)
    async with httpx.AsyncClient(transport=transport) as client:
        resp = await client.post(
            f"{settings.resolved_chat_base_url()}/chat/completions",
            json={"model": "vnptai_hackathon_small", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 200

    assert mock.requests[0]["path"] == "/v1/chat/completions"
    assert mock.requests[0]["headers"]["authorization"] == "Bearer access-tok"
    assert mock.requests[0]["headers"]["token-id"] == "tid-123"
    assert mock.requests[0]["headers"]["token-key"] == "tkey-456"


@pytest.mark.asyncio
async def test_logprobs_capture_and_margin():
    settings = Settings(vnpt_llm_virtual_key="sk-test")
    mock = MockVNPTTransport(default_answer="C")
    transport = VNPTTransport(settings=settings, inner=mock)
    LAST_CALL_LOGPROBS.set(None)
    async with httpx.AsyncClient(transport=transport) as client:
        resp = await client.post(
            "https://api.idg.vnpt.vn/data-service/v1/chat/completions",
            json={
                "model": "vnptai_hackathon_small",
                "messages": [{"role": "user", "content": "Các nhãn hợp lệ: [A, B, C, D]"}],
            },
        )
        assert resp.status_code == 200
        body = json.loads(resp.content)
        assert json.loads(body["choices"][0]["message"]["content"])["answer"] == "C"

    ans_lp, margin = extract_answer_logprob_margin(LAST_CALL_LOGPROBS.get(), ["A", "B", "C", "D"])
    assert ans_lp == pytest.approx(-0.05)
    assert margin == pytest.approx(2.45)

    # Missing logprobs degrades cleanly
    assert extract_answer_logprob_margin(None, ["A", "B"]) == (None, None)


@pytest.mark.parametrize("n_choices,expected_last", [(2, "B"), (3, "C"), (4, "D"), (5, "E"), (10, "J"), (11, "K")])
def test_dynamic_valid_labels_2_to_11(n_choices: int, expected_last: str):
    sample = QuestionSample(qid="q1", question="test", choices=[f"c{i}" for i in range(n_choices)])
    labels = sample.valid_labels()
    assert len(labels) == n_choices
    assert labels[0] == "A"
    assert labels[-1] == expected_last

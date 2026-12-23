"""Unit tests for 3-tier pyrate-limiter v4 quota guard & smart tenacity retries."""

from __future__ import annotations

import time

import httpx
import openai
import pytest

from src.config import Settings
from src.quota import QuotaManager, TransientAPIError, _is_retryable


@pytest.mark.asyncio
async def test_non_blocking_pro_escalation_exhaustion_is_fast():
    settings = Settings(pro_hourly_limit=1, pro_daily_limit=10)
    qm = QuotaManager(settings)
    assert await qm.acquire_for_escalation() is True

    t0 = time.perf_counter()
    ok = await qm.acquire_for_escalation()
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert ok is False
    assert elapsed_ms < 100.0
    assert qm.escalations_skipped_quota == 1


@pytest.mark.asyncio
async def test_primary_pro_downgrades_swift_then_flash():
    settings = Settings(
        pro_hourly_limit=1,
        pro_daily_limit=10,
        swift_hourly_limit=1,
        swift_daily_limit=10,
        flash_hourly_limit=5,
        flash_daily_limit=50,
    )
    qm = QuotaManager(settings)
    assert await qm.acquire_for_primary("pro") == "pro"
    assert await qm.acquire_for_primary("pro") == "swift"
    assert await qm.acquire_for_primary("pro") == "flash"
    assert qm.primary_downgrades == 2


@pytest.mark.asyncio
async def test_tenacity_retries_transient_error():
    qm = QuotaManager(Settings(retry_min_wait_sec=0.01, retry_max_wait_sec=0.05))
    attempts = {"count": 0}

    async def flaky() -> str:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise TransientAPIError("HTTP 502")
        return "ok"

    assert await qm.call_with_retry(flaky) == "ok"
    assert attempts["count"] == 2


def test_internal_server_error_invalid_param_is_not_retried():
    req = httpx.Request("POST", "https://api.genai.vnpt.vn/llm/v1/chat/completions")
    resp = httpx.Response(500, request=req, json={"error": {"message": "invalid parameter"}})
    exc_bad = openai.InternalServerError("invalid parameter", response=resp, body={})
    assert _is_retryable(exc_bad) is False

    resp2 = httpx.Response(500, request=req, json={"error": {"message": "server overloaded"}})
    exc_tmp = openai.InternalServerError("server overloaded", response=resp2, body={})
    assert _is_retryable(exc_tmp) is True

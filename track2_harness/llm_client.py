"""VNPT 3-tier AsyncOpenAI client wrapper, smart 429/5xx retry filter & VProPacer.

Owner: Lac Anh Doan Tran (Lead) — branch: feat/core-loop
Tái sử dụng logic lọc lỗi retry từ archive/mcq-v1 (src/quota.py) và tuân thủ PDF 2026 §3.3 & §3.7:
- `v-pro` CHỈ nhận reasoning_effort in {"low", "medium", "xhigh"} (hoặc bỏ trống).
- `v-flash` / `v-swift` bật/tắt suy luận qua extra_body={"chat_template_kwargs": {"enable_thinking": ...}}.
- Khi bật suy luận, max_tokens >= 8192.
- HTTP 500 báo lỗi tham số sai KHÔNG được retry mù.
- Khi hết retry, ĐỂ lỗi hạ tầng (RateLimitError, ServiceUnavailableError, InternalServerError,
  APIConnectionError) nổi lên để Harbor / `track2 batch resume` tự chạy lại miễn phí.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import openai
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential_jitter

from track2_harness.protocols import ModelTier

T = TypeVar("T")

ALLOWED_PRO_EFFORTS = frozenset({"low", "medium", "xhigh"})


def is_retryable_api_error(exc: BaseException) -> bool:
    """Return True only for transient gateway errors (never blind-retry invalid params)."""
    if isinstance(
        exc,
        (
            openai.APITimeoutError,
            openai.APIConnectionError,
            openai.RateLimitError,
        ),
    ):
        return True
    # 2026 PDF §3.7: HTTP 500 may signal invalid/unsupported request parameters
    if isinstance(exc, openai.InternalServerError):
        msg = str(exc).lower()
        if any(tok in msg for tok in ("invalid", "unsupported", "unrecognized", "schema")):
            return False
        return True
    return False


def build_chat_kwargs(
    tier: ModelTier,
    model_id: str,
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | dict[str, Any] | None = None,
    enable_thinking: bool = False,
    reasoning_effort: str | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
) -> dict[str, Any]:
    """Construct spec-compliant Chat Completions kwargs for v-flash / v-swift / v-pro."""
    kwargs: dict[str, Any] = {
        "model": model_id,
        "messages": messages,
        "stream": False,
    }
    if tools:
        kwargs["tools"] = tools
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice

    if tier == "pro":
        if reasoning_effort is not None:
            if reasoning_effort not in ALLOWED_PRO_EFFORTS:
                raise ValueError(
                    f"Unsupported v-pro reasoning_effort={reasoning_effort!r}; "
                    f"must be one of {sorted(ALLOWED_PRO_EFFORTS)} or None."
                )
            kwargs["reasoning_effort"] = reasoning_effort
            kwargs["max_tokens"] = max(max_tokens or 8192, 8192)
        else:
            kwargs["max_tokens"] = max_tokens or 2048
            kwargs["temperature"] = 0.0 if temperature is None else temperature
    else:
        kwargs["extra_body"] = {"chat_template_kwargs": {"enable_thinking": bool(enable_thinking)}}
        if enable_thinking:
            kwargs["max_tokens"] = max(max_tokens or 8192, 8192)
        else:
            kwargs["max_tokens"] = max_tokens or 2048
            kwargs["temperature"] = 0.0 if temperature is None else temperature

    return kwargs


class VProPacer:
    """Process-wide async semaphore + minimum spacing guard to eliminate v-pro HTTP 429 bursts."""

    def __init__(self, max_concurrent: int = 1, min_interval_sec: float = 2.5) -> None:
        self._sem = asyncio.Semaphore(max(1, max_concurrent))
        self._min_interval_sec = max(0.0, min_interval_sec)
        self._lock = asyncio.Lock()
        self._last_call_ts = 0.0

    async def run(self, fn: Callable[[], Awaitable[T]]) -> T:
        async with self._sem:
            async with self._lock:
                wait = self._min_interval_sec - (time.monotonic() - self._last_call_ts)
                if wait > 0:
                    await asyncio.sleep(wait)
                self._last_call_ts = time.monotonic()
            return await fn()


async def call_with_bounded_retry(
    fn: Callable[[], Awaitable[T]],
    *,
    max_attempts: int = 3,
    initial_wait: float = 1.5,
    max_wait: float = 12.0,
) -> T:
    """Retry transient gateway errors; let Harbor INFRA_ERRORS bubble once exhausted."""
    async for attempt in AsyncRetrying(
        stop=stop_after_attempt(max(1, max_attempts)),
        wait=wait_exponential_jitter(initial=initial_wait, max=max_wait, jitter=1.5),
        retry=retry_if_exception(is_retryable_api_error),
        reraise=True,
    ):
        with attempt:
            return await fn()
    raise RuntimeError("Unreachable retry exit")

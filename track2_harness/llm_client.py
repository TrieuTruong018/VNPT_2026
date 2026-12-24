"""VNPT 3-tier AsyncOpenAI client wrapper, smart 429/5xx retry filter & VProPacer.

Owner: Lac Anh Doan Tran (Lead) — branch: feat/core-loop
Tuân thủ 2026 PDF §3.3 & §3.7:
- `v-pro` CHỈ nhận reasoning_effort in {"low", "medium", "xhigh"} (hoặc bỏ trống).
- `v-flash` / `v-swift` bật/tắt suy luận qua extra_body={"chat_template_kwargs": {"enable_thinking": ...}}.
- Khi bật suy luận, max_tokens >= 8192; non-thinking mặc định 4096.
- HTTP 500 báo lỗi tham số sai (2026 PDF §3.7) KHÔNG được retry mù.
- Khi hết retry, ĐỂ lỗi hạ tầng (RateLimitError, ServiceUnavailableError, InternalServerError,
  APIConnectionError, APITimeoutError, 502/503/504) nổi lên để Harbor `track2 batch resume`
  tự chạy lại miễn phí.
"""

from __future__ import annotations

import asyncio
import time
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar

import openai
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential_jitter

from track2_harness.protocols import ModelTier

T = TypeVar("T")

ALLOWED_PRO_EFFORTS = frozenset({"low", "medium", "xhigh"})
ALLOWED_TIERS = frozenset({"flash", "swift", "pro"})
_PARAM_ERROR_TOKENS = (
    "invalid_request_error",
    "unsupported parameter",
    "reasoning_effort",
    "unrecognized request argument",
    "invalid schema",
    "invalid max_tokens",
    "invalid model",
    "invalid parameter",
    "unknown parameter",
    "validation error",
    "maximum context length",
    "context_length_exceeded",
    "bad request",
)

_SHARED_PACERS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, VProPacer] = (
    weakref.WeakKeyDictionary()
)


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
    if exc.__class__.__name__ == "ServiceUnavailableError":
        return True
    if isinstance(exc, openai.APIStatusError) and getattr(exc, "status_code", None) in (
        502,
        503,
        504,
    ):
        return True
    # 2026 PDF §3.7: HTTP 500 may signal invalid/unsupported request parameters
    if isinstance(exc, openai.InternalServerError):
        msg = str(exc).lower()
        if any(tok in msg for tok in _PARAM_ERROR_TOKENS):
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
    if tier not in ALLOWED_TIERS:
        raise ValueError(f"Unsupported model tier: {tier!r}")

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
            kwargs["max_tokens"] = max_tokens or 4096
            kwargs["temperature"] = 0.0 if temperature is None else temperature
    else:
        kwargs["extra_body"] = {"chat_template_kwargs": {"enable_thinking": bool(enable_thinking)}}
        if enable_thinking:
            kwargs["max_tokens"] = max(max_tokens or 8192, 8192)
        else:
            kwargs["max_tokens"] = max_tokens or 4096
            kwargs["temperature"] = 0.0 if temperature is None else temperature

    return kwargs


class VProPacer:
    """Event-loop-scoped async semaphore + minimum spacing guard against v-pro 429 bursts."""

    def __init__(self, max_concurrent: int = 1, min_interval_sec: float = 3.0) -> None:
        self._sem = asyncio.Semaphore(max(1, max_concurrent))
        self._min_interval_sec = max(0.0, min_interval_sec)
        self._lock = asyncio.Lock()
        self._last_call_ts: float | None = None

    async def run(self, fn: Callable[[], Awaitable[T]]) -> T:
        async with self._sem:
            async with self._lock:
                if self._last_call_ts is not None:
                    wait = self._min_interval_sec - (time.monotonic() - self._last_call_ts)
                    if wait > 0:
                        await asyncio.sleep(wait)
                self._last_call_ts = time.monotonic()
            return await fn()


def get_shared_vpro_pacer(*, max_concurrent: int = 1, min_interval_sec: float = 3.0) -> VProPacer:
    """Return a shared `VProPacer` scoped to the currently running asyncio event loop."""
    loop = asyncio.get_running_loop()
    pacer = _SHARED_PACERS.get(loop)
    if pacer is None:
        pacer = VProPacer(max_concurrent=max_concurrent, min_interval_sec=min_interval_sec)
        _SHARED_PACERS[loop] = pacer
    return pacer


def reset_shared_vpro_pacers() -> None:
    """Clear all event-loop-scoped shared pacers (useful for isolated tests)."""
    _SHARED_PACERS.clear()


async def call_with_bounded_retry(
    fn: Callable[[], Awaitable[T]],
    *,
    max_attempts: int = 3,
    initial_wait: float = 1.5,
    max_wait: float = 12.0,
    deadline_ts: float | None = None,
) -> T:
    """Retry transient gateway errors within optional monotonic `deadline_ts`."""
    attempts = max(1, max_attempts)
    base_wait = wait_exponential_jitter(initial=initial_wait, max=max_wait, jitter=1.5)

    if deadline_ts is None:
        retry_pred = retry_if_exception(is_retryable_api_error)
        wait_strategy: Any = base_wait
    else:

        def _should_retry(exc: BaseException) -> bool:
            return is_retryable_api_error(exc) and (deadline_ts - time.monotonic()) >= 1.0

        def _clamped_wait(retry_state: Any) -> float:
            rem = deadline_ts - time.monotonic()
            if rem <= 1.0:
                return 0.0
            return min(float(base_wait(retry_state)), max(0.0, rem - 1.0))

        retry_pred = retry_if_exception(_should_retry)
        wait_strategy = _clamped_wait

    async for attempt in AsyncRetrying(
        stop=stop_after_attempt(attempts),
        wait=wait_strategy,
        retry=retry_pred,
        reraise=True,
    ):
        with attempt:
            return await fn()
    raise RuntimeError("Unreachable retry exit")


@dataclass(frozen=True)
class VNPTModelRegistry:
    """Resolved model IDs for all three VNPT tiers."""

    flash: str
    swift: str
    pro: str

    def for_tier(self, tier: ModelTier) -> str:
        if tier == "flash":
            return self.flash
        if tier == "swift":
            return self.swift
        if tier == "pro":
            return self.pro
        raise ValueError(f"Unsupported model tier: {tier!r}")


def _strip_openai_prefix(model: str) -> str:
    s = model.strip()
    if s.lower().startswith("openai/"):
        return s[len("openai/") :].strip()
    return s


def parse_vnpt_models(
    models_csv: str | None = None,
    default_model: str | None = None,
) -> VNPTModelRegistry:
    """Parse comma-separated VNPT model IDs into a `VNPTModelRegistry`."""
    items = [_strip_openai_prefix(part) for part in (models_csv or "").split(",") if part.strip()]
    items = [part for part in items if part]
    clean_default = _strip_openai_prefix(default_model or "")
    fallback = items[0] if items else clean_default
    if not fallback:
        raise ValueError("No VNPT model name provided in models_csv or default_model.")

    resolved: dict[str, str] = {}
    targets = (("flash", "v-flash"), ("swift", "v-swift"), ("pro", "v-pro"))

    # Pass 1: prefer exact trailing segment match (e.g. ".../v-pro")
    for tier, token in targets:
        for model in items:
            tail = model.lower().rsplit("/", 1)[-1]
            if tail == token:
                resolved[tier] = model
                break

    # Pass 2: fallback to substring token match (case-insensitive)
    for tier, token in targets:
        if tier in resolved:
            continue
        for model in items:
            if token in model.lower():
                resolved[tier] = model
                break

    return VNPTModelRegistry(
        flash=resolved.get("flash", fallback),
        swift=resolved.get("swift", fallback),
        pro=resolved.get("pro", fallback),
    )


class VNPTLLMClient:
    """AsyncOpenAI wrapper enforcing `max_retries=0`, spec kwargs, and retry outside pacer."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        registry: VNPTModelRegistry,
        pacer: VProPacer | None = None,
        default_timeout_sec: float = 90.0,
        max_attempts: int = 3,
        client: Any | None = None,
    ) -> None:
        self.registry = registry
        self.pacer = pacer
        self.default_timeout_sec = default_timeout_sec
        self.max_attempts = max(1, max_attempts)
        if client is None:
            # CRITICAL: max_retries=0 avoids double-retry alongside call_with_bounded_retry
            self._client: Any = openai.AsyncOpenAI(
                api_key=api_key,
                base_url=base_url,
                max_retries=0,
                timeout=default_timeout_sec,
            )
        else:
            self._client = client

    async def chat_completion(
        self,
        tier: ModelTier,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        enable_thinking: bool = False,
        reasoning_effort: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        timeout_sec: float | None = None,
        deadline_ts: float | None = None,
    ) -> Any:
        model_id = self.registry.for_tier(tier)
        kwargs = build_chat_kwargs(
            tier,
            model_id,
            messages,
            tools=tools,
            tool_choice=tool_choice,
            enable_thinking=enable_thinking,
            reasoning_effort=reasoning_effort,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        base_timeout = self.default_timeout_sec if timeout_sec is None else timeout_sec
        if timeout_sec is not None:
            kwargs["timeout"] = timeout_sec

        last_infra_exc: BaseException | None = None

        async def _invoke() -> Any:
            nonlocal last_infra_exc
            attempt_kwargs = dict(kwargs)
            if deadline_ts is not None:
                rem = deadline_ts - time.monotonic()
                if rem < 1.0:
                    if last_infra_exc is not None:
                        raise last_infra_exc
                    raise TimeoutError(
                        f"Task deadline exhausted before LLM call ({rem:.2f}s remaining)."
                    )
                attempt_kwargs["timeout"] = min(base_timeout, rem)
            try:
                return await self._client.chat.completions.create(**attempt_kwargs)
            except BaseException as exc:
                if is_retryable_api_error(exc):
                    last_infra_exc = exc
                raise

        if tier == "pro" and self.pacer is not None:
            pacer = self.pacer
            return await call_with_bounded_retry(
                lambda: pacer.run(_invoke),
                max_attempts=self.max_attempts,
                deadline_ts=deadline_ts,
            )
        return await call_with_bounded_retry(
            _invoke,
            max_attempts=self.max_attempts,
            deadline_ts=deadline_ts,
        )

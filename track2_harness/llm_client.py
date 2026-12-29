"""VNPT 3-tier AsyncOpenAI client wrapper, smart 429/5xx retry filter & VProPacer.

Owner: Lac Anh Doan Tran (Lead) — branch: feat/core-loop
Tuân thủ 2026 PDF §3.3 & §3.7:
- `v-pro` CHỈ nhận reasoning_effort in {"low", "medium", "xhigh"} (hoặc bỏ trống).
- `v-flash` / `v-swift` bật/tắt suy luận qua extra_body={"chat_template_kwargs": {"enable_thinking": ...}}.
- Khi bật suy luận, max_tokens >= 8192; non-thinking mặc định 4096.
- HTTP 500 báo lỗi tham số sai (2026 PDF §3.7) KHÔNG được retry mù.
- Khi hết retry, ĐỂ lỗi hạ tầng (RateLimitError, ServiceUnavailableError, InternalServerError,
  APIConnectionError, 502/503/504) nổi lên để Harbor `track2 batch resume` tự chạy lại miễn phí.
  Lưu ý trung thực: `track2/cli.py` KHÔNG đưa `APITimeoutError` vào `INFRA_ERRORS`, nên timeout
  phải xử lý bằng timeout 60s + retry trong `deadline_ts` + fallback 1× `v-pro -> v-swift`
  (tuyệt đối không giả mạo loại exception).
"""

from __future__ import annotations

import asyncio
import datetime
import email.utils
import os
import time
import weakref
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, TypeVar

import openai
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential_jitter

from track2_harness.protocols import ModelTier

T = TypeVar("T")

ALLOWED_PRO_EFFORTS = frozenset({"low", "medium", "xhigh"})
ALLOWED_TIERS = frozenset({"flash", "swift", "pro"})
DEFAULT_RATE_LIMIT_WAITS: tuple[float, ...] = (15.0, 30.0, 45.0)
ROUND2_SURVIVE_ERRORS_ENV_VAR = "TRACK2_ROUND2_SURVIVE_ERRORS"
_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})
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
_SHARED_SWIFT_PACERS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, VProPacer] = (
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


def is_round2_survive_errors_enabled(
    explicit: bool | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return True iff Round 2 transient-error survival mode is enabled."""
    if explicit is not None:
        return bool(explicit)
    source = os.environ if env is None else env
    raw = source.get(ROUND2_SURVIVE_ERRORS_ENV_VAR, "")
    return str(raw).strip().lower() in _TRUTHY_ENV_VALUES


def is_round2_transient_error(exc: BaseException) -> bool:
    """Return True for transient timeout/gateway/rate-limit errors eligible for Round 2 survival."""
    if isinstance(exc, TimeoutError):
        return True
    return is_retryable_api_error(exc)


class Round2TransientExhaustedError(RuntimeError):
    """Raised in Round 2 survival mode only when all retries & tier fallbacks are exhausted."""

    def __init__(
        self,
        message: str,
        *,
        stop_reason: str = "api_error_exhausted",
        last_error: BaseException | None = None,
        tiers_tried: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.stop_reason = stop_reason
        self.last_error = last_error
        self.tiers_tried = tuple(tiers_tried)


def _round2_fallback_chain(tier: ModelTier) -> tuple[ModelTier, ...]:
    """Return ordered Round 2 transient-error fallback chain for `tier`."""
    if tier == "pro":
        return ("pro", "swift", "flash")
    if tier == "swift":
        return ("swift", "flash")
    if tier == "flash":
        return ("flash",)
    raise ValueError(f"Unsupported model tier: {tier!r}")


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


def get_shared_vswift_pacer(
    *, max_concurrent: int = 1, min_interval_sec: float = 1.8
) -> VProPacer:
    """Return a light shared pacer for `v-swift` scoped to the running asyncio event loop."""
    loop = asyncio.get_running_loop()
    pacer = _SHARED_SWIFT_PACERS.get(loop)
    if pacer is None:
        pacer = VProPacer(max_concurrent=max_concurrent, min_interval_sec=min_interval_sec)
        _SHARED_SWIFT_PACERS[loop] = pacer
    return pacer


def reset_shared_vpro_pacers() -> None:
    """Clear all event-loop-scoped shared pacers (useful for isolated tests)."""
    _SHARED_PACERS.clear()
    _SHARED_SWIFT_PACERS.clear()


def _parse_retry_after_sec(exc: BaseException) -> float | None:
    """Parse HTTP `Retry-After` header (seconds or HTTP-date), clamped to [0.0, 120.0]."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    raw: str | None = None
    for key, val in headers.items():
        if str(key).lower() == "retry-after":
            raw = str(val).strip()
            break
    if not raw:
        return None
    try:
        return max(0.0, min(120.0, float(raw)))
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        delta = (dt - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
        return max(0.0, min(120.0, delta))
    except (TypeError, ValueError, OverflowError):
        return None


async def call_with_bounded_retry(
    fn: Callable[[], Awaitable[T]],
    *,
    max_attempts: int = 4,
    initial_wait: float = 1.5,
    max_wait: float = 12.0,
    rate_limit_waits: tuple[float, ...] = DEFAULT_RATE_LIMIT_WAITS,
    deadline_ts: float | None = None,
) -> T:
    """Retry transient gateway errors within optional monotonic `deadline_ts`.

    HTTP 429 (`RateLimitError`) honors `Retry-After` when present, otherwise uses
    longer `rate_limit_waits` (default `15s -> 30s -> 45s`) to clear 60s RPM windows.
    """
    attempts = max(1, max_attempts)
    base_wait = wait_exponential_jitter(initial=initial_wait, max=max_wait, jitter=1.5)

    def _compute_wait(retry_state: Any) -> float:
        exc = retry_state.outcome.exception() if retry_state.outcome is not None else None
        if isinstance(exc, openai.RateLimitError):
            retry_after = _parse_retry_after_sec(exc)
            if retry_after is not None:
                wait_sec = retry_after
            elif rate_limit_waits:
                idx = min(max(0, retry_state.attempt_number - 1), len(rate_limit_waits) - 1)
                wait_sec = float(rate_limit_waits[idx])
            else:
                wait_sec = float(base_wait(retry_state))
        else:
            wait_sec = float(base_wait(retry_state))

        if deadline_ts is None:
            return wait_sec
        rem = deadline_ts - time.monotonic()
        if rem <= 1.0:
            return 0.0
        if rem > 2.0:
            return min(wait_sec, max(0.0, rem - 2.0))
        return min(wait_sec, max(0.0, rem - 1.0))

    if deadline_ts is None:
        retry_pred = retry_if_exception(is_retryable_api_error)
    else:

        def _should_retry(exc: BaseException) -> bool:
            return is_retryable_api_error(exc) and (deadline_ts - time.monotonic()) >= 1.0

        retry_pred = retry_if_exception(_should_retry)

    async for attempt in AsyncRetrying(
        stop=stop_after_attempt(attempts),
        wait=_compute_wait,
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
        swift_pacer: VProPacer | None = None,
        default_timeout_sec: float = 60.0,
        max_attempts: int = 4,
        rate_limit_waits: tuple[float, ...] = DEFAULT_RATE_LIMIT_WAITS,
        round2_survive_errors: bool | None = None,
        client: Any | None = None,
    ) -> None:
        self.registry = registry
        self.pacer = pacer
        self.swift_pacer = swift_pacer
        self.default_timeout_sec = default_timeout_sec
        self.max_attempts = max(1, max_attempts)
        self.rate_limit_waits = rate_limit_waits
        self.round2_survive_errors = is_round2_survive_errors_enabled(round2_survive_errors)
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

    async def _call_tier(
        self,
        tier: ModelTier,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        tool_choice: str | dict[str, Any] | None,
        enable_thinking: bool,
        reasoning_effort: str | None,
        max_tokens: int | None,
        temperature: float | None,
        timeout_sec: float | None,
        deadline_ts: float | None,
        max_attempts: int,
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
        effective_timeout = (
            min(base_timeout, 45.0)
            if (tier == "pro" and reasoning_effort in (None, "low"))
            else base_timeout
        )
        if timeout_sec is not None or (tier == "pro" and reasoning_effort in (None, "low")):
            kwargs["timeout"] = effective_timeout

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
                attempt_kwargs["timeout"] = min(effective_timeout, rem)
            try:
                return await self._client.chat.completions.create(**attempt_kwargs)
            except BaseException as exc:
                if is_retryable_api_error(exc):
                    last_infra_exc = exc
                raise

        active_pacer = (
            self.pacer if tier == "pro" else (self.swift_pacer if tier == "swift" else None)
        )
        if active_pacer is not None:
            return await call_with_bounded_retry(
                lambda: active_pacer.run(_invoke),
                max_attempts=max_attempts,
                rate_limit_waits=self.rate_limit_waits,
                deadline_ts=deadline_ts,
            )
        return await call_with_bounded_retry(
            _invoke,
            max_attempts=max_attempts,
            rate_limit_waits=self.rate_limit_waits,
            deadline_ts=deadline_ts,
        )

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
        effective_attempts = (
            min(2, self.max_attempts)
            if (deadline_ts is not None and (deadline_ts - time.monotonic()) < 120.0)
            else self.max_attempts
        )
        base_timeout = self.default_timeout_sec if timeout_sec is None else timeout_sec
        effective_timeout = (
            min(base_timeout, 45.0)
            if (tier == "pro" and reasoning_effort in (None, "low"))
            else timeout_sec
        )
        if not self.round2_survive_errors:
            try:
                return await self._call_tier(
                    tier,
                    messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    enable_thinking=enable_thinking,
                    reasoning_effort=reasoning_effort,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    timeout_sec=effective_timeout,
                    deadline_ts=deadline_ts,
                    max_attempts=effective_attempts,
                )
            except openai.APITimeoutError:
                # Honest 1x fallback from v-pro -> v-swift on exhausted timeout (track2 does not
                # list APITimeoutError in INFRA_ERRORS); let authentic exception bubble if fallback fails.
                can_fallback = (
                    tier == "pro"
                    and self.registry.swift != self.registry.pro
                    and (deadline_ts is None or (deadline_ts - time.monotonic()) >= 10.0)
                )
                if not can_fallback:
                    raise
                return await self._call_tier(
                    "swift",
                    messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    enable_thinking=False,
                    reasoning_effort=None,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    timeout_sec=effective_timeout,
                    deadline_ts=deadline_ts,
                    max_attempts=min(2, effective_attempts),
                )

        # Round 2 survival mode: deduplicated tier fallback cascade on transient errors only
        seen_models: set[str] = set()
        cascade: list[ModelTier] = []
        for candidate in _round2_fallback_chain(tier):
            model_id = self.registry.for_tier(candidate)
            if model_id in seen_models:
                continue
            seen_models.add(model_id)
            cascade.append(candidate)

        tried: list[str] = []
        last_exc: BaseException | None = None
        stopped_for_time = False
        for idx, cand_tier in enumerate(cascade):
            if idx > 0 and deadline_ts is not None and (deadline_ts - time.monotonic()) < 8.0:
                stopped_for_time = True
                break
            tried.append(cand_tier)
            try:
                if idx == 0:
                    return await self._call_tier(
                        cand_tier,
                        messages,
                        tools=tools,
                        tool_choice=tool_choice,
                        enable_thinking=enable_thinking,
                        reasoning_effort=reasoning_effort,
                        max_tokens=max_tokens,
                        temperature=temperature,
                        timeout_sec=effective_timeout,
                        deadline_ts=deadline_ts,
                        max_attempts=effective_attempts,
                    )
                return await self._call_tier(
                    cand_tier,
                    messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    enable_thinking=False,
                    reasoning_effort=None,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    timeout_sec=timeout_sec,
                    deadline_ts=deadline_ts,
                    max_attempts=min(2, effective_attempts),
                )
            except Exception as exc:
                if not is_round2_transient_error(exc):
                    raise
                last_exc = exc

        assert last_exc is not None
        stop_reason = (
            "time_budget"
            if stopped_for_time or (deadline_ts is not None and (deadline_ts - time.monotonic()) <= 10.0)
            else "api_error_exhausted"
        )
        raise Round2TransientExhaustedError(
            f"Round 2 transient API failure exhausted tiers={tried}: "
            f"{type(last_exc).__name__}: {last_exc}",
            stop_reason=stop_reason,
            last_error=last_exc,
            tiers_tried=tuple(tried),
        ) from last_exc

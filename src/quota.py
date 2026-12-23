"""3-tier quota guard (pyrate-limiter v4) & bounded retry (tenacity) for VNPT 2026.

Enforces independent hourly & daily buckets for `flash`, `swift`, and `pro`
with non-blocking escalation checks and smart 429/5xx retry filtering per PDF §3.7.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Literal, TypeVar

import httpx
import openai
from pyrate_limiter import Duration, Limiter, Rate
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from src.config import Settings
from src.schemas import ModelTier

T = TypeVar("T")


class TransientAPIError(Exception):
    """Raised for retryable upstream failures (HTTP 429/5xx/timeout)."""


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(
        exc,
        (
            httpx.TimeoutException,
            httpx.ConnectError,
            openai.APITimeoutError,
            openai.APIConnectionError,
            openai.RateLimitError,
            TransientAPIError,
        ),
    ):
        return True
    # 2026 PDF §3.7: HTTP 500 can indicate invalid/unsupported parameters -> do not retry blindly
    if isinstance(exc, openai.InternalServerError):
        msg = str(exc).lower()
        if any(tok in msg for tok in ("invalid", "unsupported", "unrecognized", "schema")):
            return False
        return True
    return False


_DOWNGRADE_ORDER: dict[ModelTier, tuple[ModelTier, ...]] = {
    "pro": ("pro", "swift", "flash"),
    "swift": ("swift", "flash"),
    "flash": ("flash", "swift"),
}


class QuotaManager:
    """Async-safe 3-tier dual-window quota controller for v-flash / v-swift / v-pro."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._limiters: dict[ModelTier, Limiter] = {
            "flash": self._build_limiter(
                settings.flash_hourly_limit, settings.flash_daily_limit
            ),
            "swift": self._build_limiter(
                settings.swift_hourly_limit, settings.swift_daily_limit
            ),
            "pro": self._build_limiter(
                settings.pro_hourly_limit, settings.pro_daily_limit
            ),
        }
        self.calls_used: dict[ModelTier, int] = {"flash": 0, "swift": 0, "pro": 0}
        self.escalations_skipped_quota: int = 0
        self.primary_downgrades: int = 0

    @staticmethod
    def _build_limiter(hourly: int, daily: int) -> Limiter:
        # pyrate-limiter v4 requires strictly increasing limits for increasing intervals
        rates = [Rate(hourly, Duration.HOUR)]
        if daily > hourly:
            rates.append(Rate(daily, Duration.DAY))
        return Limiter(rates)

    async def try_acquire(
        self,
        tier: ModelTier,
        blocking: bool = False,
        timeout: float = -1,
    ) -> bool:
        """Attempt to consume 1 quota unit for `tier` without blocking unless requested."""
        try:
            ok = await self._limiters[tier].try_acquire_async(
                name=f"vnpt_{tier}",
                weight=1,
                blocking=blocking,
                timeout=timeout,
            )
        except Exception:
            ok = False

        if ok:
            self.calls_used[tier] += 1
            return True
        return False

    async def acquire_for_primary(
        self,
        preferred: ModelTier,
        max_wait_sec: float = 2.0,
    ) -> Literal["flash", "swift", "pro", "exhausted"]:
        """Acquire a primary call permit with downgrade chain pro -> swift -> flash."""
        for candidate in _DOWNGRADE_ORDER[preferred]:
            if await self.try_acquire(candidate, blocking=False):
                if candidate != preferred:
                    self.primary_downgrades += 1
                return candidate

        # Brief bounded wait for preferred tier before declaring exhausted
        if max_wait_sec > 0 and await self.try_acquire(
            preferred, blocking=True, timeout=max_wait_sec
        ):
            return preferred

        return "exhausted"

    async def acquire_for_escalation(self) -> bool:
        """Strictly non-blocking permit check for flash/swift -> pro escalation."""
        ok = await self.try_acquire("pro", blocking=False)
        if not ok:
            self.escalations_skipped_quota += 1
        return ok

    async def call_with_retry(self, fn: Callable[[], Awaitable[T]]) -> T:
        """Run an async LLM call with configurable bounded attempts & jittered backoff."""
        min_wait = max(0.0, self._settings.retry_min_wait_sec)
        max_wait = max(min_wait, self._settings.retry_max_wait_sec)
        jitter = min(3.0, min_wait)
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(self._settings.retry_max_attempts),
            wait=wait_exponential_jitter(initial=min_wait, max=max_wait, jitter=jitter),
            retry=retry_if_exception(_is_retryable),
            reraise=True,
        ):
            with attempt:
                return await fn()
        raise RuntimeError("Unreachable retry loop exit")

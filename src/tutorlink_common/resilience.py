"""Fault tolerance for calls to other services (SPEC 16.6): retry and circuit breaker.

Usage::

    breaker = CircuitBreaker("user-service")
    contact = await resilient_call(breaker, client.get, f"/internal/users/{user_id}/contact")

- :func:`retry_call` retries only *transient* failures (timeouts, connection errors,
  HTTP 502/503/504, gRPC ``UNAVAILABLE``/``DEADLINE_EXCEEDED``) with exponential back-off
  (0.2 s, 0.4 s, 0.8 s …), at most ``attempts`` attempts. 4xx errors are never retried.
- :class:`CircuitBreaker` opens after ``failure_threshold`` consecutive transient failures, fails
  fast with :class:`CircuitOpenError` while open, lets one trial call through after
  ``reset_timeout`` seconds (``half_open``) and closes again when that call succeeds.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from enum import Enum
from typing import Any

import httpx
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential

from tutorlink_common.metrics import CIRCUIT_BREAKER_STATE

logger = logging.getLogger("tutorlink_common.resilience")

TRANSIENT_HTTP_STATUSES = frozenset({502, 503, 504})
TRANSIENT_GRPC_CODES = frozenset({"UNAVAILABLE", "DEADLINE_EXCEEDED"})

DEFAULT_ATTEMPTS = 3
DEFAULT_BASE_DELAY = 0.2
DEFAULT_FAILURE_THRESHOLD = 5
DEFAULT_RESET_TIMEOUT = 30.0


class CircuitOpenError(Exception):
    """The circuit breaker is open: the call was not made."""

    def __init__(self, target: str) -> None:
        super().__init__(f"circuit breaker for {target!r} is open")
        self.target = target


def _grpc_code_name(exc: BaseException) -> str | None:
    code = getattr(exc, "code", None)
    if not callable(code):
        return None
    try:
        value = code()
    except Exception:  # noqa: BLE001 - not a gRPC error
        return None
    return getattr(value, "name", None)


def is_transient(exc: BaseException) -> bool:
    """``True`` for failures worth retrying (and counting towards opening a breaker)."""
    if isinstance(exc, CircuitOpenError):
        return False
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in TRANSIENT_HTTP_STATUSES
    if isinstance(exc, httpx.TimeoutException | httpx.TransportError):
        return True
    if isinstance(exc, TimeoutError | ConnectionError | OSError):
        return True
    return _grpc_code_name(exc) in TRANSIENT_GRPC_CODES


async def retry_call[T](
    fn: Callable[..., Awaitable[T]],
    *args: Any,
    attempts: int = DEFAULT_ATTEMPTS,
    base_delay: float = DEFAULT_BASE_DELAY,
    retry_if: Callable[[BaseException], bool] = is_transient,
    **kwargs: Any,
) -> T:
    """Await ``fn(*args, **kwargs)``, retrying transient failures; re-raises the last error."""
    retrying = AsyncRetrying(
        stop=stop_after_attempt(attempts),
        wait=wait_exponential(multiplier=base_delay, min=base_delay),
        retry=retry_if_exception(retry_if),
        reraise=True,
    )
    async for attempt in retrying:
        with attempt:
            return await fn(*args, **kwargs)
    raise AssertionError("unreachable")  # pragma: no cover


class BreakerState(Enum):
    CLOSED = 0
    OPEN = 1
    HALF_OPEN = 2


class CircuitBreaker:
    """Async circuit breaker for one call target (one instance per target and process)."""

    def __init__(
        self,
        target: str,
        *,
        failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
        reset_timeout: float = DEFAULT_RESET_TIMEOUT,
        is_failure: Callable[[BaseException], bool] = is_transient,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.target = target
        self.failure_threshold = failure_threshold
        self.reset_timeout = reset_timeout
        self._is_failure = is_failure
        self._clock = clock
        self._failures = 0
        self._opened_at = 0.0
        self._trial_lock = asyncio.Lock()
        self._set_state(BreakerState.CLOSED)

    @property
    def state(self) -> BreakerState:
        """Current state; an open breaker whose timeout has passed reports ``HALF_OPEN``."""
        if (
            self._state is BreakerState.OPEN
            and self._clock() - self._opened_at >= self.reset_timeout
        ):
            self._set_state(BreakerState.HALF_OPEN)
        return self._state

    def _set_state(self, state: BreakerState) -> None:
        self._state = state
        CIRCUIT_BREAKER_STATE.labels(self.target).set(state.value)

    def _open(self) -> None:
        self._opened_at = self._clock()
        self._set_state(BreakerState.OPEN)
        logger.warning(
            "circuit_breaker_opened",
            extra={"target": self.target, "failures": self._failures},
        )

    def _on_success(self) -> None:
        self._failures = 0
        if self._state is not BreakerState.CLOSED:
            self._set_state(BreakerState.CLOSED)
            logger.info("circuit_breaker_closed", extra={"target": self.target})

    def _on_failure(self) -> None:
        self._failures += 1
        if self._state is BreakerState.HALF_OPEN or self._failures >= self.failure_threshold:
            self._open()

    async def call[T](self, fn: Callable[..., Awaitable[T]], *args: Any, **kwargs: Any) -> T:
        state = self.state
        if state is BreakerState.OPEN:
            raise CircuitOpenError(self.target)
        if state is BreakerState.HALF_OPEN:
            # Only one trial call at a time; concurrent callers fail fast.
            if self._trial_lock.locked():
                raise CircuitOpenError(self.target)
            async with self._trial_lock:
                return await self._invoke(fn, *args, **kwargs)
        return await self._invoke(fn, *args, **kwargs)

    async def _invoke[T](self, fn: Callable[..., Awaitable[T]], *args: Any, **kwargs: Any) -> T:
        try:
            result = await fn(*args, **kwargs)
        except Exception as exc:
            if self._is_failure(exc):
                self._on_failure()
            else:
                # The target answered (e.g. 404): it is healthy.
                self._on_success()
            raise
        self._on_success()
        return result


async def resilient_call[T](
    breaker: CircuitBreaker,
    fn: Callable[..., Awaitable[T]],
    *args: Any,
    attempts: int = DEFAULT_ATTEMPTS,
    base_delay: float = DEFAULT_BASE_DELAY,
    **kwargs: Any,
) -> T:
    """Circuit breaker around retry: one exhausted retry sequence counts as one failure."""
    return await breaker.call(
        retry_call, fn, *args, attempts=attempts, base_delay=base_delay, **kwargs
    )

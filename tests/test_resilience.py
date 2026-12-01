import asyncio

import httpx
import pytest

from tutorlink_common.metrics import CIRCUIT_BREAKER_STATE
from tutorlink_common.resilience import (
    BreakerState,
    CircuitBreaker,
    CircuitOpenError,
    is_transient,
    resilient_call,
    retry_call,
)


def _status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "http://svc/x")
    return httpx.HTTPStatusError(
        "err", request=request, response=httpx.Response(status, request=request)
    )


class _GrpcLikeError(Exception):
    def __init__(self, name: str) -> None:
        self._name = name

    def code(self):
        return type("Code", (), {"name": self._name})()


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Calls:
    """Async callable that raises the queued exceptions, then returns ``"ok"``."""

    def __init__(self, *errors: BaseException) -> None:
        self.errors = list(errors)
        self.count = 0

    async def __call__(self) -> str:
        self.count += 1
        if self.errors:
            raise self.errors.pop(0)
        return "ok"


def _gauge(target: str) -> float:
    return CIRCUIT_BREAKER_STATE.labels(target)._value.get()


# --- is_transient ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "exc",
    [
        httpx.ConnectTimeout("t"),
        httpx.ReadTimeout("t"),
        httpx.ConnectError("c"),
        _status_error(502),
        _status_error(503),
        _status_error(504),
        TimeoutError(),
        ConnectionRefusedError(),
        _GrpcLikeError("UNAVAILABLE"),
        _GrpcLikeError("DEADLINE_EXCEEDED"),
    ],
)
def test_transient(exc):
    assert is_transient(exc)


@pytest.mark.parametrize(
    "exc",
    [
        _status_error(400),
        _status_error(404),
        _status_error(500),
        ValueError("x"),
        _GrpcLikeError("NOT_FOUND"),
        CircuitOpenError("x"),
    ],
)
def test_not_transient(exc):
    assert not is_transient(exc)


# --- retry ----------------------------------------------------------------------------------


async def test_retry_succeeds_after_transient_failures():
    fn = Calls(httpx.ConnectError("down"), _status_error(503))

    assert await retry_call(fn, base_delay=0) == "ok"
    assert fn.count == 3


async def test_retry_gives_up_after_three_attempts():
    fn = Calls(*(httpx.ReadTimeout("slow") for _ in range(5)))

    with pytest.raises(httpx.ReadTimeout):
        await retry_call(fn, base_delay=0)
    assert fn.count == 3


async def test_retry_does_not_retry_4xx():
    fn = Calls(_status_error(404))

    with pytest.raises(httpx.HTTPStatusError):
        await retry_call(fn, base_delay=0)
    assert fn.count == 1


async def test_retry_waits_exponentially(monkeypatch):
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    fn = Calls(*(TimeoutError() for _ in range(3)))

    with pytest.raises(TimeoutError):
        await retry_call(fn)
    assert sleeps == pytest.approx([0.2, 0.4])


async def test_retry_passes_arguments():
    async def add(a: int, b: int = 0) -> int:
        return a + b

    assert await retry_call(add, 1, b=2) == 3


# --- circuit breaker ------------------------------------------------------------------------


def _breaker(target: str, clock: FakeClock) -> CircuitBreaker:
    return CircuitBreaker(target, failure_threshold=5, reset_timeout=30, clock=clock)


async def _fail(breaker: CircuitBreaker, times: int) -> None:
    for _ in range(times):
        with pytest.raises(httpx.ConnectError):
            await breaker.call(Calls(httpx.ConnectError("down")))


async def test_breaker_starts_closed():
    breaker = _breaker("t-closed", FakeClock())

    assert breaker.state is BreakerState.CLOSED
    assert _gauge("t-closed") == 0
    assert await breaker.call(Calls()) == "ok"


async def test_breaker_opens_after_five_consecutive_failures():
    breaker = _breaker("t-open", FakeClock())

    await _fail(breaker, 4)
    assert breaker.state is BreakerState.CLOSED
    await _fail(breaker, 1)
    assert breaker.state is BreakerState.OPEN
    assert _gauge("t-open") == 1


async def test_breaker_success_resets_failure_count():
    breaker = _breaker("t-reset", FakeClock())

    await _fail(breaker, 4)
    await breaker.call(Calls())
    await _fail(breaker, 4)
    assert breaker.state is BreakerState.CLOSED


async def test_open_breaker_fails_fast_without_calling(caplog):
    breaker = _breaker("t-fast", FakeClock())
    with caplog.at_level("WARNING", logger="tutorlink_common.resilience"):
        await _fail(breaker, 5)
    assert any(r.message == "circuit_breaker_opened" for r in caplog.records)

    fn = Calls()
    with pytest.raises(CircuitOpenError):
        await breaker.call(fn)
    assert fn.count == 0


async def test_breaker_half_open_after_timeout_then_closes_on_success():
    clock = FakeClock()
    breaker = _breaker("t-half", clock)
    await _fail(breaker, 5)

    clock.now += 29
    assert breaker.state is BreakerState.OPEN
    clock.now += 1
    assert breaker.state is BreakerState.HALF_OPEN
    assert _gauge("t-half") == 2

    assert await breaker.call(Calls()) == "ok"
    assert breaker.state is BreakerState.CLOSED
    assert _gauge("t-half") == 0


async def test_breaker_half_open_failure_reopens():
    clock = FakeClock()
    breaker = _breaker("t-reopen", clock)
    await _fail(breaker, 5)
    clock.now += 30

    await _fail(breaker, 1)
    assert breaker.state is BreakerState.OPEN
    clock.now += 29
    with pytest.raises(CircuitOpenError):
        await breaker.call(Calls())


async def test_breaker_half_open_allows_single_trial():
    clock = FakeClock()
    breaker = _breaker("t-trial", clock)
    await _fail(breaker, 5)
    clock.now += 30
    release = asyncio.Event()

    async def slow() -> str:
        await release.wait()
        return "ok"

    trial = asyncio.create_task(breaker.call(slow))
    await asyncio.sleep(0)
    with pytest.raises(CircuitOpenError):
        await breaker.call(Calls())
    release.set()
    assert await trial == "ok"
    assert breaker.state is BreakerState.CLOSED


async def test_non_transient_errors_do_not_open_breaker():
    breaker = _breaker("t-4xx", FakeClock())

    for _ in range(10):
        with pytest.raises(httpx.HTTPStatusError):
            await breaker.call(Calls(_status_error(404)))
    assert breaker.state is BreakerState.CLOSED


async def test_resilient_call_counts_exhausted_retries_as_one_failure():
    breaker = _breaker("t-resilient", FakeClock())
    fn = Calls(*(httpx.ConnectError("down") for _ in range(3)))

    with pytest.raises(httpx.ConnectError):
        await resilient_call(breaker, fn, base_delay=0)
    assert fn.count == 3

    fn = Calls(httpx.ConnectError("down"))
    assert await resilient_call(breaker, fn, base_delay=0) == "ok"
    assert breaker.state is BreakerState.CLOSED

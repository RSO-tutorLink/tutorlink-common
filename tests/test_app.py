import asyncio
import json
import logging
import re

import httpx
from prometheus_client import generate_latest

from tests.conftest import build_app
from tutorlink_common.logging import JsonFormatter, request_id_var


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
    )


async def test_live_always_ok(anon_client):
    response = await anon_client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_ready_ok_without_checks(anon_client):
    response = await anon_client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_ready_reports_failed_checks():
    async def ok() -> bool:
        return True

    async def returns_false() -> bool:
        return False

    async def raises() -> None:
        raise ConnectionError("down")

    async def none_is_ok() -> None:
        return None

    app = build_app({"postgres": ok, "rabbitmq": returns_false, "mongo": raises, "x": none_is_ok})
    async with _client(app) as client:
        response = await client.get("/health/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unavailable"
    assert sorted(body["failed"]) == ["mongo", "rabbitmq"]


async def test_ready_check_timeout_counts_as_failure(monkeypatch):
    monkeypatch.setattr("tutorlink_common.app.READINESS_TIMEOUT_SECONDS", 0.05)

    async def slow() -> bool:
        await asyncio.sleep(1)
        return True

    app = build_app({"slow": slow})
    async with _client(app) as client:
        response = await client.get("/health/ready")
    assert response.status_code == 503
    assert response.json()["failed"] == ["slow"]


async def test_docs_and_openapi_available(anon_client):
    assert (await anon_client.get("/docs")).status_code == 200
    schema = (await anon_client.get("/openapi.json")).json()
    assert "/health/live" not in schema["paths"]
    assert "/metrics" not in schema["paths"]


async def test_metrics_use_route_template(anon_client):
    await anon_client.get("/items/7")
    await anon_client.get("/items/8")
    response = await anon_client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    text = generate_latest().decode()
    match = re.search(
        r'http_requests_total\{method="GET",route="/items/\{item_id\}",status="200"\} (\S+)', text
    )
    assert match and float(match.group(1)) >= 2
    assert 'http_request_duration_seconds_bucket{le="0.005",method="GET",route="/items/' in text
    assert 'route="/items/7"' not in text


async def test_metrics_unmatched_route(anon_client):
    await anon_client.get("/does-not-exist")
    text = generate_latest().decode()
    assert 'http_requests_total{method="GET",route="unmatched",status="404"}' in text


async def test_request_id_is_propagated(anon_client):
    response = await anon_client.get("/health/live", headers={"X-Request-ID": "abc-123"})
    assert response.headers["x-request-id"] == "abc-123"


async def test_request_id_is_generated(anon_client):
    first = (await anon_client.get("/health/live")).headers["x-request-id"]
    second = (await anon_client.get("/health/live")).headers["x-request-id"]
    assert re.fullmatch(r"[0-9a-f-]{36}", first)
    assert first != second


async def test_access_log_contains_request_fields(anon_client, caplog):
    caplog.set_level(logging.INFO, logger="tutorlink_common.access")
    await anon_client.get("/items/5", headers={"X-Request-ID": "req-1"})
    record = next(r for r in caplog.records if r.name == "tutorlink_common.access")
    assert record.levelno == logging.INFO
    assert record.path == "/items/5"
    assert record.status == 200
    assert record.method == "GET"
    assert isinstance(record.duration_ms, float)


async def test_health_probe_logged_at_debug(anon_client, caplog):
    caplog.set_level(logging.DEBUG, logger="tutorlink_common.access")
    await anon_client.get("/health/live")
    record = next(r for r in caplog.records if r.name == "tutorlink_common.access")
    assert record.levelno == logging.DEBUG


def test_json_formatter_fields():
    formatter = JsonFormatter("booking-service")
    record = logging.makeLogRecord(
        {
            "name": "x",
            "levelname": "INFO",
            "levelno": logging.INFO,
            "msg": "request %s",
            "args": ("ok",),
            "path": "/api/bookings/sessions",
            "status": 201,
            "duration_ms": 12.5,
        }
    )
    token = request_id_var.set("rid-42")
    try:
        payload = json.loads(formatter.format(record))
    finally:
        request_id_var.reset(token)
    assert payload["service"] == "booking-service"
    assert payload["level"] == "INFO"
    assert payload["request_id"] == "rid-42"
    assert payload["message"] == "request ok"
    assert payload["path"] == "/api/bookings/sessions"
    assert payload["status"] == 201
    assert payload["duration_ms"] == 12.5
    assert payload["timestamp"].endswith("Z")

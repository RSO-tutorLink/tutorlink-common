"""Application factory: every service is built with :func:`create_app`."""

import asyncio
import logging
import time
import uuid
from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tutorlink_common.auth import JWTVerifier
from tutorlink_common.errors import install_error_handlers
from tutorlink_common.health import ReadinessCheck
from tutorlink_common.logging import configure_logging, request_id_var
from tutorlink_common.metrics import HTTP_REQUEST_DURATION_SECONDS, HTTP_REQUESTS_TOTAL
from tutorlink_common.settings import CommonSettings

READINESS_TIMEOUT_SECONDS = 2.0
REQUEST_ID_HEADER = "x-request-id"
QUIET_ROUTES = frozenset({"/health/live", "/health/ready", "/metrics"})

access_logger = logging.getLogger("tutorlink_common.access")
logger = logging.getLogger("tutorlink_common.app")


def create_app(
    title: str,
    settings: CommonSettings,
    readiness_checks: Mapping[str, ReadinessCheck] | None = None,
    lifespan: Any = None,
) -> FastAPI:
    """Return a FastAPI app with health, metrics, error handling, JSON logs and auth wired up."""
    configure_logging(settings.service_name, settings.log_level)

    app = FastAPI(title=title, lifespan=lifespan)
    app.state.settings = settings
    app.state.jwt_verifier = JWTVerifier.from_settings(settings)
    checks = dict(readiness_checks or {})

    install_error_handlers(app)
    app.add_middleware(RequestContextMiddleware)

    @app.get("/health/live", include_in_schema=False)
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready", include_in_schema=False)
    async def ready() -> JSONResponse:
        failed = await run_readiness_checks(checks)
        if failed:
            return JSONResponse(
                status_code=503, content={"status": "unavailable", "failed": failed}
            )
        return JSONResponse(status_code=200, content={"status": "ok"})

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


async def run_readiness_checks(checks: Mapping[str, ReadinessCheck]) -> list[str]:
    async def run(name: str, check: ReadinessCheck) -> str | None:
        try:
            result = await asyncio.wait_for(check(), timeout=READINESS_TIMEOUT_SECONDS)
        except Exception as exc:  # noqa: BLE001 - any failure means "not ready"
            logger.warning("readiness_check_failed", extra={"check": name, "error": repr(exc)})
            return name
        if result is False:
            logger.warning("readiness_check_failed", extra={"check": name})
            return name
        return None

    results = await asyncio.gather(*(run(name, check) for name, check in checks.items()))
    return [name for name in results if name is not None]


def _route_template(scope: Scope) -> str:
    route = scope.get("route")
    if route is not None and hasattr(route, "path"):
        return route.path
    app = scope.get("app")
    for candidate in getattr(getattr(app, "router", None), "routes", []):
        match, _ = candidate.matches(scope)
        if match == Match.FULL:
            return getattr(candidate, "path", "unmatched")
    return "unmatched"


class RequestContextMiddleware:
    """Sets ``request_id``, echoes it back, writes the access log and records metrics."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers") or [])
        incoming = headers.get(REQUEST_ID_HEADER.encode())
        request_id = incoming.decode("latin-1") if incoming else str(uuid.uuid4())
        token = request_id_var.set(request_id)
        status_code = 500
        start = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                message.setdefault("headers", [])
                message["headers"] = [
                    *message["headers"],
                    (REQUEST_ID_HEADER.encode(), request_id.encode("latin-1")),
                ]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration = time.perf_counter() - start
            method = scope.get("method", "")
            route = _route_template(scope)
            status = str(status_code)
            HTTP_REQUESTS_TOTAL.labels(method, route, status).inc()
            HTTP_REQUEST_DURATION_SECONDS.labels(method, route, status).observe(duration)
            # Probes and scrapes would flood the logs; log them only when they fail.
            quiet = route in QUIET_ROUTES and status_code < 400
            access_logger.log(
                logging.DEBUG if quiet else logging.INFO,
                "request",
                extra={
                    "method": method,
                    "path": scope.get("path", ""),
                    "status": status_code,
                    "duration_ms": round(duration * 1000, 2),
                },
            )
            request_id_var.reset(token)

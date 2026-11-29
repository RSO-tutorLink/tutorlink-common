"""Uniform error handling: every error is returned as ``{"detail": ..., "code": ...}``.

Validation errors (``422`` from FastAPI/Pydantic) intentionally keep FastAPI's default shape.
"""

import logging
from collections.abc import Iterable, Mapping
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("tutorlink_common.errors")

_HTTP_CODES: dict[int, str] = {
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
}

_HTTP_DETAILS: dict[int, str] = {
    401: "Manjka ali neveljaven žeton.",
    403: "Nimate pravice za to dejanje.",
    404: "Vir ne obstaja.",
    405: "Metoda ni dovoljena.",
}


class AppError(Exception):
    """Domain error rendered as ``{"detail": detail, "code": code}`` with ``status_code``."""

    def __init__(self, status_code: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail


class ErrorResponse(BaseModel):
    """Error body returned by all Tutor Link services."""

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"detail": "Termin je že zaseden.", "code": "SLOT_TAKEN"}]}
    )

    detail: str
    code: str


def error_responses(
    errors: Mapping[int, Iterable[tuple[str, str]]],
) -> dict[int | str, dict[str, Any]]:
    """Build a FastAPI ``responses=`` mapping with one named example per error code.

    >>> error_responses({404: [("SESSION_NOT_FOUND", "Rezervacija ne obstaja.")]})
    """
    result: dict[int | str, dict[str, Any]] = {}
    for status_code, items in errors.items():
        examples = {
            code: {"summary": code, "value": {"detail": detail, "code": code}}
            for code, detail in items
        }
        result[status_code] = {
            "model": ErrorResponse,
            "description": ", ".join(examples) or "Napaka",
            "content": {"application/json": {"examples": examples}},
        }
    return result


def _body(detail: str, code: str) -> dict[str, str]:
    return {"detail": detail, "code": code}


async def _app_error_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)
    return JSONResponse(status_code=exc.status_code, content=_body(exc.detail, exc.code))


async def _http_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    code = _HTTP_CODES.get(exc.status_code, "HTTP_ERROR")
    detail = exc.detail if isinstance(exc.detail, str) else None
    # Replace Starlette's default English phrase ("Not Found") with Slovenian text.
    if detail is None or detail == HTTPStatus(exc.status_code).phrase:
        detail = _HTTP_DETAILS.get(exc.status_code, "Napaka pri obdelavi zahteve.")
    return JSONResponse(
        status_code=exc.status_code,
        content=_body(detail, code),
        headers=getattr(exc, "headers", None),
    )


async def _unhandled_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled_exception", exc_info=exc)
    return JSONResponse(
        status_code=500, content=_body("Notranja napaka strežnika.", "INTERNAL_ERROR")
    )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(Exception, _unhandled_exception_handler)

"""Shared library for Tutor Link microservices."""

from tutorlink_common.app import create_app
from tutorlink_common.auth import (
    CurrentUser,
    JWTVerifier,
    get_current_user,
    get_optional_user,
    require_roles,
)
from tutorlink_common.errors import AppError, ErrorResponse, error_responses
from tutorlink_common.health import check_mongo, check_postgres, check_rabbitmq
from tutorlink_common.pagination import Page, PageParams
from tutorlink_common.resilience import (
    CircuitBreaker,
    CircuitOpenError,
    is_transient,
    resilient_call,
    retry_call,
)
from tutorlink_common.settings import CommonSettings

__version__ = "0.2.0"

__all__ = [
    "AppError",
    "CircuitBreaker",
    "CircuitOpenError",
    "CommonSettings",
    "CurrentUser",
    "ErrorResponse",
    "JWTVerifier",
    "Page",
    "PageParams",
    "check_mongo",
    "check_postgres",
    "check_rabbitmq",
    "create_app",
    "error_responses",
    "get_current_user",
    "get_optional_user",
    "is_transient",
    "require_roles",
    "resilient_call",
    "retry_call",
]

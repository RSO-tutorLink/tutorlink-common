"""JWT authentication against Keycloak (JWKS) and role-based authorization.

The issuer (``iss`` check) and the JWKS URL (where keys are fetched) are configured
separately: in Docker the browser sees ``http://localhost:8080`` while services reach
Keycloak at ``http://keycloak:8080``.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from tutorlink_common.errors import AppError

if TYPE_CHECKING:
    from tutorlink_common.settings import CommonSettings

logger = logging.getLogger("tutorlink_common.auth")

ALGORITHMS = ["RS256"]

# Resolves the verification key for a raw token (usually via the token's ``kid``).
KeyResolver = Callable[[str], Awaitable[Any]]

_bearer = HTTPBearer(auto_error=False, description="Keycloak access token")


@dataclass(frozen=True, slots=True)
class CurrentUser:
    sub: UUID
    roles: frozenset[str]
    email: str | None = None
    given_name: str | None = None
    family_name: str | None = None

    def has_role(self, *roles: str) -> bool:
        return any(role in self.roles for role in roles)


def unauthorized() -> AppError:
    return AppError(401, "UNAUTHORIZED", "Manjka ali neveljaven žeton.")


def forbidden() -> AppError:
    return AppError(403, "FORBIDDEN", "Nimate pravice za to dejanje.")


def jwks_key_resolver(jwks_url: str) -> KeyResolver:
    """Key resolver backed by ``PyJWKClient`` (keys are cached between calls)."""
    client = jwt.PyJWKClient(jwks_url, cache_keys=True, timeout=3)

    async def resolve(token: str) -> Any:
        # PyJWKClient does blocking HTTP; keep it off the event loop.
        signing_key = await asyncio.to_thread(client.get_signing_key_from_jwt, token)
        return signing_key.key

    resolve.jwk_client = client  # type: ignore[attr-defined]
    return resolve


class JWTVerifier:
    def __init__(self, issuer: str, key_resolver: KeyResolver) -> None:
        self.issuer = issuer
        self.key_resolver = key_resolver

    @classmethod
    def from_settings(cls, settings: "CommonSettings") -> "JWTVerifier":
        return cls(settings.keycloak_issuer, jwks_key_resolver(settings.keycloak_jwks_url))

    async def verify(self, token: str) -> CurrentUser:
        try:
            key = await self.key_resolver(token)
        except jwt.PyJWKClientConnectionError as exc:
            logger.error("jwks_unavailable", extra={"error": repr(exc)})
            raise unauthorized() from exc
        except (jwt.PyJWKClientError, jwt.InvalidTokenError) as exc:
            raise unauthorized() from exc

        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=ALGORITHMS,
                issuer=self.issuer,
                options={"verify_aud": False, "require": ["exp", "iss", "sub"]},
            )
            return user_from_claims(claims)
        except (jwt.InvalidTokenError, ValueError, TypeError) as exc:
            raise unauthorized() from exc


def user_from_claims(claims: dict[str, Any]) -> CurrentUser:
    realm_access = claims.get("realm_access")
    roles = realm_access.get("roles") if isinstance(realm_access, dict) else None
    if not isinstance(roles, list):
        roles = []
    return CurrentUser(
        sub=UUID(str(claims["sub"])),
        roles=frozenset(str(role) for role in roles),
        email=claims.get("email"),
        given_name=claims.get("given_name"),
        family_name=claims.get("family_name"),
    )


def _verifier(request: Request) -> JWTVerifier:
    verifier = getattr(request.app.state, "jwt_verifier", None)
    if verifier is None:
        raise RuntimeError("jwt_verifier is not configured; build the app with create_app()")
    return verifier


async def get_optional_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> CurrentUser | None:
    """``None`` without an Authorization header; ``401`` if a token is present but invalid."""
    if request.headers.get("authorization") is None:
        return None
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthorized()
    return await _verifier(request).verify(credentials.credentials)


async def get_current_user(
    user: CurrentUser | None = Depends(get_optional_user),
) -> CurrentUser:
    if user is None:
        raise unauthorized()
    return user


def require_roles(*roles: str) -> Callable[..., Awaitable[CurrentUser]]:
    """Dependency that requires at least one of ``roles``; returns the current user."""
    if not roles:
        raise ValueError("require_roles() needs at least one role")

    async def dependency(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if not user.has_role(*roles):
            raise forbidden()
        return user

    return dependency

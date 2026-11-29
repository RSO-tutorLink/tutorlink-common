"""Test helpers for services: locally signed JWTs, JWKS override and a fake publisher."""

import time
import uuid
from functools import cache
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI

from tutorlink_common.auth import JWTVerifier
from tutorlink_common.events.envelope import EventEnvelope, validate_event

TEST_ISSUER = "http://test-keycloak/realms/tutorlink"
TEST_KID = "tutorlink-test-key"


@cache
def _private_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def signing_public_key() -> rsa.RSAPublicKey:
    return _private_key().public_key()


def jwks_document() -> dict[str, Any]:
    """JWKS document with the test public key (useful for mocking a JWKS endpoint)."""
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(signing_public_key(), as_dict=True)
    jwk.update({"kid": TEST_KID, "use": "sig", "alg": "RS256"})
    return {"keys": [jwk]}


def make_token(
    sub: uuid.UUID | str | None = None,
    roles: tuple[str, ...] | list[str] = ("student",),
    *,
    given_name: str = "Test",
    family_name: str = "Uporabnik",
    email: str | None = "test@example.com",
    expires_in: int = 300,
    issuer: str = TEST_ISSUER,
    **extra_claims: Any,
) -> str:
    """Return an RS256 JWT shaped like a Keycloak access token, signed with the test key."""
    now = int(time.time())
    claims: dict[str, Any] = {
        "sub": str(sub or uuid.uuid4()),
        "iss": issuer,
        "aud": "account",
        "iat": now,
        "exp": now + expires_in,
        "realm_access": {"roles": list(roles)},
        "given_name": given_name,
        "family_name": family_name,
        "email": email,
        **extra_claims,
    }
    return jwt.encode(claims, _private_key(), algorithm="RS256", headers={"kid": TEST_KID})


def make_verifier(issuer: str = TEST_ISSUER) -> JWTVerifier:
    async def resolve(_: str) -> Any:
        return signing_public_key()

    return JWTVerifier(issuer, resolve)


def jwks_override(app: FastAPI, issuer: str = TEST_ISSUER) -> None:
    """Make ``app`` accept tokens from :func:`make_token` instead of fetching Keycloak JWKS."""
    app.state.jwt_verifier = make_verifier(issuer)


class FakePublisher:
    """In-memory :class:`~tutorlink_common.events.EventPublisher` for service tests."""

    def __init__(self) -> None:
        self.published: list[tuple[str, EventEnvelope]] = []
        self.is_connected = True

    async def publish(
        self, routing_key: str, event_type: str, data: dict[str, Any]
    ) -> EventEnvelope:
        validate_event(routing_key, event_type)
        envelope = EventEnvelope.new(event_type, data)
        self.published.append((routing_key, envelope))
        return envelope

    def events(self, event_type: str | None = None) -> list[EventEnvelope]:
        return [env for _, env in self.published if event_type in (None, env.event_type)]

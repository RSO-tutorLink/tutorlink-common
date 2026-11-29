import uuid

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from tutorlink_common import AppError, CommonSettings, JWTVerifier
from tutorlink_common.auth import user_from_claims
from tutorlink_common.testing import (
    TEST_ISSUER,
    TEST_KID,
    jwks_document,
    make_token,
    make_verifier,
)

UNAUTHORIZED = {"detail": "Manjka ali neveljaven žeton.", "code": "UNAUTHORIZED"}
FORBIDDEN = {"detail": "Nimate pravice za to dejanje.", "code": "FORBIDDEN"}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_missing_token_is_401(anon_client):
    response = await anon_client.get("/me")
    assert response.status_code == 401
    assert response.json() == UNAUTHORIZED


async def test_non_bearer_scheme_is_401(anon_client):
    response = await anon_client.get("/me", headers={"Authorization": "Basic Zm9vOmJhcg=="})
    assert response.status_code == 401


async def test_garbage_token_is_401(anon_client):
    response = await anon_client.get("/me", headers=_bearer("not-a-jwt"))
    assert response.status_code == 401
    assert response.json() == UNAUTHORIZED


async def test_wrong_signature_is_401(anon_client):
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = jwt.encode(
        {"sub": str(uuid.uuid4()), "iss": TEST_ISSUER, "exp": 9999999999},
        other_key,
        algorithm="RS256",
    )
    response = await anon_client.get("/me", headers=_bearer(token))
    assert response.status_code == 401


async def test_expired_token_is_401(anon_client):
    response = await anon_client.get("/me", headers=_bearer(make_token(expires_in=-60)))
    assert response.status_code == 401


async def test_wrong_issuer_is_401(anon_client):
    token = make_token(issuer="http://evil/realms/tutorlink")
    response = await anon_client.get("/me", headers=_bearer(token))
    assert response.status_code == 401


async def test_hs256_token_is_rejected(anon_client):
    token = jwt.encode(
        {"sub": str(uuid.uuid4()), "iss": TEST_ISSUER, "exp": 9999999999},
        "secret-secret-secret-secret-secret!",
        algorithm="HS256",
    )
    response = await anon_client.get("/me", headers=_bearer(token))
    assert response.status_code == 401


async def test_valid_token_returns_current_user(client_factory):
    sub = uuid.uuid4()
    client = await client_factory(
        sub=sub, roles=("student", "tutor"), given_name="Ana", family_name="Novak", email="a@b.si"
    )
    response = await client.get("/me")
    assert response.status_code == 200
    assert response.json() == {
        "sub": str(sub),
        "roles": ["student", "tutor"],
        "email": "a@b.si",
        "given_name": "Ana",
        "family_name": "Novak",
    }


async def test_audience_is_not_checked(client_factory):
    client = await client_factory(aud="something-else")
    assert (await client.get("/me")).status_code == 200


async def test_missing_role_is_403(client_factory):
    client = await client_factory(roles=("student",))
    response = await client.get("/tutor-only")
    assert response.status_code == 403
    assert response.json() == FORBIDDEN


async def test_required_role_is_200(client_factory):
    client = await client_factory(roles=("tutor",))
    assert (await client.get("/tutor-only")).status_code == 200


async def test_role_check_without_token_is_401(anon_client):
    assert (await anon_client.get("/tutor-only")).status_code == 401


@pytest.mark.parametrize(("roles", "status"), [(("system",), 200), (("tutor",), 200), ((), 403)])
async def test_any_of_roles_is_enough(client_factory, roles, status):
    client = await client_factory(roles=roles)
    assert (await client.get("/tutor-or-system")).status_code == status


async def test_optional_user_without_token(anon_client):
    response = await anon_client.get("/optional")
    assert response.status_code == 200
    assert response.json() == {"sub": None}


async def test_optional_user_with_token(client_factory):
    sub = uuid.uuid4()
    client = await client_factory(sub=sub)
    assert (await client.get("/optional")).json() == {"sub": str(sub)}


async def test_optional_user_with_invalid_token_is_401(anon_client):
    response = await anon_client.get("/optional", headers=_bearer("broken"))
    assert response.status_code == 401


def test_roles_missing_realm_access():
    user = user_from_claims({"sub": str(uuid.uuid4())})
    assert user.roles == frozenset()


def test_sub_must_be_uuid():
    with pytest.raises(ValueError):
        user_from_claims({"sub": "not-a-uuid"})


async def test_non_uuid_sub_is_401(anon_client):
    response = await anon_client.get("/me", headers=_bearer(make_token(sub="service-account")))
    assert response.status_code == 401


async def test_verifier_raises_app_error():
    with pytest.raises(AppError) as exc_info:
        await make_verifier().verify("bad")
    assert exc_info.value.status_code == 401


async def test_from_settings_uses_jwks_url_and_issuer_separately(monkeypatch):
    fetched_urls: list[str] = []

    def fake_fetch_data(self):  # PyJWKClient.fetch_data
        fetched_urls.append(self.uri)
        return jwks_document()

    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", fake_fetch_data)
    settings = CommonSettings(
        keycloak_issuer=TEST_ISSUER,
        keycloak_jwks_url="http://keycloak:8080/realms/tutorlink/protocol/openid-connect/certs",
    )
    verifier = JWTVerifier.from_settings(settings)
    assert verifier.issuer == TEST_ISSUER

    sub = uuid.uuid4()
    user = await verifier.verify(make_token(sub=sub, roles=("tutor",)))
    assert user.sub == sub
    assert user.roles == frozenset({"tutor"})
    # Second verification is served from PyJWKClient's key cache.
    await verifier.verify(make_token())
    assert fetched_urls == [settings.keycloak_jwks_url]


async def test_unknown_kid_is_401(monkeypatch):
    def fake_fetch_data(self):
        doc = jwks_document()
        doc["keys"][0]["kid"] = "another-kid"
        return doc

    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", fake_fetch_data)
    verifier = JWTVerifier.from_settings(CommonSettings(keycloak_issuer=TEST_ISSUER))
    with pytest.raises(AppError) as exc_info:
        await verifier.verify(make_token())
    assert exc_info.value.code == "UNAUTHORIZED"
    assert TEST_KID != "another-kid"


async def test_jwks_unreachable_is_401(monkeypatch):
    def fake_fetch_data(self):
        raise jwt.PyJWKClientConnectionError("connection refused")

    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", fake_fetch_data)
    verifier = JWTVerifier.from_settings(CommonSettings(keycloak_issuer=TEST_ISSUER))
    with pytest.raises(AppError) as exc_info:
        await verifier.verify(make_token())
    assert exc_info.value.status_code == 401

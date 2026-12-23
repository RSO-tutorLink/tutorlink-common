# tutorlink-common

Shared Python library for the Tutor Link microservices: application factory (health, metrics,
error handling, JSON logs), Keycloak JWT auth, errors and pagination, RabbitMQ events, retry and
circuit breaker, and test helpers. Specification: `infrastructure/docs/SPEC.md` sections 3, 16.3
and 16.6; contract:
`infrastructure/docs/zasnova-api.md` sections 2 and 9.

## Installation

In a service's `pyproject.toml` pin a tag:

```toml
dependencies = [
    "tutorlink-common @ git+https://github.com/RSO-tutorLink/tutorlink-common@v0.3.1",
]
```

For local development of the library next to a service:

```bash
pip install -e ../tutorlink-common
```

## Configuration

Service settings subclass `CommonSettings` (env vars > `.env` > defaults):

| Variable | Default | Description |
|---|---|---|
| `SERVICE_NAME` | `tutorlink-service` | `service` field in JSON logs |
| `LOG_LEVEL` | `INFO` | log level |
| `SERVICE_PORT` | `8000` | HTTP port inside the container |
| `KEYCLOAK_ISSUER` | `http://localhost:8080/realms/tutorlink` | expected `iss` of tokens (browser URL) |
| `KEYCLOAK_JWKS_URL` | `http://keycloak:8080/realms/tutorlink/protocol/openid-connect/certs` | where signing keys are fetched |

`KEYCLOAK_ISSUER` and `KEYCLOAK_JWKS_URL` are separate on purpose: in Docker the browser gets
tokens from `localhost:8080`, while services reach Keycloak as `keycloak:8080`.

## Usage

### App factory

```python
from contextlib import asynccontextmanager
from tutorlink_common import CommonSettings, check_postgres, check_rabbitmq, create_app


class Settings(CommonSettings):
    database_url: str = Field(default="postgresql+asyncpg://...", description="Database URL.")
    rabbitmq_url: str = Field(default="amqp://guest:guest@rabbitmq:5672/", description="Broker.")


@asynccontextmanager
async def lifespan(app):
    await publisher.connect()
    await consumer.start(settings.rabbitmq_url)
    yield
    await consumer.stop()
    await publisher.close()


app = create_app(
    "Booking Service",
    settings,
    readiness_checks={"postgres": check_postgres(engine), "rabbitmq": check_rabbitmq(publisher)},
    lifespan=lifespan,
)
app.include_router(sessions_router)
```

`create_app` provides:

- `GET /health/live` → `200 {"status": "ok"}`
- `GET /health/ready` → runs all checks in parallel (2 s timeout each); a check fails if it
  raises or returns `False` → `503 {"status": "unavailable", "failed": ["rabbitmq"]}`
- `GET /metrics` → `http_requests_total` and `http_request_duration_seconds` by `method`,
  `route` (path template, e.g. `/api/bookings/sessions/{session_id}`) and `status`
- `/docs` (FastAPI default)
- JSON logs on stdout (`timestamp`, `level`, `service`, `request_id`, `message`, plus `path`,
  `status`, `duration_ms` for the access log). `request_id` comes from `X-Request-ID` or is
  generated, and is echoed in the response. Health/metrics requests are logged at DEBUG.
- error handlers (below). CORS is not added (Traefik handles it).

`check_rabbitmq(publisher, consumer)` fails while a client has no connection to the broker (also while
it is reconnecting) and passes again after the reconnect.

`check_mongo(client)` works with `pymongo.AsyncMongoClient` (the library does not depend on pymongo).

### Errors

```python
from tutorlink_common import AppError, error_responses

@router.post(
    "/sessions/{session_id}/confirm",
    summary="Potrditev rezervacije",
    responses=error_responses({
        404: [("SESSION_NOT_FOUND", "Rezervacija ne obstaja.")],
        409: [("INVALID_STATE", "Rezervacije v tem stanju ni mogoče potrditi.")],
    }),
)
async def confirm(...):
    raise AppError(409, "INVALID_STATE", "Rezervacije v tem stanju ni mogoče potrditi.")
```

- `AppError` → `{"detail": ..., "code": ...}`; `ErrorResponse` is the OpenAPI model.
- `422` validation errors keep FastAPI's default shape.
- Unknown route → `404 NOT_FOUND`, wrong method → `405 METHOD_NOT_ALLOWED`, other
  `HTTPException` → `HTTP_ERROR`, unhandled exception → `500 INTERNAL_ERROR` (logged with trace).

### Pagination

```python
from tutorlink_common import Page, PageParams


@router.get("/sessions")
async def list_sessions(params: PageParams = Depends()) -> Page[Session]:
    rows, total = await service.list(offset=params.offset, limit=params.limit)
    return Page.create(rows, total, params)
```

`page >= 1` (default 1), `1 <= page_size <= 100` (default 20); out of range → `422`.

### Auth

```python
from tutorlink_common import CurrentUser, get_current_user, get_optional_user, require_roles


async def me(user: CurrentUser = Depends(get_current_user)): ...
async def update_offer(user: CurrentUser = Depends(require_roles("tutor"))): ...
async def reminders(_: CurrentUser = Depends(require_roles("system"))): ...
async def search(user: CurrentUser | None = Depends(get_optional_user)): ...
```

- Signature checked with JWKS (`PyJWKClient`, keys cached), plus `exp` and `iss`; `aud` is not
  checked. Only RS256 is accepted. Roles come from `realm_access.roles`.
- `CurrentUser`: `sub: UUID`, `roles: frozenset[str]`, `email`, `given_name`, `family_name`.
- Missing/invalid token → `401 UNAUTHORIZED`; none of the required roles → `403 FORBIDDEN`
  (one of several roles is enough). `get_optional_user` returns `None` without a header but
  still rejects an invalid token with `401`. If JWKS cannot be fetched the request gets `401`
  and `jwks_unavailable` is logged.

With ruff's bugbear rules, add `require_roles` to the allowed calls:

```toml
[tool.ruff.lint.flake8-bugbear]
extend-immutable-calls = ["fastapi.Depends", "fastapi.Query", "tutorlink_common.require_roles"]
```

### Events

Envelope (contract section 9): `event_id` (UUID), `event_type`, `occurred_at` (UTC, `Z`), `data`.
Only the events from the contract are allowed (`EVENT_ROUTING_KEYS`); publishing anything else
raises `ValueError`.

**Publishing** — always **after** the database transaction has been committed:

```python
from tutorlink_common.events import RabbitMQPublisher

publisher = RabbitMQPublisher(settings.rabbitmq_url)  # connect()/close() in lifespan
async with session.begin():
    ...  # save the session
await publisher.publish("session.booked", "SessionBooked", {...})
```

Messages go to the durable topic exchange `tutorlink.events`, persistent, `application/json`,
`message_id = event_id`, with the current `request_id` in the `x-request-id` header.
`publish` waits for the broker's confirmation for at most `publish_timeout` seconds (default 3) and then
raises `TimeoutError`; if the broker is down it raises at once. The data is already committed, so
catch and log the error instead of failing the request.
Type your dependency as `EventPublisher` (protocol) so tests can inject `FakePublisher`.

**Consuming** (PostgreSQL services):

```python
from tutorlink_common.events import EventConsumer

consumer = EventConsumer(
    service="notification",
    bindings=["session.*", "message.sent", "review.created"],
    session_factory=async_session_maker,
)


async def on_session_booked(envelope, db_session):  # runs inside a transaction
    ...


consumer.register("SessionBooked", on_session_booked)
await consumer.start(settings.rabbitmq_url)  # stop() on shutdown
```

- Durable queue `<service>.events` bound to the given routing keys, manual ack, prefetch 10.
- For every message, in **one** transaction: `INSERT INTO processed_events ... ON CONFLICT DO
  NOTHING`; an already processed `event_id` is skipped, otherwise the handler runs. Ack only
  after commit.
- Handler exception or malformed message → `nack(requeue=False)` → dead-letter exchange
  `tutorlink.events.dlx` → queue `<service>.events.dlq`; logged as `event_dead_lettered`.
- An event without a registered handler is acked and logged as a warning.
- `request_id` from the message header is set for the handler's logs.

The `processed_events` table is `ProcessedEvent` on `EventsBase.metadata`. Include it in Alembic:

```python
# alembic/env.py
from tutorlink_common.events import EventsBase

target_metadata = [Base.metadata, EventsBase.metadata]
```

`claim_event(session, event_id) -> bool` is available for custom consumers.

### Resilience (retry and circuit breaker)

Wrap every call to another service or external system (SPEC 16.6):

```python
from tutorlink_common import CircuitBreaker, CircuitOpenError, resilient_call, retry_call

user_service = CircuitBreaker("user-service")  # one instance per target and process

response = await resilient_call(user_service, http.get, f"/internal/users/{user_id}/contact")
await retry_call(aiosmtplib.send, message, hostname="mailpit", port=1025)  # retry only
```

- `retry_call` retries only transient failures (`is_transient`: timeouts, connection errors,
  HTTP 502/503/504, gRPC `UNAVAILABLE`/`DEADLINE_EXCEEDED`), at most 3 attempts with 0.2 s, 0.4 s …
  back-off. 4xx is never retried. The last exception is re-raised.
- `CircuitBreaker` opens after 5 consecutive transient failures, then raises `CircuitOpenError`
  without calling for 30 s, lets one trial call through (`half_open`) and closes on success.
  Non-transient errors (e.g. 404) count as a healthy answer. State is exported as the gauge
  `circuit_breaker_state{target}` (0 closed, 1 open, 2 half_open); opening logs
  `circuit_breaker_opened`.
- `resilient_call(breaker, fn, ...)` = breaker around retry (an exhausted retry sequence is one
  failure). Map `CircuitOpenError` and the re-raised error to the service's `503` code.

### gRPC (Catalog)

The contract is `proto/catalog.proto` (zasnova-api, section 4). Catalog Service is the server,
Booking Service the client; both import the same generated stubs:

```python
from tutorlink_common.proto import catalog_pb2, catalog_pb2_grpc

# server (catalog-service): subclass catalog_pb2_grpc.CatalogServicer
# client (booking-service):
stub = catalog_pb2_grpc.CatalogStub(channel)
reply = await stub.GetTutorOffer(catalog_pb2.GetTutorOfferRequest(tutor_id=str(tutor_id)))
```

The stubs are generated once and committed. After changing the `.proto`, regenerate them from the
repository root (needs `grpcio-tools` from the dev group):

```bash
./scripts/gen_proto.sh
```

### Testing helpers

```python
# tests/conftest.py
pytest_plugins = ["tutorlink_common.pytest_plugin"]


@pytest.fixture
def app():
    return create_service_app()


# tests/test_sessions.py
async def test_confirm(client_factory):
    tutor = await client_factory(sub=tutor_id, roles=("tutor",))
    response = await tutor.post(f"/api/bookings/sessions/{session_id}/confirm")


async def test_requires_token(anon_client):
    assert (await anon_client.get("/api/bookings/sessions")).status_code == 401
```

- `make_token(sub, roles, given_name=..., family_name=..., email=..., expires_in=..., issuer=...)`
  signs a Keycloak-like RS256 token with a local test key.
- `jwks_override(app)` makes the app accept those tokens (the `client_factory` fixture calls it).
- `client_factory(...)` creates `httpx.AsyncClient`s bound to the app (ASGI transport, lifespan
  is **not** run); `authenticated=False` gives an anonymous client.
- `FakePublisher` records published envelopes (`fake.events("SessionBooked")`).
- `jwks_document()` returns the test JWKS, e.g. for mocking a JWKS endpoint.

## Development

```bash
python -m venv .venv
.venv/Scripts/activate            # Windows; source .venv/bin/activate elsewhere
pip install -e . --group dev      # pip >= 25.1
pytest                            # unit + integration (integration is skipped without Docker)
pytest -m "not integration"
ruff check . && ruff format --check .
```

Integration tests (`tests/integration`) start PostgreSQL 16 and RabbitMQ 3.13 with
testcontainers.

GitHub Actions runs the same checks for every pull request to `dev` or `main`
(`.github/workflows/ci.yml`).

## Releases

Change → PR into `dev` → tag (`v0.1.0`, `v0.2.0`, …) → bump the tag in each service in its own PR.

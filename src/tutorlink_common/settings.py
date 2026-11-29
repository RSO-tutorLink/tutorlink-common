"""Settings shared by every Tutor Link service.

Services subclass :class:`CommonSettings` and add their own fields. Values are read from
environment variables first, then from a local ``.env`` file, then from the defaults below.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class CommonSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_name: str = Field(
        default="tutorlink-service",
        description="Service name used in JSON logs (field `service`).",
    )
    log_level: str = Field(
        default="INFO",
        description="Log level (DEBUG, INFO, WARNING, ERROR).",
    )
    service_port: int = Field(
        default=8000,
        description="Port the HTTP server listens on inside the container.",
    )
    keycloak_issuer: str = Field(
        default="http://localhost:8080/realms/tutorlink",
        description="Expected `iss` claim of access tokens (URL as seen by the browser).",
    )
    keycloak_jwks_url: str = Field(
        default="http://keycloak:8080/realms/tutorlink/protocol/openid-connect/certs",
        description="URL the service fetches Keycloak signing keys (JWKS) from.",
    )

import socket
import ssl
from ipaddress import ip_address
from pathlib import Path
from re import fullmatch
from typing import Annotated, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from sentinel.telemetry.tempo import validate_tempo_url


def validate_tempo_trace_url_template(value: str | None) -> str | None:
    if value is None:
        return None
    remainder = value.replace("{trace_id}", "")
    if value.count("{trace_id}") != 1 or "{" in remainder or "}" in remainder:
        raise ValueError("tempo_trace_url_template_invalid")
    rendered = value.replace("{trace_id}", "a" * 32)
    try:
        validate_tempo_url(rendered)
    except ValueError:
        raise ValueError("tempo_trace_url_template_invalid") from None
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SENTINEL_", extra="ignore")

    database_url: SecretStr = SecretStr(
        "postgresql+psycopg://sentinel:sentinel-local-only@127.0.0.1:5432/sentinel"
    )
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    api_token: SecretStr | None = None
    cors_allowed_origins: list[str] = Field(default_factory=list)
    lease_seconds: int = Field(default=60, ge=5, le=300)
    heartbeat_seconds: float = Field(default=15, ge=0.1, le=60)
    max_deliveries: int = Field(default=3, ge=1, le=3)
    poll_seconds: float = Field(default=1, ge=0.05, le=1)
    linked_trace_search_enabled: bool = False
    artifact_retention_days: int = Field(default=7, ge=1, le=30)
    execution_retention_days: int = Field(default=30, ge=30, le=365)
    retention_batch_size: int = Field(default=100, ge=1, le=1000)
    tempo_url: str = "http://127.0.0.1:3200"
    tempo_trace_url_template: str | None = None
    otlp_endpoint: str | None = None
    target_allowed_ports: list[Annotated[int, Field(ge=1, le=65535)]] = Field(
        default=[80, 443], min_length=1
    )
    target_ca_bundle: str | None = Field(default=None, repr=False)

    @field_validator("cors_allowed_origins")
    @classmethod
    def validate_cors_origins(cls, origins: list[str]) -> list[str]:
        canonical_origins: list[str] = []
        for origin in origins:
            parsed = urlsplit(origin)
            try:
                port = parsed.port
            except ValueError:
                raise ValueError("cors_origin_invalid") from None
            hostname = parsed.hostname
            if (
                parsed.scheme not in {"http", "https"}
                or not hostname
                or not hostname.isascii()
                or "%" in hostname
                or any(char.isspace() or char == "\\" for char in origin)
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("cors_origin_invalid")
            try:
                address = ip_address(hostname)
            except ValueError:
                try:
                    canonical_host = socket.inet_ntoa(socket.inet_aton(hostname))
                except OSError:
                    if hostname.rsplit(".", 1)[-1].isdigit():
                        raise ValueError("cors_origin_invalid") from None
                    canonical_host = hostname.lower()
            else:
                canonical_host = (
                    f"[{address.compressed}]" if address.version == 6 else address.compressed
                )
            default_port = {"http": 80, "https": 443}[parsed.scheme]
            netloc = canonical_host
            if port is not None and port != default_port:
                netloc = f"{netloc}:{port}"
            canonical_origins.append(f"{parsed.scheme}://{netloc}")
        if len(canonical_origins) != len(set(canonical_origins)):
            raise ValueError("cors_allowed_origins must be unique")
        return canonical_origins

    @model_validator(mode="after")
    def validate_safety(self) -> Self:
        if not self.database_url.get_secret_value().startswith("postgresql+psycopg://"):
            raise ValueError("database_url must use postgresql+psycopg")
        try:
            local = ip_address(self.api_host).is_loopback
        except ValueError:
            local = self.api_host == "localhost"
        token = self.api_token.get_secret_value() if self.api_token is not None else None
        if token is not None and (fullmatch(r"[A-Za-z0-9._~+/\-]+=*", token) is None):
            raise ValueError("api_token must be a valid bearer credential")
        if not local and not token:
            raise ValueError("non-loopback API binding requires api_token")
        if self.heartbeat_seconds >= self.lease_seconds / 2:
            raise ValueError("heartbeat must be less than half the lease duration")
        validate_tempo_url(self.tempo_url)
        validate_tempo_trace_url_template(self.tempo_trace_url_template)
        if self.target_ca_bundle is not None:
            path = Path(self.target_ca_bundle)
            if not path.is_absolute():
                raise ValueError("target_ca_bundle must be an absolute path")
            try:
                ssl.create_default_context().load_verify_locations(cafile=path)
            except (OSError, ssl.SSLError):
                raise ValueError("target_ca_bundle_invalid") from None
        return self

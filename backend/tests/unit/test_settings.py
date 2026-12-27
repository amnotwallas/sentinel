from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from sentinel.api import main as api_main
from sentinel.config import Settings
from sentinel.worker import main as worker_main


def test_remote_bind_requires_token() -> None:
    with pytest.raises(ValidationError):
        Settings(api_host="0.0.0.0", api_token=None)


def test_retention_defaults_and_bounds() -> None:
    settings = Settings()
    assert settings.artifact_retention_days == 7
    assert settings.execution_retention_days == 30
    assert settings.retention_batch_size == 100

    with pytest.raises(ValidationError):
        Settings(artifact_retention_days=31)
    with pytest.raises(ValidationError):
        Settings(execution_retention_days=29)
    with pytest.raises(ValidationError):
        Settings(retention_batch_size=1001)
    assert Settings(artifact_retention_days=30, execution_retention_days=30)


@pytest.mark.parametrize("token", ["", "   ", "bad token", "canary\r\nvalue"])
def test_configured_token_must_be_a_safe_bearer_value(token: str) -> None:
    with pytest.raises(ValidationError):
        Settings(api_token=SecretStr(token))


def test_cors_origins_are_exact_http_origins() -> None:
    origins = Settings(cors_allowed_origins=["https://sentinel.example.test"]).cors_allowed_origins
    assert origins == ["https://sentinel.example.test"]
    for origin in ("*", "https://sentinel.example.test/", "https://example.test/path"):
        with pytest.raises(ValidationError):
            Settings(cors_allowed_origins=[origin])


def test_cors_origins_are_normalized_to_browser_serialization() -> None:
    settings = Settings(
        cors_allowed_origins=[
            "HTTPS://SENTINEL.EXAMPLE.TEST:443",
            "http://[2001:0db8:0:0::1]:80",
            "http://0x7f.1",
        ]
    )
    assert settings.cors_allowed_origins == [
        "https://sentinel.example.test",
        "http://[2001:db8::1]",
        "http://127.0.0.1",
    ]

    with pytest.raises(ValidationError, match="unique"):
        Settings(
            cors_allowed_origins=[
                "https://sentinel.example.test",
                "HTTPS://SENTINEL.EXAMPLE.TEST:443",
            ]
        )


def test_heartbeat_cannot_outlive_lease() -> None:
    with pytest.raises(ValidationError):
        Settings(lease_seconds=30, heartbeat_seconds=30)


def test_database_requires_postgresql() -> None:
    with pytest.raises(ValidationError):
        Settings(database_url=SecretStr("sqlite:///:memory:"))


def test_settings_repr_hides_credentials() -> None:
    settings = Settings(
        database_url=SecretStr("postgresql+psycopg://user:canary-password@localhost/test"),
        api_token=SecretStr("canary-token"),
    )
    assert "canary" not in repr(settings)


def test_target_ca_bundle_requires_absolute_valid_pem(tmp_path: Path) -> None:
    invalid = tmp_path / "invalid.pem"
    invalid.write_text("not-a-certificate", encoding="utf-8")
    with pytest.raises(ValidationError):
        Settings(target_ca_bundle=str(invalid))
    with pytest.raises(ValidationError):
        Settings(target_ca_bundle="relative.pem")


def test_target_ca_bundle_path_is_not_in_settings_repr() -> None:
    settings = Settings(target_ca_bundle=None)
    assert "target_ca_bundle" not in repr(settings)


@pytest.mark.parametrize(
    "template",
    [
        "http://tempo.example.test/traces/{trace_id}/{trace_id}",
        "http://user:password@tempo.example.test/traces/{trace_id}",
        "http://tempo.example.test/traces/{trace_id}?token=secret",
        "ftp://tempo.example.test/traces/{trace_id}",
        "tempo.example.test/traces/{trace_id}",
    ],
)
def test_tempo_trace_url_template_rejects_unsafe_shapes(template: str) -> None:
    with pytest.raises(ValidationError):
        Settings(tempo_trace_url_template=template)


def test_tempo_trace_url_template_is_optional_and_exactly_one_placeholder() -> None:
    assert Settings().tempo_trace_url_template is None
    assert (
        Settings(
            tempo_trace_url_template="https://grafana.example.test/traces/{trace_id}"
        ).tempo_trace_url_template
        == "https://grafana.example.test/traces/{trace_id}"
    )


def test_target_ports_default_to_http_and_https() -> None:
    assert Settings().target_allowed_ports == [80, 443]


def test_target_ports_are_read_as_a_json_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SENTINEL_TARGET_ALLOWED_PORTS", "[3000,8080]")
    assert Settings().target_allowed_ports == [3000, 8080]


@pytest.mark.parametrize("value", ["[]", "[0]", "[65536]", "3000"])
def test_invalid_target_ports_stop_startup(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("SENTINEL_TARGET_ALLOWED_PORTS", value)
    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.parametrize("value", ["3000,8080", "", "[0]"])
@pytest.mark.parametrize("entry_point", [api_main.main, worker_main.main], ids=["api", "worker"])
def test_startup_reports_unreadable_settings_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch, entry_point: Callable[[], None], value: str
) -> None:
    monkeypatch.setenv("SENTINEL_TARGET_ALLOWED_PORTS", value)
    with pytest.raises(SystemExit, match="^invalid_configuration$"):
        entry_point()

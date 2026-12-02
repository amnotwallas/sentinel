from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi.exceptions import RequestValidationError
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

import sentinel.api.app as api_app
from sentinel.api.app import create_app
from sentinel.api.problems import validation_problem
from sentinel.config import Settings


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async def database() -> bool:
        return True

    async def tempo() -> bool:
        return False

    app = create_app(Settings(), database_probe=database, tempo_probe=tempo)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://testserver"
        ) as client,
    ):
        yield client


async def test_tempo_degradation_does_not_fail_readiness(client: httpx.AsyncClient) -> None:
    response = await client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "postgres": "available", "tempo": "unavailable"}


async def test_liveness_does_not_need_database(client: httpx.AsyncClient) -> None:
    response = await client.get("/health/live")
    assert response.json() == {"status": "alive"}


async def test_unknown_route_returns_problem_without_echoing_path(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/canary-secret")
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "resource_not_found"
    assert "canary-secret" not in response.text


async def test_database_unavailable_returns_503() -> None:
    async def unavailable() -> bool:
        return False

    app = create_app(Settings(), database_probe=unavailable, tempo_probe=unavailable)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://testserver"
        ) as client,
    ):
        response = await client.get("/health/ready")
    assert response.status_code == 503
    assert response.json()["postgres"] == "unavailable"


async def test_remote_bind_protects_api_docs_but_allows_liveness() -> None:
    app = create_app(Settings(api_host="0.0.0.0", api_token=SecretStr("canary-token")))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://testserver"
        ) as client,
    ):
        assert (await client.get("/health/live")).status_code == 200
        assert (await client.get("/openapi.json")).status_code == 401
        response = await client.get(
            "/openapi.json", headers={"Authorization": "Bearer canary-token"}
        )
        assert response.status_code == 200
        assert "canary-token" not in response.text


async def test_cors_is_exact_and_openapi_requires_bearer_when_configured() -> None:
    app = create_app(
        Settings(
            api_host="0.0.0.0",
            api_token=SecretStr("canary-token"),
            cors_allowed_origins=["HTTPS://SENTINEL.EXAMPLE.TEST:443"],
        )
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://testserver"
        ) as client,
    ):
        allowed = await client.options(
            "/api/v1/projects",
            headers={
                "Origin": "https://sentinel.example.test",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )
        denied = await client.options(
            "/api/v1/projects",
            headers={
                "Origin": "https://attacker.example.test",
                "Access-Control-Request-Method": "GET",
            },
        )
        schema = (
            await client.get("/openapi.json", headers={"Authorization": "Bearer canary-token"})
        ).json()

    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "https://sentinel.example.test"
    assert "access-control-allow-credentials" not in allowed.headers
    assert denied.status_code == 400
    assert "access-control-allow-origin" not in denied.headers
    assert schema["components"]["securitySchemes"]["BearerAuth"] == {
        "type": "http",
        "scheme": "bearer",
        "description": "Required when configured or when the API binds beyond loopback.",
    }
    assert schema["paths"]["/api/v1/projects"]["get"]["security"] == [{"BearerAuth": []}]
    assert schema["paths"]["/health/live"]["get"]["security"] == []


def test_validation_problem_does_not_echo_input() -> None:
    # All exposed M1 routes have no user inputs; characterization of shared error renderer.
    error = RequestValidationError([{"type": "bad", "loc": ["body"], "input": "canary-secret"}])
    response = validation_problem(error)
    assert response.status_code == 422
    assert b"canary-secret" not in response.body


async def test_non_ascii_authentication_header_is_rejected_cleanly() -> None:
    app = create_app(Settings(api_host="0.0.0.0", api_token=SecretStr("canary-token")))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://testserver"
        ) as client,
    ):
        response = await client.get("/openapi.json", headers={b"Authorization": b"Bearer \xff"})
    assert response.status_code == 401
    assert response.json()["code"] == "authentication_required"


async def test_api_request_span_contains_only_safe_route_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(api_app, "provider", lambda *_: provider)

    async def ready() -> bool:
        return True

    app = create_app(Settings(), database_probe=ready, tempo_probe=ready)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://testserver"
        ) as client,
    ):
        response = await client.get("/health/live")

    assert response.status_code == 200
    spans = exporter.get_finished_spans()
    request_span = next(span for span in spans if span.name == "sentinel.api.request")
    assert request_span.attributes == {
        "http.request.method": "GET",
        "http.route": "/health/live",
        "http.response.status_code": 200,
    }

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

import pytest
from opentelemetry.sdk.trace import TracerProvider
from pydantic import SecretStr
from sqlalchemy.orm import Session, sessionmaker

from sentinel.catalog.environments import TargetPolicy
from sentinel.config import Settings
from sentinel.execution.domain import Lease
from sentinel.execution.orchestration import ExecutionOrchestrator
from sentinel.execution.ports import NO_CANCELLATION
from sentinel.persistence.orchestration import PostgresOrchestrationStore
from sentinel.security.secrets import EnvironmentSecretResolver
from sentinel.telemetry.execution import OpenTelemetryTraceLifecycle
from sentinel.transport.http import HTTPTransportAdapter
from sentinel.worker.execution import build_execution_orchestrator, execution_handler
from sentinel.worker.runtime import HandlerCompletion, WorkerCancellation
from tests.unit.test_http_transport import request, server

LEASE = Lease(
    UUID("20000000-0000-4000-8000-000000000001"),
    UUID("20000000-0000-4000-8000-000000000002"),
    "execute_execution",
    UUID("20000000-0000-4000-8000-000000000003"),
    UUID("20000000-0000-4000-8000-000000000004"),
    datetime(2030, 1, 1, tzinfo=UTC),
    1,
)
LOOPBACK = ("127.0.0.1/32",)


async def test_execution_handler_runs_orchestrator_and_owns_job_completion() -> None:
    class RecordingOrchestrator:
        def __init__(self) -> None:
            self.calls: list[tuple[Lease, WorkerCancellation]] = []

        def run(self, lease: Lease, cancellation: WorkerCancellation) -> None:
            self.calls.append((lease, cancellation))

    orchestrator = RecordingOrchestrator()
    cancellation = WorkerCancellation()

    result = await execution_handler(cast(ExecutionOrchestrator, orchestrator))(LEASE, cancellation)

    assert result == HandlerCompletion.DURABLY_COMPLETED
    assert orchestrator.calls == [(LEASE, cancellation)]


def test_runtime_composition_uses_frozen_execution_security_adapters() -> None:
    sessions = cast(sessionmaker[Session], object())
    settings = Settings(
        database_url=SecretStr("postgresql+psycopg://sentinel:test@127.0.0.1/sentinel")
    )
    tracer = TracerProvider().get_tracer("sentinel.test.worker")

    orchestrator = build_execution_orchestrator(sessions, settings, tracer)

    assert isinstance(orchestrator.store, PostgresOrchestrationStore)
    assert isinstance(orchestrator.transport, HTTPTransportAdapter)
    assert isinstance(orchestrator.secrets_resolver, EnvironmentSecretResolver)
    assert isinstance(orchestrator.traces, OpenTelemetryTraceLifecycle)


@pytest.mark.parametrize(
    ("deployment_permits_port", "environment_policy", "outcome", "requests_received"),
    [
        (True, lambda port: TargetPolicy(allowed_cidrs=LOOPBACK), "response_received", 1),
        (False, lambda port: TargetPolicy(allowed_cidrs=LOOPBACK), "target_denied", 0),
        (True, lambda port: TargetPolicy(), "target_denied", 0),
        (
            True,
            lambda port: TargetPolicy(allowed_cidrs=LOOPBACK, allowed_ports=(443,)),
            "target_denied",
            0,
        ),
        (
            False,
            lambda port: TargetPolicy(allowed_cidrs=LOOPBACK, allowed_ports=(port,)),
            "target_denied",
            0,
        ),
    ],
    ids=["permitted", "default", "private-address", "environment-narrows", "cannot-widen"],
)
def test_worker_enforces_configured_target_ports(
    deployment_permits_port: bool,
    environment_policy: Callable[[int], TargetPolicy],
    outcome: str,
    requests_received: int,
) -> None:
    instance, port, received = server((200, {}, b"ok"))
    try:
        settings = Settings(target_allowed_ports=[port] if deployment_permits_port else [80, 443])
        orchestrator = build_execution_orchestrator(
            cast(sessionmaker[Session], object()), settings, TracerProvider().get_tracer("test")
        )
        result = orchestrator.transport.dispatch_cancellable(
            replace(
                request(f"http://127.0.0.1:{port}/health"),
                target_policy=environment_policy(port),
            ),
            NO_CANCELLATION,
        )
    finally:
        instance.shutdown()
        instance.server_close()
    assert result.outcome == outcome
    assert len(received) == requests_received

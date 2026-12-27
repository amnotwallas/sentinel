from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from sentinel.execution.attempts import ResponseArtifact
from sentinel.execution.domain import (
    DispatchCertainty,
    InfrastructureFailure,
    Lease,
    TransportOutcome,
)
from sentinel.persistence.attempts import AttemptConflict
from sentinel.persistence.orchestration import PostgresOrchestrationStore

LEASE = Lease(
    UUID("70000000-0000-4000-8000-000000000001"),
    UUID("70000000-0000-4000-8000-000000000002"),
    "execute_execution",
    UUID("70000000-0000-4000-8000-000000000003"),
    UUID("70000000-0000-4000-8000-000000000004"),
    datetime(2030, 1, 1, tzinfo=UTC),
    1,
)
ATTEMPT_ID = LEASE.subject_id
NOW = datetime(2030, 1, 1, tzinfo=UTC)


class BrokenSessions:
    @contextmanager
    def begin(self) -> Iterator[Session]:
        raise OperationalError(
            "SELECT synthetic-sensitive-detail",
            {},
            RuntimeError("synthetic-sensitive-detail"),
        )
        yield cast(Session, object())


def test_database_operational_error_is_sanitized_as_retryable_infrastructure_failure() -> None:
    store = PostgresOrchestrationStore(cast(sessionmaker[Session], BrokenSessions()))

    with pytest.raises(InfrastructureFailure) as captured:
        store.complete_execution(LEASE)

    assert str(captured.value) == "database_operation_failed"
    assert "synthetic-sensitive-detail" not in str(captured.value)


@pytest.mark.parametrize(
    ("outcome", "truncated"),
    [
        (TransportOutcome.DNS_FAILURE, False),
        (TransportOutcome.RESPONSE_RECEIVED, True),
        (TransportOutcome.RESPONSE_LIMIT_EXCEEDED, False),
    ],
)
def test_response_outcome_must_describe_the_bounded_capture(
    outcome: TransportOutcome, truncated: bool
) -> None:
    store = PostgresOrchestrationStore(cast(sessionmaker[Session], BrokenSessions()))
    artifact = ResponseArtifact(
        ATTEMPT_ID, 200, {}, "text", "bounded", 7, truncated, False, NOW, NOW + timedelta(days=7)
    )
    with pytest.raises(AttemptConflict):
        store.record_response(ATTEMPT_ID, LEASE, artifact, outcome=outcome)


@pytest.mark.parametrize(
    ("outcome", "certainty"),
    [
        (TransportOutcome.DNS_FAILURE, DispatchCertainty.NOT_SENT),
        (TransportOutcome.RESPONSE_LIMIT_EXCEEDED, DispatchCertainty.POSSIBLY_SENT),
    ],
    ids=["not-sent-without-proof", "bounded-capture-as-failure"],
)
def test_transport_failure_requires_valid_evidence(
    outcome: TransportOutcome, certainty: DispatchCertainty
) -> None:
    store = PostgresOrchestrationStore(cast(sessionmaker[Session], BrokenSessions()))
    with pytest.raises(AttemptConflict):
        store.record_transport_failure(ATTEMPT_ID, LEASE, outcome=outcome, certainty=certainty)

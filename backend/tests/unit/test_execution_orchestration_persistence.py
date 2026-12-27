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
    AttemptState,
    DispatchCertainty,
    InfrastructureFailure,
    InvalidTransition,
    Lease,
    TransportOutcome,
)
from sentinel.persistence.attempts import AttemptConflict, set_dispatch
from sentinel.persistence.models import TestAttemptRow as AttemptRow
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


IDENTITY = {"fingerprint": "a" * 64, "trace_id": "b" * 32, "span_id": "c" * 16}


def test_a_dispatched_attempt_cannot_be_dispatched_again() -> None:
    row = AttemptRow(state=AttemptState.PREPARED)
    set_dispatch(row, now=NOW, **IDENTITY)

    with pytest.raises(InvalidTransition):
        set_dispatch(row, now=NOW + timedelta(seconds=1), **{**IDENTITY, "trace_id": "d" * 32})

    assert (row.primary_trace_id, row.dispatch_recorded_at) == ("b" * 32, NOW)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("fingerprint", "a" * 63),
        ("trace_id", "B" * 32),
        ("trace_id", "0" * 32),
        ("span_id", "c" * 17),
        ("span_id", "0" * 16),
    ],
)
def test_invalid_dispatch_identity_leaves_the_attempt_prepared(field: str, value: str) -> None:
    row = AttemptRow(state=AttemptState.PREPARED)

    with pytest.raises(AttemptConflict):
        set_dispatch(row, now=NOW, **{**IDENTITY, field: value})

    assert (row.state, row.primary_trace_id) == (AttemptState.PREPARED, None)

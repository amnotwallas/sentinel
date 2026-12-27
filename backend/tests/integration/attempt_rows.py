"""Attempt rows written directly, without a lease, to set up persistence tests."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from sentinel.execution.attempts import ResponseArtifact
from sentinel.execution.domain import AttemptState, DispatchCertainty, TransportOutcome
from sentinel.persistence.attempts import set_dispatch
from sentinel.persistence.models import (
    ExecutionItemRow,
    ExecutionRow,
    ResponseArtifactRow,
    TestAttemptRow,
)
from sentinel.persistence.trace_references import TraceReferenceRepository


def _scope(
    session: Session, attempt_id: UUID
) -> tuple[TestAttemptRow, ExecutionItemRow, ExecutionRow]:
    attempt = session.get_one(TestAttemptRow, attempt_id)
    item = session.get_one(ExecutionItemRow, attempt.execution_item_id)
    return attempt, item, session.get_one(ExecutionRow, item.execution_id)


def prepare_attempt(factory: sessionmaker[Session], item_id: UUID, *, now: datetime) -> UUID:
    attempt_id = uuid4()
    with factory.begin() as session:
        item = session.get_one(ExecutionItemRow, item_id)
        sequence = session.scalar(
            select(func.max(TestAttemptRow.sequence)).where(
                TestAttemptRow.execution_item_id == item_id
            )
        )
        session.add(
            TestAttemptRow(
                id=attempt_id,
                execution_item_id=item_id,
                sequence=(sequence or 0) + 1,
                result_contract_version=item.result_contract_version,
                state=AttemptState.PREPARED,
                dispatch_certainty=DispatchCertainty.NOT_STARTED,
                created_at=now,
                included_in_verdict=True,
            )
        )
    return attempt_id


def dispatch_attempt(
    factory: sessionmaker[Session],
    attempt_id: UUID,
    *,
    now: datetime,
    fingerprint: str = "a" * 64,
    trace_id: str = "b" * 32,
    span_id: str = "c" * 16,
) -> None:
    with factory.begin() as session:
        attempt, item, execution = _scope(session, attempt_id)
        set_dispatch(attempt, fingerprint=fingerprint, trace_id=trace_id, span_id=span_id, now=now)
        TraceReferenceRepository.create_primary(
            session,
            attempt=attempt,
            item=item,
            execution=execution,
            trace_id=trace_id,
            span_id=span_id,
            now=now,
        )


def finish_attempt(
    factory: sessionmaker[Session],
    attempt_id: UUID,
    *,
    now: datetime,
    outcome: TransportOutcome,
    certainty: DispatchCertainty,
    artifact: ResponseArtifact | None = None,
) -> None:
    """End the attempt only; the item and execution keep their status."""
    accepted = outcome in {
        TransportOutcome.RESPONSE_RECEIVED,
        TransportOutcome.RESPONSE_LIMIT_EXCEEDED,
    }
    with factory.begin() as session:
        attempt, _, execution = _scope(session, attempt_id)
        if artifact is not None:
            session.add(
                ResponseArtifactRow(
                    attempt_id=attempt_id,
                    status_code=artifact.status_code,
                    headers=artifact.headers,
                    body_kind=artifact.body_kind,
                    body_content=artifact.body_content,
                    source_bytes_captured=artifact.source_bytes_captured,
                    truncated=artifact.truncated,
                    redaction_unavailable=artifact.redaction_unavailable,
                    recorded_at=artifact.recorded_at,
                    expires_at=artifact.expires_at,
                )
            )
            attempt.response_recorded_at = artifact.recorded_at
        attempt.state = (
            AttemptState.RESPONSE_RECEIVED if accepted else AttemptState.TRANSPORT_FAILED
        )
        attempt.dispatch_certainty = certainty
        attempt.transport_outcome = outcome
        attempt.finished_at = now
        attempt.duration_ms = int((now - attempt.created_at).total_seconds() * 1000)
        TraceReferenceRepository.finalize_primary(
            session, attempt=attempt, terminal_at=now, execution_id=execution.id
        )

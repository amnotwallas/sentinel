"""Attempt row mapping and the dispatch checkpoint shared by PostgreSQL adapters."""

from __future__ import annotations

import re
from datetime import datetime

from sentinel.execution.attempts import AttemptRecord
from sentinel.execution.domain import (
    AttemptState,
    DispatchCertainty,
    InvalidTransition,
    PreparationErrorCode,
    RedirectRejectionCode,
    TransportOutcome,
)
from sentinel.persistence.models import TestAttemptRow


class AttemptNotFound(LookupError):
    pass


class AttemptConflict(ValueError):
    pass


def attempt_record(row: TestAttemptRow) -> AttemptRecord:
    return AttemptRecord(
        id=row.id,
        execution_item_id=row.execution_item_id,
        sequence=row.sequence,
        state=AttemptState(row.state),
        dispatch_certainty=DispatchCertainty(row.dispatch_certainty),
        request_fingerprint=row.request_fingerprint,
        created_at=row.created_at,
        dispatch_recorded_at=row.dispatch_recorded_at,
        response_recorded_at=row.response_recorded_at,
        finished_at=row.finished_at,
        duration_ms=row.duration_ms,
        transport_outcome=(
            TransportOutcome(row.transport_outcome) if row.transport_outcome is not None else None
        ),
        preparation_error_code=(
            PreparationErrorCode(row.preparation_error_code)
            if row.preparation_error_code is not None
            else None
        ),
        redirect_rejection_code=(
            RedirectRejectionCode(row.redirect_rejection_code)
            if row.redirect_rejection_code is not None
            else None
        ),
        replay_successor_id=row.replay_successor_id,
        primary_trace_id=row.primary_trace_id,
        client_span_id=row.client_span_id,
        included_in_verdict=row.included_in_verdict,
        result_contract_version=row.result_contract_version,
        verdict=row.verdict,
        evaluation_error_code=row.evaluation_error_code,
    )


def set_dispatch(
    row: TestAttemptRow, *, fingerprint: str, trace_id: str, span_id: str, now: datetime
) -> None:
    if row.state != AttemptState.PREPARED:
        raise InvalidTransition(f"invalid attempt transition: {row.state} -> dispatching")
    if (
        re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None
        or re.fullmatch(r"[0-9a-f]{32}", trace_id) is None
        or re.fullmatch(r"[0-9a-f]{16}", span_id) is None
        or set(trace_id) == {"0"}
        or set(span_id) == {"0"}
    ):
        raise AttemptConflict("invalid dispatch identity")
    row.state = AttemptState.DISPATCHING
    row.dispatch_certainty = DispatchCertainty.POSSIBLY_SENT
    row.request_fingerprint = fingerprint
    row.primary_trace_id = trace_id
    row.client_span_id = span_id
    row.dispatch_recorded_at = now

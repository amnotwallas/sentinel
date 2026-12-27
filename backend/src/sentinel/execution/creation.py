from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Protocol
from uuid import UUID

from sentinel.catalog.changes import ChangeEvent
from sentinel.execution.attempts import AttemptRecord, ResponseArtifact, TraceReferenceRecord
from sentinel.regression.policy import canonical_json
from sentinel.regression.read_models import (
    ChangeRead,
    ComparisonRead,
    EvaluationRead,
    PromotionRead,
)


class ExecutionError(Exception):
    pass


class ExecutionResourceNotFound(ExecutionError):
    pass


class ExecutionIdempotencyConflict(ExecutionError):
    pass


class ExecutionValidationError(ExecutionError):
    pass


class ExecutionInfrastructureError(ExecutionError):
    pass


@dataclass(frozen=True, slots=True)
class ExecutionItemRecord:
    id: UUID
    ordinal: int
    test_case_id: UUID
    test_case_revision_id: UUID
    test_case_revision_version: int
    status: str
    verdict: str | None
    started_at: datetime | None
    finished_at: datetime | None
    attempts: tuple[AttemptRecord, ...] = ()
    attempt_count: int = 0
    attempts_truncated: bool = False
    baseline_activation_id: UUID | None = None
    baseline_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class AttemptReadRecord:
    execution_id: UUID
    attempt: AttemptRecord
    artifact: ResponseArtifact | None
    read_at: datetime
    comparison: ComparisonRead | None = None
    evaluations: tuple[EvaluationRead, ...] = ()
    promotion: PromotionRead | None = None
    trace_references: tuple[TraceReferenceRecord, ...] = ()
    trace_references_truncated: bool = False


@dataclass(frozen=True, slots=True)
class ExecutionRecord:
    id: UUID
    project_id: UUID
    environment_id: UUID
    environment_revision_id: UUID
    source_type: str
    source_id: UUID
    source_revision_id: UUID
    status: str
    verdict: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    items: tuple[ExecutionItemRecord, ...]
    pinned_change_events: tuple[ChangeEvent, ...] = ()
    change_evidence: ChangeRead = ChangeRead(())

    @property
    def completed_item_count(self) -> int:
        return sum(
            item.status in {"completed", "failed", "indeterminate", "skipped"}
            for item in self.items
        )


@dataclass(frozen=True, slots=True)
class ExecutionPageRecord:
    items: tuple[ExecutionRecord, ...]
    next_after: tuple[datetime, UUID] | None


@dataclass(frozen=True, slots=True)
class ExecutionCreateCommand:
    environment_id: UUID
    test_case_id: UUID | None = None
    suite_id: UUID | None = None


def hash_idempotency_key(value: str) -> str:
    return sha256(value.encode("ascii")).hexdigest()


def request_hash(command: ExecutionCreateCommand) -> str:
    payload = {
        "environment_id": str(command.environment_id),
        "suite_id": str(command.suite_id) if command.suite_id is not None else None,
        "test_case_id": str(command.test_case_id) if command.test_case_id is not None else None,
    }
    return sha256(canonical_json(payload).encode("utf-8")).hexdigest()


class ExecutionService(Protocol):
    """Atomic execution creation and bounded reads."""

    def create(
        self, command: ExecutionCreateCommand, *, idempotency_key: str | None = None
    ) -> ExecutionRecord: ...

    def get(self, execution_id: UUID) -> ExecutionRecord | None: ...

    def get_attempt(self, attempt_id: UUID) -> AttemptReadRecord | None: ...

    def list(
        self,
        *,
        limit: int,
        after: tuple[datetime, UUID] | None = None,
        project_id: UUID | None = None,
        environment_id: UUID | None = None,
        test_case_id: UUID | None = None,
        suite_id: UUID | None = None,
        status: str | None = None,
        verdict: str | None = None,
        created_from: datetime | None = None,
        created_before: datetime | None = None,
    ) -> ExecutionPageRecord: ...

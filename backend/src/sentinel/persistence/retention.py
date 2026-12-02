"""Bounded, restartable deletion of expired execution data."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import case, delete, exists, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.sql import Select

from sentinel.execution.domain import InfrastructureFailure
from sentinel.persistence.models import (
    ExecutionItemRow,
    ExecutionRow,
    IdempotencyRecordRow,
    JobRow,
    ResponseArtifactRow,
    TestAttemptRow,
)


@dataclass(frozen=True)
class RetentionBatch:
    artifacts_deleted: int
    executions_deleted: int
    has_more: bool


class PostgresRetentionStore:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        *,
        clock: Callable[[], datetime] | None = None,
        artifact_retention: timedelta = timedelta(days=7),
        execution_retention: timedelta = timedelta(days=30),
        batch_size: int = 100,
    ) -> None:
        if artifact_retention <= timedelta(0) or execution_retention <= timedelta(0):
            raise ValueError("retention periods must be positive")
        if not 1 <= batch_size <= 1000:
            raise ValueError("retention batch_size must be between 1 and 1000")
        self.sessions = sessions
        self.clock = clock or (lambda: datetime.now(UTC))
        self.artifact_retention = artifact_retention
        self.execution_retention = execution_retention
        self.batch_size = batch_size

    def run_batch(self) -> RetentionBatch:
        now = self.clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("retention clock must return an aware datetime")
        cutoff = now - self.execution_retention
        try:
            with self.sessions.begin() as session:
                artifact_ids = session.scalars(
                    select(ResponseArtifactRow.attempt_id)
                    .where(ResponseArtifactRow.expires_at <= now)
                    .order_by(ResponseArtifactRow.expires_at, ResponseArtifactRow.attempt_id)
                    .limit(self.batch_size)
                    .with_for_update(skip_locked=True)
                ).all()
                artifacts_deleted = 0
                if artifact_ids:
                    session.execute(
                        delete(ResponseArtifactRow)
                        .where(ResponseArtifactRow.attempt_id.in_(artifact_ids))
                        .execution_options(synchronize_session=False)
                    )
                    artifacts_deleted = len(artifact_ids)

                execution_ids = session.scalars(
                    self._eligible_executions(cutoff)
                    .order_by(ExecutionRow.finished_at, ExecutionRow.id)
                    .limit(self.batch_size)
                    .with_for_update(of=ExecutionRow, skip_locked=True)
                ).all()
                if execution_ids:
                    self._delete_execution_history(session, execution_ids)

                has_more = self._has_more(session, now, cutoff)
                return RetentionBatch(artifacts_deleted, len(execution_ids), has_more)
        except OperationalError:
            raise InfrastructureFailure("retention_database_operation_failed") from None

    @staticmethod
    def _eligible_executions(cutoff: datetime) -> Select[tuple[UUID]]:
        active_job = select(JobRow.id).where(
            JobRow.subject_id == ExecutionRow.id,
            JobRow.state.in_(("pending", "leased")),
        )
        artifact = (
            select(ResponseArtifactRow.attempt_id)
            .join(TestAttemptRow, TestAttemptRow.id == ResponseArtifactRow.attempt_id)
            .join(
                ExecutionItemRow,
                ExecutionItemRow.id == TestAttemptRow.execution_item_id,
            )
            .where(ExecutionItemRow.execution_id == ExecutionRow.id)
        )
        return select(ExecutionRow.id).where(
            ExecutionRow.status.in_(("completed", "failed")),
            ExecutionRow.finished_at <= cutoff,
            ~exists(active_job),
            ~exists(artifact),
        )

    def _has_more(self, session: Session, now: datetime, cutoff: datetime) -> bool:
        expired_artifacts = session.scalar(
            select(
                exists(
                    select(ResponseArtifactRow.attempt_id).where(
                        ResponseArtifactRow.expires_at <= now
                    )
                )
            )
        )
        if expired_artifacts:
            return True
        return bool(session.scalar(select(self._eligible_executions(cutoff).exists())))

    @staticmethod
    def _delete_execution_history(session: Session, execution_ids: Sequence[UUID]) -> None:
        item_ids = select(ExecutionItemRow.id).where(
            ExecutionItemRow.execution_id.in_(execution_ids)
        )
        attempt_ids = select(TestAttemptRow.id).where(
            TestAttemptRow.execution_item_id.in_(item_ids)
        )
        session.execute(
            delete(IdempotencyRecordRow)
            .where(IdempotencyRecordRow.execution_id.in_(execution_ids))
            .execution_options(synchronize_session=False)
        )
        session.execute(
            delete(JobRow)
            .where(JobRow.subject_id.in_(execution_ids))
            .execution_options(synchronize_session=False)
        )
        session.execute(
            update(TestAttemptRow)
            .where(TestAttemptRow.id.in_(attempt_ids))
            .values(
                state=case(
                    (TestAttemptRow.state == "replay_scheduled", "failed"),
                    else_=TestAttemptRow.state,
                ),
                replay_successor_id=None,
            )
            .execution_options(synchronize_session=False)
        )
        session.execute(
            delete(TestAttemptRow)
            .where(TestAttemptRow.id.in_(attempt_ids))
            .execution_options(synchronize_session=False)
        )
        session.execute(
            delete(ExecutionItemRow)
            .where(ExecutionItemRow.execution_id.in_(execution_ids))
            .execution_options(synchronize_session=False)
        )
        session.execute(
            delete(ExecutionRow)
            .where(ExecutionRow.id.in_(execution_ids))
            .execution_options(synchronize_session=False)
        )

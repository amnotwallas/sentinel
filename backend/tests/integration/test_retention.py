from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from sentinel.execution.attempts import ResponseArtifact
from sentinel.execution.domain import DispatchCertainty, TransportOutcome
from sentinel.persistence.models import (
    BaselineActivationRow,
    BaselineComparisonRow,
    BaselineRow,
    ChangeEventRow,
    EvaluationRow,
    ExecutionItemRow,
    ExecutionRow,
    IdempotencyRecordRow,
    JobRow,
    ProjectRow,
    ResponseArtifactRow,
    TestAttemptRow,
    TestCaseRevisionRow,
    TraceReferenceRow,
)
from sentinel.persistence.queue import PostgresJobStore
from sentinel.persistence.retention import PostgresRetentionStore
from sentinel.regression.baselines import BaselineScope, ScopeState, make_scope_etag
from tests.integration.attempt_rows import dispatch_attempt, finish_attempt, prepare_attempt
from tests.integration.test_m4_baseline_services import (
    NOW,
    _add_source,
    _ids,
    _seed_evaluable_scope,
    _service,
)

pytestmark = pytest.mark.integration


def _store(
    factory: sessionmaker[Session],
    now: Callable[[], datetime],
    *,
    batch_size: int = 100,
) -> PostgresRetentionStore:
    return PostgresRetentionStore(
        factory,
        clock=now,
        artifact_retention=timedelta(days=7),
        execution_retention=timedelta(days=30),
        batch_size=batch_size,
    )


def _live_execution(factory: sessionmaker[Session], ids: Mapping[str, UUID]) -> tuple[UUID, UUID]:
    execution_id, item_id, job_id = uuid4(), uuid4(), uuid4()
    with factory.begin() as session:
        session.add(
            ExecutionRow(
                id=execution_id,
                project_id=ids["project"],
                environment_id=ids["environment"],
                environment_revision_id=ids["environment_revision"],
                source_type="test_case",
                source_id=ids["test_case"],
                source_revision_id=ids["test_case_revision"],
                status="running",
                verdict=None,
                result_contract_version=1,
                created_at=NOW,
                started_at=NOW,
                finished_at=None,
            )
        )
        session.flush()
        session.add_all(
            [
                ExecutionItemRow(
                    id=item_id,
                    execution_id=execution_id,
                    ordinal=0,
                    project_id=ids["project"],
                    test_case_id=ids["test_case"],
                    test_case_revision_id=ids["test_case_revision"],
                    test_case_revision_version=1,
                    result_contract_version=1,
                    baseline_activation_id=None,
                    baseline_id=None,
                    status="running",
                    verdict=None,
                    started_at=NOW,
                    finished_at=None,
                ),
                JobRow(
                    id=job_id,
                    kind="execute_execution",
                    subject_id=execution_id,
                    state="pending",
                    available_at=NOW,
                    delivery_count=0,
                    max_deliveries=3,
                    created_at=NOW,
                ),
            ]
        )
    return execution_id, item_id


def _add_replay_chain(factory: sessionmaker[Session], item_id: UUID) -> tuple[UUID, UUID]:
    predecessor_id, successor_id = uuid4(), uuid4()
    with factory.begin() as session:
        session.add(
            TestAttemptRow(
                id=successor_id,
                execution_item_id=item_id,
                sequence=3,
                result_contract_version=1,
                state="prepared",
                dispatch_certainty="not_started",
                created_at=NOW,
                included_in_verdict=True,
            )
        )
        session.flush()
        session.add(
            TestAttemptRow(
                id=predecessor_id,
                execution_item_id=item_id,
                sequence=2,
                result_contract_version=1,
                state="replay_scheduled",
                dispatch_certainty="possibly_sent",
                request_fingerprint="c" * 64,
                created_at=NOW,
                dispatch_recorded_at=NOW,
                finished_at=NOW,
                duration_ms=0,
                replay_successor_id=successor_id,
                primary_trace_id="d" * 32,
                client_span_id="e" * 16,
                included_in_verdict=False,
            )
        )
    return predecessor_id, successor_id


def test_retention_boundaries_preserve_baselines_and_live_correlation(
    engine: Engine,
) -> None:
    factory = sessionmaker(engine, expire_on_commit=False)
    ids = _seed_evaluable_scope(factory, seed=73000000)
    scope = BaselineScope(ids["test_case"], ids["environment"])
    promoted = _service(factory, ids).promote(
        scope,
        source_attempt_id=ids["attempt"],
        reason="bootstrap",
        confirmation="promote_selected_values",
        acknowledged_warnings=["missing_baseline"],
        if_match=make_scope_etag(scope, ScopeState(0, None)),
    )
    _add_source(factory, ids, seed=73000001)
    active = _ids(73000001)
    active_job_id = uuid4()
    trace_reference_id = uuid4()
    with factory.begin() as session:
        session.add(
            TraceReferenceRow(
                id=trace_reference_id,
                attempt_id=active["attempt"],
                execution_item_id=active["item"],
                execution_id=active["execution"],
                project_id=ids["project"],
                relation="primary",
                trace_id="c" * 32,
                span_id="d" * 16,
                correlation_source="sentinel_context",
                status="pending",
                deadline_at=NOW + timedelta(days=2),
                lookup_attempt_count=0,
                evidence_schema_version=1,
                evidence_json=None,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        session.flush()
        session.add_all(
            [
                IdempotencyRecordRow(
                    key_hash="a" * 64,
                    request_hash="b" * 64,
                    execution_id=ids["execution"],
                    expires_at=NOW + timedelta(hours=24),
                    created_at=NOW,
                ),
                JobRow(
                    id=active_job_id,
                    kind="correlate_trace",
                    subject_id=active["execution"],
                    trace_reference_id=trace_reference_id,
                    state="pending",
                    available_at=NOW,
                    delivery_count=0,
                    max_deliveries=3,
                    created_at=NOW,
                ),
            ]
        )
        session.add(
            JobRow(
                id=uuid4(),
                kind="execute_execution",
                subject_id=ids["execution"],
                state="succeeded",
                available_at=NOW,
                delivery_count=1,
                max_deliveries=3,
                created_at=NOW,
                finished_at=NOW,
            )
        )

    live_execution_id, live_item_id = _live_execution(factory, ids)
    queue = PostgresJobStore(factory, clock=lambda: NOW)
    lease = queue.claim(uuid4(), 60)
    assert lease is not None and lease.subject_id == live_execution_id
    artifact_attempt_id = prepare_attempt(factory, live_item_id, now=NOW)
    dispatch_attempt(
        factory,
        artifact_attempt_id,
        now=NOW,
        fingerprint="f" * 64,
        trace_id="e" * 32,
        span_id="a" * 16,
    )
    finish_attempt(
        factory,
        artifact_attempt_id,
        now=NOW,
        outcome=TransportOutcome.RESPONSE_RECEIVED,
        certainty=DispatchCertainty.RESPONSE_RECEIVED,
        artifact=ResponseArtifact(
            artifact_attempt_id,
            200,
            {},
            "json",
            {"value": "stable"},
            16,
            False,
            False,
            NOW,
            NOW + timedelta(days=7),
        ),
    )

    at_artifact_expiry = _store(factory, lambda: NOW + timedelta(days=7), batch_size=1)
    artifact_batch = at_artifact_expiry.run_batch()
    assert artifact_batch.artifacts_deleted == 1
    assert artifact_batch.executions_deleted == 0

    at_metadata_expiry = _store(factory, lambda: NOW + timedelta(days=30), batch_size=1)
    metadata_batch = at_metadata_expiry.run_batch()
    assert metadata_batch.executions_deleted == 1
    assert metadata_batch.has_more is False

    with Session(engine) as session:
        assert session.get(ExecutionRow, ids["execution"]) is None
        assert session.get(TestAttemptRow, ids["attempt"]) is None
        assert session.get(ExecutionItemRow, ids["item"]) is None
        assert session.get(ResponseArtifactRow, artifact_attempt_id) is None
        assert session.get(ExecutionRow, live_execution_id) is not None
        assert session.get(TestAttemptRow, artifact_attempt_id) is not None
        assert session.get(IdempotencyRecordRow, "a" * 64) is None
        baseline = session.get(BaselineRow, promoted.baseline.id)
        assert baseline is not None
        assert baseline.source_attempt_id == ids["attempt"]
        assert baseline.source_execution_id == ids["execution"]
        assert baseline.selected_values
        assert session.get(BaselineActivationRow, promoted.activation.id) is not None
        assert session.scalar(select(ChangeEventRow.id)) is not None
        assert session.scalar(select(ProjectRow.id)) == ids["project"]
        assert session.scalar(select(TestCaseRevisionRow.id)) == ids["test_case_revision"]
        assert session.get(ExecutionRow, active["execution"]) is not None
        assert session.get(TestAttemptRow, active["attempt"]) is not None
        assert session.get(TraceReferenceRow, trace_reference_id) is not None
        assert session.get(JobRow, active_job_id) is not None
        assert (
            session.scalar(
                select(EvaluationRow.id).where(EvaluationRow.attempt_id == ids["attempt"])
            )
            is None
        )
        assert session.get(BaselineComparisonRow, ids["attempt"]) is None


def test_retention_is_bounded_and_resumes_after_restart(engine: Engine) -> None:
    factory = sessionmaker(engine, expire_on_commit=False)
    ids = _seed_evaluable_scope(factory, seed=74000000)
    _add_source(factory, ids, seed=74000001)
    _add_source(factory, ids, seed=74000002)
    first = _ids(74000001)
    second = _ids(74000002)
    replay_attempt_ids = _add_replay_chain(factory, first["item"])

    def now() -> datetime:
        return NOW + timedelta(days=31)

    first_process = _store(factory, now, batch_size=1)
    first_batch = first_process.run_batch()
    assert first_batch.executions_deleted == 1
    assert first_batch.has_more

    restarted_process = _store(factory, now, batch_size=1)
    second_batch = restarted_process.run_batch()
    third_batch = restarted_process.run_batch()
    assert second_batch.executions_deleted == 1
    assert third_batch.executions_deleted == 1
    assert third_batch.has_more is False

    with Session(engine) as session:
        for execution_id in (ids["execution"], first["execution"], second["execution"]):
            assert session.get(ExecutionRow, execution_id) is None
        for attempt_id in replay_attempt_ids:
            assert session.get(TestAttemptRow, attempt_id) is None


def test_retention_skips_rows_locked_by_another_maintenance_transaction(engine: Engine) -> None:
    factory = sessionmaker(engine, expire_on_commit=False)
    ids = _seed_evaluable_scope(factory, seed=75000000)
    store = _store(factory, lambda: NOW + timedelta(days=31), batch_size=1)

    with Session(engine) as lock_session, lock_session.begin():
        lock_session.execute(
            select(ExecutionRow).where(ExecutionRow.id == ids["execution"]).with_for_update()
        ).scalar_one()
        with ThreadPoolExecutor(max_workers=1) as pool:
            locked_batch = pool.submit(store.run_batch).result(timeout=5)
        assert locked_batch.executions_deleted == 0

    assert store.run_batch().executions_deleted == 1

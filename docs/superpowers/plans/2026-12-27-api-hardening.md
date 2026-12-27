# API Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the worker test APIs on operator-approved ports, delete the superseded attempt store, and make the domain packages obey the documented import boundaries.

**Architecture:** One new setting feeds the deployment target policy that ADR 0007 already defines. Tests stop depending on `PostgresAttemptStore`, which production replaced with `PostgresOrchestrationStore`, so it can be deleted. SQL code moves from domain packages to `sentinel.persistence`, behind protocols, with an import test that keeps it there.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2 / pydantic-settings, SQLAlchemy 2, PostgreSQL 16, httpx/httpcore 1.0.9, pytest, Ruff, mypy strict, Docker Compose.

**Spec:** `docs/architecture/ADRs/0007-outbound-execution-safety.md` (Target policy), `docs/implementation/milestone-2.md:186` (port inheritance), `docs/architecture/README.md` §4 (module boundaries), `docs/ROADMAP.md:350` (known gap).

## Improvements and where they land

| # | Improvement | Evidence | Where |
| --- | --- | --- | --- |
| 1 | Worker only reaches ports 80/443 (bug) | `worker/execution.py:33` passes no deployment policy; reproduced on a loopback server: `target_denied` today, `200` with a policy | Task 1 |
| 2 | About 300 lines of attempt store used only by tests, plus dead ports and helpers | Production uses only `_record`, `_set_dispatch`, and two exceptions | Task 2 |
| 3 | `regression` and `telemetry` import persistence | `regression/baselines.py:13`, `telemetry/reconciliation.py:14` | Task 3 |
| 4 | `execution` contains a 750-line SQLAlchemy service | `execution/creation.py:12-40` | Task 4 |
| 5 | Hand-written OpenAPI: 2,008 lines of JSON plus patching in `api/app.py:95-265` | Of 120 published schemas, only 28 equal what Pydantic generates, 37 differ, 55 exist only by hand | Separate plan: regenerating changes the published contract, so its accepted differences need a decision first |
| 6 | `result_contract_version = 0` branches | `execution/creation.py`, `persistence/{orchestration,queue,regression}.py` | Separate plan: needs a migration and confirmation that no v0 data must survive |
| 7 | Duplicated `_definition_*` helpers and cursor decoders | `security/definition_policy.py`, `regression/policy.py`, `api/catalog/pagination.py` | Not planned: small gain; merge when those files next change |
| 8 | Product: suite runner CLI with exit code and JUnit; interviews with 3–5 developers | Not in the MVP | Needs its own scope approval |

Tasks 1, 2, and 3 are independent. Task 4 follows Tasks 2 and 3.

## Global Constraints

- Before Task 1, the pending frontend removal must be committed separately, on a branch other than `main`. Commits, pushes, and merges need the owner's authorization.
- Commit messages and PR text carry no AI attribution.
- Default behavior stays the same: with no new variable, the permitted ports are exactly 80 and 443.
- "null ports means inherit deployment policy, not bypass it; nonnull set may only narrow deployment-permitted ports. Deployment denies cannot be weakened."
- No migration, no new dependency, and no change to `docs/contracts/openapi.json`; `make check-contract` must pass after every task.
- Integration tests use a disposable PostgreSQL whose database name ends in `_test`, created with the recipe in `docs/development/quality-gates.md` ("Isolated PostgreSQL and Docker recipe"). Never run two suites against one database.
- Commands run from the repository root.

## Review Focus

- A permitted port on a private address that nobody allowlisted: still `target_denied`, and no request arrives (Task 1).
- An environment that lists a port the deployment does not permit: still `target_denied` (Task 1).
- `SENTINEL_TARGET_ALLOWED_PORTS` empty, out of range, or not a JSON list: the process refuses to start rather than falling back to all ports (Task 1).
- A truncated response recorded by the live store: keeps `response_limit_exceeded`; today only the dead store is tested for this (Task 2).
- A trace dashboard filtering on the instrumentation scope `sentinel.execution.creation`: keeps matching after the service moves (Task 4).

---

### Task 1: Operator-configured target ports

**Files:**
- Modify: `backend/src/sentinel/config.py`, `backend/src/sentinel/worker/execution.py:33`
- Modify: `infra/compose.yaml` (`&backend-environment`), `.env.example`
- Modify: `docs/operations/durable-work.md` (Operator responsibilities), `docs/architecture/README.md` §12.3, `README.md:64`, `docs/ROADMAP.md:350`
- Test: `backend/tests/unit/test_settings.py`, `backend/tests/unit/test_worker_execution.py`

**Interfaces:**
- Consumes: `DeploymentTargetPolicy(allowed_ports: tuple[int, ...] | None)` from `sentinel.security.targets`; `request()` and `server()` from `tests.unit.test_http_transport`.
- Produces: `Settings.target_allowed_ports: list[int]`, environment variable `SENTINEL_TARGET_ALLOWED_PORTS` (JSON list).

- [ ] **Step 1: Write the failing settings tests**

```python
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
```

- [ ] **Step 2: Write the failing worker test**

It goes through `build_execution_orchestrator`, because the bug is in that composition.

```python
LOOPBACK = ("127.0.0.1/32",)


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
```

- [ ] **Step 3: Run both files and see them fail**

Run: `uv run --frozen --project backend pytest backend/tests/unit/test_settings.py backend/tests/unit/test_worker_execution.py -q`
Expected: FAIL; `Settings` has no attribute `target_allowed_ports`, and the `permitted` case returns `target_denied`.

- [ ] **Step 4: Implement**

- `config.py`: `target_allowed_ports: list[Annotated[int, Field(ge=1, le=65535)]] = Field(default=[80, 443], min_length=1)`.
- `worker/execution.py`: pass `deployment_policy=DeploymentTargetPolicy(allowed_ports=tuple(settings.target_allowed_ports))` to `HTTPTransportAdapter`.

- [ ] **Step 5: Run Step 3 again**

Expected: PASS.

- [ ] **Step 6: Expose the setting to operators**

- `infra/compose.yaml`, in `&backend-environment`: `SENTINEL_TARGET_ALLOWED_PORTS: '${SENTINEL_TARGET_ALLOWED_PORTS:-[80,443]}'`
- `.env.example`: `SENTINEL_TARGET_ALLOWED_PORTS=[80,443]`, under the comment `# JSON list of target ports the worker may call; environments can only narrow it.`
- `durable-work.md`: state the default, that an environment can narrow but never widen the list, that a private address still needs an environment hostname or CIDR allowlist, and that the worker must restart to pick up a change. Add that inside Compose `localhost` is the worker container: an API on the host uses `http://host.docker.internal:<port>` with `host.docker.internal` in the environment's `allowed_hostnames`, and Linux also needs `extra_hosts: ["host.docker.internal:host-gateway"]` on the worker.
- `docs/architecture/README.md` §12.3: one sentence naming the setting and its default.
- `README.md:64` and `docs/ROADMAP.md:350`: replace the "only 80 and 443" limitation with the setting.

- [ ] **Step 7: Verify**

Run: `make check-fast && SENTINEL_TARGET_ALLOWED_PORTS='[3000]' POSTGRES_PASSWORD=x SENTINEL_API_TOKEN=x docker compose --env-file /dev/null -f infra/compose.yaml config | grep ALLOWED_PORTS`
Expected: checks pass, then two lines reading `SENTINEL_TARGET_ALLOWED_PORTS: '[3000]'`.

- [ ] **Step 8: Commit** — `fix(worker): make deployment target ports configurable`

---

### Task 2: Delete the superseded attempt store

**Files:**
- Create: `backend/tests/integration/attempt_rows.py`
- Modify: `backend/src/sentinel/persistence/attempts.py`, `backend/src/sentinel/persistence/orchestration.py:30,190,349`, `backend/src/sentinel/execution/creation.py:18,490,626`
- Modify: `backend/src/sentinel/execution/ports.py`, `backend/src/sentinel/execution/domain.py:85-112`, `backend/src/sentinel/telemetry/ports.py:87`, `backend/src/sentinel/persistence/regression.py:41,119`
- Test: `backend/tests/unit/test_execution_orchestration_persistence.py`, `backend/tests/unit/test_regression_persistence.py`, `backend/tests/integration/{test_attempt_persistence,test_trace_reconciliation,test_retention,test_execution_orchestration,test_m4_persistence}.py`
- Delete: `backend/tests/unit/test_attempt_domain.py`

**Interfaces:**
- Consumes: `PostgresOrchestrationStore`, `TraceReferenceRepository.create_primary`, `TraceReferenceRepository.finalize_primary`.
- Produces, in `sentinel.persistence.attempts` (same bodies as today's static methods):
  - `attempt_record(row: TestAttemptRow) -> AttemptRecord`
  - `set_dispatch(row: TestAttemptRow, *, fingerprint: str, trace_id: str, span_id: str, now: datetime) -> None`
  - `AttemptNotFound` and `AttemptConflict`, unchanged.
- Produces, in `tests.integration.attempt_rows`:
  - `prepare_attempt(factory: sessionmaker[Session], item_id: UUID, *, now: datetime) -> UUID`
  - `dispatch_attempt(factory: sessionmaker[Session], attempt_id: UUID, *, now: datetime, fingerprint: str = "a" * 64, trace_id: str = "b" * 32, span_id: str = "c" * 16) -> None`
  - `finish_attempt(factory: sessionmaker[Session], attempt_id: UUID, *, now: datetime, outcome: TransportOutcome, certainty: DispatchCertainty, artifact: ResponseArtifact | None = None) -> None`

- [ ] **Step 1: Record the baseline**

Start the disposable PostgreSQL and run `uv run --frozen --project backend pytest backend/tests -m integration -q`.
Expected: PASS. If anything fails here, stop and report it: this suite has not run since the frontend removal.

- [ ] **Step 2: Pin the live store's validation without a database**

In `test_execution_orchestration_persistence.py`, using the existing `BrokenSessions`: reaching the database raises `InfrastructureFailure`, so `AttemptConflict` proves the check runs first. Move the inline `Lease` to a module constant `LEASE` and add `ATTEMPT_ID = LEASE.subject_id` and `NOW = datetime(2030, 1, 1, tzinfo=UTC)`.

```python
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
```

- [ ] **Step 3: Cover truncated responses on the live store**

Add `test_truncated_response_keeps_limit_outcome` to `test_execution_orchestration.py`. Setup: `create_execution`, claim, `acquire_next`, `checkpoint_dispatch`, then `record_response` with a `truncated=True` artifact and `RESPONSE_LIMIT_EXCEEDED`, all on `PostgresOrchestrationStore`. Assertions on the reloaded rows:

```python
    assert (attempt.state, attempt.dispatch_certainty, attempt.transport_outcome) == (
        "response_received",
        "response_received",
        "response_limit_exceeded",
    )
    assert artifact.truncated is True
```

- [ ] **Step 4: Run the new tests**

Run: `uv run --frozen --project backend pytest backend/tests/unit/test_execution_orchestration_persistence.py backend/tests/integration/test_execution_orchestration.py -q`
Expected: PASS at once. These describe behavior the live store already has; a failure is a real defect, so stop and report it.

- [ ] **Step 5: Write `attempt_rows.py`**

Fixture helpers that write rows directly, with no lease checks. `prepare_attempt` uses the next `sequence` and copies `result_contract_version` from the item. `dispatch_attempt` calls the dispatch mutator and `create_primary`. `finish_attempt` sets `response_received` for the two accepted response outcomes and `transport_failed` for the rest, adds the artifact row when given, and calls `finalize_primary`. None of them changes the item or execution status, because the callers assert on it.

- [ ] **Step 6: Move the tests off `PostgresAttemptStore`**

- `test_attempt_persistence.py`: use the helpers for setup in the two `test_database_rejects_*` tests, the three migration tests, and the three `test_m5_*` tests that are not migrations.
- Delete these seven from that file; each is covered on the live store:

| Deleted test | Covered by |
| --- | --- |
| `test_attempt_checkpoint_and_redacted_response_are_fenced` | `test_every_checkpoint_rejects_invalid_fence_without_any_overwrite`, `test_resolved_secret_exists_only_in_memory_not_durable_results_or_logs` |
| `test_expired_lease_cannot_commit_attempt_outcome` | the same fence test, `expired` cases |
| `test_replay_successor_can_dispatch_after_predecessor_link` | `test_safe_recovery_creates_one_fresh_linked_successor` |
| `test_bounded_final_capture_preserves_response_limit_outcome` | Step 3 |
| `test_not_sent_requires_positive_phase_proof`, `test_bounded_final_capture_cannot_be_recorded_as_transport_failure`, `test_response_outcome_must_describe_the_bounded_capture` | Step 2 |

- `test_trace_reconciliation.py` and `test_retention.py`: use the helpers.
- `test_execution_orchestration.py`: lines 711 and 770 use the `PostgresOrchestrationStore` already in scope. Lines 858, 1481, and 1608 use `finish_attempt`, because the live store finishes the item in the same transaction and cannot produce that half-finished state.

- [ ] **Step 7: Delete the dead code**

- `PostgresAttemptStore`, after moving its two static methods to the module functions above and updating the three production callers.
- Protocols `AttemptStore` and `TransportAdapter` (`execution/ports.py`) and `LinkedTraceSearchPort` (`telemetry/ports.py`).
- `validate_attempt_transition`, `_ATTEMPT_TRANSITIONS`, `AttemptInvalidTransition`, and `test_attempt_domain.py`. The live store checks each transition itself; `docs/architecture/README.md` §6.3 remains the reference.
- `bounded_evidence`, `MAX_EVALUATION_EVIDENCE_BYTES`, their two unit tests, and the two assertions in `test_m4_persistence.py:414-415`. Keep `BoundedEvidence`; the live store uses it.
- Keep `HTTPTransportAdapter.dispatch`: a one-line wrapper that about 25 transport tests call.

- [ ] **Step 8: Verify**

Run: `grep -rnE "PostgresAttemptStore|\bAttemptStore\b|\bTransportAdapter\b|LinkedTraceSearchPort|validate_attempt_transition|bounded_evidence" backend/src backend/tests`
Expected: no output.
Run: `make check-fast`, then `uv run --frozen --project backend pytest backend/tests -m integration -q`
Expected: PASS.

- [ ] **Step 9: Commit** — `refactor(persistence): remove superseded attempt store`

---

### Task 3: Keep persistence out of `regression` and `telemetry`

**Files:**
- Create: `backend/tests/unit/test_module_boundaries.py`
- Modify: `backend/src/sentinel/regression/policy.py`, `backend/src/sentinel/regression/baselines.py:13,189`, `backend/src/sentinel/persistence/regression.py:128`
- Modify: `backend/src/sentinel/telemetry/ports.py`, `backend/src/sentinel/telemetry/reconciliation.py:14,55`, `backend/src/sentinel/persistence/queue.py:33-50`

**Interfaces:**
- Produces:
  - `sentinel.regression.policy.reason_is_valid(reason: str | None) -> bool`: `None`, or 1–500 UTF-8 bytes with no character below `0x20` and no `0x7F`.
  - In `sentinel.telemetry.ports`: `CorrelationSnapshot` and `CorrelationUpdate`, moved unchanged from `persistence/queue.py`, and the protocol `CorrelationStore` with `correlation_snapshot(self, lease: Lease) -> CorrelationSnapshot`, `record_trace_lookup(self, lease: Lease, result: TraceLookup, linked_traces: tuple[LinkedTrace, ...] = ()) -> CorrelationUpdate`, and `finalize_correlation(self, lease: Lease) -> CorrelationUpdate`.

- [ ] **Step 1: Write the failing boundary test**

```python
import ast
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "src/sentinel"
FORBIDDEN = ("fastapi", "sqlalchemy", "sentinel.api", "sentinel.persistence", "sentinel.worker")


@pytest.mark.parametrize("package", ["catalog", "regression", "security", "telemetry"])
def test_domain_package_does_not_import_outer_layers(package: str) -> None:
    violations = []
    for path in sorted((SOURCE / package).rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            else:
                continue
            violations += [
                f"{path.name}:{node.lineno} {name}"
                for name in names
                if any(name == item or name.startswith(f"{item}.") for item in FORBIDDEN)
            ]
    assert violations == []
```

- [ ] **Step 2: Run it**

Run: `uv run --frozen --project backend pytest backend/tests/unit/test_module_boundaries.py -q`
Expected: 2 failed, 2 passed. The failures name `baselines.py:13 sentinel.persistence.regression` and `reconciliation.py:14 sentinel.persistence.queue`.

- [ ] **Step 3: Implement**

- `baselines.py` raises `BaselineValidationError`, and `persistence/regression.py::validate_reason` raises `PersistenceValidationError`, when `reason_is_valid` is false. Both error types and messages stay the same.
- `TraceReconciliationService.__init__` takes `store: CorrelationStore`. `queue.py` imports the two moved dataclasses.

- [ ] **Step 4: Verify**

Run: `make check-fast`, then `uv run --frozen --project backend pytest backend/tests/integration/test_trace_reconciliation.py backend/tests/integration/test_m4_baseline_services.py backend/tests/integration/test_m4_persistence.py -q`
Expected: PASS.

- [ ] **Step 5: Commit** — `refactor: keep persistence out of regression and telemetry`

---

### Task 4: Move the execution SQL service to `persistence`

**Files:**
- Create: `backend/src/sentinel/persistence/executions.py`
- Modify: `backend/src/sentinel/execution/creation.py`, `backend/src/sentinel/api/executions.py:28,984,1127`, `backend/src/sentinel/api/app.py:33,288,330`
- Test: `backend/tests/unit/test_module_boundaries.py`, `backend/tests/contract/{test_executions,test_attempt_reads}.py`, `backend/tests/integration/{test_execution_creation,test_execution_orchestration,test_m4_persistence}.py` (imports only)

**Interfaces:**
- Consumes: `attempt_record` from Task 2 and the boundary test from Task 3.
- Produces:
  - `sentinel.persistence.executions.PostgresExecutionService`, with an unchanged constructor and methods.
  - `sentinel.execution.creation` keeps the errors, record dataclasses, `ExecutionCreateCommand`, `hash_idempotency_key`, and `request_hash`, and gains the protocol `ExecutionService` with `create`, `get`, `get_attempt`, and `list`, using the exact signatures `PostgresExecutionService` has today.

- [ ] **Step 1: Extend the boundary test**

Add `"execution"` to the `package` parameters and run it.
Expected: FAIL listing only `creation.py` lines.

- [ ] **Step 2: Move the class**

This is a move, not a rewrite: method bodies do not change. The default tracer becomes `trace.get_tracer("sentinel.execution.creation")`, because `__name__` would now rename the published instrumentation scope.

- [ ] **Step 3: Update the consumers**

`execution_router`, `attempt_router`, and `create_app(execution_service=...)` are typed as `ExecutionService`; only `app.py` imports `PostgresExecutionService`, to build the default. Contract tests cast their fakes to `ExecutionService`. Integration tests import the class from its new module.

- [ ] **Step 4: Pin the scope name**

Add to `backend/tests/unit/test_execution_creation.py`:

```python
def test_default_tracer_keeps_its_published_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    scopes: list[str] = []
    monkeypatch.setattr("opentelemetry.trace.get_tracer", scopes.append)
    PostgresExecutionService(cast(sessionmaker[Session], object()))
    assert scopes == ["sentinel.execution.creation"]
```

- [ ] **Step 5: Verify**

Run: `make check-fast && make check-contract`, then `uv run --frozen --project backend pytest backend/tests -m integration -q`
Expected: PASS, with no change to `docs/contracts/openapi.json`.

- [ ] **Step 6: Commit** — `refactor(execution): move SQL service to persistence`

---

### Task 5: Whole-branch verification

**Files:** none, unless a check finds a defect.

- [ ] **Step 1:** In the disposable project from `docs/development/quality-gates.md`, run the native suite, the migration round trip, and the full Compose smoke test. Expected: every command exits 0.
- [ ] **Step 2:** Prove the original problem is gone. Start the same Compose project with `SENTINEL_TARGET_ALLOWED_PORTS='[80,443,3000]'`, serve `{"ok": true}` on host port 3000, create an environment with base URL `http://host.docker.internal:3000` and `allowed_hostnames: ["host.docker.internal"]`, and execute a `GET` test case that asserts status 200. Expected: the execution ends `completed` / `passed`. Then restart the worker with the default ports and repeat. Expected: attempt outcome `target_denied`, and no request on the server.
- [ ] **Step 3:** Remove the disposable project with `down --volumes`, as the recipe describes, and report every command and result, including any that were skipped.

# R6 Backend Release Foundation: contract-freeze plan

Status: **R6 complete in the local working candidate; authorized by the owner on 2026-12-01.** R6 pulls forward the backend, privacy, retention and operations foundation of [original M7](../ROADMAP.md). This closes the R6 tranche, not M7 or a release candidate. [ADR 0006](../architecture/ADRs/0006-security-privacy-retention.md), [ADR 0011](../architecture/ADRs/0011-trace-correlation-and-evidence-contract.md), the [MVP](../MVP.md), and the [architecture overview](../architecture/README.md) remain normative. Public project deletion stays outside R6; the workflow remains deferred as allowed by the architecture overview.

## Freeze order and review artifact

| Decision to freeze | Reviewable artifact and evidence | Existing constraint |
| --- | --- | --- |
| Retention eligibility and ordering | Entity/FK deletion matrix, reviewed SQL shape and restart checkpoints; synthetic rows with active baselines, references, live jobs, legacy attempts and expired artifacts | Artifacts expire at seven days; execution/attempt/evaluation metadata at 30 by default; definitions/change events/baselines remain until explicit project deletion |
| Policy configuration | Default/min/max values, validation, schedule, chunk size, failure/retry reporting and clock behavior | Bounded, daily, idempotent maintenance; no unbounded scan or secret-bearing log |
| Live-work and reference safety | Race matrix for retention versus leased execution/correlation jobs, active baseline pins and trace-reference cascades | Retention cannot treat lease recovery as HTTP replay, change a verdict, orphan a baseline, or rewrite immutable history |
| Project-deletion boundary | Written interpretation and shape-test matrix for owned rows, trace references, baseline provenance and unrelated projects; new clarification decision if approved | ADR 0011's M7 ownership remains recorded; public deletion workflow is proposed for R11 under the architecture overview's first-release allowance |
| Network and browser security | Bind/token/CORS/startup matrix including loopback, non-loopback, absent/malformed token, allowed/denied origin, health routes and same-origin frontend | Installation token is not identity/RBAC; no value in logs, errors or OpenAPI examples |
| Operations | Draft installation, secret injection, target allowlist, backup responsibility, upgrade/rollback, Tempo-retention and recovery instructions | No new required infrastructure; R10 verifies and publishes final instructions |
| Query and privacy proof | Representative-volume plans/index rationale; canary scan of PostgreSQL, logs, spans, API/problem payloads and test output | Redaction precedes persistence; Tempo outage cannot fail functional work |

## Frozen R6 decisions

- Delete response artifacts when `expires_at <= now`. Delete a whole execution
  and its idempotency rows, terminal jobs, items, attempts, evaluations,
  comparisons, artifacts and trace references when it is terminal and
  `finished_at <= now - execution_retention_days`. Baseline provenance fields
  are values, not attempt foreign keys; baseline values, activation history,
  definitions and change events therefore survive. Execution-item pins are
  deleted with the execution.
- Skip queued/running executions, any execution with a pending or leased job, any
  execution locked by another transaction, and any old execution that still has
  an artifact whose own expiry has not arrived. A cleanup batch clears replay
  links only inside rows that are being deleted, then removes terminal jobs,
  attempts, items and executions in FK order in one transaction. It never calls
  queue recovery or an execution handler.
- Keep accepted defaults of 7 artifact days and 30 execution days. Operators may
  set artifact retention to 1–30 days, execution retention to 30–365 days, and
  batch size to 1–1000 rows (default 100); artifact retention cannot exceed
  execution retention. Maintenance runs once at worker start, daily when caught
  up, and continues one bounded transaction per worker pass while a batch is
  full. A restart safely repeats the same expiry query.
- R6 ships retention safety, not a public project-deletion command. This follows
  the first-release allowance in the architecture overview; public deletion and
  its operator confirmation contract remain deferred.
- Remote bind requires a non-empty, syntactically safe bearer token. Liveness
  and readiness remain public; other API routes require the token when set. CORS
  uses exact configured HTTP(S) origins, no wildcard and no credentials. The
  same-origin server proxy may inject the installation token from its process
  environment for `/api` requests; browser code never reads or persists it.

The completed contract packet governed shared wiring, migration `0012`, generated artifacts, and the isolated PostgreSQL/Compose acceptance run under the [development workflow](../development/workflow.md).

## Independent R6 acceptance gate

- A real-PostgreSQL test proves seven-day artifact expiry and 30-day execution/attempt/evaluation metadata expiry at the boundary, with configured bounds and injected time. Active baseline selected values, activation history, immutable definitions and change records survive.
- Restart and concurrent maintenance tests prove chunk-level idempotency, no orphaned attempt/trace/job references, no lease or HTTP replay side effect, and progress after mid-batch interruption.
- Project-deletion **shape** tests prove which references must cascade and that unrelated projects and retained baseline values are unaffected. These tests do not constitute a public deletion API.
- Non-loopback startup without a valid bearer token fails closed. CORS admits only configured origins; health and product routes follow their documented auth boundary. Privacy canaries are absent from all sinks.
- Migrations, reviewed SQL, up/down where safe, schema drift, backend lint/type/full relevant tests, and a foundation Compose run pass in an isolated runtime. Representative query plans and bounded history evidence are recorded.
- Operations drafts are complete enough for a fresh-install and upgrade dry run. R10 remains responsible for final documentation, license, security/contribution policies, release notes, complete failure matrix and release acceptance.

## Resolved contract questions

1. Baseline source attempt/execution IDs are retained as immutable provenance values; they do not pin expiring attempt rows. Execution-owned baseline pins disappear only with their expired execution.
2. Pending or leased jobs block cleanup. Terminal jobs and their trace references are deleted only as part of the same execution transaction after their work is no longer live.
3. Bounds and scheduling are fixed above; no per-project policy or independent scheduler configuration is added.
4. The public project-deletion workflow remains deferred, while its storage cascade remains available for a later authorized slice.
5. The browser uses same-origin proxy injection; the bearer token is server-only and is never part of frontend configuration exposed to JavaScript.

## Completion evidence

- Full PostgreSQL suite: `env -u SENTINEL_API_TOKEN -u SENTINEL_API_HOST uv run --frozen --project backend pytest backend/tests` — **563 passed** on the task-owned `sentinel_r6_final_test` database.
- Local gates: `make check-fast` passed after the final implementation edit — backend lint/format/strict types and **365 tests**, frontend lint/format/types, **13 Vitest tests**, production build, OpenAPI drift, planned contracts, and tooling checks.
- Migration: generated upgrade and downgrade SQL for `0012`; real disposable-database `downgrade base`, `upgrade head`, `alembic check`, and `alembic current` passed at `0012 (head)`. The schema check reported no new upgrade operations.
- Compose: `make check-compose-config` passed with all published ports on loopback. Isolated API, worker, PostgreSQL, frontend and Tempo services became healthy; worker smoke completed; same-origin proxied API returned 200 while direct unauthenticated API returned 401; protected OpenAPI requires bearer auth; canonicalized mixed-case/default-port and abbreviated IPv4 CORS origins passed preflight; readiness stayed `ready` with Tempo unavailable, then Tempo recovered.
- Query plans used 100,000 synthetic rows. The terminal-execution retention query scanned `ix_executions_retention`, returned its first 100 locked rows in 0.180 ms with 407 shared-buffer hits. The expiry query over a temporary two-column relation scanned `ix_response_artifacts_expiry`, returned 100 rows in 0.184 ms, and used incremental sort for equal expiry values. These timings are local evidence, not performance targets; R8/R10 still own workload-specific analytics plans and final release measurements.
- The full suite includes synthetic secret canaries across API errors, catalog persistence, execution artifacts/logs, worker errors and telemetry adapters. R10 repeats the privacy matrix over the integrated release sinks.

Freeze record: entity/FK and race rules above; migration `0012`; PostgreSQL expiry, restart, concurrency and reference tests; config/auth/CORS contract tests; OpenAPI update; privacy canaries; operations guidance. R10 still owns final release documentation, full failure matrix, supported-upgrade exercise, and complete product acceptance.

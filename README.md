# Sentinel

Sentinel is an open-source, self-hosted platform for deterministic API
regression testing with distributed-trace correlation. It is built for a single
operator running locally or on a trusted development network.

Sentinel is designed to answer three questions with evidence:

1. **What broke?** Which required assertion or explicitly selected baseline
   value changed?
2. **Where did it fail?** Which related spans contain errors or unexpected
   latency?
3. **What changed before the failure?** Which definition, baseline, service
   version, or deployment attribute differs from an earlier run?

Sentinel reports deterministic observations; it does not guess or claim root
cause.

## Why Sentinel

- **Deterministic by design.** Only explicit assertions and baseline selectors
  affect a verdict. Exact response-body comparison is opt-in.
- **Trace-aware, not trace-dependent.** OpenTelemetry evidence enriches a result,
  but missing or delayed telemetry never changes the functional verdict.
- **Safe execution semantics.** Dispatch intent is persisted before network I/O,
  ambiguous non-idempotent requests are not silently replayed, and every replay
  receives new attempt and trace identifiers.
- **Secure local operation.** Secret references, response redaction, bounded
  capture, SSRF defenses, verified TLS, and loopback-only published ports are
  part of the core design.
- **Simple infrastructure.** The API and worker form a modular monolith backed by
  PostgreSQL; no Redis, message broker, or proprietary tracing protocol is
  required.

## Current status

Sentinel is under active MVP development. The current `main` branch includes:

- versioned projects, environments, test cases, and ordered suites;
- immutable definition revisions, change records, strong ETags, and optimistic
  concurrency;
- atomic execution creation, immutable revision pinning, and optional
  `Idempotency-Key` handling;
- a durable PostgreSQL job queue with leases, fencing, heartbeats, bounded retry,
  and crash recovery;
- request preparation with environment variables and out-of-band secret
  resolution;
- a DNS-pinned HTTP adapter with target validation, verified TLS, redirect
  controls, timeouts, bounded response capture, and no implicit proxy or retry;
- conservative replay handling for ambiguous dispatches;
- redacted execution and attempt observations exposed through `/api/v1`;
- deterministic assertion and selected-baseline evaluation with explainable,
  bounded evidence;
- immutable baseline promotion, activation history, rollback, and typed baseline
  APIs;
- W3C Trace Context and Baggage propagation with OpenTelemetry client spans;
- Tempo trace reconciliation with bounded, persisted evidence;
- retention cleanup, a drift-checked OpenAPI contract, Docker Compose, migrations,
  and CI quality gates.

Sentinel is API-first: the web UI is deferred by
[ADR 0012](docs/architecture/ADRs/0012-api-first-defer-web-ui.md). Milestones 1–5 are
complete, and the remaining MVP work is API improvement and release hardening.
The worker calls target ports 80 and 443 unless `SENTINEL_TARGET_ALLOWED_PORTS`
lists others. See the [roadmap](docs/ROADMAP.md).

## How it works

Definitions are immutable inputs to an execution. The API creates the execution
and its job in one transaction, then a worker owns the network boundary and
checkpoints each attempt around the outbound request.

```mermaid
flowchart LR
    A[Define project and environment] --> B[Create versioned test or suite]
    B --> C[POST /api/v1/executions]
    C --> D[(Persist execution, pinned revisions, and job)]
    D --> E[Worker leases job]
    E --> F[Prepare request and resolve secret references]
    F --> G[Persist attempt and trace context]
    G --> H[Validate target and send request]
    H --> I[Redact and bound observation]
    I --> K[Assertions and immutable baselines]
    K --> J[Execution and attempt APIs]
    I --> L[Tempo trace reconciliation]
```

PostgreSQL delivery is **at least once**, but a recovered job is not automatic
permission to repeat an HTTP request. If a crash leaves dispatch ambiguous,
Sentinel replays safe methods with a new attempt and marks unsafe requests
inconclusive unless the definition explicitly permits replay.

```mermaid
flowchart TD
    A[Attempt persisted as dispatching] --> B{Dispatch outcome known?}
    B -->|Response received| C[Store redacted response]
    B -->|Known transport failure| D[Store transport failure]
    B -->|Crash or uncertain send| E{Replay allowed?}
    E -->|GET, HEAD, OPTIONS or explicit opt-in| F[Create a new attempt]
    E -->|No| G[Mark attempt indeterminate]
    F --> A
    C --> H[Finish current execution step]
    D --> H
    G --> I[Return an inconclusive outcome]
```

## Architecture

The backend is one Python package with separate API and worker processes. Domain
modules remain independent from FastAPI, SQLAlchemy, HTTPX, and worker runtime
details; adapters provide those external capabilities.

```mermaid
flowchart LR
    Operator[Operator HTTP client] --> API[FastAPI control plane]
    API <--> PostgreSQL[(PostgreSQL)]
    Worker[Worker data plane] <--> PostgreSQL
    Worker --> Target[Target APIs]
    Worker -->|OTLP spans| Tempo[Grafana Tempo]
    Worker -->|trace lookup| Tempo

    subgraph Sentinel
        API
        Worker
        PostgreSQL
    end
```

| Component  | Responsibility                                                                                 |
| ---------- | ---------------------------------------------------------------------------------------------- |
| FastAPI    | Authentication, validation, RFC 9457 problems, catalog operations, and execution APIs.         |
| Worker     | Job leasing, request preparation, safe HTTP dispatch, recovery, and result recording.          |
| PostgreSQL | Source of truth and low-volume durable job queue.                                              |
| Tempo      | OpenTelemetry trace storage; unavailable telemetry does not make functional execution fail.    |

## Technology

- Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, HTTPX/httpcore
- PostgreSQL 16
- OpenTelemetry and Grafana Tempo
- Docker Compose, pytest, Ruff, and mypy
- GitHub Actions

## Prerequisites

- Docker Engine/Desktop with Docker Compose v2.20 or newer for the full stack
- Python 3.12 and [uv](https://docs.astral.sh/uv/) for native backend development
- PostgreSQL 16 for native integration tests

## Quick start with Docker Compose

Create the local environment file and generate an API token:

```sh
cp .env.example .env
openssl rand -hex 32
```

Paste the generated value into `SENTINEL_API_TOKEN` in `.env`. Change the
default database password before sharing a machine, and keep `.env` private and
uncommitted.

Start PostgreSQL, apply migrations, and launch the stack:

```sh
docker compose --env-file .env -f infra/compose.yaml config --quiet
docker compose --env-file .env -f infra/compose.yaml up -d --wait postgres
docker compose --env-file .env -f infra/compose.yaml run --build --rm api alembic upgrade head
docker compose --env-file .env -f infra/compose.yaml up -d --build --wait --wait-timeout 180
```

Services are published on loopback only:

- API: `http://127.0.0.1:8000`
- Tempo readiness: `http://127.0.0.1:3200/ready`

Check the stack and exercise the durable worker probe:

```sh
curl --fail http://127.0.0.1:8000/health/live
curl --fail http://127.0.0.1:8000/health/ready
docker compose --env-file .env -f infra/compose.yaml exec -T api python -m sentinel.worker.smoke
docker compose --env-file .env -f infra/compose.yaml logs --tail 100 worker
```

Health endpoints are public and expose no secret configuration. Business routes,
`/docs`, and `/openapi.json` require the configured bearer token because the
container API listens on a non-loopback interface internally.

Send the token as `Authorization: Bearer <token>` on every `/api/v1` request, and
do not embed it in browser code. Cross-origin browser calls are denied unless
`SENTINEL_CORS_ALLOWED_ORIGINS` is set to a JSON list of exact HTTP(S) origins;
wildcards and credentials are disabled.

The worker deletes response artifacts after 7 days and terminal execution,
attempt, and evaluation history after 30 days, in batches of 100. Configure
`SENTINEL_ARTIFACT_RETENTION_DAYS` from 1–30,
`SENTINEL_EXECUTION_RETENTION_DAYS` from 30–365, and
`SENTINEL_RETENTION_BATCH_SIZE` from 1–1000. Baselines, their selected values,
definitions, and change events remain until explicit project deletion. Tempo's
example retention is independently set to 7 days. Sentinel does not back up
PostgreSQL; operators own backup and restore procedures.

Stop the stack without deleting its named volumes:

```sh
docker compose --env-file .env -f infra/compose.yaml down
```

Do not add `--volumes` unless you intend to delete local PostgreSQL and Tempo
data.

## Native development

Install locked dependencies and migrate the configured database:

```sh
make setup
uv run --env-file .env --project backend alembic -c backend/alembic.ini upgrade head
```

Run the backend processes in separate terminals:

```sh
uv run --env-file .env --project backend sentinel-api
uv run --env-file .env --project backend sentinel-worker
```

The API and worker never run migrations automatically. Native API binding
defaults to `127.0.0.1`; binding to a non-loopback address requires a bearer
token.

## Verification

Use the repository wrappers for local feedback:

```sh
make check-backend
make check-contract
make check-fast
make check-compose-config
```

`make check-fast` excludes PostgreSQL integration, migration round-trip, and full
Compose acceptance. Integration tests require a dedicated disposable database
whose name ends in `_test`; the fixtures clean database state and must never point
at data you want to keep. Follow the exact isolated recipes in
[local quality gates](docs/development/quality-gates.md).

The runtime OpenAPI document is committed at `docs/contracts/openapi.json`. Run
`make export-contract` after an API change; CI rejects contract drift.

## Repository layout

```text
backend/   FastAPI API, worker, domain modules, persistence, migrations, tests
infra/     Docker Compose, Tempo configuration, infrastructure checks
docs/      MVP, architecture, ADRs, operations, roadmap, implementation records
```

## Documentation

- [MVP scope and acceptance contract](docs/MVP.md)
- [Architecture](docs/architecture/README.md)
- [Architecture decision records](docs/architecture/ADRs/)
- [Roadmap](docs/ROADMAP.md)
- [Durable work operations](docs/operations/durable-work.md)
- [Development workflow](docs/development/workflow.md)
- [Engineering guide](AGENTS.md)

## Product boundaries

The MVP is deliberately single-user, local-first, and self-hosted. It does not
include multi-tenancy, billing, AI-generated analysis, scheduling, alerting,
Kubernetes, a dedicated message broker, load testing, or a proprietary tracing
protocol. Those exclusions keep Sentinel focused on reproducible API evidence and
safe recovery.

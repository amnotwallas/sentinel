# Sentinel

![A pencil drawing on grid paper. A trace of a GET /checkout request shows the api, auth, orders and db services, with the failing db span circled and labeled "where?". Next to it, notes read define, run, compare, "what changed? v1.4 to v1.5" and "what broke? status 500 is not 200".](assets/banner.jpg)

Know what your API broke, with evidence.
Describe the requests that matter, say what a good answer looks like, and run them whenever you ship. Sentinel tells you which check failed, links the run to its distributed trace, and shows what changed since an earlier run.

**Define a test → Run it → Compare with what you expected**

<p align="center">
  <a href="https://github.com/amnotwallas/sentinel/actions/workflows/ci.yaml"><img src="https://github.com/amnotwallas/sentinel/actions/workflows/ci.yaml/badge.svg" alt="Automated checks" /></a>
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/FastAPI-API--first-009688?style=flat-square&logo=fastapi&logoColor=white" alt="API-first with FastAPI" />
  <img src="https://img.shields.io/badge/PostgreSQL-16-4169E1?style=flat-square&logo=postgresql&logoColor=white" alt="PostgreSQL 16" />
  <img src="https://img.shields.io/badge/OpenTelemetry-Tempo-2F3140?style=flat-square&logo=opentelemetry&logoColor=white" alt="OpenTelemetry and Tempo" />
  <img src="https://img.shields.io/badge/Self--hosted-local--first-F2AE0C?style=flat-square" alt="Self-hosted and local-first" />
</p>

## The project in one minute

| | |
| --- | --- |
| **What it is** | A self-hosted API for regression tests that are tied to distributed traces |
| **The problem** | A test says a request failed, but not which service was involved or what was different the last time it worked |
| **The solution** | Versioned tests, explicit assertions and baselines, and a durable worker that records every attempt with its trace ID |
| **Privacy** | Runs on your machine; secrets are referenced by name and responses are redacted before they are stored |
| **Quality** | More than 500 automated tests, including queue, locking and migration tests against a real PostgreSQL |
| **Status** | MVP in development. You use it through the API: there is no web UI or command-line client yet |

## See what broke

This test expects JSON from a page that returns HTML. With the stack [running](#quick-start):

```sh
make demo
```

It reads the token from `.env`, needs `curl` and `jq`, and sends one request to `https://example.com`. Each run leaves a `demo-…` project behind. The [script](infra/demo.sh) is the whole API flow: project, environment, test, run and result.

It prints which check failed, with what was expected and what arrived:

```json
{
  "verdict": "functional_regression",
  "duration_ms": 148,
  "primary_trace_id": "58a36d3077f85505a6e6865fe5b40a75",
  "checks": [
    {"rule_id": "11111111-1111-4111-8111-111111111111", "outcome": "passed", "expected": [200], "actual": 200},
    {"rule_id": "22222222-2222-4222-8222-222222222222", "outcome": "failed", "expected": "application/json", "actual": "text/html; charset=utf-8"}
  ]
}
```

## What you get

- **Verdicts you can trust.** Only the assertions and baseline fields you chose count. A slow response is a warning, not a failure, and exact body comparison is opt-in.
- **History that does not move.** Tests, environments and suites are versioned, and a baseline is never overwritten: you promote a new one or roll back.
- **Traces next to results.** Every attempt carries W3C Trace Context. When your API exports OpenTelemetry to the same Tempo, the attempt records which services took part, their versions, and how many spans failed. Missing telemetry never changes a verdict.
- **No surprise retries.** The attempt is saved before the request leaves. After a crash, only `GET`, `HEAD` and `OPTIONS`, or tests that opt in, are sent again; anything else is marked inconclusive.
- **Safe by default.** Private and metadata addresses are blocked unless allowed, TLS is verified, redirects are off, and only ports 80 and 443 are called.
- **Small to run.** An API, a worker, PostgreSQL and Tempo. No Redis and no message broker.

Sentinel reports observations. It does not guess a root cause.

## How it works

```mermaid
flowchart LR
    A[Versioned test] --> B[API creates execution and job]
    B --> C[Worker leases the job]
    C --> D[Save attempt and trace context]
    D --> E[Validate target and send]
    E --> F[Redact and store the response]
    F --> G[Assertions and baselines]
    G --> H[Verdict and evidence]
    E -.-> I[Tempo trace]
    I -.-> H
```

## Quick start

You need Docker with Compose v2.20 or newer.

```sh
cp .env.example .env
openssl rand -hex 32
```

Paste the value into `SENTINEL_API_TOKEN` in `.env`, change the database password if others can reach the machine, and keep that file private.

```sh
docker compose --env-file .env -f infra/compose.yaml up -d --wait postgres
docker compose --env-file .env -f infra/compose.yaml run --build --rm api alembic upgrade head
docker compose --env-file .env -f infra/compose.yaml up -d --build --wait --wait-timeout 180
curl --fail http://127.0.0.1:8000/health/ready
```

The API listens on `http://127.0.0.1:8000`. Everything under `/api/v1`, plus `/docs` and `/openapi.json`, needs the token. Health endpoints are public.

Stop it with `docker compose --env-file .env -f infra/compose.yaml down`. Adding `--volumes` deletes your data.

### Settings worth knowing

| Variable | Default | What it does |
| --- | --- | --- |
| `SENTINEL_TARGET_ALLOWED_PORTS` | `[80,443]` | Ports the worker may call. In `.env`, keep the single quotes around the list |
| `SENTINEL_CORS_ALLOWED_ORIGINS` | `[]` | Exact browser origins allowed to call the API |
| `SENTINEL_ARTIFACT_RETENTION_DAYS` | `7` | How long stored responses are kept (1–30) |
| `SENTINEL_EXECUTION_RETENTION_DAYS` | `30` | How long run history is kept (30–365) |

To test an API on your own machine, private targets and Linux need a little more: see [durable work operations](docs/operations/durable-work.md). Sentinel does not back up PostgreSQL.

## Development

You need Python 3.12, [uv](https://docs.astral.sh/uv/) and PostgreSQL 16.

```sh
make setup
uv run --env-file .env --project backend alembic -c backend/alembic.ini upgrade head
uv run --env-file .env --project backend sentinel-api
uv run --env-file .env --project backend sentinel-worker
```

Run the API and the worker in separate terminals. `make check-fast` runs lint, types, unit and contract tests; integration tests need a disposable database whose name ends in `_test`, because they erase it. See [local quality gates](docs/development/quality-gates.md). After an API change, run `make export-contract`: CI rejects a stale `docs/contracts/openapi.json`.

```text
backend/   API, worker, domain modules, persistence, migrations, tests
infra/     Docker Compose, Tempo configuration, checks
docs/      MVP, architecture, decision records, operations, roadmap
```

## Documentation

- [MVP scope and acceptance contract](docs/MVP.md)
- [Architecture](docs/architecture/README.md) and [decision records](docs/architecture/ADRs/)
- [Roadmap](docs/ROADMAP.md)
- [Durable work operations](docs/operations/durable-work.md)
- [Development workflow](docs/development/workflow.md) and [engineering guide](AGENTS.md)

## What it is not

Sentinel is built for one operator on a local or trusted network. It has no multi-tenancy, billing, AI analysis, scheduling, alerting, load testing or proprietary tracing protocol. The web UI is deferred by [ADR 0012](docs/architecture/ADRs/0012-api-first-defer-web-ui.md).

#!/usr/bin/env bash
# Run one test that fails on purpose and print what broke: `make demo`.
# It expects JSON from https://example.com, which answers with HTML.
set -euo pipefail

token=${SENTINEL_API_TOKEN:-$(sed -n 's/^SENTINEL_API_TOKEN=//p' "$(dirname "$0")/../.env" 2>/dev/null | tr -d "\"'\r" || true)}
[ -n "$token" ] || { echo "Set SENTINEL_API_TOKEN in .env first." >&2; exit 1; }

api() {
  curl -sS --fail-with-body -H "Authorization: Bearer $token" \
    -H 'Content-Type: application/json' "http://127.0.0.1:8000/api/v1$1" "${@:2}"
}

project=$(api /projects -d "{\"name\":\"demo-$(date +%s)\"}" | jq -r .id)
environment=$(api "/projects/$project/environments" \
  -d '{"name":"public","definition":{"base_url":"https://example.com"}}' | jq -r .id)
test_case=$(api "/projects/$project/test-cases" -d '{"name":"home page","definition":{
  "request":{"method":"GET","path":"/"},
  "assertions":[
    {"id":"11111111-1111-4111-8111-111111111111","kind":"status_code","severity":"required",
     "expected_codes":[200]},
    {"id":"22222222-2222-4222-8222-222222222222","kind":"header_equals","severity":"required",
     "header_name":"content-type","expected":"application/json"}
  ]}}' | jq -r .id)
run=$(api /executions -d "{\"environment_id\":\"$environment\",\"test_case_id\":\"$test_case\"}" |
  jq -r .id)

for _ in {1..60}; do
  execution=$(api "/executions/$run")
  case $(jq -r .status <<<"$execution") in
    queued | running) sleep 1 ;;
    *) break ;;
  esac
done
attempt=$(jq -r '.items[0].attempts[0].id // empty' <<<"$execution")
[ -n "$attempt" ] || { echo "No attempt yet. Is the worker running?" >&2; exit 1; }

api "/attempts/$attempt" | jq '{verdict, duration_ms, primary_trace_id,
  checks: [.evaluations[] | {rule_id, outcome, expected, actual}]}'

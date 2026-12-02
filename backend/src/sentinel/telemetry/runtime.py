import json
import logging
from typing import Literal
from uuid import UUID

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor


def provider(service_name: str, endpoint: str | None) -> TracerProvider:
    instance = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if endpoint:
        instance.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, timeout=2))
        )
    return instance


def event(name: str, *, job_id: UUID | None = None) -> None:
    # Closed field set: never serialize arbitrary exceptions, settings, or payloads.
    logging.getLogger("sentinel").info(
        json.dumps({"event": name, "job_id": str(job_id) if job_id else None})
    )


def retention_event(
    *,
    artifacts_deleted: int = 0,
    executions_deleted: int = 0,
    has_more: bool = False,
    error_code: Literal["retention_database_operation_failed"] | None = None,
) -> None:
    fields: dict[str, object] = {
        "event": "retention_failed" if error_code else "retention_batch",
        "artifacts_deleted": artifacts_deleted,
        "executions_deleted": executions_deleted,
        "has_more": has_more,
    }
    if error_code is not None:
        fields["error_code"] = error_code
    logging.getLogger("sentinel").info(json.dumps(fields))

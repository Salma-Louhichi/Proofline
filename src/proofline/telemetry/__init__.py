"""OpenTelemetry tracing: one trace per run, with cost and tokens as span attributes.

Span tree: ``run`` → ``step.<state>`` → ``agent.<name>`` → ``chat <model>`` and
``tool <name>``; ``sandbox.run`` for test batches. LLM spans follow the GenAI
semantic conventions (``gen_ai.*``) plus ``proofline.cost_usd`` and
``proofline.agent``, so a trace backend can sum dollars per agent, per step or
per run. Export goes to any OTLP/HTTP endpoint (Jaeger locally); without an
endpoint nothing is exported and the spans cost nothing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter

from proofline import __version__

if TYPE_CHECKING:
    from opentelemetry.trace import Tracer

_configured = False


def tracer() -> Tracer:
    return trace.get_tracer("proofline", __version__)


def setup(
    *,
    service: str,
    endpoint: str | None = None,
    exporter: SpanExporter | None = None,
    azure_connection_string: str | None = None,
) -> TracerProvider | None:
    """Install a tracer provider once per process. Returns it, or None when disabled.

    Application Insights (``azure_connection_string``) wins over an OTLP endpoint.
    """
    global _configured
    if _configured or (endpoint is None and exporter is None and not azure_connection_string):
        return None
    if exporter is None and azure_connection_string:
        from azure.monitor.opentelemetry.exporter import AzureMonitorTraceExporter

        exporter = AzureMonitorTraceExporter(connection_string=azure_connection_string)
    provider = TracerProvider(
        resource=Resource.create({"service.name": service, "service.version": __version__})
    )
    if exporter is None:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter(endpoint=f"{endpoint.rstrip('/')}/v1/traces")  # type: ignore[union-attr]
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    _configured = True
    return provider

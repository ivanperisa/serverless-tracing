"""The otel-sync and otel-batch modes (CL6), imported only when one of them is selected."""

from collections.abc import Iterator

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from sltrace.tracer import Span

_propagator = TraceContextTextMapPropagator()


class OtelTracer:
    def __init__(self, service: str, batch: bool) -> None:
        processor = BatchSpanProcessor if batch else SimpleSpanProcessor
        provider = TracerProvider(
            sampler=ALWAYS_ON, resource=Resource.create({"service.name": service})
        )
        provider.add_span_processor(processor(OTLPSpanExporter()))
        self._tracer = provider.get_tracer("sltrace")

    def span(self, name: str, traceparent: str | None) -> Iterator[Span]:
        context = _propagator.extract({"traceparent": traceparent}) if traceparent else None
        otel_span = self._tracer.start_span(
            name, context=context, record_exception=False, set_status_on_exception=False
        )
        ids = otel_span.get_span_context()
        parent = otel_span.parent
        current = Span(
            format(ids.trace_id, "032x"),
            format(ids.span_id, "016x"),
            format(parent.span_id, "016x") if parent else "",
        )
        status = StatusCode.OK
        try:
            yield current
        except BaseException:
            status = StatusCode.ERROR
            raise
        finally:
            otel_span.set_attributes(current.attributes)
            otel_span.set_status(status)
            otel_span.end()

import json, time
from prometheus_client import Counter, start_http_server
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

provider = TracerProvider(resource=Resource.create({"service.name": "claims-worker"}))
provider.add_span_processor(BatchSpanProcessor(
    OTLPSpanExporter(endpoint="http://jaeger:4317", insecure=True)))
trace.set_tracer_provider(provider)
tracer = trace.get_tracer(__name__)
start_http_server(8001)

PROCESSED = Counter("claims_processed_total", "Обработанные заявки", ["product"])

def log(level, event, **fields):
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "level": level, "event": event, **fields}
    print(json.dumps(rec, ensure_ascii=False), flush=True)

log("info", "worker_started")
while True:
    with tracer.start_as_current_span("process_claim") as span:
        span.set_attribute("claim.id", 4512)
        PROCESSED.labels("kasko").inc()
        log("info", "claim_processed", claim_id=4512, product="kasko",
            trace_id=format(span.get_span_context().trace_id, "032x"))
    time.sleep(5)
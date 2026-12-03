"""Opt-in, content-free tracing for isolated Enterprise executions."""
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from urllib.parse import urlsplit

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor


@dataclass(frozen=True)
class TraceSettings:
    otlp_endpoint: str | None = None
    langsmith_project: str | None = None
    langsmith_key: str | None = field(default=None, repr=False)

    def __post_init__(self):
        if self.otlp_endpoint is not None:
            url = urlsplit(self.otlp_endpoint)
            if (url.scheme != "http" or url.hostname != "127.0.0.1" or url.username or url.password
                    or url.path != "/v1/traces" or url.query or url.fragment):
                raise ValueError("Use a loopback OTLP HTTP traces endpoint")
        if bool(self.langsmith_key) != bool(self.langsmith_project):
            raise ValueError("LangSmith requires an explicit project and key")


class EnterpriseTracing:
    def __init__(self, settings: TraceSettings):
        self.provider = TracerProvider(resource=Resource({"service.name": "mewhelp-enterprise"}))
        if settings.otlp_endpoint:
            self.provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(
                endpoint=settings.otlp_endpoint, timeout=2, headers={"content-type": "application/x-protobuf"},
            )))
        if settings.langsmith_key:
            self.provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(
                endpoint="https://api.smith.langchain.com/otel/v1/traces", timeout=2,
                headers={"x-api-key": settings.langsmith_key, "Langsmith-Project": settings.langsmith_project},
            )))
        self.tracer = self.provider.get_tracer("mewhelp.enterprise")
        self.export_identifiers = not settings.langsmith_key
        self.links = OrderedDict()

    def bind_http(self, run_id):
        span = trace.get_current_span()
        if self.export_identifiers:
            span.set_attribute("mewhelp.run_id", run_id)
        context = span.get_span_context()
        if context.is_valid and run_id not in self.links:
            self.links[run_id] = context
            if len(self.links) > 128:
                self.links.popitem(last=False)

    @contextmanager
    def http(self, method):
        with self.tracer.start_as_current_span(
            "enterprise.http", context=Context(), kind=trace.SpanKind.SERVER,
            attributes={"http.request.method": method if method in {"GET", "POST"} else "OTHER"},
            record_exception=False, set_status_on_exception=False,
        ) as span:
            try:
                yield span
            except BaseException:
                span.set_status(trace.StatusCode.ERROR)
                raise

    @contextmanager
    def dispatch(self, run):
        parent = self.links.pop(run["id"], None)
        with self.tracer.start_as_current_span(
            "deepagents.execute", context=Context(), links=[trace.Link(parent)] if parent else None,
            record_exception=False, set_status_on_exception=False,
        ) as root:
            if self.export_identifiers:
                root.set_attribute("mewhelp.run_id", run["id"])
                root.set_attribute("mewhelp.conversation_id", run["conversation_id"])
            root.set_attribute("mewhelp.resume", run["pending"] is not None)
            observation = _ExecutionTrace(self.tracer, root)
            token = _CURRENT.set(observation)
            try:
                yield
            except BaseException:
                observation.outcome("interrupted")
                raise
            finally:
                observation.end_business()
                _CURRENT.reset(token)


class _ExecutionTrace:
    def __init__(self, tracer, root):
        self.tracer = tracer
        self.root = root
        self.business = None

    def begin_business(self):
        if self.business is None:
            self.business = self.tracer.start_span("langgraph.subagent", context=trace.set_span_in_context(self.root))

    def end_business(self, status=None):
        if self.business is not None:
            if status:
                self.business.set_attribute("mewhelp.status", status)
            if status in {"failed", "unknown", "interrupted"}:
                self.business.set_status(trace.StatusCode.ERROR)
            self.business.end()
            self.business = None

    def outcome(self, status, code=None):
        self.root.set_attribute("mewhelp.status", status)
        if code:
            self.root.set_attribute("mewhelp.error_code", code)
        if status in {"failed", "unknown", "interrupted"}:
            self.root.set_status(trace.StatusCode.ERROR)
        self.end_business(status)


_CURRENT = ContextVar("enterprise_execution_trace", default=None)


def begin_business():
    if active := _CURRENT.get():
        active.begin_business()


def end_business():
    if active := _CURRENT.get():
        active.end_business("completed")


@contextmanager
def observe_usage(scope):
    try:
        yield
    finally:
        if active := _CURRENT.get():
            summary = scope.summary()
            for key in ("model_calls", "tool_calls", "usage_coverage"):
                if summary[key] is not None:
                    active.root.set_attribute(f"mewhelp.{key}", summary[key])
            if summary["usage_coverage"]:
                for key in ("measured_input_tokens", "measured_output_tokens"):
                    active.root.set_attribute(f"mewhelp.{key}", summary[key])


def record_outcome(status, code=None):
    if active := _CURRENT.get():
        active.outcome(status, code)


@contextmanager
def operation(name):
    active = _CURRENT.get()
    if active is None or name is None:
        yield None
        return
    current = trace.get_current_span()
    parent = current if current not in (trace.INVALID_SPAN, active.root) else active.business or active.root
    with active.tracer.start_as_current_span(
        name, context=trace.set_span_in_context(parent), record_exception=False, set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except BaseException as error:
            span.set_status(trace.StatusCode.ERROR)
            span.set_attribute("error.type", type(error).__name__)
            raise


def traced_operation(name):
    def decorate(func):
        @wraps(func)
        async def invoke(*args, **kwargs):
            with operation(name):
                return await func(*args, **kwargs)
        return invoke
    return decorate

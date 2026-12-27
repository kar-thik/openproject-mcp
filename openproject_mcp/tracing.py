"""Optional CLI-owned OTLP/HTTP export of FastMCP's native server spans.

Import only when requested. The SDK provider is process-global, so a CLI
invocation installs it once and shuts it down when the transport exits.
"""

from __future__ import annotations

import os
from contextlib import ExitStack
from threading import Thread
from urllib.parse import urlsplit

from anyio import CapacityLimiter
from anyio.to_thread import run_sync
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from openproject_mcp import __version__
from openproject_mcp.observability import get_logger

logger = get_logger("tracing")

# Unknown method names can be arbitrary client input.
_METHODS = frozenset(
    {
        "initialize",
        "server/discover",
        "ping",
        "tools/list",
        "tools/call",
        "prompts/list",
        "prompts/get",
        "resources/list",
        "resources/templates/list",
        "resources/read",
        "resources/subscribe",
        "resources/unsubscribe",
        "completion/complete",
        "logging/setLevel",
        "tasks/get",
        "tasks/list",
        "tasks/result",
        "tasks/cancel",
    }
)


def tracing_problem() -> str | None:
    """Validate the protocol and collector address without contacting the collector."""
    protocol = os.getenv("OTEL_EXPORTER_OTLP_TRACES_PROTOCOL") or os.getenv(
        "OTEL_EXPORTER_OTLP_PROTOCOL"
    )
    if protocol and protocol.strip().lower() != "http/protobuf":
        return "Only OTLP/HTTP is supported. Set OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf."
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or os.getenv(
        "OTEL_EXPORTER_OTLP_ENDPOINT"
    )
    if endpoint is not None:
        try:
            url = urlsplit(endpoint)
            if (
                url.scheme in {"http", "https"}
                and url.hostname
                and url.port != 0
                and not any(c.isspace() for c in url.netloc)
            ):
                return None
        except ValueError:
            pass
        return "Set the OTLP endpoint to a valid http:// or https:// collector URL."
    return None


class _ServerSpans(BatchSpanProcessor):
    """Queue only safe fields. Native names, events and errors can contain user input."""

    def on_end(self, span: ReadableSpan) -> None:
        scope = span.instrumentation_scope
        if not scope or scope.name != "fastmcp" or span.kind != trace.SpanKind.SERVER:
            return
        attrs = span.attributes or {}
        method = attrs.get("mcp.method.name")
        if not isinstance(method, str) or method not in _METHODS:
            method = "mcp.request"
        # Only the handler supplies these fields, after the tool has been resolved.
        safe = {"mcp.method.name": method}
        for key in ("openproject.tool", "openproject.outcome", "openproject.correlation_id"):
            value = attrs.get(key)
            if isinstance(value, str):
                safe[key] = value
        context = span.context
        if context is None:
            return
        super().on_end(
            ReadableSpan(
                name=method,
                context=trace.SpanContext(
                    context.trace_id, context.span_id, context.is_remote, context.trace_flags
                ),
                parent=span.parent,
                resource=span.resource,
                attributes=safe,
                kind=span.kind,
                status=trace.Status(span.status.status_code),
                start_time=span.start_time,
                end_time=span.end_time,
                instrumentation_scope=scope,
            )
        )


def start_tracing() -> TracerProvider:
    """Start one batch exporter, respecting the operator's OTEL_* settings."""
    resource = Resource.create(
        {
            "service.name": os.getenv("OTEL_SERVICE_NAME") or "openproject-mcp-server",
            "service.version": __version__,
        }
    )
    provider = TracerProvider(resource=resource, shutdown_on_exit=False)
    provider.add_span_processor(_ServerSpans(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    if trace.get_tracer_provider() is not provider:
        provider.shutdown()
        raise ValueError("A tracer provider is already installed.")
    return provider


class FlushTracingOnShutdown:
    """Drain the CLI provider before Uvicorn replays SIGTERM."""

    def __init__(self, app: ASGIApp, cleanup: ExitStack) -> None:
        self.app = app
        self.cleanup = cleanup

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "lifespan":
            await self.app(scope, receive, send)
            return

        async def send_with_flush(message: Message) -> None:
            if message["type"] in {"lifespan.shutdown.complete", "lifespan.shutdown.failed"}:
                await self._drain()
            await send(message)

        await self.app(scope, receive, send_with_flush)

    async def _drain(self) -> None:
        # SDK shutdown drains the batch. Transfer ownership before starting
        # the worker so the CLI cannot wait again after a timeout.
        shutdown = self.cleanup.pop_all().close

        def drain() -> None:
            try:
                shutdown()
            except Exception:
                logger.warning("Tracing flush failed")

        # Python waits for abandoned AnyIO workers on exit. Only run the
        # bounded join in AnyIO, without queuing behind other worker tasks.
        worker = Thread(target=drain, daemon=True)
        worker.start()
        await run_sync(worker.join, 3, limiter=CapacityLimiter(1))
        if worker.is_alive():
            logger.warning("Tracing flush timed out")

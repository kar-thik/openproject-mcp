"""Exercise real FastMCP spans without an external collector or global SDK state."""

from __future__ import annotations

import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
import requests
import respx
from fastmcp import Client
from opentelemetry import trace
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from openproject_mcp import __version__, tracing
from openproject_mcp.__main__ import EXIT_CONFIG_ERROR, EXIT_INTERRUPTED, main
from openproject_mcp.config import Settings
from openproject_mcp.server import build_server
from tests.conftest import TEST_URL


@pytest.fixture(autouse=True)
def isolated_tracing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    for key in list(os.environ):
        if key.startswith("OTEL_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("OPENPROJECT_URL", TEST_URL)
    monkeypatch.setenv("OPENPROJECT_API_KEY", "private-api-key")
    monkeypatch.setenv("OPENPROJECT_MCP_OTEL", "1")

    # OTel's global provider can only be set once per process.
    def install(provider: trace.TracerProvider) -> None:
        monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)

    monkeypatch.setattr(trace, "set_tracer_provider", install)


def test_check_validates_endpoint_without_starting_exporter(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    exporter = Mock()
    monkeypatch.setattr(tracing, "OTLPSpanExporter", exporter)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://collector.test:4318")
    assert main(["--check"]) == 0
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "https://secret@host:bad")
    assert main(["--check"]) == EXIT_CONFIG_ERROR
    err = capsys.readouterr().err
    assert "collector URL" in err and "secret" not in err
    exporter.assert_not_called()


def test_check_respects_traces_protocol_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "grpc")
    assert main(["--check"]) == EXIT_CONFIG_ERROR
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_PROTOCOL", "http/protobuf")
    assert main(["--check"]) == 0
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_PROTOCOL", "grpc")
    assert main(["--check"]) == EXIT_CONFIG_ERROR


async def test_failed_shutdown_drains_before_forwarding_failure() -> None:
    shutdown = Mock()
    message = {"type": "lifespan.shutdown.failed", "message": "failed"}
    send = AsyncMock()

    async def app(scope, receive, forward):
        await forward(message)
        shutdown.assert_called_once()

    with ExitStack() as cleanup:
        cleanup.callback(shutdown)
        middleware = tracing.FlushTracingOnShutdown(app, cleanup)
        await middleware({"type": "lifespan"}, AsyncMock(), send)
    send.assert_awaited_once_with(message)
    shutdown.assert_called_once()


def test_missing_extra_only_matters_when_enabled(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(sys.modules, "openproject_mcp.tracing", None)
    assert main(["--check"]) == EXIT_CONFIG_ERROR
    assert "openproject-mcp-server[otel]" in capsys.readouterr().err
    monkeypatch.delenv("OPENPROJECT_MCP_OTEL")
    assert main(["--check"]) == 0


@pytest.mark.parametrize("enabled", [False, True])
def test_cli_owns_provider_only_when_enabled(
    monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    monkeypatch.setenv("OPENPROJECT_MCP_OTEL", str(int(enabled)))
    start = Mock()
    monkeypatch.setattr(tracing, "start_tracing", start)
    server = Mock()
    server.run.side_effect = KeyboardInterrupt
    monkeypatch.setattr("openproject_mcp.server.build_server", lambda *a, **kw: server)
    assert main([]) == EXIT_INTERRUPTED
    assert start.call_count == int(enabled)
    assert start.return_value.shutdown.call_count == int(enabled)


def test_bad_exporter_configuration_fails_without_exposing_values(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        tracing, "OTLPSpanExporter", Mock(side_effect=RuntimeError("private-invalid-value"))
    )
    assert main([]) == EXIT_CONFIG_ERROR
    err = capsys.readouterr().err
    assert "OpenTelemetry" in err and "private-invalid-value" not in err


async def test_native_spans_correlate_failures_without_exporting_inputs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], mock_api: respx.MockRouter
) -> None:
    exporter = InMemorySpanExporter()
    monkeypatch.setattr(tracing, "OTLPSpanExporter", lambda: exporter)
    monkeypatch.setenv("OTEL_SERVICE_NAME", "test-deployment")

    mock_api.get("projects/private-name").respond(404, json={"message": "private-error"})
    provider = tracing.start_tracing()
    try:
        async with Client(build_server(Settings(log_format="json"))) as client:
            await client.call_tool(
                "get_project", {"id_or_identifier": "private-name"}, raise_on_error=False
            )
            await client.call_tool("private-unknown-tool", {}, raise_on_error=False)
    finally:
        provider.shutdown()

    records = [
        json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")
    ]
    call = next(r for r in records if r["message"] == "tool call")
    upstream = next(r for r in records if r["message"] == "upstream request")
    spans = exporter.get_finished_spans()
    span = next(s for s in spans if s.attributes.get("openproject.tool") == "get_project")
    assert span.name == "tools/call"
    assert span.status.status_code == trace.StatusCode.ERROR
    assert span.resource.attributes["service.name"] == "test-deployment"
    assert span.resource.attributes["service.version"] == __version__
    assert span.attributes["openproject.outcome"] == "not_found"
    assert span.attributes["openproject.correlation_id"] == call["correlation_id"]
    assert trace.format_trace_id(span.context.trace_id) == call["trace_id"] == upstream["trace_id"]
    assert trace.format_span_id(span.context.span_id) == call["span_id"]
    assert all("private-" not in s.to_json() for s in spans)
    assert all(not s.events and not s.status.description for s in spans)


def test_otlp_http_sends_only_safe_server_fields_on_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://collector.test:4318")
    response = requests.Response()
    response.status_code = 200
    send = Mock(return_value=response)
    monkeypatch.setattr(requests.Session, "send", send)
    provider = tracing.start_tracing()
    try:
        tracer = provider.get_tracer("fastmcp")
        with tracer.start_as_current_span(
            "resources/read private-uri",
            kind=trace.SpanKind.SERVER,
            attributes={
                "mcp.method.name": "resources/read",
                "mcp.resource.uri": "private-uri",
                "mcp.session.id": "private-session",
            },
        ) as span:
            span.record_exception(ValueError("private-exception"))
            span.set_status(trace.StatusCode.ERROR, "private-description")
        with tracer.start_as_current_span(
            "handshake",
            kind=trace.SpanKind.SERVER,
            attributes={"mcp.method.name": "server/discover"},
        ):
            pass
        with tracer.start_as_current_span("private-internal"):
            pass
        with tracer.start_as_current_span(
            "private-method",
            kind=trace.SpanKind.SERVER,
            attributes={"mcp.method.name": "private-method"},
        ):
            pass
    finally:
        provider.shutdown()
    send.assert_called_once()
    request = send.call_args.args[0]
    assert request.url == "https://collector.test:4318/v1/traces"
    assert request.headers["Content-Type"] == "application/x-protobuf"
    assert b"private-" not in request.body
    batch = ExportTraceServiceRequest.FromString(request.body)
    spans = batch.resource_spans[0].scope_spans[0].spans
    assert [s.name for s in spans] == ["resources/read", "server/discover", "mcp.request"]

"""Exercise Uvicorn's signal replay and the real OTLP batch processor."""

import asyncio
import os
import re
import signal
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastmcp import Client
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX signal handling")
@pytest.mark.parametrize(
    ("sig", "stall"),
    [
        (signal.SIGTERM, False),
        (signal.SIGINT, False),
        (signal.SIGTERM, True),
        (signal.SIGINT, True),
    ],
)
async def test_http_shutdown_flushes_pending_spans(
    tmp_path: Path, sig: signal.Signals, stall: bool
) -> None:
    batches = []
    release = threading.Event()

    class Collector(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            # Also stand in for OpenProject so get_project needs no external service.
            self.send_error(404)

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            batches.append(ExportTraceServiceRequest.FromString(body))
            if stall:
                release.wait(20)
                return
            self.send_response(200)
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Collector) as collector:
        thread = threading.Thread(target=collector.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        endpoint = f"http://127.0.0.1:{collector.server_port}"
        env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
        env.update(
            OPENPROJECT_URL=endpoint,
            OPENPROJECT_API_KEY="test-key",
            OPENPROJECT_MCP_INSECURE="1",
            OPENPROJECT_MCP_HTTP_PORT="0",
            OPENPROJECT_MCP_OTEL="1",
            OTEL_EXPORTER_OTLP_ENDPOINT=endpoint,
            OTEL_EXPORTER_OTLP_TIMEOUT="15",
            OTEL_BSP_SCHEDULE_DELAY="60000",
            NO_PROXY="127.0.0.1",
        )
        log = tmp_path / "server.log"
        with log.open("w") as output:
            proc = subprocess.Popen(
                [sys.executable, "-m", "openproject_mcp", "--transport", "http"],
                cwd=tmp_path,
                env=env,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
        try:
            async with asyncio.timeout(30):
                while not (
                    match := re.search(
                        r"Uvicorn running on (http://127\.0\.0\.1:\d+)", log.read_text()
                    )
                ):
                    assert proc.poll() is None, log.read_text()
                    await asyncio.sleep(0.05)
                async with Client(f"{match[1]}/mcp") as client:
                    await client.call_tool(
                        "get_project", {"id_or_identifier": "missing"}, raise_on_error=False
                    )
            assert not batches
            proc.send_signal(sig)
            # Allow 5s for teardown after the 3s flush, well below the 15s exporter timeout.
            proc.wait(timeout=8)
            spans = [
                s
                for b in batches
                for r in b.resource_spans
                for scope in r.scope_spans
                for s in scope.spans
            ]
            assert [s.name for s in spans].count("tools/call") == 1, log.read_text()
            assert ("Tracing flush timed out" in log.read_text()) == stall
        finally:
            release.set()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            collector.shutdown()
            thread.join(timeout=2)

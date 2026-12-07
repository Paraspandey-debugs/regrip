"""Integration test for the legacy MCP HTTP+SSE transport driver (#9)."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Empty, Queue
from typing import Any

from regrip.adapters.driver_factory import select_driver
from regrip.adapters.mcp_http import MCPHttpDriver
from regrip.adapters.mcp_sse import MCPSseDriver
from regrip.types import (
    ActorInfo,
    InteractionEnvelope,
    OperationInfo,
    ProtocolDriverKind,
    ProtocolInfo,
    RequestPayload,
    TargetInfo,
    TelemetryInfo,
    TransportKind,
)
from regrip.types.envelope import ResponsePayload, ResponseStatus


class _MockSseServer:
    """Minimal legacy MCP HTTP+SSE server: GET /sse streams, POST /messages replies."""

    def __init__(self) -> None:
        self.outbox: Queue[bytes] = Queue()
        self.posted: list[dict[str, Any]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if not self.path.startswith("/sse"):
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b"event: endpoint\ndata: /messages?sessionId=sess-1\n\n")
                self.wfile.flush()
                outbox: Queue[bytes] = Queue()
                owner.outbox = outbox
                while True:
                    try:
                        chunk = outbox.get(timeout=5)
                    except Empty:
                        return
                    if chunk == b"__close__":
                        return
                    self.wfile.write(chunk)
                    self.wfile.flush()

            def do_POST(self) -> None:
                if not self.path.startswith("/messages"):
                    self.send_error(405)
                    return
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                owner.posted.append(payload)
                reply = owner.reply(payload)
                if reply is not None:
                    owner.outbox.put(f"event: message\ndata: {json.dumps(reply)}\n\n".encode())
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def reply(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        method = payload.get("method")
        request_id = payload.get("id")
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "legacy-sse", "version": "1.0.0"},
                },
            }
        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "tools": [
                        {
                            "name": "ping",
                            "description": "Ping the server.",
                            "inputSchema": {"type": "object", "properties": {}},
                        }
                    ]
                },
            }
        if method == "tools/call":
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"isError": False, "structuredContent": {"ok": True}},
            }
        return None

    def close(self) -> None:
        self.outbox.put(b"__close__")
        self._server.shutdown()
        self._server.server_close()


def _envelope() -> InteractionEnvelope:
    return InteractionEnvelope(
        protocol=ProtocolInfo(driver=ProtocolDriverKind.MCP, transport=TransportKind.SSE),
        actor=ActorInfo(agent_id="sse-agent"),
        target=TargetInfo(server_name="legacy-sse"),
        operation=OperationInfo(tool_name="ping"),
        request=RequestPayload(arguments={}),
        response=ResponsePayload(status=ResponseStatus.OK),
        telemetry=TelemetryInfo(duration_ms=1.0),
    )


def test_sse_driver_discovers_and_invokes() -> None:
    server = _MockSseServer()
    try:
        driver = MCPSseDriver(timeout_seconds=5.0)

        async def scenario() -> tuple[Any, Any]:
            manifest = await driver.discover_capabilities(f"{server.base_url}/sse")
            response = await driver.invoke(_envelope(), f"{server.base_url}/sse")
            return manifest, response

        manifest, response = asyncio.run(scenario())
        assert manifest.server_name == "legacy-sse"
        assert [tool.name for tool in manifest.tools] == ["ping"]
        assert response.status == ResponseStatus.OK
        assert server.posted[0]["method"] == "initialize"
        assert server.posted[1]["method"] == "notifications/initialized"
    finally:
        server.close()


def test_select_driver_uses_sse_for_mcp_sse_scheme() -> None:
    server = _MockSseServer()
    try:
        driver = select_driver(f"mcp+sse://{server.base_url.removeprefix('http://')}/sse")
        assert isinstance(driver, MCPSseDriver)
        manifest = asyncio.run(
            driver.discover_capabilities(f"mcp+sse://{server.base_url.removeprefix('http://')}/sse")
        )
        assert [tool.name for tool in manifest.tools] == ["ping"]
    finally:
        server.close()


def test_streamable_http_driver_falls_back_to_sse() -> None:
    server = _MockSseServer()
    try:
        driver = MCPHttpDriver(timeout_seconds=5.0)
        manifest = asyncio.run(driver.discover_capabilities(server.base_url))
        assert [tool.name for tool in manifest.tools] == ["ping"]
        assert driver._sse_driver is not None
    finally:
        server.close()

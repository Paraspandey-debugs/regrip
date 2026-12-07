"""Legacy MCP HTTP+SSE client driver (2024-11-05 transport, FR-CAP-002)."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.parse import urljoin

import httpx

from regrip.adapters.mcp_jsonrpc import (
    build_initialize_request,
    build_initialized_notification,
    build_tools_call_request,
    build_tools_list_request,
    parse_capabilities,
    parse_jsonrpc_tool_response,
)
from regrip.types.baseline import CapabilityManifest
from regrip.types.envelope import InteractionEnvelope, ResponsePayload
from regrip.types.errors import ProtocolError

_SSE_SCHEME = "mcp+sse://"


def resolve_sse_endpoint(target_uri: str) -> str:
    """Normalize an mcp+sse:// target or a plain URL into the SSE endpoint URL."""
    if target_uri.lower().startswith(_SSE_SCHEME):
        remainder = target_uri[len(_SSE_SCHEME) :]
        if remainder.lower().startswith(("http://", "https://")):
            return remainder
        return f"http://{remainder}"
    return target_uri


class _SseConnection:
    """Open SSE stream plus the message endpoint advertised by the server."""

    def __init__(self, client: httpx.AsyncClient, sse_url: str, timeout: float) -> None:
        self._client = client
        self._sse_url = sse_url
        self._timeout = timeout
        self._stream: Any = None
        self._lines: Any = None
        self._messages_url: str | None = None

    async def __aenter__(self) -> _SseConnection:
        self._stream = self._client.stream(
            "GET", self._sse_url, headers={"Accept": "text/event-stream"}
        )
        response = await self._stream.__aenter__()
        if response.status_code >= 400:
            raise ProtocolError(
                f"SSE connect failed with HTTP {response.status_code}",
                context={"url": self._sse_url},
            )
        self._lines = response.aiter_lines()
        self._messages_url = await self._read_endpoint()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        if self._stream is not None:
            await self._stream.__aexit__(*exc_info)
            self._stream = None

    async def _next_event(self) -> tuple[str, str] | None:
        event = "message"
        data: list[str] = []
        while True:
            try:
                line = await asyncio.wait_for(anext(self._lines), timeout=self._timeout)
            except TimeoutError, StopAsyncIteration:
                return None
            if line == "":
                if data:
                    return event, "\n".join(data)
                event, data = "message", []
                continue
            if line.startswith(":"):
                continue
            field, _, value = line.partition(":")
            value = value.lstrip()
            if field == "event":
                event = value
            elif field == "data":
                data.append(value)

    async def _read_endpoint(self) -> str:
        while True:
            item = await self._next_event()
            if item is None:
                raise ProtocolError(
                    "SSE stream closed before the endpoint event", context={"url": self._sse_url}
                )
            event, data = item
            if event == "endpoint" and data:
                return urljoin(self._sse_url, data.strip())

    async def post(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        if self._messages_url is None:
            raise ProtocolError("SSE message endpoint is not available")
        try:
            response = await self._client.post(self._messages_url, json=payload)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProtocolError(
                f"SSE message post failed: {exc}", context={"url": self._messages_url}
            ) from exc
        if "id" not in payload:
            return None
        return await self._await_response(payload["id"])

    async def _await_response(self, request_id: Any) -> dict[str, Any]:
        while True:
            item = await self._next_event()
            if item is None:
                raise ProtocolError(
                    "SSE stream ended before the JSON-RPC response arrived",
                    context={"url": self._sse_url},
                )
            event, data = item
            if event not in {"message", ""} or not data:
                continue
            try:
                parsed: Any = json.loads(data)
            except ValueError:
                continue
            if isinstance(parsed, dict) and parsed.get("id") == request_id:
                return parsed


class MCPSseDriver:
    """ProtocolDriver implementation for the legacy MCP HTTP+SSE transport."""

    driver_name: str = "mcp"

    def __init__(self, timeout_seconds: float = 30.0) -> None:
        self._timeout = timeout_seconds

    async def _session(
        self, client: httpx.AsyncClient, sse_url: str
    ) -> tuple[dict[str, Any], _SseConnection]:
        connection = await _SseConnection(client, sse_url, self._timeout).__aenter__()
        init_msg = await connection.post(build_initialize_request(1))
        if init_msg is None or "error" in init_msg:
            await connection.__aexit__(None, None, None)
            raise ProtocolError("MCP SSE initialize failed", context={"url": sse_url})
        await connection.post(build_initialized_notification())
        init_result = init_msg.get("result")
        return (init_result if isinstance(init_result, dict) else {}), connection

    async def discover_capabilities(self, target_uri: str) -> CapabilityManifest:
        sse_url = resolve_sse_endpoint(target_uri)
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            init_result, connection = await self._session(client, sse_url)
            try:
                tools_msg = await connection.post(build_tools_list_request(2))
            finally:
                await connection.__aexit__(None, None, None)
            tools_result = tools_msg.get("result") if tools_msg else {}
            return parse_capabilities(
                init_result, tools_result if isinstance(tools_result, dict) else {}
            )

    async def invoke(self, envelope: InteractionEnvelope, target_uri: str) -> ResponsePayload:
        sse_url = resolve_sse_endpoint(target_uri)
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            _, connection = await self._session(client, sse_url)
            try:
                req = build_tools_call_request(
                    3, envelope.operation.tool_name, envelope.request.arguments
                )
                resp_msg = await connection.post(req)
            finally:
                await connection.__aexit__(None, None, None)
            if resp_msg is None:
                raise ProtocolError("Empty SSE response for tools/call", context={"url": sse_url})
            return parse_jsonrpc_tool_response(resp_msg)

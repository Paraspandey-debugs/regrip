"""ProtocolDriver selection and container sandbox command resolution."""

from __future__ import annotations

import shlex

from regrip.adapters.a2a_driver import A2ADriver
from regrip.adapters.graphql_driver import GraphQLDriver
from regrip.adapters.grpc_driver import GRPCDriver
from regrip.adapters.http_driver import HTTPDriver
from regrip.adapters.mcp_http import MCPHttpDriver
from regrip.adapters.mcp_sse import MCPSseDriver
from regrip.adapters.mcp_stdio import MCPStdioDriver
from regrip.adapters.protocol_driver import ProtocolDriver
from regrip.adapters.sandbox_runner import build_ephemeral_container_cmd


def select_driver(
    target_uri: str, *, cwd: str | None = None, env: dict[str, str] | None = None
) -> ProtocolDriver:
    """Choose the appropriate ProtocolDriver for the target URI."""
    lowered = target_uri.lower()
    if lowered.startswith(("openapi+http://", "openapi+https://")):
        return HTTPDriver()
    if lowered.startswith(("a2a+http://", "a2a+https://")):
        return A2ADriver()
    if lowered.startswith(("graphql+http://", "graphql+https://")):
        return GraphQLDriver()
    if lowered.startswith(("grpc+http://", "grpc+https://", "grpc://", "grpcs://")):
        return GRPCDriver()
    if lowered.startswith("mcp+sse://"):
        return MCPSseDriver()
    if lowered.startswith(("http://", "https://")):
        return MCPHttpDriver()
    return MCPStdioDriver(cwd=cwd, env=env)


def resolve_execution_target(
    target_uri: str,
    resolved_mode: str,
    runtime: str | None,
    sandbox_image: str | None,
) -> str:
    """Wrap stdio target commands in an ephemeral container when docker mode + image are set."""
    if (
        resolved_mode != "docker"
        or not runtime
        or not sandbox_image
        or target_uri.lower().startswith(("http://", "https://"))
    ):
        return target_uri
    cleaned = target_uri.removeprefix("stdio://").strip()
    parts = shlex.split(cleaned)
    if not parts or parts[0] in {"docker", "podman"}:
        return target_uri
    return shlex.join(build_ephemeral_container_cmd(runtime, sandbox_image, parts))

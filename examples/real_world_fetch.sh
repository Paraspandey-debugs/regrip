#!/usr/bin/env bash
# real_world_fetch.sh — Compare published mcp-server-fetch releases with regrip.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/regrip-fetch-demo.XXXXXX")"
OLD_VERSION="2026.8.18"
NEW_VERSION="2026.11.27"
OLD_MCP_SDK="1.30.0"
NEW_MCP_SDK="2.3.0"

trap 'rm -rf "$WORK_DIR"' EXIT

if ! command -v uv >/dev/null 2>&1 || ! command -v uvx >/dev/null 2>&1; then
  echo "This example requires uv and uvx on PATH." >&2
  exit 1
fi

OLD_TARGET="uvx --offline --python 3.12 --with mcp==$OLD_MCP_SDK --from mcp-server-fetch==$OLD_VERSION mcp-server-fetch"
NEW_TARGET="uvx --offline --python 3.12 --with mcp==$NEW_MCP_SDK --from mcp-server-fetch==$NEW_VERSION mcp-server-fetch"

cd "$WORK_DIR"

cat > regrip.yaml <<'EOF'
version: "1.0"
project: fetch-mcp-audit

storage:
  mode: local
  dsn: "sqlite:///.regrip/regrip.db"
  blob_dir: ".regrip/blobs"

safety:
  trust_mcp_annotations: false
  default_tier: WRITE_BLOCKED
  tool_policies:
    fetch:
      tier: READ_SAFE

ci_gate:
  # This example fetches the public httpbin delay endpoint during replay.
  egress_audit: false

consumers:
  - agent_id: docs-reader
    tools:
      fetch:
        consumed_jsonpaths: ["$.content[0].text"]
EOF

echo "1/4 Preparing pinned fetch-server environments..."
uvx --python 3.12 --with "mcp==$OLD_MCP_SDK" \
  --from "mcp-server-fetch==$OLD_VERSION" mcp-server-fetch </dev/null >/dev/null
uvx --python 3.12 --with "mcp==$NEW_MCP_SDK" \
  --from "mcp-server-fetch==$NEW_VERSION" mcp-server-fetch </dev/null >/dev/null

echo "2/4 Recording interactions with mcp-server-fetch@$OLD_VERSION..."
uv run --project "$ROOT_DIR" --python 3.14 python - \
  "$WORK_DIR/regrip.yaml" "$OLD_VERSION" "$OLD_MCP_SDK" <<'PY'
import json
import os
import select
import subprocess
import sys
import time

config_path, server_version, sdk_version = sys.argv[1:]
server_command = [
    "uvx",
    "--offline",
    "--python",
    "3.12",
    "--with",
    f"mcp=={sdk_version}",
    "--from",
    f"mcp-server-fetch=={server_version}",
    "mcp-server-fetch",
]
record_command = [
    sys.executable,
    "-m",
    "regrip.cli.app",
    "record",
    "--config",
    config_path,
    "--server",
    "fetch-mcp",
    "--agent",
    "docs-reader",
    "--stdio",
    "--",
    *server_command,
]
proc = subprocess.Popen(
    record_command,
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    bufsize=0,
)
if proc.stdin is None or proc.stdout is None:
    proc.kill()
    proc.wait()
    raise RuntimeError("Could not open the Regrip recorder pipes")
buffer = bytearray()


def send(frame: dict[str, object]) -> None:
    proc.stdin.write((json.dumps(frame) + "\n").encode())
    proc.stdin.flush()


def receive(request_id: int) -> dict[str, object]:
    deadline = time.monotonic() + 60
    while True:
        line_end = buffer.find(b"\n")
        if line_end >= 0:
            line = bytes(buffer[:line_end])
            del buffer[: line_end + 1]
            if not line.strip():
                continue
            frame = json.loads(line)
            if not isinstance(frame, dict):
                raise RuntimeError("Recorder emitted a non-object JSON-RPC frame")
            if frame.get("id") == request_id:
                if "error" in frame:
                    raise RuntimeError(f"MCP request {request_id} failed: {frame['error']}")
                return frame

        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([proc.stdout], [], [], remaining)[0]:
            raise TimeoutError(f"Timed out waiting for MCP response {request_id}")
        chunk = os.read(proc.stdout.fileno(), 4096)
        if not chunk:
            raise RuntimeError(f"Recorder exited before MCP response {request_id}")
        buffer.extend(chunk)


try:
    send(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "docs-reader", "version": "1.0.0"},
            },
        }
    )
    init_result = receive(1).get("result")
    if not isinstance(init_result, dict) or init_result.get("protocolVersion") != "2025-11-25":
        raise RuntimeError("Fetch server did not negotiate MCP protocol 2025-11-25")
    send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
    send(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "fetch",
                "arguments": {
                    "url": "https://httpbin.org/delay/2",
                    "max_length": 1000,
                    "timeout_ms": 100,
                },
            },
        }
    )
    result = receive(2).get("result")
    if not isinstance(result, dict) or result.get("isError"):
        raise RuntimeError(f"Fetch request failed: {result}")
    proc.stdin.close()
    if proc.wait(timeout=15) != 0:
        raise RuntimeError("Regrip recorder exited unsuccessfully")
finally:
    if not proc.stdin.closed:
        proc.stdin.close()
    if proc.poll() is None:
        proc.kill()
        proc.wait()
PY

echo "3/4 Building the $OLD_VERSION baseline..."
uv run --project "$ROOT_DIR" --python 3.14 python -m regrip.cli.app baseline build \
  --config "$WORK_DIR/regrip.yaml" \
  --server fetch-mcp \
  --tag "$OLD_VERSION" \
  --target "$OLD_TARGET"

echo "4/4 Comparing mcp-server-fetch@$NEW_VERSION in the subprocess sandbox..."
ci_status=0
uv run --project "$ROOT_DIR" --python 3.14 python -m regrip.cli.app ci \
  --config "$WORK_DIR/regrip.yaml" \
  --server fetch-mcp \
  --baseline "$OLD_VERSION" \
  --target "$NEW_TARGET" \
  --sandbox subprocess \
  --format markdown \
  --out-dir "$WORK_DIR/reports" || ci_status=$?

if [ "$ci_status" -ne 1 ]; then
  echo "Expected a behavioral-diff CI result (exit 1), got exit $ci_status." >&2
  exit 1
fi

if ! grep -Fq "Error state changed" "$WORK_DIR/reports/regrip-report.md"; then
  echo "Expected the report to identify the timeout behavior change." >&2
  exit 1
fi

echo "Expected behavioral diff detected; report excerpt:"
grep -F -C 2 "Error state changed" "$WORK_DIR/reports/regrip-report.md"

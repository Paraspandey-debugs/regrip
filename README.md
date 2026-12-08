<div align="center">
  <img width="952.8" height="312" alt="regrip-02-horizontal-lockup" src="https://github.com/user-attachments/assets/522e175d-5f62-477d-b5ab-f06a6fe1167e" />
  <br/><br/>

  <strong>Catch breaking MCP tool changes before they break your agents.</strong>
  <br/>
  It records real calls, replays your new server version, and tells you which agent breaks.
  <br/><br/>

  [![CI](https://github.com/Paraspandey-debugs/regrip/actions/workflows/ci.yml/badge.svg)](https://github.com/Paraspandey-debugs/regrip/actions/workflows/ci.yml)
  [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
  [![Python 3.14+](https://img.shields.io/badge/python-3.14+-blue.svg)](pyproject.toml)
  [![Rust](https://img.shields.io/badge/rust-regrip--proxy-orange.svg)](crates/regrip-proxy/Cargo.toml)
  [![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)

  <br/><br/>
  <img src="assets/regrip-demo.gif" alt="Regrip running against real @modelcontextprotocol/server-filesystem (2025.3.28 vs 2025.11.25) and live dashboard" width="840" />

</div>

---

## The problem

MCP servers change silently. Schema linters only check `tools/list` shapes. LLM evals are stochastic. Neither tells you which of your agents breaks when `get_balance` starts returning paise instead of rupees, or when `search_products` drops the `description` field.

**Regrip** records real tool interactions, builds deterministic behavioral baselines, replays candidate servers safely, and maps every behavioral shift to the AI agents that consume those fields — before you ship.

---

## 30-second demo

```bash
git clone https://github.com/Paraspandey-debugs/regrip && cd regrip
bash examples/run_demo.sh   # records v1 → builds baseline → diffs v2 → opens dashboard
```

**What the demo shows:** `commerce-mcp` v2 ships silent regressions caught before release:

![Regrip Behavioral Diff Dashboard showing 4 findings and Agent Dependency Graph](assets/dashboard-screenshot.png)

Both agents (`support-agent`, `pricing-bot`) are flagged **CONFIRMED_REGRESSION** with exact field-level evidence — no flakiness, no LLM opinion.

<details>
<summary>CLI / GitHub Action CI gate output</summary>

![Regrip CI gate terminal output](assets/demo-ci-output.svg)

</details>

---

## Real-world example: `@modelcontextprotocol/server-filesystem`

Running Regrip against two published versions of the official `@modelcontextprotocol/server-filesystem` package (`2025.3.28` → `2025.11.25`):

```bash
bash examples/real_world_filesystem.sh
```

```text
 FAIL   regrip ci · fs-mcp@2025.3.28
  candidate: npx --offline @modelcontextprotocol/server-filesystem@2025.11.25
  replay: 2/2 executed · 0 skipped · 0 errored

  create_directory
    FAIL  Schema     $.inputSchema.required.path
          Input parameter 'path' became required
  edit_file
    FAIL  Schema     $.inputSchema.required.edits
          Input parameter 'edits' became required
  list_directory
    FAIL  Schema     $.inputSchema.required.path
          Input parameter 'path' became required
  read_file
    FAIL  Schema     $.inputSchema.required.path
          Input parameter 'path' became required
    FAIL  Output     $.hello
          Field '$.hello' missing (present in 100% of baseline)
```

Regrip catches the exact schema tightening and output envelope shift between `2025.3.28` and `2025.11.25` (15 findings across 10 tools), while confirming `coding-assistant` is `UNAFFECTED` because its recorded calls already supply `path` and read `$.content[0].text`.

---

## Real-world example: `mcp-server-fetch`

The official Fetch MCP server is now published on PyPI as `mcp-server-fetch`. This script compares versions `2026.8.18` and `2026.11.27` end to end:

```bash
bash examples/real_world_fetch.sh
```

The script requires `uv`/`uvx` and network access; it prepares the pinned server environments automatically.

The newer version adds a `timeout_ms` input. The script pins both server and MCP SDK versions, assigns `fetch` the `READ_SAFE` policy, and runs the replay with `--sandbox subprocess`. It requests a two-second delay from `httpbin.org` with a 100 ms timeout: the older version ignores the new argument and succeeds, while the newer one times out. Egress auditing is disabled so the read-only request reaches that public test endpoint.

The observed replay diff is:

```text
FAIL  Error  $.status
Error state changed: expected ok (is_error=False), got tool_error (is_error=True)
```

---

## Why Regrip?

| | Schema linter | LLM eval | **Regrip** |
|---|:---:|:---:|:---:|
| Detects value/unit shifts (100x scale) | ✗ | ~ | **✓** |
| Detects field removal across call sites | ~ | ~ | **✓** |
| Knows *which agents* break | ✗ | ✗ | **✓** |
| Deterministic (no flakiness) | ✓ | ✗ | **✓** |
| Works with stdio + HTTP + GraphQL + gRPC | ✗ | ✗ | **✓** |
| Zero-config capture via proxy | ✗ | ✗ | **✓** |
| Blocks CI on regressions | ~ | ✗ | **✓** |

---

## Features

- **Zero-config capture** — transparent `stdio` proxy or Streamable HTTP/SSE proxy; drop in with one flag
- **Auto-noise calibration** — UUIDs, ISO-8601 timestamps, and nonces masked automatically; no manual patterns
- **9-category diff engine** — Schema, Output (missing keys + Jaro-Winkler renames), Type, Value/Unit (100x PSI drift), Ordering (Kendall τ), Default, Error, Semantic (JSONPath assertions), Side-Effect
- **Consumer impact graph** — three-source field lineage maps broken tools to downstream agent verdicts (`UNAFFECTED` / `POTENTIALLY_BROKEN` / `CONFIRMED_REGRESSION`)
- **Safety-first replay** — 3-tier `SafetyTier` (`READ_SAFE`, `DRY_RUN_ONLY`, `WRITE_BLOCKED`), never touches production URLs, audits unexpected egress
- **Pre-persistence PII & secret redaction** — `drop`/`mask`/`hmac_token` enforced in both Python and the Rust `regrip-proxy` crate before disk writes
- **Multi-protocol** — MCP (stdio + HTTP), OpenAPI, A2A, GraphQL, gRPC — single unified diff engine
- **Rust `regrip-proxy`** — hot-path capture at line rate via `tokio`/`hyper`/`axum` with optional `--ca-cert` HTTPS termination
- **GitHub Action** — `uses: Paraspandey-debugs/regrip@main` publishes a job summary and maintains a sticky `<!-- regrip-report -->` PR comment with Check Run status
- **Local dashboard** — `regrip serve --port 8787` launches a dependency graph, timeline, and baseline explorer

---

## Installation

### Recommended (uv)

```bash
uv tool install regrip
```

### pip

```bash
pip install regrip
```

### One-liner

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/Paraspandey-debugs/regrip/main/install.sh)
```

### From source

```bash
git clone https://github.com/Paraspandey-debugs/regrip
cd regrip
make dev        # uv sync --dev
make demo       # run the v1→v2 demo without opening a browser
```

---

## Usage

```bash
# 1. Initialize workspace
regrip init --project my-agents

# 2. Record live MCP interactions (stdio or HTTP proxy)
regrip record --server finance-mcp --agent billing-bot --stdio -- python -m finance_mcp
regrip record --server catalog-mcp --listen http://127.0.0.1:9100 --upstream http://127.0.0.1:8000/mcp

# 3. Build an immutable behavioral baseline
regrip baseline build --server finance-mcp --tag v1.0.0 --output .regrip/baselines/v1.json

# 4. Run the CI gate against a candidate (replay + diff + impact)
regrip ci \
  --baseline .regrip/baselines/v1.json \
  --target "python -m finance_mcp_v2" \
  --format markdown,json,junit \
  --out-dir .regrip/reports

# 5. Inspect drift history or browse the dashboard
regrip history --tool get_balance
regrip serve --port 8787
```

### Plain terminal output

Use `--quiet` (or `-q`) to print one line with the compatibility verdict and exit code,
such as `PASS (exit code 0)`. The CI gate still generates the selected report files
and prints operational errors to stderr.

Use `--no-color` to disable ANSI colours and styling in the `regrip ci` terminal report:

```bash
regrip ci --baseline .regrip/baselines/v1.json --target "python -m finance_mcp_v2" --no-color
```

You can also set `NO_COLOR` to any non-empty value (including `0`). An empty or unset
`NO_COLOR` preserves the default colour behaviour. For Bash:

```bash
NO_COLOR=1 regrip ci --baseline .regrip/baselines/v1.json --target "python -m finance_mcp_v2"
```

For PowerShell, set the variable before running the command and remove it afterwards:

```powershell
$env:NO_COLOR = "1"
regrip ci --baseline .regrip/baselines/v1.json --target "python -m finance_mcp_v2"
Remove-Item Env:NO_COLOR
```

### Exit codes

| Code | Meaning |
|:---:|---|
| `0` | All tools pass — no behavioral regressions |
| `1` | Regressions detected — CI gate FAILED |
| `2` | Replay errors (server unreachable, timeout) |
| `3` | Configuration or baseline error |

---

## Python SDK

```python
from regrip import RegripRecorder, expect_fields

recorder = RegripRecorder(
    agent_id="support-agent",
    store_uri="sqlite:///.regrip/regrip.db",
    fail_open=True,  # never block your agent on regrip errors
)

async with recorder.wrap_mcp_session(mcp_session, server_name="orders-mcp") as session:
    with expect_fields(
        tool="search_products",
        jsonpaths=["$.results[*].id", "$.results[*].description"],
        order_sensitive=True,
    ):
        result = await session.call_tool("search_products", {"query": "laptop"})

# Optional: track which keys your agent actually reads
tracked = recorder.track_consumption(tool="get_user", payload=result.structuredContent)
user_id = tracked["id"]  # recorded as a consumed field → drives CONFIRMED_REGRESSION
```

For a complete runnable example, see
[`examples/sdk_consumer_lineage.py`](examples/sdk_consumer_lineage.py). From the repository root:

```bash
uv run python examples/sdk_consumer_lineage.py
```

The example records real calls to `examples/mcp_v1.py` using `RegripRecorder`, declares
balance expectations with `expect_fields`, and reads a product description through
`track_consumption`. It persists the discovered contracts, builds a baseline, replays
against `examples/mcp_v2.py`, and runs `regrip impact`. The dynamically accessed
`$.results[*].description` field is removed in v2, producing `CONFIRMED_REGRESSION`
for `support-agent -> search_products`; the balance scale change is also confirmed.
No external server or extra dependencies are needed. Each run saves its configuration,
database, and baseline in a new `.regrip/sdk-consumer-lineage/run-*` directory and prints
the command to inspect that replay again.

---

## GitHub Action

```yaml
# .github/workflows/regrip.yml
- uses: Paraspandey-debugs/regrip@main
  with:
    baseline: .regrip/baselines/v1.json
    target: "python -m finance_mcp_v2"
    sandbox: auto          # auto-detects docker/podman; falls back to subprocess
    format: markdown,json
```

The action publishes a job summary, posts a sticky `<!-- regrip-report -->` PR comment, and fails the check if `regrip ci` exits non-zero.

---

## CLI reference

| Command | Purpose |
|:---|:---|
| `regrip init` | Initialize `regrip.yaml` and `.regrip/` workspace |
| `regrip record` | Capture MCP stdio or Streamable HTTP interactions |
| `regrip baseline build / inspect / diff / export / import` | Manage and compare baseline bundles (`.regrip-baseline.tar.zst`) |
| `regrip replay` | Safely replay a baseline against a candidate target |
| `regrip diff` | Run the 9-category deterministic diff engine |
| `regrip impact` | Compute per-agent verdict matrix |
| `regrip ci` | Full gate: replay + diff + impact (exit 0/1/2/3) |
| `regrip export` | Export a report in JSON, Markdown, or JUnit XML |
| `regrip history` | Query chronological drift per tool |
| `regrip serve` | Launch REST API + dashboard at `http://127.0.0.1:8787` |

---

## Architecture

```
  Your agents
      │  MCP calls (stdio / HTTP)
      ▼
 ┌─────────────────────────────────────────────┐
 │  regrip-proxy  (Rust · tokio · hyper)        │  ← zero-overhead capture
 │  PII/secret redaction before disk writes     │
 └────────────────┬────────────────────────────┘
                  │  InteractionEnvelope (SQLite WAL + .jsonl.zst)
                  ▼
 ┌─────────────────────────────────────────────┐
 │  core/  (pure Python, no I/O)               │
 │  ├─ baseline_model   (noise calibration)    │
 │  ├─ diff_detectors   (9 categories)         │
 │  ├─ consumer_graph   (field lineage)        │
 │  └─ replay_policy    (SafetyTier)           │
 └────────────────┬────────────────────────────┘
                  │
         adapters/  (MCPDriver, GraphQLDriver, GRPCDriver,
                     SQLiteStore, PostgreSQLStore, S3Store,
                     DockerSandbox, GitHubCheckRunReporter)
                  │
              CLI / GitHub Action / Python SDK
```

See [docs/architecture.md](docs/architecture.md) for full module boundaries.

---

## Contributing

```bash
make dev        # install all dependencies
make check      # ruff + mypy + pytest (CI-equivalent)
make demo       # run the demo regression scenario
make rust-test  # cargo test --workspace
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the full guide, including the strict anti-monolith rules (< 300 lines per file, one concern per module) enforced by CI.

---

## License

[MIT](LICENSE) © Paras Pandey

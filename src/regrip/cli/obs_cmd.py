"""Observability CLI subcommands (`regrip history`, `regrip serve`)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from regrip.adapters.api_server import serve_api_server
from regrip.adapters.config_store import load_config
from regrip.adapters.remote_store import open_store
from regrip.adapters.sqlite_store import SQLiteStore
from regrip.core.history_analyzer import build_tool_history
from regrip.types.errors import RegripError


def history_cmd(
    tool: Annotated[str, typer.Option("--tool", help="MCP tool name to inspect.")],
    server: Annotated[
        str | None, typer.Option("--server", help="Optional server name filter.")
    ] = None,
    output_format: Annotated[str, typer.Option("--format", help="text or json.")] = "text",
    config_path: Annotated[
        Path | None, typer.Option("--config", help="Path to regrip.yaml.")
    ] = None,
) -> None:
    """Query historical behavioral shifts, error rates, and consumers per tool (FR-OBS-001)."""
    try:
        cfg = load_config(config_path)
        store = SQLiteStore(cfg.storage, cfg.capture)
        interactions = store.list_interactions(server_name=server, tool_name=tool, limit=5000)
        runs = store.list_replay_runs(limit=500)
        report = build_tool_history(tool, interactions, runs)
        if output_format == "json":
            typer.echo(report.model_dump_json(indent=2))
            return
        typer.echo(
            f"History for {report.tool_name}: calls={report.total_recorded_calls} "
            f"error_rate={report.error_rate * 100:.1f}% "
            f"agents={','.join(report.dependent_agents) or 'none'}"
        )
        for ev in report.timeline:
            typer.echo(
                f"  - {ev.started_at} baseline={ev.baseline_tag} sha={ev.target_git_sha or '-'} "
                f"failed={ev.failed_cases}/{ev.total_cases}"
            )
    except RegripError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=exc.exit_code) from exc


def serve_cmd(
    host: Annotated[str, typer.Option("--host", help="Bind host.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="Bind port.")] = 8787,
    config_path: Annotated[
        Path | None, typer.Option("--config", help="Path to regrip.yaml.")
    ] = None,
) -> None:
    """Start local REST API + Web Dashboard (default :8787)."""
    try:
        cfg = load_config(config_path)
        store = open_store(cfg)
        typer.echo(f"Serving Regrip Dashboard at http://{host}:{port}")
        serve_api_server(cfg, store, host=host, port=port)
    except RegripError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=exc.exit_code) from exc

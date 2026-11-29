"""Unit tests for SARIF 2.1.0 report exporter and CLI `--format sarif` (#7)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from regrip.adapters.config_store import write_default_config
from regrip.adapters.sqlite_store import SQLiteStore
from regrip.cli.app import app
from regrip.core.report_exporters import render_sarif_report
from regrip.types.baseline import BaselineCase, BehavioralBaseline, ReplayRun, ReplaySummary
from regrip.types.config import RegripConfig
from regrip.types.diff import DiffReport, FindingCategory, FindingSeverity, RegressionFinding
from regrip.types.impact import AgentImpactEntry, AgentImpactStatus, ImpactReport

runner = CliRunner()


def test_render_sarif_report_maps_severities_rules_and_consumers() -> None:
    diff = DiffReport(
        baseline_tag="v1.0.0",
        target_label="stdio://cand",
        verdict=FindingSeverity.FAIL,
        summary_counts={"FAIL": 1, "WARN": 1, "PASS": 0},
        findings=[
            RegressionFinding(
                tool_name="get_balance",
                category=FindingCategory.VALUE_UNIT,
                severity=FindingSeverity.FAIL,
                json_path="$.balance",
                deterministic_reason="100x scale shift: 1250 -> 125000",
            ),
            RegressionFinding(
                tool_name="search_products",
                category=FindingCategory.SCHEMA,
                severity=FindingSeverity.WARN,
                json_path="$.description",
                deterministic_reason="Tool description drifted (similarity=0.40 < 0.85)",
            ),
        ],
    )
    impact = ImpactReport(
        baseline_tag="v1.0.0",
        target_label="stdio://cand",
        agent_impacts=[
            AgentImpactEntry(
                agent_id="billing-bot",
                tool_name="get_balance",
                impact_status=AgentImpactStatus.CONFIRMED_REGRESSION,
                matched_jsonpaths=["$.balance"],
            ),
            AgentImpactEntry(
                agent_id="safe-bot",
                tool_name="search_products",
                impact_status=AgentImpactStatus.UNAFFECTED,
            ),
        ],
    )

    doc = json.loads(render_sarif_report(diff, impact, artifact_uri="configs/regrip.yaml"))
    assert doc["version"] == "2.1.0"
    assert "sarif-schema-2.1.0.json" in doc["$schema"]
    run_obj = doc["runs"][0]
    assert run_obj["tool"]["driver"]["name"] == "regrip"
    rule_ids = [r["id"] for r in run_obj["tool"]["driver"]["rules"]]
    assert rule_ids == ["regrip/schema", "regrip/value-unit"]

    results = run_obj["results"]
    assert len(results) == 2
    assert results[0]["ruleId"] == "regrip/value-unit"
    assert results[0]["level"] == "error"
    assert results[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == (
        "configs/regrip.yaml"
    )
    assert results[0]["properties"]["affected_consumers"] == ["billing-bot:CONFIRMED_REGRESSION"]
    assert results[1]["ruleId"] == "regrip/schema"
    assert results[1]["level"] == "warning"
    assert results[1]["properties"]["affected_consumers"] == []


def test_cli_export_supports_sarif(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    cfg_file = write_default_config(tmp_path, project_name="sarif-demo")
    cfg = RegripConfig.model_validate_json(json.dumps({}))
    cfg.storage.dsn = f"sqlite:///{tmp_path / '.regrip/regrip.db'}"
    store = SQLiteStore(cfg.storage, cfg.capture)

    baseline = BehavioralBaseline(
        server_name="svc",
        tag="v1",
        cases=[BaselineCase(tool_name="ping", cluster_key="c1")],
    )
    run = ReplayRun(
        baseline_id=baseline.baseline_id,
        baseline_tag="v1",
        target_uri="stdio://cand",
        summary=ReplaySummary(total=1, passed=1),
    )
    store.save_baseline(baseline)
    store.save_replay_run(run)

    out_file = tmp_path / "out.sarif"
    res = runner.invoke(
        app,
        [
            "export",
            "--baseline",
            "v1",
            "--server",
            "svc",
            "--run-id",
            str(run.run_id),
            "--format",
            "sarif",
            "--output",
            str(out_file),
            "--config",
            str(cfg_file),
        ],
    )
    assert res.exit_code == 0, res.output
    sarif_data = json.loads(out_file.read_text(encoding="utf-8"))
    assert sarif_data["version"] == "2.1.0"
    assert sarif_data["runs"][0]["results"] == []

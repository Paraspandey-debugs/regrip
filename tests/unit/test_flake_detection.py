"""Unit tests for multi-sample replay and deterministic flake detection (#15)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from typer.testing import CliRunner

from regrip.adapters.config_store import write_default_config
from regrip.adapters.replay_runner import ReplayRunner
from regrip.adapters.sqlite_store import SQLiteStore
from regrip.cli.app import app
from regrip.core.detectors import diff_baseline_against_run
from regrip.core.replay_comparator import aggregate_sample_results
from regrip.types.baseline import (
    BaselineCase,
    BehavioralBaseline,
    CapabilityManifest,
    ReplayCaseResult,
    ReplayCaseStatus,
    SafetyTier,
)
from regrip.types.config import ComparisonConfig, RegripConfig, SafetyConfig, ToolPolicyConfig
from regrip.types.diff import FindingSeverity
from regrip.types.envelope import InteractionEnvelope, ResponsePayload, ResponseStatus

runner = CliRunner()


class _SequenceDriver:
    driver_name = "mock"

    def __init__(self, payloads: list[dict[str, int]]) -> None:
        self._payloads = list(payloads)
        self.calls = 0

    async def discover_capabilities(self, target_uri: str) -> CapabilityManifest:
        return CapabilityManifest(server_name="svc", spec_version="2025-11-25")

    async def invoke(self, envelope: InteractionEnvelope, target_uri: str) -> ResponsePayload:
        idx = min(self.calls, len(self._payloads) - 1)
        self.calls += 1
        return ResponsePayload(status=ResponseStatus.OK, structured_content=self._payloads[idx])


def _make_baseline(tool_name: str = "search") -> BehavioralBaseline:
    return BehavioralBaseline(
        server_name="svc",
        tag="v1",
        cases=[
            BaselineCase(
                tool_name=tool_name,
                cluster_key="c1",
                expected_status=ResponseStatus.OK,
                expected_payload={"score": 100},
            )
        ],
    )


def _sample_result(status: ReplayCaseStatus, reason: str, paths: list[str]) -> ReplayCaseResult:
    case = _make_baseline().cases[0]
    return ReplayCaseResult(
        case_id=case.case_id,
        tool_name=case.tool_name,
        cluster_key=case.cluster_key,
        status=status,
        reason=reason,
        baseline_status=ResponseStatus.OK,
        diff_paths=paths,
    )


def test_aggregate_sample_results_outcomes() -> None:
    passed = [_sample_result(ReplayCaseStatus.PASS, "ok", []) for _ in range(3)]
    agg_pass = aggregate_sample_results(passed)
    assert agg_pass.status == ReplayCaseStatus.PASS
    assert agg_pass.sample_count == 3
    assert agg_pass.flake_rate == 0.0

    failed = [_sample_result(ReplayCaseStatus.FAIL, "mismatch", ["$.score"]) for _ in range(3)]
    agg_fail = aggregate_sample_results(failed)
    assert agg_fail.status == ReplayCaseStatus.FAIL
    assert agg_fail.sample_count == 3
    assert agg_fail.flake_rate == 0.0

    flaky = [
        _sample_result(ReplayCaseStatus.PASS, "ok", []),
        _sample_result(ReplayCaseStatus.FAIL, "mismatch", ["$.score"]),
        _sample_result(ReplayCaseStatus.PASS, "ok", []),
    ]
    agg_warn = aggregate_sample_results(flaky, flake_policy="warn")
    assert agg_warn.status == ReplayCaseStatus.WARN
    assert agg_warn.sample_count == 3
    assert agg_warn.flake_rate == pytest.approx(0.3333, abs=1e-3)
    assert "1/3 samples failed" in agg_warn.reason

    agg_strict = aggregate_sample_results(flaky, flake_policy="fail")
    assert agg_strict.status == ReplayCaseStatus.FAIL
    assert agg_strict.flake_rate == pytest.approx(0.3333, abs=1e-3)


def test_replay_runner_flaky_warns_and_honors_fail_policy() -> None:
    baseline = _make_baseline()
    cfg = RegripConfig(
        safety=SafetyConfig(tool_policies={"search": ToolPolicyConfig(tier=SafetyTier.READ_SAFE)}),
        comparison=ComparisonConfig(flake_policy="warn"),
    )
    driver = _SequenceDriver([{"score": 100}, {"score": 999}, {"score": 100}])
    run = asyncio.run(
        ReplayRunner(cfg, driver=driver).run(
            baseline, "stdio://mock", samples=3, sandbox="subprocess"
        )
    )
    assert driver.calls == 3
    assert run.summary.warned == 1
    assert run.summary.failed == 0
    assert run.results[0].flake_rate == pytest.approx(0.3333, abs=1e-3)

    diff = diff_baseline_against_run(baseline, run, cfg.comparison)
    assert diff.verdict == FindingSeverity.WARN
    assert "1/3 samples failed" in diff.findings[0].deterministic_reason

    strict_cfg = cfg.model_copy(update={"comparison": ComparisonConfig(flake_policy="fail")})
    driver_strict = _SequenceDriver([{"score": 100}, {"score": 999}, {"score": 100}])
    strict_run = asyncio.run(
        ReplayRunner(strict_cfg, driver=driver_strict).run(
            baseline, "stdio://mock", samples=3, sandbox="subprocess"
        )
    )
    assert strict_run.summary.failed == 1
    strict_diff = diff_baseline_against_run(baseline, strict_run, strict_cfg.comparison)
    assert strict_diff.verdict == FindingSeverity.FAIL


def test_replay_runner_never_multi_samples_write_blocked() -> None:
    baseline = _make_baseline("delete_item")
    cfg = RegripConfig(
        safety=SafetyConfig(
            tool_policies={"delete_item": ToolPolicyConfig(tier=SafetyTier.WRITE_BLOCKED)}
        )
    )
    driver = _SequenceDriver([{"score": 100}])
    run = asyncio.run(
        ReplayRunner(cfg, driver=driver).run(
            baseline, "stdio://mock", allow_mutations=True, samples=5, sandbox="subprocess"
        )
    )
    assert driver.calls == 1
    assert run.results[0].sample_count == 1


def test_cli_ci_accepts_samples_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    cfg_file = write_default_config(tmp_path, project_name="samples-cli")
    cfg = RegripConfig()
    cfg.storage.dsn = f"sqlite:///{tmp_path / '.regrip/regrip.db'}"
    cfg.safety = SafetyConfig(tool_policies={"search": ToolPolicyConfig(tier=SafetyTier.READ_SAFE)})
    store = SQLiteStore(cfg.storage, cfg.capture)
    baseline = _make_baseline()
    store.save_baseline(baseline)

    orig_run = ReplayRunner.run

    async def _fake_run(self, b, target_uri, **kwargs):  # type: ignore[no-untyped-def]
        assert kwargs["samples"] == 3
        runner_inst = ReplayRunner(self._config, driver=_SequenceDriver([{"score": 100}]))
        return await orig_run(runner_inst, b, target_uri, samples=3, sandbox="subprocess")

    monkeypatch.setattr("regrip.adapters.replay_runner.ReplayRunner.run", _fake_run)
    res = runner.invoke(
        app,
        [
            "ci",
            "--baseline",
            "v1",
            "--server",
            "svc",
            "--target",
            "stdio://mock",
            "--samples",
            "3",
            "--config",
            str(cfg_file),
        ],
    )
    assert res.exit_code == 0, res.output

"""Safe Replay Runner orchestrating guardrails, probes, sandbox audit, and diffs."""

from __future__ import annotations

import tempfile
import time
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import JsonValue

from regrip.adapters.driver_factory import resolve_execution_target, select_driver
from regrip.adapters.egress_proxy import EgressMockProxy
from regrip.adapters.protocol_driver import ProtocolDriver
from regrip.adapters.sandbox_runner import (
    diff_directory_snapshots,
    resolve_sandbox_mode,
    snapshot_directory,
)
from regrip.adapters.side_effect_probes import (
    make_replay_envelope,
    payload_digest,
    run_side_effect_probes,
)

if TYPE_CHECKING:
    from regrip.adapters.store_protocol import StoreBackend
from regrip.core.replay_comparator import (
    aggregate_sample_results,
    compare_case_response,
    summarize_results,
)
from regrip.core.safety_policy import prepare_replay_arguments, validate_target_allowed
from regrip.types.baseline import (
    BaselineCase,
    BehavioralBaseline,
    ReplayCaseResult,
    ReplayCaseStatus,
    ReplayRun,
    SafetyTier,
    ToolDescriptor,
)
from regrip.types.config import RegripConfig, ToolPolicyConfig

__all__ = ["ReplayRunner", "resolve_execution_target", "select_driver"]


class ReplayRunner:
    """Executes policy-gated replay of a BehavioralBaseline against a target server."""

    def __init__(
        self,
        config: RegripConfig,
        store: StoreBackend | None = None,
        driver: ProtocolDriver | None = None,
    ) -> None:
        self._config = config
        self._store = store
        self._driver = driver

    async def _run_single_sample(
        self,
        driver: ProtocolDriver,
        baseline: BehavioralBaseline,
        case: BaselineCase,
        target_uri: str,
        *,
        tier: SafetyTier,
        prepared_args: dict[str, JsonValue],
        policy: ToolPolicyConfig | None,
        sandbox_dir: Path | None,
        egress_proxy: EgressMockProxy | None,
    ) -> ReplayCaseResult:
        pre_digest: str | None = None
        if policy and policy.state_probe_tool:
            pre_env = make_replay_envelope(
                baseline.server_name,
                "tools/call",
                policy.state_probe_tool,
                policy.state_probe_args,
            )
            pre_resp = await driver.invoke(pre_env, target_uri)
            pre_digest = payload_digest(pre_resp, set(baseline.noise_masks))

        if egress_proxy is not None:
            egress_proxy.drain_blocked()
        envelope = make_replay_envelope(
            baseline.server_name, case.method, case.tool_name, prepared_args
        )
        fs_before = snapshot_directory(sandbox_dir) if sandbox_dir else {}
        started = time.monotonic()
        try:
            candidate_resp = await driver.invoke(envelope, target_uri)
        except Exception as exc:  # capture invocation failure per case
            duration_ms = round((time.monotonic() - started) * 1000.0, 3)
            return ReplayCaseResult(
                case_id=case.case_id,
                tool_name=case.tool_name,
                cluster_key=case.cluster_key,
                status=ReplayCaseStatus.ERROR,
                reason=f"Replay invocation error: {exc}",
                duration_ms=duration_ms,
                baseline_status=case.expected_status,
            )

        duration_ms = round((time.monotonic() - started) * 1000.0, 3)
        fs_changes = (
            diff_directory_snapshots(fs_before, snapshot_directory(sandbox_dir))
            if (sandbox_dir and tier == SafetyTier.READ_SAFE)
            else []
        )
        blocked_egress = (
            egress_proxy.drain_blocked()
            if (egress_proxy is not None and tier == SafetyTier.READ_SAFE)
            else []
        )
        result = compare_case_response(
            case,
            candidate_resp,
            noise_masks=baseline.noise_masks,
            comparison=self._config.comparison,
            duration_ms=duration_ms,
        )
        if result.status != ReplayCaseStatus.ERROR:
            note = await run_side_effect_probes(
                driver,
                baseline,
                case,
                target_uri,
                envelope,
                candidate_resp,
                policy,
                pre_digest,
                fs_changes,
                blocked_egress,
            )
            if note is not None:
                return result.model_copy(
                    update={"status": ReplayCaseStatus.FAIL, "side_effect_note": note}
                )
        return result

    async def _run_case(
        self,
        driver: ProtocolDriver,
        baseline: BehavioralBaseline,
        case: BaselineCase,
        target_uri: str,
        *,
        allow_mutations: bool,
        sandbox_dir: Path | None,
        egress_proxy: EgressMockProxy | None,
        samples: int = 1,
    ) -> ReplayCaseResult:
        tier, prepared_args = prepare_replay_arguments(
            case.tool_name,
            case.representative_input,
            self._config.safety,
            allow_mutations=allow_mutations,
        )
        if prepared_args is None:
            return ReplayCaseResult(
                case_id=case.case_id,
                tool_name=case.tool_name,
                cluster_key=case.cluster_key,
                status=ReplayCaseStatus.SKIPPED_UNSAFE,
                reason=f"Blocked by replay safety policy (tier={tier.value})",
                baseline_status=case.expected_status,
            )

        policy = self._config.safety.tool_policies.get(case.tool_name)
        effective_samples = (
            samples if tier in (SafetyTier.READ_SAFE, SafetyTier.DRY_RUN_ONLY) else 1
        )
        sample_results = [
            await self._run_single_sample(
                driver,
                baseline,
                case,
                target_uri,
                tier=tier,
                prepared_args=prepared_args,
                policy=policy,
                sandbox_dir=sandbox_dir,
                egress_proxy=egress_proxy,
            )
            for _ in range(effective_samples)
        ]
        override = self._config.comparison.tool_overrides.get(case.tool_name)
        flake_policy = (
            override.flake_policy
            if override and override.flake_policy is not None
            else self._config.comparison.flake_policy
        )
        return aggregate_sample_results(sample_results, flake_policy=flake_policy)

    async def run(
        self,
        baseline: BehavioralBaseline,
        target_uri: str,
        *,
        allow_mutations: bool = False,
        target_git_sha: str | None = None,
        sandbox: str | None = None,
        sandbox_image: str | None = None,
        egress_audit: bool | None = None,
        samples: int = 1,
    ) -> ReplayRun:
        """Validate safety rules, replay safe cases, compare outputs, and persist run."""
        if samples < 1:
            raise ValueError("samples must be >= 1")
        validate_target_allowed(target_uri, self._config.safety)
        resolved_mode, runtime = resolve_sandbox_mode(sandbox or self._config.ci_gate.sandbox)
        effective_target = resolve_execution_target(
            target_uri,
            resolved_mode,
            runtime,
            sandbox_image or self._config.ci_gate.sandbox_image,
        )
        use_egress = (
            self._config.ci_gate.egress_audit if egress_audit is None else egress_audit
        ) and not effective_target.lower().startswith(
            ("http://", "https://", "openapi+http", "a2a+http")
        )

        candidate_schemas: dict[str, ToolDescriptor] = {}
        async with AsyncExitStack() as stack:
            tmp_dir = stack.enter_context(tempfile.TemporaryDirectory(prefix="regrip-sandbox-"))
            sandbox_path = Path(tmp_dir)
            egress_proxy = (
                await stack.enter_async_context(EgressMockProxy())
                if (use_egress and self._driver is None)
                else None
            )
            driver = self._driver or select_driver(
                effective_target,
                cwd=tmp_dir,
                env=egress_proxy.env_vars() if egress_proxy else None,
            )
            if baseline.tool_schemas:
                manifest = await driver.discover_capabilities(effective_target)
                candidate_schemas = {t.name: t for t in manifest.tools}
            results = [
                await self._run_case(
                    driver,
                    baseline,
                    case,
                    effective_target,
                    allow_mutations=allow_mutations,
                    sandbox_dir=None if self._driver is not None else sandbox_path,
                    egress_proxy=egress_proxy,
                    samples=samples,
                )
                for case in baseline.cases
            ]

        run = ReplayRun(
            baseline_id=baseline.baseline_id,
            baseline_tag=baseline.tag,
            target_uri=target_uri,
            target_git_sha=target_git_sha,
            execution_mode=resolved_mode,
            completed_at=datetime.now(UTC),
            candidate_tool_schemas=candidate_schemas,
            summary=summarize_results(results),
            results=results,
        )
        if self._store is not None:
            self._store.save_replay_run(run)
        return run

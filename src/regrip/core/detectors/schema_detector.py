"""Schema diff detector for tools/list inputSchema and outputSchema (FR-CMP-001)."""

from __future__ import annotations

import re
from typing import Any

from regrip.core.detectors.semantic_detector import text_cosine_similarity
from regrip.types.baseline import ToolDescriptor
from regrip.types.config import ComparisonConfig
from regrip.types.diff import FindingCategory, FindingSeverity, RegressionFinding

_DEPRECATION_RE = re.compile(r"\bdeprecate[ds]?\b", re.IGNORECASE)


def _extract_properties(schema: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not schema:
        return {}
    props = schema.get("properties")
    if not isinstance(props, dict):
        return {}
    return {k: v for k, v in props.items() if isinstance(k, str) and isinstance(v, dict)}


def _extract_required(schema: dict[str, Any] | None) -> set[str]:
    if not schema:
        return set()
    req = schema.get("required")
    if not isinstance(req, list):
        return set()
    return {x for x in req if isinstance(x, str)}


def _drift_reason(
    base_norm: str, cand_norm: str, *, label: str, similarity_min: float
) -> str | None:
    if base_norm == cand_norm:
        return None
    if base_norm and not cand_norm:
        return f"{label} was removed"
    if _DEPRECATION_RE.search(cand_norm) and not _DEPRECATION_RE.search(base_norm):
        return f"{label} introduced a deprecation notice"
    sim = text_cosine_similarity(base_norm, cand_norm)
    if sim < similarity_min:
        return f"{label} drifted (similarity={sim:.2f} < {similarity_min:.2f})"
    return None


def _normalize_description(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _check_input_schema(
    tool_name: str,
    base_in: dict[str, Any],
    cand_in: dict[str, Any],
    *,
    description_policy: str = "warn",
    description_similarity_min: float = 0.85,
) -> list[RegressionFinding]:
    findings: list[RegressionFinding] = []
    base_props = _extract_properties(base_in)
    cand_props = _extract_properties(cand_in)
    base_req = _extract_required(base_in)
    cand_req = _extract_required(cand_in)

    for removed in sorted(set(base_props) - set(cand_props)):
        findings.append(
            RegressionFinding(
                tool_name=tool_name,
                category=FindingCategory.SCHEMA,
                severity=FindingSeverity.FAIL,
                json_path=f"$.inputSchema.properties.{removed}",
                baseline_excerpt=base_props[removed],
                candidate_excerpt=None,
                deterministic_reason=f"Input parameter '{removed}' was removed",
            )
        )

    for newly_req in sorted(cand_req - base_req):
        findings.append(
            RegressionFinding(
                tool_name=tool_name,
                category=FindingCategory.SCHEMA,
                severity=FindingSeverity.FAIL,
                json_path=f"$.inputSchema.required.{newly_req}",
                baseline_excerpt=False,
                candidate_excerpt=True,
                deterministic_reason=f"Input parameter '{newly_req}' became required",
            )
        )

    for shared in sorted(set(base_props) & set(cand_props)):
        b_enum = base_props[shared].get("enum")
        c_enum = cand_props[shared].get("enum")
        if isinstance(b_enum, list) and isinstance(c_enum, list):
            dropped_vals = [v for v in b_enum if v not in c_enum]
            if dropped_vals:
                findings.append(
                    RegressionFinding(
                        tool_name=tool_name,
                        category=FindingCategory.SCHEMA,
                        severity=FindingSeverity.FAIL,
                        json_path=f"$.inputSchema.properties.{shared}.enum",
                        baseline_excerpt=b_enum,
                        candidate_excerpt=c_enum,
                        deterministic_reason=f"Enum narrowed on '{shared}'; dropped {dropped_vals}",
                    )
                )
        if description_policy == "ignore":
            continue
        base_prop_desc = _normalize_description(base_props[shared].get("description"))
        cand_prop_desc = _normalize_description(cand_props[shared].get("description"))
        if not base_prop_desc:
            # Adding a description where the baseline had none is additive, not drift.
            continue
        reason = _drift_reason(
            base_prop_desc,
            cand_prop_desc,
            label=f"Input parameter description '{shared}'",
            similarity_min=description_similarity_min,
        )
        if reason is not None:
            findings.append(
                RegressionFinding(
                    tool_name=tool_name,
                    category=FindingCategory.SCHEMA,
                    severity=(
                        FindingSeverity.FAIL
                        if description_policy == "fail"
                        else FindingSeverity.WARN
                    ),
                    json_path=f"$.inputSchema.properties.{shared}.description",
                    baseline_excerpt=base_prop_desc,
                    candidate_excerpt=cand_prop_desc,
                    deterministic_reason=reason,
                )
            )
    return findings


def _check_output_schema(
    tool_name: str, base_out: dict[str, Any] | None, cand_out: dict[str, Any] | None
) -> list[RegressionFinding]:
    if not base_out or not cand_out:
        return []
    findings: list[RegressionFinding] = []
    base_props = _extract_properties(base_out)
    cand_props = _extract_properties(cand_out)
    for removed in sorted(set(base_props) - set(cand_props)):
        findings.append(
            RegressionFinding(
                tool_name=tool_name,
                category=FindingCategory.SCHEMA,
                severity=FindingSeverity.FAIL,
                json_path=f"$.outputSchema.properties.{removed}",
                baseline_excerpt=base_props[removed],
                candidate_excerpt=None,
                deterministic_reason=f"Declared output property '{removed}' was removed",
            )
        )
    for added in sorted(set(cand_props) - set(base_props)):
        findings.append(
            RegressionFinding(
                tool_name=tool_name,
                category=FindingCategory.SCHEMA,
                severity=FindingSeverity.WARN,
                json_path=f"$.outputSchema.properties.{added}",
                baseline_excerpt=None,
                candidate_excerpt=cand_props[added],
                deterministic_reason=f"Declared output property '{added}' was added",
            )
        )
    return findings


def _check_description_drift(
    tool_name: str,
    base_desc: str | None,
    cand_desc: str | None,
    *,
    policy: str,
    similarity_min: float,
) -> list[RegressionFinding]:
    if policy == "ignore":
        return []
    base_norm = _normalize_description(base_desc)
    cand_norm = _normalize_description(cand_desc)
    reason = _drift_reason(
        base_norm, cand_norm, label="Tool description", similarity_min=similarity_min
    )
    if reason is None:
        return []
    severity = FindingSeverity.FAIL if policy == "fail" else FindingSeverity.WARN
    return [
        RegressionFinding(
            tool_name=tool_name,
            category=FindingCategory.SCHEMA,
            severity=severity,
            json_path="$.description",
            baseline_excerpt=base_norm,
            candidate_excerpt=cand_norm,
            deterministic_reason=reason,
        )
    ]


def _resolve_description_settings(
    tool_name: str, comparison: ComparisonConfig | None
) -> tuple[str, float]:
    if comparison is None:
        return "warn", 0.85
    override = comparison.tool_overrides.get(tool_name)
    policy = (
        override.description_drift_policy
        if override and override.description_drift_policy is not None
        else comparison.description_drift_policy
    )
    sim_min = (
        override.description_similarity_min
        if override and override.description_similarity_min is not None
        else comparison.description_similarity_min
    )
    return policy, sim_min


def detect_schema_changes(
    baseline_tools: dict[str, ToolDescriptor],
    candidate_tools: dict[str, ToolDescriptor],
    *,
    comparison: ComparisonConfig | None = None,
) -> list[RegressionFinding]:
    """Compare declared tool schemas and descriptions between baseline and candidate."""
    findings: list[RegressionFinding] = []
    for name in sorted(baseline_tools):
        base_tool = baseline_tools[name]
        cand_tool = candidate_tools.get(name)
        if cand_tool is None:
            findings.append(
                RegressionFinding(
                    tool_name=name,
                    category=FindingCategory.SCHEMA,
                    severity=FindingSeverity.FAIL,
                    json_path="$",
                    baseline_excerpt=name,
                    candidate_excerpt=None,
                    deterministic_reason=f"Tool '{name}' missing from candidate tools/list",
                )
            )
            continue
        policy, sim_min = _resolve_description_settings(name, comparison)
        findings.extend(
            _check_input_schema(
                name,
                base_tool.input_schema,
                cand_tool.input_schema,
                description_policy=policy,
                description_similarity_min=sim_min,
            )
        )
        findings.extend(
            _check_output_schema(name, base_tool.output_schema, cand_tool.output_schema)
        )
        findings.extend(
            _check_description_drift(
                name,
                base_tool.description,
                cand_tool.description,
                policy=policy,
                similarity_min=sim_min,
            )
        )
    return findings

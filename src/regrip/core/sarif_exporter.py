"""SARIF 2.1.0 exporter for GitHub Code Scanning (FR-CICD-002 / #7)."""

from __future__ import annotations

import json
from collections import defaultdict

from regrip.types.diff import DiffReport, FindingSeverity, RegressionFinding
from regrip.types.impact import ImpactReport

_SARIF_SCHEMA = (
    "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/main/"
    "sarif-2.1/schema/sarif-schema-2.1.0.json"
)
_SARIF_LEVEL = {
    FindingSeverity.FAIL: "error",
    FindingSeverity.WARN: "warning",
    FindingSeverity.PASS: "note",
}


def _sarif_rule_id(category: str) -> str:
    slug = category.lower().replace("/", "-").replace(" ", "-")
    return f"regrip/{slug}"


def _build_sarif_result(
    finding: RegressionFinding,
    *,
    rule_id: str,
    level: str,
    artifact_uri: str,
    affected_consumers: list[str],
) -> dict[str, object]:
    return {
        "ruleId": rule_id,
        "level": level,
        "message": {
            "text": f"[{finding.tool_name}] {finding.json_path}: {finding.deterministic_reason}"
        },
        "locations": [
            {
                "physicalLocation": {
                    "artifactLocation": {"uri": artifact_uri},
                    "region": {"startLine": 1},
                },
                "logicalLocations": [
                    {
                        "name": finding.tool_name,
                        "fullyQualifiedName": f"{finding.tool_name}:{finding.json_path}",
                        "kind": "function",
                    }
                ],
            }
        ],
        "properties": {
            "tool": finding.tool_name,
            "category": finding.category.value,
            "json_path": finding.json_path,
            "affected_consumers": affected_consumers,
        },
    }


def render_sarif_report(
    diff_report: DiffReport,
    impact_report: ImpactReport | None = None,
    *,
    artifact_uri: str = "regrip.yaml",
) -> str:
    """Render DiffReport findings as SARIF 2.1.0 JSON for GitHub Code Scanning."""
    impacts_by_tool: dict[str, list[str]] = defaultdict(list)
    if impact_report is not None:
        for entry in impact_report.agent_impacts:
            if entry.impact_status.value != "UNAFFECTED":
                impacts_by_tool[entry.tool_name].append(
                    f"{entry.agent_id}:{entry.impact_status.value}"
                )

    rules_map: dict[str, dict[str, object]] = {}
    results: list[dict[str, object]] = []
    for f in diff_report.findings:
        rule_id = _sarif_rule_id(f.category.value)
        level = _SARIF_LEVEL[f.severity]
        rules_map.setdefault(
            rule_id,
            {
                "id": rule_id,
                "name": f.category.value,
                "shortDescription": {"text": f"Regrip {f.category.value} regression check"},
                "defaultConfiguration": {"level": level},
            },
        )
        results.append(
            _build_sarif_result(
                f,
                rule_id=rule_id,
                level=level,
                artifact_uri=artifact_uri,
                affected_consumers=sorted(impacts_by_tool.get(f.tool_name, [])),
            )
        )

    sarif = {
        "$schema": _SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "regrip",
                        "informationUri": "https://github.com/Paraspandey-debugs/regrip",
                        "rules": [rules_map[k] for k in sorted(rules_map)],
                    }
                },
                "results": results,
            }
        ],
    }
    return json.dumps(sarif, indent=2, sort_keys=True)

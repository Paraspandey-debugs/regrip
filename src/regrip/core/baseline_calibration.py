"""Pure calibration of per-tool tolerances and noise masks from recorded samples (#26)."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import JsonValue

DEFAULT_STABLE_SPREAD = 0.01
DEFAULT_VOLATILE_SPREAD = 0.20
MAX_RECOMMENDED_TOLERANCE = 0.50
_YAML_SAFE_KEY = re.compile(r"^[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class ToolCalibration:
    """Calibration recommendation for a single tool cluster."""

    tool_name: str
    sample_count: int
    numeric_paths: int
    numeric_relative_tolerance: float | None
    noise_masks: tuple[str, ...]
    order_sensitive: bool | None


@dataclass(frozen=True)
class CalibrationReport:
    """Calibration recommendations across every analysed tool."""

    tools: tuple[ToolCalibration, ...]

    @property
    def noise_masks(self) -> tuple[str, ...]:
        """Union of every volatile path across the analysed tools."""
        return tuple(sorted({mask for tool in self.tools for mask in tool.noise_masks}))


def _walk(value: Any, path: str = "$") -> Iterator[tuple[str, Any]]:
    """Yield (jsonpath, value) pairs, with list elements keyed by their index."""
    if isinstance(value, Mapping):
        for key in sorted(value, key=str):
            yield from _walk(value[key], f"{path}.{key}")
    elif isinstance(value, list):
        yield path, value
        for index, item in enumerate(value):
            yield from _walk(item, f"{path}[{index}]")
    else:
        yield path, value


def _relative_spread(values: Sequence[float]) -> float:
    low, high = min(values), max(values)
    if high == low:
        return 0.0
    mean = sum(values) / len(values)
    return (high - low) / max(abs(mean), 1e-9)


def _round_up(value: float) -> float:
    return math.ceil(value * 1000) / 1000


def _is_order_sensitive(samples: Sequence[Sequence[JsonValue]]) -> bool:
    for left in range(len(samples)):
        for right in range(left + 1, len(samples)):
            first, second = samples[left], samples[right]
            if first == second:
                continue
            if sorted(map(json.dumps, first, strict=False)) == sorted(
                map(json.dumps, second, strict=False)
            ):
                return True
    return False


def _calibrate_tool(
    tool_name: str,
    samples: Sequence[JsonValue],
    *,
    stable_spread: float,
    volatile_spread: float,
) -> ToolCalibration:
    numeric: dict[str, list[float]] = {}
    lists: dict[str, list[list[JsonValue]]] = {}
    for payload in samples:
        for path, value in _walk(payload):
            if isinstance(value, list):
                lists.setdefault(path, []).append(value)
            elif isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            else:
                numeric.setdefault(path, []).append(float(value))

    spreads: dict[str, float] = {
        path: _relative_spread(values) for path, values in numeric.items() if len(values) > 1
    }
    masks = tuple(sorted(path for path, spread in spreads.items() if spread >= volatile_spread))
    comparable = [spread for spread in spreads.values() if spread < volatile_spread]
    tolerance = min(_round_up(max(comparable)), MAX_RECOMMENDED_TOLERANCE) if comparable else None
    order_sensitive: bool | None = None
    if lists:
        order_sensitive = any(
            _is_order_sensitive(orderings) for orderings in lists.values() if len(orderings) > 1
        )
    return ToolCalibration(
        tool_name=tool_name,
        sample_count=len(samples),
        numeric_paths=len(numeric),
        numeric_relative_tolerance=tolerance,
        noise_masks=masks,
        order_sensitive=order_sensitive,
    )


def calibrate_tools(
    samples: Mapping[str, Sequence[JsonValue]],
    *,
    stable_spread: float = DEFAULT_STABLE_SPREAD,
    volatile_spread: float = DEFAULT_VOLATILE_SPREAD,
) -> CalibrationReport:
    """Recommend tolerances, noise masks and order hints from recorded payloads per tool."""
    tools = tuple(
        _calibrate_tool(
            tool_name,
            payloads,
            stable_spread=stable_spread,
            volatile_spread=volatile_spread,
        )
        for tool_name, payloads in sorted(samples.items())
        if payloads
    )
    return CalibrationReport(tools=tools)


def render_calibration_yaml(report: CalibrationReport) -> str:
    """Render the recommendations as a regrip.yaml snippet plus baseline noise masks."""
    lines = ["comparison:", "  tool_overrides:"]
    overrides = 0
    for tool in report.tools:
        if tool.numeric_relative_tolerance is None and not tool.order_sensitive:
            continue
        key = tool.tool_name if _YAML_SAFE_KEY.match(tool.tool_name) else f'"{tool.tool_name}"'
        lines.append(f"    {key}:")
        overrides += 1
        if tool.numeric_relative_tolerance is not None:
            lines.append(f"      numeric_relative_tolerance: {tool.numeric_relative_tolerance}")
        if tool.order_sensitive:
            lines.append("      order_sensitive: true")
    if overrides == 0:
        lines.append("    {}")
    lines.append("noise_masks:")
    masks = report.noise_masks
    if masks:
        lines.extend(f"  - {mask}" for mask in masks)
    else:
        lines.append("  []")
    return "\n".join(lines)

"""Unit tests for baseline calibration from recorded samples (#26)."""

from __future__ import annotations

from regrip.core.baseline_calibration import calibrate_tools, render_calibration_yaml


def test_stable_numeric_field_yields_small_tolerance() -> None:
    report = calibrate_tools({"search": [{"score": 100.0}, {"score": 100.4}, {"score": 99.8}]})

    tool = report.tools[0]
    assert tool.tool_name == "search"
    assert tool.sample_count == 3
    assert tool.numeric_paths == 1
    assert tool.numeric_relative_tolerance == 0.006
    assert tool.noise_masks == ()


def test_noisy_numeric_field_becomes_noise_mask() -> None:
    tool = calibrate_tools({"weather": [{"temp": 10.0}, {"temp": 31.0}]}).tools[0]

    assert tool.noise_masks == ("$.temp",)
    assert tool.numeric_relative_tolerance is None
    assert render_calibration_yaml(calibrate_tools({"weather": [{"temp": 10.0}, {"temp": 31.0}]}))


def test_nested_paths_are_calibrated_per_element() -> None:
    samples = {
        "list": [
            {"results": [{"score": 1.0}, {"score": 2.0}]},
            {"results": [{"score": 1.1}, {"score": 2.1}]},
        ]
    }
    tool = calibrate_tools(samples).tools[0]

    assert tool.noise_masks == ()
    assert tool.numeric_relative_tolerance == 0.096


def test_stable_and_noisy_fields_in_one_tool() -> None:
    samples = {
        "report": [
            {"count": 42, "latency": 5.0, "name": "a"},
            {"count": 42, "latency": 500.0, "name": "a"},
        ]
    }
    tool = calibrate_tools(samples).tools[0]

    assert tool.numeric_paths == 2
    assert tool.noise_masks == ("$.latency",)
    assert tool.numeric_relative_tolerance == 0.0


def test_reordered_list_sets_the_order_sensitive_hint() -> None:
    samples = {"tags": [{"tags": ["a", "b"]}, {"tags": ["b", "a"]}]}
    tool = calibrate_tools(samples).tools[0]

    assert tool.order_sensitive is True
    assert tool.numeric_paths == 0
    assert "tags:\n      order_sensitive: true" in render_calibration_yaml(calibrate_tools(samples))


def test_stable_order_is_not_flagged() -> None:
    samples = {"tags": [{"tags": ["a", "b"]}, {"tags": ["a", "b"]}]}

    assert calibrate_tools(samples).tools[0].order_sensitive is False


def test_single_sample_yields_no_recommendation() -> None:
    tool = calibrate_tools({"ping": [{"ok": True}]}).tools[0]

    assert tool.sample_count == 1
    assert tool.numeric_paths == 0
    assert tool.numeric_relative_tolerance is None
    assert tool.noise_masks == ()
    assert tool.order_sensitive is None


def test_empty_samples_are_ignored() -> None:
    assert calibrate_tools({"idle": []}).tools == ()


def test_render_lists_overrides_and_masks() -> None:
    report = calibrate_tools(
        {
            "search": [{"score": 100.0}, {"score": 100.4}],
            "weather": [{"temp": 10.0}, {"temp": 31.0}],
            "tags": [{"tags": ["a", "b"]}, {"tags": ["b", "a"]}],
        }
    )
    rendered = render_calibration_yaml(report)

    assert rendered.startswith("comparison:\n  tool_overrides:")
    assert "    search:\n      numeric_relative_tolerance: 0.004" in rendered
    assert "    tags:\n      order_sensitive: true" in rendered
    assert "noise_masks:\n  - $.temp" in rendered
    assert "weather" not in rendered.split("noise_masks:")[0].split("tags:")[0]

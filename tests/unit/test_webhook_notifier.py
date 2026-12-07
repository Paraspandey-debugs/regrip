"""Unit tests for the Slack / Discord CI webhook notifier (#10)."""

from __future__ import annotations

import json

import httpx
import pytest

from regrip.adapters.notifier import (
    build_notification_payload,
    build_notification_text,
    is_discord_webhook,
    send_ci_notification,
    should_notify,
)
from regrip.types.diff import DiffReport, FindingCategory, FindingSeverity, RegressionFinding
from regrip.types.impact import AgentImpactEntry, AgentImpactStatus, ImpactReport

_SLACK_URL = "https://hooks.slack.com/services/T000/B000/XXXX"
_DISCORD_URL = "https://discord.com/api/webhooks/123/abc"


def _diff_report(
    verdict: FindingSeverity = FindingSeverity.FAIL,
    *,
    fail_count: int = 1,
    warn_count: int = 1,
) -> DiffReport:
    findings = [
        RegressionFinding(
            tool_name="search",
            category=FindingCategory.SCHEMA,
            severity=FindingSeverity.FAIL,
            json_path="$.inputSchema.properties.q",
            baseline_excerpt={"type": "string"},
            candidate_excerpt=None,
            deterministic_reason="Input parameter 'q' was removed",
        )
        for _ in range(fail_count)
    ] + [
        RegressionFinding(
            tool_name="search",
            category=FindingCategory.SCHEMA,
            severity=FindingSeverity.WARN,
            json_path="$.outputSchema.properties.extra",
            baseline_excerpt=None,
            candidate_excerpt={"type": "string"},
            deterministic_reason="Declared output property 'extra' was added",
        )
        for _ in range(warn_count)
    ]
    return DiffReport(
        baseline_tag="search@v1",
        target_label="stdio://candidate",
        verdict=verdict,
        findings=findings,
        summary_counts={"FAIL": fail_count, "WARN": warn_count},
    )


def _impact_report(*statuses: AgentImpactStatus) -> ImpactReport:
    return ImpactReport(
        baseline_tag="search@v1",
        target_label="stdio://candidate",
        agent_impacts=[
            AgentImpactEntry(
                agent_id=f"agent-{i}",
                tool_name="search",
                impact_status=status,
            )
            for i, status in enumerate(statuses)
        ],
    )


def test_should_notify_on_fail_or_confirmed_regression() -> None:
    assert should_notify(_diff_report(FindingSeverity.FAIL), None) is True
    assert (
        should_notify(
            _diff_report(FindingSeverity.WARN),
            _impact_report(AgentImpactStatus.CONFIRMED_REGRESSION),
        )
        is True
    )
    assert (
        should_notify(
            _diff_report(FindingSeverity.WARN),
            _impact_report(AgentImpactStatus.UNAFFECTED, AgentImpactStatus.POTENTIALLY_BROKEN),
        )
        is False
    )
    assert should_notify(_diff_report(FindingSeverity.PASS), None) is False


def test_notification_text_is_a_concise_summary() -> None:
    text = build_notification_text(
        _diff_report(),
        _impact_report(AgentImpactStatus.CONFIRMED_REGRESSION, AgentImpactStatus.UNAFFECTED),
        report_dir=".regrip/reports",
    )
    assert text.splitlines()[0] == "Regrip CI FAIL: search@v1 -> stdio://candidate"
    assert "2 findings (FAIL 1, WARN 1)" in text
    assert "Confirmed regression for: agent-0" in text
    assert "Reports: .regrip/reports" in text


@pytest.mark.parametrize(
    ("url", "key"),
    [
        (_SLACK_URL, "text"),
        ("https://hooks.slack.com/workflows/T000/A000/123", "text"),
        (_DISCORD_URL, "content"),
        ("https://canary.discord.com/api/webhooks/123/abc", "content"),
    ],
)
def test_payload_key_matches_provider(url: str, key: str) -> None:
    assert is_discord_webhook(url) is (key == "content")
    assert build_notification_payload(url, "summary") == {key: "summary"}


async def test_send_posts_payload_to_webhook() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        assert str(request.url) == _DISCORD_URL
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ok = await send_ci_notification(
            _DISCORD_URL, _diff_report(), None, report_dir=".regrip/reports", client=client
        )

    assert ok is True
    assert len(seen) == 1
    assert "Regrip CI FAIL" in str(seen[0]["content"])


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError("boom"),
        httpx.ReadTimeout("slow"),
        RuntimeError("unexpected"),
    ],
)
async def test_send_is_fail_open_on_transport_errors(failure: Exception) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise failure

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ok = await send_ci_notification(
            _SLACK_URL, _diff_report(), None, report_dir=".regrip/reports", client=client
        )

    assert ok is False


async def test_send_reports_false_on_error_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="nope")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ok = await send_ci_notification(
            _SLACK_URL, _diff_report(), None, report_dir=".regrip/reports", client=client
        )

    assert ok is False


async def test_send_is_fail_open_on_invalid_url() -> None:
    assert (
        await send_ci_notification("not-a-url", _diff_report(), None, report_dir=".regrip/reports")
        is False
    )

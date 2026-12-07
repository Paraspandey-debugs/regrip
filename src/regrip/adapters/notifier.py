"""Slack / Discord webhook notifier for `regrip ci` outcomes (fail-open)."""

from __future__ import annotations

import httpx

from regrip.types.diff import DiffReport, FindingSeverity
from regrip.types.impact import AgentImpactStatus, ImpactReport

_DISCORD_HOSTS = frozenset(
    {"discord.com", "discordapp.com", "canary.discord.com", "ptb.discord.com"}
)
_TIMEOUT_SECONDS = 5.0


def is_discord_webhook(url: str) -> bool:
    """Return True when the webhook URL belongs to Discord (payload key differs)."""
    try:
        host = (httpx.URL(url).host or "").lower()
    except Exception:
        return False
    return host in _DISCORD_HOSTS


def should_notify(diff_report: DiffReport, impact: ImpactReport | None) -> bool:
    """Notify on a FAIL verdict or on any confirmed consumer regression."""
    if diff_report.verdict == FindingSeverity.FAIL:
        return True
    if impact is None:
        return False
    return any(
        entry.impact_status == AgentImpactStatus.CONFIRMED_REGRESSION
        for entry in impact.agent_impacts
    )


def build_notification_text(
    diff_report: DiffReport,
    impact: ImpactReport | None,
    *,
    report_dir: str,
) -> str:
    """Render the concise one-message regression summary posted to the webhook."""
    counts = diff_report.summary_counts
    lines = [
        f"Regrip CI {diff_report.verdict.value}: "
        f"{diff_report.baseline_tag} -> {diff_report.target_label}",
        f"{len(diff_report.findings)} findings "
        f"(FAIL {counts.get('FAIL', 0)}, WARN {counts.get('WARN', 0)})",
    ]
    if impact is not None:
        confirmed = sorted(
            {
                entry.agent_id
                for entry in impact.agent_impacts
                if entry.impact_status == AgentImpactStatus.CONFIRMED_REGRESSION
            }
        )
        if confirmed:
            lines.append(f"Confirmed regression for: {', '.join(confirmed)}")
    lines.append(f"Reports: {report_dir}")
    return "\n".join(lines)


def build_notification_payload(url: str, text: str) -> dict[str, object]:
    """Build the provider-specific payload (Discord uses `content`, Slack uses `text`)."""
    if is_discord_webhook(url):
        return {"content": text}
    return {"text": text}


async def send_ci_notification(
    url: str,
    diff_report: DiffReport,
    impact: ImpactReport | None,
    *,
    report_dir: str,
    client: httpx.AsyncClient | None = None,
) -> bool:
    """POST the summary to the webhook. Returns True on 2xx, False on any failure."""
    payload = build_notification_payload(
        url, build_notification_text(diff_report, impact, report_dir=report_dir)
    )
    try:
        if client is not None:
            response = await client.post(url, json=payload)
        else:
            async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as own_client:
                response = await own_client.post(url, json=payload)
    except Exception:
        # Fail-open: a broken webhook must never change the CI gate outcome.
        return False
    return response.is_success

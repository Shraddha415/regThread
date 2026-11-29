"""Alert delivery (§8.2): stored alerts that have not been sent go out through the digest's senders.

Both senders are injectable, a channel that is switched off or not configured is a state and not a failure, and an
alert is marked sent only once some channel delivered it, so a mail server that is down is retried next hour.
Nothing here raises an alert about a failed alert: that would loop.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.db.models import Alert
from regthreads.db.repo import alerts as alerts_repo
from regthreads.digest import send
from regthreads.digest.render import body_html, md_escape, plain_text
from regthreads.logging import get_logger
from regthreads.settings import Settings

log = get_logger(__name__)


def render(alerts: list[Alert]) -> tuple[str, str]:
    lines = [f"- **{a.kind.value}** · {md_escape(a.message)}" for a in alerts]
    md_text = "RegThreads alerts\n\n" + "\n".join(lines) + "\n"
    return md_text, body_html(md_text)


def telegram_text(md_text: str) -> str:
    """Plain text, cut to one Telegram message (alerts are short; a flood is summarised, not split)."""
    text = plain_text(md_text)
    if len(text) <= send.TELEGRAM_LIMIT:
        return text
    return text[: send.TELEGRAM_LIMIT - 40].rsplit("\n", 1)[0] + "\n... and more: see the Alerts list."


def deliver(
    session: Session,
    settings: Settings,
    *,
    email_sender: send.Sender | None = None,
    telegram_sender: send.Sender | None = None,
    now: dt.datetime | None = None,
) -> send.SendReport:
    now = now or dt.datetime.now(dt.UTC)
    report = send.SendReport()
    pending = alerts_repo.unsent(session)
    if not pending:
        return report
    md_text, html = render(pending)
    subject = f"RegThreads: {len(pending)} alert{'s' if len(pending) != 1 else ''}"
    channels = (
        (
            "email",
            "alerts_email",
            email_sender or (send.SmtpSender(settings) if send.email_configured(settings) else None),
        ),
        (
            "telegram",
            "alerts_telegram",
            telegram_sender or (send.TelegramSender(settings) if send.telegram_configured(settings) else None),
        ),
    )
    delivered = False
    for name, switch, sender in channels:
        if not features.is_enabled(session, switch):
            report.channels[name] = "switched off"
        elif sender is None:
            report.channels[name] = "not configured"
        else:
            try:
                sender.send(subject, telegram_text(md_text) if name == "telegram" else md_text, html)
            except Exception as exc:
                log.error("alerts.send_failed", channel=name, error=send.describe(exc))
                report.channels[name] = f"failed: {type(exc).__name__}"
            else:
                report.channels[name] = "sent"
                delivered = True
    if delivered:
        alerts_repo.mark_sent(session, pending, now)
    return report

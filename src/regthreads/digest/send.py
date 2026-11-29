"""Digest delivery (§8.1): SMTP and Telegram senders, both injectable.

No credentials exist in this repository and nothing is sent unless they are configured **and** the channel's
feature switch is on. A channel that is not configured reports ``not configured`` - it is not a failure. A real
failure raises a ``digest_failure`` alert but never prevents the digest row from being stored. A channel that has
already delivered (``sent_email_at`` / ``sent_telegram_at``) is never sent again, which is what makes a second run
on the same day harmless.
"""

from __future__ import annotations

import datetime as dt
import smtplib
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Any, Protocol

import httpx
from sqlalchemy.orm import Session

from regthreads import features
from regthreads.db.models import AlertKind, Digest
from regthreads.db.repo import alerts as alerts_repo
from regthreads.db.repo import digests as repo
from regthreads.db.repo import pipeline_state
from regthreads.digest.render import plain_text, split_for_telegram
from regthreads.logging import get_logger
from regthreads.settings import Settings

log = get_logger(__name__)


class Sender(Protocol):
    def send(self, subject: str, markdown_text: str, html: str) -> None: ...


def email_configured(settings: Settings) -> bool:
    return bool(settings.smtp_host and settings.digest_email_to)


def telegram_configured(settings: Settings) -> bool:
    return bool(settings.telegram_bot_token.get_secret_value() and settings.telegram_chat_id)


class SmtpSender:
    def __init__(self, settings: Settings, smtp_factory: Callable[..., Any] = smtplib.SMTP) -> None:
        self.settings, self.factory = settings, smtp_factory

    def send(self, subject: str, markdown_text: str, html: str) -> None:
        s = self.settings
        msg = EmailMessage()
        msg["Subject"], msg["To"] = subject, s.digest_email_to
        msg["From"] = s.smtp_user or s.digest_email_to
        msg.set_content(markdown_text)
        msg.add_alternative(html, subtype="html")
        with self.factory(s.smtp_host, s.smtp_port, timeout=30) as smtp:
            smtp.starttls()
            if s.smtp_user:
                smtp.login(s.smtp_user, s.smtp_password.get_secret_value())
            smtp.send_message(msg)


TELEGRAM_LIMIT = 4000


def describe(exc: Exception) -> str:
    """What to log about a failed send: the type and an HTTP status, never ``str(exc)`` (an httpx error quotes the
    request URL, and a Telegram URL contains the bot token)."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"{type(exc).__name__} HTTP {exc.response.status_code}"
    return type(exc).__name__


class TelegramSender:
    """One message per call, as plain text: legacy Markdown rejects an unescaped ``_`` (``COMPANY_RESPONSE``), and a
    rejected message would be retried forever. The caller splits long text (:func:`send_in_parts`)."""

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        self.settings, self.transport = settings, transport

    def send(self, subject: str, markdown_text: str, html: str) -> None:
        token = self.settings.telegram_bot_token.get_secret_value()
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        with httpx.Client(transport=self.transport, timeout=30) as client:
            resp = client.post(url, json={"chat_id": self.settings.telegram_chat_id, "text": markdown_text})
            resp.raise_for_status()


def send_in_parts(session: Session, progress_key: str, sender: Sender, subject: str, text: str) -> None:
    """Send ``text`` in Telegram-sized parts, committing after each one so that a failure on part 3 is resumed at
    part 3 on the next run instead of re-sending parts 1 and 2."""
    parts = split_for_telegram(text, TELEGRAM_LIMIT)
    done = int((pipeline_state.get(session, progress_key) or {}).get("parts", 0))
    for index in range(min(done, len(parts)), len(parts)):
        sender.send(subject, parts[index], "")
        pipeline_state.set_(session, progress_key, {"parts": index + 1})
        session.commit()


@dataclass
class SendReport:
    channels: dict[str, str] = field(default_factory=dict)

    def lines(self) -> list[str]:
        return [f"{name}: {state}" for name, state in self.channels.items()]


def deliver(
    session: Session,
    digest: Digest,
    settings: Settings,
    *,
    email_sender: Sender | None = None,
    telegram_sender: Sender | None = None,
    now: dt.datetime | None = None,
) -> SendReport:
    """Send the stored digest on each channel that is switched on and configured and has not sent yet."""
    now = now or dt.datetime.now(dt.UTC)
    report = SendReport()
    subject = f"RegThreads digest {digest.digest_date.isoformat()}"
    mail = email_sender or (SmtpSender(settings) if email_configured(settings) else None)
    chat = telegram_sender or (TelegramSender(settings) if telegram_configured(settings) else None)
    channels: list[tuple[str, str, bool, Sender | None, dt.datetime | None]] = [
        ("email", "digest_email", email_configured(settings), mail, digest.sent_email_at),
        ("telegram", "digest_telegram", telegram_configured(settings), chat, digest.sent_telegram_at),
    ]
    for name, switch, configured, sender, already in channels:
        if not features.is_enabled(session, switch):
            report.channels[name] = "switched off"
        elif already is not None:
            report.channels[name] = "already sent"
        elif (not configured and sender is None) or sender is None:
            report.channels[name] = "not configured"
        else:
            try:
                if name == "telegram":
                    key = f"digest.telegram.{digest.digest_date.isoformat()}"
                    send_in_parts(session, key, sender, subject, plain_text(digest.content_md))
                else:
                    sender.send(subject, digest.content_md, digest.content_html)
            except Exception as exc:  # a failing mail server must not lose the digest
                log.error("digest.send_failed", channel=name, error=describe(exc))
                alerts_repo.raise_once(
                    session,
                    AlertKind.DIGEST_FAILURE,
                    f"{name} delivery failed: {type(exc).__name__}",
                    key=name,
                    now=now,
                )
                report.channels[name] = f"failed: {type(exc).__name__}"
            else:
                repo.mark_sent(session, digest, name, now)
                report.channels[name] = "sent"
    return report

"""Regression tests for the independent review's findings (units, no database)."""

from __future__ import annotations

import datetime as dt
import io
import logging
import re
from contextlib import redirect_stderr

import httpx
import pytest

from regthreads.digest import build, render
from regthreads.digest.render import body_html, md_escape, plain_text
from regthreads.digest.send import TelegramSender
from regthreads.logging import configure_logging, get_logger
from regthreads.settings import Settings

TOKEN = "123456789:AAH-secretTOKENvalue_0123456789abcdefg"
ALLOWED_TAGS = {"p", "h1", "h2", "h3", "ul", "ol", "li", "a", "strong", "em", "hr", "br", "code"}


def tags(html: str) -> list[str]:
    return re.findall(r"<\s*/?\s*([a-zA-Z0-9]+)([^>]*)>", html)


def assert_inert(html: str) -> None:
    for name, rest in tags(html):
        assert name.lower() in ALLOWED_TAGS, f"unexpected tag <{name}>"
        assert not re.search(r"\bon\w+\s*=", rest, re.IGNORECASE), f"event handler on <{name}{rest}>"
        assert not re.search(r"\b(style|id|class)\s*=", rest, re.IGNORECASE), f"attribute injected on <{name}{rest}>"
        assert "javascript:" not in rest.lower()


# --------------------------------------------------------------------------- 1. XSS through attr_list and newlines
@pytest.mark.parametrize(
    "payload",
    [
        'A summary ending {: onclick="alert(1)" }',
        'Ends with {: #x .y onmouseover="z" }\n',
        "first line\n# Injected heading\nthird line",
        "text\n\n- injected\n- list",
        "1. numbered\n2. list",
        "# starts as a heading",
        "- starts as a list",
        "<img src=x onerror=alert(1)>",
        "[a](javascript:alert(1))",
    ],
)
def test_no_summary_can_inject_markup(payload: str) -> None:
    escaped = md_escape(payload)
    assert "\n" not in escaped and "\r" not in escaped
    assert_inert(body_html(f"- X · [{escaped}](https://e.invalid/) — {escaped}"))
    assert_inert(body_html(escaped))  # a summary that sits on a line of its own (a thread's)
    assert "<h1" not in body_html(escaped) and "<li" not in body_html(escaped)


def test_every_external_field_in_the_template_is_neutralised() -> None:
    hostile = 'x {: onclick="a()" }\n# H\n<script>1</script>'
    event = build.Event(  # type: ignore[attr-defined]
        issuer=hostile, title=hostile, url="javascript:alert(1)", summary=hostile,
        published_at=dt.datetime(2026, 9, 1, tzinfo=dt.UTC), applies_to=[hostile],
    )  # fmt: skip
    item = build.ItemView(hostile, hostile, "javascript:alert(1)", hostile, company_name=hostile, subreddit=hostile,
                          sentiment=hostile, is_rumour=True)  # fmt: skip
    view = build.ThreadView(
        id=__import__("uuid").uuid4(), title=hostile, issuers=[hostile], current_effective_date=dt.date(2027, 1, 1),
        summary=hostile, new_members=[build.MemberView(hostile, event)], verticals=["payments"],
    )  # fmt: skip
    data = build.DigestData(
        dt.date(2026, 9, 24), dt.datetime(2026, 9, 23, tzinfo=dt.UTC), dt.datetime(2026, 9, 24, tzinfo=dt.UTC),
        threads_payments=[view], drafts=[item], filings=[item], editorial=[item], community=[item],
        stale_sources=[hostile], labels={hostile: hostile},
    )  # fmt: skip
    md_text, html = render.render(data)
    assert_inert(body_html(md_text))
    assert "<script" not in html
    assert "<script" not in md_text and "\n# H" not in md_text and "{:" not in md_text.replace("\\{:", "")


# --------------------------------------------------------------------------- 2. the Telegram token in logs
def test_the_bot_token_never_reaches_a_log_line_on_success_or_failure() -> None:
    sink = io.StringIO()
    with redirect_stderr(sink):
        configure_logging("INFO")
        try:
            for status in (200, 500):
                sender = TelegramSender(
                    Settings(_env_file=None, telegram_bot_token=TOKEN, telegram_chat_id="1"),  # type: ignore[call-arg]
                    transport=httpx.MockTransport(lambda r, s=status: httpx.Response(s, json={"ok": s == 200})),
                )
                try:
                    sender.send("s", "text", "")
                except httpx.HTTPStatusError as exc:
                    get_logger("t").error("digest.send_failed", error=str(exc), exception_text=repr(exc))
                get_logger("t").info(f"posted to https://api.telegram.org/bot{TOKEN}/sendMessage")
                logging.getLogger("regthreads.x").warning("raw stdlib line bot%s", TOKEN)
                try:
                    raise RuntimeError(f"boom https://api.telegram.org/bot{TOKEN}/sendMessage")
                except RuntimeError:
                    get_logger("t").exception("scheduler.digest_failed")
        finally:
            logging.getLogger().handlers = []
            logging.getLogger("httpx").setLevel(logging.NOTSET)
    out = sink.getvalue()
    assert out and TOKEN not in out and "AAH-secret" not in out
    assert "HTTP Request" not in out  # httpx's own INFO line is silenced, not just scrubbed
    assert "redacted" in out


def test_the_http_client_loggers_are_quiet_by_default() -> None:
    configure_logging("DEBUG")
    try:
        assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
        assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING
    finally:
        logging.getLogger().handlers = []


# --------------------------------------------------------------------------- 6. plain text for Telegram
def test_plain_text_drops_the_markdown_so_telegram_cannot_reject_it() -> None:
    md_text = "# RegThreads — 2026-09-24\n\n- **COMPANY_RESPONSE** · [A \\_title\\_ with \\*stars\\*](https://e.invalid/a) — fetch_error\n"
    text = plain_text(md_text)
    assert "COMPANY_RESPONSE" in text and "A _title_ with *stars* https://e.invalid/a" in text
    assert "**" not in text and "\\" not in text and not text.startswith("#") and "](" not in text


def test_the_telegram_sender_sends_plain_text_without_a_parse_mode() -> None:
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    sender = TelegramSender(
        Settings(_env_file=None, telegram_bot_token=TOKEN, telegram_chat_id="1"),  # type: ignore[call-arg]
        transport=httpx.MockTransport(handler),
    )
    sender.send("s", "fetch_error in COMPANY_RESPONSE", "")
    assert bodies == [{"chat_id": "1", "text": "fetch_error in COMPANY_RESPONSE"}]


# --------------------------------------------------------------------------- 9. Reddit author in the content
def test_the_submitted_by_tail_and_any_handle_are_removed_before_excerpt_and_model() -> None:
    from regthreads.fetch.adapters.feeds import plain_excerpt, strip_author

    real = (
        '<div class="md"><p>Thanks /u/helpful_guy and u/other for the answer.</p></div> &#32; submitted by &#32; '
        '<a href="https://www.reddit.com/user/someone"> /u/someone </a> <br/> <span><a href="x">[link]</a></span>'
        ' &#32; <span><a href="y">[comments]</a></span>'
    )
    cleaned = strip_author(real)
    assert "someone" not in cleaned and "helpful_guy" not in cleaned and "[comments]" not in cleaned
    assert "submitted" not in plain_excerpt(cleaned) and plain_excerpt(cleaned).startswith("Thanks")


# --------------------------------------------------------------------------- 8. re-extraction trusts the rules, not the last model answer
def test_the_merge_keeps_the_rules_vertical_scores() -> None:
    from tests.unit.test_llm_merge import run as merge_run

    scores = {"payments": 0.45, "lending": 0.05}
    merged = merge_run(scores=scores, relevance_score=0.45, verticals=[])
    assert merged.meta["verticals"]["scores"] == scores  # used to be dropped, so a second pass saw no rule scores

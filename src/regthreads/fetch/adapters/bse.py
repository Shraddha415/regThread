"""BSE corporate announcements (§4.3): an **unofficial** JSON endpoint, queried once per watchlist scrip.

`bse_announcements` ships `enabled: false`: BSE's Terms of Use forbid automated collection (V8 = FAIL in
docs/source-notes.md). This adapter exists, behind the interface, so that the day that is resolved nothing else
changes, and it is tested only on a synthetic fixture (`tests/fixtures/bse_announcements/synthetic/`). The field
names in `config.field_map` are VERIFY items; if a response stops having them the adapter raises
:class:`FieldDrift` instead of quietly producing empty events, so a changed endpoint fails loudly (§4.3
"Breakage plan").

The watchlist (scrip codes) reaches the adapter as ``config['scrips']``, filled in by the driver: adapters have
no database access (F063).
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any
from urllib.parse import urlencode

from regthreads.db.models import DocKind
from regthreads.fetch.base import BaseAdapter, EventStub, ListingItem, RawDocRef, RunState, SourceView, register
from regthreads.fetch.http import FetchError, PoliteClient
from regthreads.ist import IST, ist_midnight

ANNOUNCEMENTS_PAGE = "https://www.bseindia.com/corporates/ann.html?scrip={scrip}"
REQUIRED = ("id", "headline", "date")


class FieldDrift(FetchError):
    """The response no longer has the fields `config.field_map` names."""


def _rows(payload: Any) -> list[dict[str, Any]]:
    rows = payload.get("Table") if isinstance(payload, dict) else payload
    return [r for r in (rows or []) if isinstance(r, dict)]


def _date(raw: Any) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(raw)[:19]).replace(tzinfo=IST)
    except ValueError:
        return None


class BseAnnouncementsAdapter(BaseAdapter):
    key = "bse_announcements"
    default_doc_kind = DocKind.EXCHANGE_FILING

    def list_items(self, client: PoliteClient, source: SourceView, run: RunState) -> list[ListingItem]:
        cfg = source.config
        fm: dict[str, str] = cfg["field_map"]
        deny = [str(t).lower() for t in cfg.get("category_denylist", [])]
        today = dt.datetime.now(IST).date()
        start = today - dt.timedelta(days=int(cfg.get("lookback_days", 3)))
        items: list[ListingItem] = []
        seen: set[str] = set()
        for scrip in cfg.get("scrips", []):
            params = {
                **cfg.get("params", {}),
                cfg["scrip_param"]: scrip["code"],
                cfg["date_param_from"]: start.strftime("%Y%m%d"),
                cfg["date_param_to"]: today.strftime("%Y%m%d"),
            }
            resp = client.get(
                f"{source.url}?{urlencode(params)}", headers=cfg.get("headers") or {}, source_key=source.key
            )
            run.http_status = resp.status_code
            try:
                rows = _rows(json.loads(resp.content))
            except ValueError as exc:
                raise FieldDrift(f"{source.key}: the response for scrip {scrip['code']} is not JSON") from exc
            for row in rows:
                missing = [fm[k] for k in REQUIRED if fm.get(k) not in row]
                if missing:
                    raise FieldDrift(
                        f"{source.key}: field(s) {missing} missing from the response; the endpoint changed"
                    )
                category = f"{row.get(fm.get('category', ''), '')} {row.get(fm.get('subcategory', ''), '')}".lower()
                if any(term in category for term in deny):
                    continue
                news_id = str(row[fm["id"]])
                if news_id in seen:
                    continue
                seen.add(news_id)
                attachment = str(row.get(fm.get("attachment", ""), "") or "").strip()
                page = ANNOUNCEMENTS_PAGE.format(scrip=scrip["code"])
                headline = str(row[fm["headline"]]).strip()
                items.append(
                    ListingItem(
                        external_id=news_id,
                        title=headline or str(row.get(fm.get("subject", ""), "")).strip() or news_id,
                        url=page,
                        document_url=f"{cfg['attachment_base']}{attachment}" if attachment else None,
                        published_at=_date(row[fm["date"]]) or ist_midnight(today),
                        extra={
                            "company_key": scrip.get("key"),
                            "scrip": scrip["code"],
                            "category": str(row.get(fm.get("category", ""), "")),
                        },
                    )
                )
        run.hash_listing([i.external_id or i.url for i in items])
        return items

    def to_event_stub(self, item: ListingItem, raw: RawDocRef, source: SourceView) -> EventStub:
        stub = super().to_event_stub(item, raw, source)
        return stub.model_copy(update={"dedup_key": f"BSE:{item.external_id}"})  # §5.0 exchange row


register(BseAnnouncementsAdapter())

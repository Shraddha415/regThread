"""NPCI adapters (§4.3, issuer `NPCI`): one source per product page, an HTML list of circular PDFs.

**Everything here was written from §4.3's description, not from a real page.** NPCI's site answers 403 to a
self-identifying client and the saved `tests/fixtures/npci_*/listing.html` files are an SPA shell with no
circulars in it (docs/source-notes.md, V7 = FAIL). The tests therefore use clearly-marked synthetic
listings (`tests/fixtures/npci_upi/synthetic/`), and every NPCI source ships `enabled: false`. The item
selector and the date markup are VERIFY items.

What it does (§4.3):

* **Listing hash.** A hash over the sorted set of item hrefs; the same set as the last good run means the
  page did not change, and the run is skipped without touching any document.
* **Dates.** A date shown next to the item in the listing; otherwise `None`, which the driver turns into
  the fetch time at confidence 0.3 and the rules stage revises from the PDF's first page (F043).
* **References.** Not parsed here (adapters never read documents): the rules stage reads the header, or
  rebuilds ``NPCI/<PRODUCT>/OC-<n>/<FY>`` from the title and ``config.product`` (`refs.npci_ref_from_title`).
* **Addenda.** A title containing "Addendum" is marked ``extra['addendum']``; the rules stage turns the
  OC number in its title into a citation of the base circular (a `cites` + `amends` edge).
"""

from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from regthreads.db.models import DocKind
from regthreads.extract.rules import dates
from regthreads.fetch.base import BaseAdapter, ListingItem, RunState, SourceView, register
from regthreads.fetch.http import PoliteClient

DEFAULT_ITEM_SELECTOR = "a[href*='/PDF/npci/']"
_YEAR_IN_PATH = re.compile(r"/(20\d{2})(?:-\d{2})?/")


def is_addendum(title: str) -> bool:
    return bool(re.search(r"\baddend(?:um|a)\b", title, re.IGNORECASE))


class NpciListAdapter(BaseAdapter):
    default_doc_kind = DocKind.CIRCULAR

    def __init__(self, key: str) -> None:
        self.key = key

    def list_items(self, client: PoliteClient, source: SourceView, run: RunState) -> list[ListingItem]:
        resp = run.listing_request(client, source)
        if resp.not_modified:
            return []
        soup = BeautifulSoup(resp.content, "lxml")
        selector = str(source.config.get("item_selector") or DEFAULT_ITEM_SELECTOR)
        items: list[ListingItem] = []
        seen: set[str] = set()
        for anchor in soup.select(selector):
            href = anchor.get("href")
            if not isinstance(href, str) or not href.strip():
                continue
            url = urljoin(source.url, href.strip())
            if url in seen:
                continue
            seen.add(url)
            title = re.sub(r"\s+", " ", anchor.get_text(" ")).strip() or url.rsplit("/", 1)[-1]
            items.append(
                ListingItem(
                    title=title,
                    url=url,
                    document_url=url,
                    published_at=self._listed_date(anchor),
                    extra={"addendum": True} if is_addendum(title) else {},
                )
            )
        run.hash_listing([i.doc_url for i in items])
        # Unchanged since the last good run: nothing to download (§4.3). The driver records a skipped run.
        if run.listing_hash is not None and run.listing_hash == run.prev_listing_hash:
            run.not_modified = True
            return []
        return items

    @staticmethod
    def _listed_date(anchor):  # type: ignore[no-untyped-def]
        """A date printed in the same list row as the link, if any (not the link text itself)."""
        from regthreads.ist import ist_midnight

        row = anchor.find_parent(["li", "tr", "div"])
        if row is None:
            return None
        text = row.get_text(" ")
        title = anchor.get_text(" ")
        found = dates.find_dates(text.replace(title, " ", 1))
        return ist_midnight(found[0][0]) if found else None


for _key in ("npci_upi", "npci_rupay", "npci_imps", "npci_nach", "npci_aeps", "npci_bbps", "npci_netc"):
    register(NpciListAdapter(_key))

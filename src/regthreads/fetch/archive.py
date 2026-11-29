"""Archive traversal for the backfill (§12 Phase 5). Tooling only: nothing here runs until the owner enables the
`backfill` switch and runs `regthreads backfill`, and it has never touched the real site.

**RBI circular index.** The archive is an ASP.NET postback, not query-string pagination (source-notes V3): a GET of
`BS_CircularIndexDisplay.aspx` returns hidden `__VIEWSTATE` / `__EVENTVALIDATION` fields plus `hdnYear` / `hdnMonth`,
and the page's own `GetYearMonth(year, month)` script sets the last two and clicks the hidden submit button. So the
traversal is GET, then one POST per year carrying every hidden field back with `hdnYear` = the year and `hdnMonth` =
`0` ("all months"). Each response is the same table the live adapter already parses.

**SEBI and NPCI.** Their archive addresses are not verified (SEBI's `sebirss.xml` holds only recent items; NPCI
answers 403, V7), so no archive URL is guessed. A backfill of those sources is a normal fetch of the listing they do
serve, which `driver.run` already deduplicates.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from bs4 import BeautifulSoup

from regthreads.fetch.adapters.rbi import RbiCircularIndexAdapter
from regthreads.fetch.base import ListingItem, RunState, SourceView
from regthreads.fetch.http import PoliteClient

_PERIOD = re.compile(r"GetYearMonth\(\s*[\"'](\d{4})[\"']\s*,\s*[\"'](\d{1,2})[\"']\s*\)")
#: The hidden submit button's name (`UsrFontCntr$btn`, id `btn`): ASP.NET only fires the handler if it is posted.
SUBMIT_ID = "btn"


def archive_periods(page: bytes) -> list[tuple[int, int]]:
    """Every (year, month) the page's archive tree offers; month 0 is "all months"."""
    seen: dict[tuple[int, int], None] = {}
    for year, month in _PERIOD.findall(page.decode("utf-8", "replace")):
        seen[(int(year), int(month))] = None
    return list(seen)


def postback_form(page: bytes, year: int, month: int = 0) -> dict[str, str]:
    """The POST body that selects ``year``/``month`` on an ASP.NET page: all hidden fields as served, the two
    `hdn*` selectors set, and the submit button. Raises ``ValueError`` if the page is not the expected form."""
    soup = BeautifulSoup(page, "lxml")
    form = soup.find("form")
    if form is None:
        raise ValueError("no <form> on the archive page; the markup changed")
    fields = {
        str(i["name"]): str(i.get("value", "")) for i in form.find_all("input", type="hidden") if i.get("name")
    }
    if "__VIEWSTATE" not in fields:
        raise ValueError("the archive page has no __VIEWSTATE; the markup changed")
    fields["hdnYear"], fields["hdnMonth"] = str(year), str(month)
    button = form.find("input", id=SUBMIT_ID)
    if button is not None and button.get("name"):
        fields[str(button["name"])] = str(button.get("value", ""))
    return fields


class RbiCircularIndexArchiveAdapter(RbiCircularIndexAdapter):
    """The live index adapter, walked back through ``years`` (each as "all months")."""

    def __init__(self, years: Iterable[int]) -> None:
        self.years = list(years)

    def list_items(self, client: PoliteClient, source: SourceView, run: RunState) -> list[ListingItem]:
        first = run.listing_request(client, source)  # the page that carries the viewstate
        items = list(self.parse_rows(first.content, source))
        for year in self.years:
            page = client.post(
                source.url, postback_form(first.content, year), source_key=source.key, headers={"Referer": source.url}
            )
            items += self.parse_rows(page.content, source)
        unique = list({i.doc_url: i for i in items}.values())
        run.hash_listing([i.doc_url for i in unique])
        return unique

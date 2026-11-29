# ruff: noqa: C408, E501 -- the two tables below are data, kept one document per entry
"""Load illustrative documents into a development database so the UI has something to show.

BLUEPRINT §9 / §12: "API/UI work can proceed against dev_seed.py data while adapters are built."

    uv run regthreads db upgrade && uv run regthreads sources sync
    uv run python scripts/dev_seed.py            # load (replaces an earlier sample set)
    uv run python scripts/dev_seed.py --clear    # remove every sample row

Everything written here is **synthetic**. The titles read like regulator circulars so the layout can be
judged with realistic text, but none of it is a real document: reference numbers use the 9xxx range, the
URLs point at `sample.invalid`, and the script sets `pipeline_state['dev.seed']`, which makes every
page say "Sample data". It refuses to run against an archive that already holds real documents.

Dates are relative to today, so the sample always has deadlines ahead of it.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import sys
import uuid
from typing import Any

from sqlalchemy import delete, func, select, update

from regthreads.db.engine import session
from regthreads.db.models import (
    ChangeType,
    DocKind,
    EffectiveDateKind,
    Event,
    EventLink,
    ExtractionStatus,
    FetchRun,
    LinkOrigin,
    LinkType,
    LlmCall,
    MemberRole,
    PipelineState,
    RunStatus,
    Source,
    Thread,
    ThreadMember,
    Vertical,
)
from regthreads.db.repo import pipeline_state

SAMPLE_KEY = "dev.seed"
PREFIX = "sample:"
NOW = dt.datetime.now(dt.UTC)
TODAY = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date()

P, L, OTHER = Vertical.PAYMENTS, Vertical.LENDING, Vertical.OTHER
RULE, MODEL = "rule", "llm"


def _fy(day: dt.date) -> str:
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start}-{str(start + 1)[2:]}"


def _meta(eff: tuple[str, float], applies: tuple[str, float], change: tuple[str, float]) -> dict[str, Any]:
    return {
        "effective_date": {"source": eff[0], "confidence": eff[1]},
        "applies_to": {"source": applies[0], "confidence": applies[1]},
        "change_type": {"source": change[0], "confidence": change[1]},
        "verticals": {"source": RULE, "confidence": 0.9},
    }


# key, source, title, published (days ago), then keyword fields
DOCS: list[dict[str, Any]] = [
    # ---- thread A: an RBI circular, announced, covered, then extended
    dict(key="pa-pr", src="rbi_press_releases", title="Statement on developmental and regulatory policies: escrow reconciliation for payment aggregators",
         ago=63, kind=DocKind.PRESS_RELEASE, eff_kind=EffectiveDateKind.NOT_APPLICABLE, verticals=[P],
         summary="Announces that payment aggregators will be required to reconcile escrow balances daily, with a circular to follow."),
    dict(key="pa-root", src="rbi_notifications", title="Payment aggregators: daily reconciliation of escrow accounts",
         ago=62, kind=DocKind.CIRCULAR, seq=9014, change=ChangeType.NEW, eff=8, eff_kind=EffectiveDateKind.EXPLICIT,
         applies=["PA"], verticals=[P], meta=_meta((RULE, 0.9), (RULE, 0.9), (RULE, 0.6)),
         raw="All Payment Aggregators",
         summary="Payment aggregators must reconcile escrow account balances with merchant settlement records at the end of every day and report unreconciled amounts older than three days to their board.",
         changes=["Daily end-of-day reconciliation of escrow balances", "Unreconciled items older than three days go to the board", "Quarterly certificate from the statutory auditor"]),
    dict(key="pa-news", src="editorial_medianama", title="What daily escrow reconciliation will cost smaller payment aggregators",
         ago=59, kind=DocKind.ARTICLE, eff_kind=EffectiveDateKind.NOT_APPLICABLE, verticals=[P], fact=False,
         summary="Coverage of the reconciliation requirement, with estimates of the engineering effort for aggregators that settle through more than one bank."),
    dict(key="pa-ext", src="rbi_notifications", title="Payment aggregators: extension of timeline for daily escrow reconciliation",
         ago=5, kind=DocKind.CIRCULAR, seq=9031, change=ChangeType.EXTENSION, eff=38, eff_kind=EffectiveDateKind.EXPLICIT,
         applies=["PA"], verticals=[P], meta=_meta((RULE, 0.9), (RULE, 0.9), (RULE, 0.8)), cites=["pa-root"],
         raw="All Payment Aggregators",
         summary="Moves the date for daily escrow reconciliation back by thirty days after representations from aggregators about bank-side reporting formats. All other requirements are unchanged.",
         changes=["Compliance date moved back by thirty days", "No change to the reconciliation or reporting requirements"]),
    # ---- thread B: NPCI operating circular with an addendum
    dict(key="upi-root", src="npci_upi", title="UPI: limits on balance-enquiry and transaction-status API calls",
         ago=40, kind=DocKind.CIRCULAR, oc=9215, change=ChangeType.NEW, eff=12, eff_kind=EffectiveDateKind.EXPLICIT,
         applies=["PSP_BANK", "TPAP"], verticals=[P], meta=_meta((RULE, 0.9), (RULE, 0.9), (MODEL, 0.75)),
         raw="All Members, Unified Payments Interface",
         summary="Caps balance-enquiry requests at 50 per customer per app per day and requires apps to space transaction-status checks at least 90 seconds apart.",
         changes=["50 balance enquiries per customer per app per day", "Status checks at least 90 seconds apart", "Non-compliant apps may be rate-limited at the switch"]),
    dict(key="upi-add", src="npci_upi", title="Addendum: balance-enquiry limits do not apply to merchant-initiated mandates",
         ago=9, kind=DocKind.CIRCULAR, oc=9221, change=ChangeType.CLARIFICATION, eff_kind=EffectiveDateKind.NOT_APPLICABLE,
         applies=["PSP_BANK", "TPAP"], verticals=[P], meta=_meta((RULE, 0.9), (RULE, 0.9), (RULE, 0.8)), cites=["upi-root"],
         raw="All Members, Unified Payments Interface",
         summary="Clarifies that the daily cap counts only customer-initiated balance enquiries. Checks made while executing a recurring mandate are outside it."),
    # ---- thread C: lending, amendment plus FAQ
    dict(key="kfs-root", src="rbi_notifications", title="Digital lending: revised format of the key facts statement",
         ago=20, kind=DocKind.CIRCULAR, seq=9022, change=ChangeType.AMENDMENT, eff=21, eff_kind=EffectiveDateKind.EXPLICIT,
         applies=["SCB", "NBFC", "LSP"], excl=["RRB"], verticals=[L], meta=_meta((RULE, 0.9), (MODEL, 0.8), (RULE, 0.8)),
         raw="All Commercial Banks (excluding Regional Rural Banks), all Non-Banking Financial Companies and Lending Service Providers",
         summary="Replaces the key facts statement template for retail and MSME term loans. The annual percentage rate must now appear on the first page with every fee that feeds into it itemised.",
         changes=["New template applies to all new loans sanctioned from the effective date", "APR and itemised fees on the first page", "Statement must be offered in the borrower's chosen language"]),
    dict(key="kfs-faq", src="rbi_notifications", title="FAQs on the revised key facts statement for digital loans",
         ago=2, kind=DocKind.FAQ, change=ChangeType.CLARIFICATION, eff_kind=EffectiveDateKind.NOT_APPLICABLE,
         applies=["SCB", "NBFC", "LSP"], verticals=[L], meta=_meta((RULE, 0.9), (MODEL, 0.7), (RULE, 0.8)), cites=["kfs-root"],
         summary="Fourteen questions and answers. Confirms that top-up loans need a fresh statement and that insurance premiums collected by the lender count towards the APR."),
    dict(key="kfs-news", src="editorial_entrackr", title="Lenders get three weeks to redo loan disclosure screens",
         ago=1, kind=DocKind.ARTICLE, eff_kind=EffectiveDateKind.NOT_APPLICABLE, verticals=[L], fact=False,
         summary="A short explainer on the revised statement and which loan-app screens it changes."),
    # ---- thread D: cross-regulator, phased dates
    dict(key="tok-root", src="rbi_notifications", title="Card-on-file tokenisation: extension to guest checkout transactions",
         ago=30, kind=DocKind.CIRCULAR, seq=9018, change=ChangeType.AMENDMENT, eff=54, eff_kind=EffectiveDateKind.PHASED,
         applies=["CARD_NETWORK", "CARD_ISSUER", "PA"], verticals=[P], meta=_meta((MODEL, 0.7), (RULE, 0.9), (RULE, 0.8)),
         raw="All Card Networks, Card Issuers and Payment Aggregators",
         phases=[(54, "Card networks and issuers enable tokens for guest checkout"), (115, "Payment aggregators stop storing card numbers for guest checkout")],
         summary="Extends tokenisation to guest checkout in two steps: networks and issuers first, then payment aggregators, who must stop holding card numbers entered at guest checkout.",
         changes=["Phase one for card networks and issuers", "Phase two for payment aggregators about two months later", "Merchants may not store the card number at any point"]),
    dict(key="tok-npci", src="npci_rupay", title="RuPay: token provisioning for guest checkout",
         ago=12, kind=DocKind.CIRCULAR, oc=9107, change=ChangeType.NEW, eff=54, eff_kind=EffectiveDateKind.EXPLICIT,
         applies=["RUPAY_ISSUER", "RUPAY_ACQUIRER"], verticals=[P], meta=_meta((RULE, 0.9), (RULE, 0.9), (MODEL, 0.75)), cites=["tok-root"],
         raw="All Members, RuPay",
         summary="Sets out the message formats and certification steps RuPay issuers and acquirers need to provision tokens for guest checkout."),
    # ---- on their own
    dict(key="dlg", src="rbi_notifications", title="Default loss guarantee arrangements: reporting to credit information companies",
         ago=3, kind=DocKind.CIRCULAR, seq=9033, change=ChangeType.NEW, eff_kind=EffectiveDateKind.IMMEDIATE,
         applies=["NBFC", "SCB", "CIC"], verticals=[L], meta=_meta((RULE, 0.95), (RULE, 0.9), (MODEL, 0.75)),
         raw="All Commercial Banks, all Non-Banking Financial Companies and Credit Information Companies",
         summary="Loans covered by a default loss guarantee must be reported to credit information companies with a flag identifying the guarantee, starting with the next monthly submission.",
         changes=["New flag in the monthly credit-bureau file", "Applies to existing guaranteed portfolios as well as new ones"]),
    dict(key="ppi", src="rbi_notifications", title="Prepaid payment instruments: UPI interoperability for full-KYC wallets",
         ago=0, hours=2, kind=DocKind.CIRCULAR, seq=9036, change=ChangeType.NEW, eff=75, eff_kind=EffectiveDateKind.EXPLICIT,
         applies=["PPI_ISSUER"], verticals=[P], meta=_meta((RULE, 0.9), (RULE, 0.9), (RULE, 0.6)),
         raw="All Authorised Non-bank Prepaid Payment Instrument Issuers", status=ExtractionStatus.RULES_DONE),
    dict(key="colend", src="rbi_drafts", title="Draft directions on co-lending arrangements: comments invited",
         ago=6, kind=DocKind.DRAFT, change=ChangeType.NEW, eff=16, eff_kind=EffectiveDateKind.EXPLICIT,
         applies=["SCB", "NBFC"], verticals=[L], meta=_meta((RULE, 0.75), (MODEL, 0.8), (RULE, 0.6)),
         summary="A consultation draft that would let co-lending cover all loan categories and cap the blended interest rate. The date shown is the deadline for comments, not a compliance date.",
         changes=["Comments accepted until the date shown", "Would replace the priority-sector-only co-lending model"]),
    dict(key="recovery", src="rbi_notifications", title="Review of the fair practices code: conduct of recovery agents",
         ago=8, kind=DocKind.CIRCULAR, seq=9027, change=ChangeType.AMENDMENT, eff_kind=EffectiveDateKind.UNKNOWN,
         applies=["NBFC", "SCB", "HFC"], verticals=[L], meta=_meta((MODEL, 0.3), (RULE, 0.9), (RULE, 0.8)),
         raw="All Commercial Banks, Non-Banking Financial Companies and Housing Finance Companies",
         review="Two dates appear near the commencement clause and neither could be tied to the obligation.",
         summary="Restricts the hours in which recovery agents may contact borrowers and requires lenders to record every call. The commencement date could not be established from the text.",
         changes=["Calls only between 8 am and 7 pm", "Call recordings kept for one year"]),
    dict(key="sebi", src="sebi_rss", title="KYC registration agencies: validation of client records within two working days",
         ago=4, kind=DocKind.CIRCULAR, sebi=9118, change=ChangeType.AMENDMENT, eff=28, eff_kind=EffectiveDateKind.EXPLICIT,
         applies=["KRA", "STOCK_BROKER"], verticals=[OTHER], meta=_meta((RULE, 0.9), (RULE, 0.9), (RULE, 0.8)),
         raw="All KYC Registration Agencies and Stock Brokers",
         summary="Shortens the time KYC registration agencies have to validate a client record from three working days to two."),
]

# thread key -> (title, root, member roles in order, link (src, dst, type, confidence, origin))
THREADS: list[dict[str, Any]] = [
    dict(title="Payment aggregators: daily reconciliation of escrow accounts", root="pa-root", sets="pa-ext",
         summary="RBI announced daily escrow reconciliation for payment aggregators and issued the circular a day later. After aggregators raised problems with bank reporting formats, RBI moved the date back by thirty days. Nothing else in the requirement changed.",
         members=[("pa-pr", MemberRole.ANNOUNCEMENT, LinkType.ANNOUNCES, 0.85, LinkOrigin.RULE), ("pa-root", MemberRole.ROOT, None, 1.0, None),
                  ("pa-news", MemberRole.EDITORIAL, LinkType.REPORTS_ON, 0.65, LinkOrigin.LLM), ("pa-ext", MemberRole.EXTENSION, LinkType.EXTENDS, 0.95, LinkOrigin.RULE)]),
    dict(title="UPI: limits on balance-enquiry and transaction-status API calls", root="upi-root", sets="upi-root",
         summary="NPCI capped balance enquiries and spaced out status checks, then clarified that checks made for recurring mandates do not count towards the cap.",
         members=[("upi-root", MemberRole.ROOT, None, 1.0, None), ("upi-add", MemberRole.CLARIFICATION, LinkType.CLARIFIES, 0.95, LinkOrigin.RULE)]),
    dict(title="Digital lending: revised format of the key facts statement", root="kfs-root", sets="kfs-root",
         summary="RBI replaced the key facts statement template and followed it with FAQs confirming that top-up loans need a fresh statement.",
         members=[("kfs-root", MemberRole.ROOT, None, 1.0, None), ("kfs-faq", MemberRole.CLARIFICATION, LinkType.CLARIFIES, 0.95, LinkOrigin.RULE),
                  ("kfs-news", MemberRole.EDITORIAL, LinkType.REPORTS_ON, 0.65, LinkOrigin.LLM)]),
    dict(title="Card-on-file tokenisation: extension to guest checkout", root="tok-root", sets="tok-root",
         summary="RBI extended tokenisation to guest checkout in two phases. NPCI has published the RuPay message formats for the first phase.",
         members=[("tok-root", MemberRole.ROOT, None, 1.0, None), ("tok-npci", MemberRole.IMPLEMENTATION, LinkType.IMPLEMENTS, 0.8, LinkOrigin.RULE)]),
]


def clear(s: Any) -> int:
    sample_ids = select(Event.id).where(Event.dedup_key.like(f"{PREFIX}%"))
    s.execute(update(Event).where(Event.id.in_(sample_ids)).values(thread_id=None))
    s.execute(delete(Thread).where(Thread.root_event_id.in_(sample_ids)))
    removed = s.execute(delete(Event).where(Event.dedup_key.like(f"{PREFIX}%"))).rowcount
    s.execute(delete(FetchRun).where(FetchRun.listing_hash == "sample"))
    s.execute(delete(LlmCall).where(LlmCall.purpose == "sample"))
    s.execute(delete(PipelineState).where(PipelineState.key.in_([SAMPLE_KEY, pipeline_state.TICK_KEY])))
    return int(removed)


def seed(s: Any) -> int:
    sources = {src.key: src for src in s.execute(select(Source)).scalars()}
    if not sources:
        sys.exit("No sources in the database. Run `uv run regthreads sources sync` first.")
    real = s.execute(select(func.count()).select_from(Event).where(~Event.dedup_key.like(f"{PREFIX}%"))).scalar_one()
    if real:
        sys.exit(f"This archive holds {real} real documents. Sample data is for an empty development database.")
    clear(s)

    ids = {d["key"]: uuid.uuid4() for d in DOCS}
    refs: dict[str, str] = {}
    for d in DOCS:
        src = sources[d["src"]]
        published = NOW - dt.timedelta(days=d["ago"], hours=d.get("hours", 5))
        fy = _fy(published.date())
        ref = None
        if "seq" in d:
            ref = f"RBI/{fy}/{d['seq']}"
        elif "oc" in d:
            ref = f"NPCI/{src.config.get('product', 'UPI')}/OC-{d['oc']}/{fy}"
        elif "sebi" in d:
            ref = f"SEBI/HO/MIRSD/P/CIR/{published.year}/{d['sebi']}"
        if ref:
            refs[d["key"]] = ref
        eff = TODAY + dt.timedelta(days=d["eff"]) if "eff" in d else None
        summary = d.get("summary")
        s.add(
            Event(
                id=ids[d["key"]],
                source_id=src.id,
                source_type=src.source_type,
                issuer=src.issuer,
                title=d["title"],
                url=f"https://sample.invalid/{d['key']}",
                published_at=published,
                doc_kind=d["kind"],
                reference_number=ref,
                reference_aliases=[ref] if ref else [],
                references_out=[refs[c] for c in d.get("cites", []) if c in refs],
                change_type=d.get("change"),
                change_type_confidence=0.8 if d.get("change") else 0,
                effective_date=eff,
                effective_date_kind=d["eff_kind"],
                effective_date_confidence=d.get("meta", {}).get("effective_date", {}).get("confidence", 0),
                effective_dates=[
                    {"date": (TODAY + dt.timedelta(days=n)).isoformat(), "scope": scope, "is_deadline": False}
                    for n, scope in d.get("phases", [])
                ],
                applies_to=d.get("applies", []),
                applies_to_exclusions=d.get("excl", []),
                applies_to_confidence=0.9 if d.get("applies") else 0,
                applies_to_raw=d.get("raw"),
                verticals=d["verticals"],
                relevance_score=0.2 if d["verticals"] == [OTHER] else 0.8,
                summary=summary if d.get("fact", True) else None,
                excerpt=None if d.get("fact", True) else summary,
                key_changes=d.get("changes", []),
                content_hash=hashlib.sha256(d["key"].encode()).hexdigest(),
                dedup_key=f"{PREFIX}{d['key']}",
                is_fact_source=d.get("fact", True),
                extraction_status=d.get("status", ExtractionStatus.LLM_DONE),
                extraction_meta=d.get("meta", {}),
                needs_review="review" in d,
                review_reason=d.get("review"),
            )
        )
    s.flush()

    by_key = {d["key"]: d for d in DOCS}
    for t in THREADS:
        thread_id = uuid.uuid4()
        member_keys = [m[0] for m in t["members"]]
        facts = [by_key[k] for k in member_keys if by_key[k].get("fact", True)]
        setter = by_key[t["sets"]]
        s.add(
            Thread(
                id=thread_id,
                title=t["title"],
                root_event_id=ids[t["root"]],
                current_effective_date=TODAY + dt.timedelta(days=setter["eff"]),
                current_effective_date_source_event_id=ids[t["sets"]],
                summary=t["summary"],
                summary_version=1,
                summary_stale=False,
                member_count=len(member_keys),
                issuers=sorted({sources[d["src"]].issuer for d in facts}),
                verticals=by_key[t["root"]]["verticals"],
                first_event_at=NOW - dt.timedelta(days=max(by_key[k]["ago"] for k in member_keys)),
                last_event_at=NOW - dt.timedelta(days=min(by_key[k]["ago"] for k in member_keys)),
            )
        )
        s.flush()
        for key, role, link_type, confidence, origin in t["members"]:
            link_id = None
            if link_type is not None:
                link = EventLink(src_event_id=ids[key], dst_event_id=ids[t["root"]], link_type=link_type,
                                 confidence=confidence, origin=origin, evidence={"sample": True})
                s.add(link)
                s.flush()
                link_id = link.id
            s.add(ThreadMember(thread_id=thread_id, event_id=ids[key], role=role, attached_via_link_id=link_id, confidence=confidence))
        s.execute(update(Event).where(Event.id.in_([ids[k] for k in member_keys])).values(thread_id=thread_id))

    # A believable monitor: every enabled source checked recently, one of them failing.
    for n, src in enumerate(sorted((x for x in sources.values() if x.enabled), key=lambda x: x.key)):
        failing = src.key == "editorial_finshots"
        s.add(
            FetchRun(
                source_id=src.id,
                started_at=NOW - dt.timedelta(minutes=6 + 3 * n),
                finished_at=NOW - dt.timedelta(minutes=5 + 3 * n),
                status=RunStatus.ERROR if failing else RunStatus.OK,
                http_status=503 if failing else 200,
                items_seen=0 if failing else 10,
                items_new=1 if src.key == "rbi_notifications" else 0,
                error="HTTP 503 after 3 attempts" if failing else None,
                listing_hash="sample",
            )
        )
    for _ in range(6):
        s.add(LlmCall(purpose="sample", model="sample/model", provider="sample", mode="sync", structured_mode="native",
                      input_tokens=5200, output_tokens=410, cost_usd=0.0113, cost_source="none", status="ok",
                      created_at=NOW - dt.timedelta(minutes=30)))
    pipeline_state.set_(s, pipeline_state.TICK_KEY, {"sample": True})
    pipeline_state.set_(s, SAMPLE_KEY, {"loaded_at": NOW.isoformat(), "documents": len(DOCS)})
    return len(DOCS)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--clear", action="store_true", help="remove the sample rows and exit")
    args = parser.parse_args()
    with session() as s:
        if args.clear:
            print(f"removed {clear(s)} sample documents")
        else:
            print(f"loaded {seed(s)} sample documents and {len(THREADS)} threads")


if __name__ == "__main__":
    main()

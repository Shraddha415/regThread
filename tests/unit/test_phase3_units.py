"""Phase 3 pure pieces: thread rules, similarity and pairing maths, linking config, the embedder contract.
No database, no network, no fastembed."""

from __future__ import annotations

import datetime as dt
import subprocess
import sys
import types
import uuid

import pytest
from pydantic import ValidationError

from regthreads.config_loader import ConfigError, LinkingFile, SimilarityThresholds, ThreadThresholds, load_linking
from regthreads.db.models import ChangeType, DocKind, EffectiveDateKind, MemberRole, SourceType
from regthreads.embed import model
from regthreads.link import pairing, similarity
from regthreads.link import threads as th
from tests.embed_helpers import FakeEmbedder, hashed


def ev(
    n: int = 1,
    *,
    when: str = "2026-09-01T10:00:00+00:00",
    kind: DocKind | None = DocKind.CIRCULAR,
    change: ChangeType | None = ChangeType.NEW,
    date: dt.date | None = None,
    date_kind: EffectiveDateKind = EffectiveDateKind.EXPLICIT,
    issuer: str = "RBI",
    source_type: SourceType = SourceType.REGULATOR,
    title: str = "T",
    ident: uuid.UUID | None = None,
    **kw: object,
) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        id=ident or uuid.UUID(int=n), published_at=dt.datetime.fromisoformat(when), doc_kind=kind, change_type=change,
        effective_date=date, effective_date_kind=date_kind, issuer=issuer, source_type=source_type, title=title,
        reference_number=None, reference_aliases=[], references_out=[],
        is_fact_source=source_type in (SourceType.REGULATOR, SourceType.EXCHANGE), **kw,
    )  # type: ignore[arg-type]  # fmt: skip


# --------------------------------------------------------------------------- roots and roles
def test_the_root_is_the_earliest_addressed_fact_member_and_ties_break_on_id() -> None:
    press = ev(1, when="2026-09-01T00:00:00+00:00", kind=DocKind.PRESS_RELEASE)
    late = ev(2, when="2026-09-03T00:00:00+00:00")
    early = ev(3, when="2026-09-02T00:00:00+00:00")
    assert th.pick_root([press, late, early]).id == early.id  # the press release is earlier but not "addressed"
    assert th.pick_root([press]).id == press.id  # fallback: the earliest fact member
    tie_a, tie_b = ev(7, when="2026-09-02T00:00:00+00:00"), ev(5, when="2026-09-02T00:00:00+00:00")
    assert th.pick_root([tie_a, tie_b]).id == tie_b.id == th.pick_root([tie_b, tie_a]).id  # deterministic


def test_roles_follow_the_6_6_table_and_root_always_wins() -> None:
    root = uuid.UUID(int=1)
    assert th.role_for(ev(1, change=ChangeType.EXTENSION), root, set()) == MemberRole.ROOT
    for change, role in ((ChangeType.EXTENSION, MemberRole.EXTENSION), (ChangeType.AMENDMENT, MemberRole.AMENDMENT),
                         (ChangeType.WITHDRAWAL, MemberRole.WITHDRAWAL), (ChangeType.CLARIFICATION, MemberRole.CLARIFICATION)):  # fmt: skip
        assert th.role_for(ev(2, change=change), root, set()) == role
    assert th.role_for(ev(3, kind=DocKind.PRESS_RELEASE), root, set()) == MemberRole.ANNOUNCEMENT
    npci = ev(4, issuer="NPCI")
    assert th.role_for(npci, root, {npci.id}) == MemberRole.IMPLEMENTATION
    assert th.role_for(npci, root, set()) == MemberRole.RELATED
    assert th.role_for(ev(5, source_type=SourceType.EXCHANGE), root, set()) == MemberRole.COMPANY_RESPONSE


# --------------------------------------------------------------------------- the current-date fold (F071)
def fold(*members: tuple[MemberRole, types.SimpleNamespace]) -> th.DateState:
    state, _ = th.effective_fold(members)  # type: ignore[arg-type]
    return state


def test_an_extension_overrides_the_root_and_a_later_amendment_overrides_it() -> None:
    root = ev(1, when="2026-09-01T00:00:00+00:00", date=dt.date(2026, 10, 1))
    ext = ev(2, when="2026-09-10T00:00:00+00:00", date=dt.date(2027, 1, 1))
    amend = ev(3, when="2026-09-20T00:00:00+00:00", date=dt.date(2027, 4, 1))
    assert fold((MemberRole.ROOT, root)).date == dt.date(2026, 10, 1)
    assert fold((MemberRole.ROOT, root), (MemberRole.EXTENSION, ext)).source_event_id == ext.id
    assert fold((MemberRole.ROOT, root), (MemberRole.EXTENSION, ext), (MemberRole.AMENDMENT, amend)).date == dt.date(2027, 4, 1)


def test_a_withdrawal_clears_the_date_and_a_later_extension_can_set_it_again() -> None:
    """The requirement was withdrawn: the thread must not keep advertising a dead deadline."""
    root = ev(1, when="2026-09-01T00:00:00+00:00", date=dt.date(2026, 10, 1))
    withdrawn = ev(2, when="2026-09-10T00:00:00+00:00", change=ChangeType.WITHDRAWAL)
    assert fold((MemberRole.ROOT, root), (MemberRole.WITHDRAWAL, withdrawn)) == th.DateState(None, None)
    revived = ev(3, when="2026-09-12T00:00:00+00:00", date=dt.date(2027, 6, 1))
    assert fold((MemberRole.ROOT, root), (MemberRole.WITHDRAWAL, withdrawn), (MemberRole.EXTENSION, revived)).date == dt.date(2027, 6, 1)


def test_unusable_dates_and_other_roles_are_ignored_and_the_fold_is_order_independent() -> None:
    root = ev(1, date=dt.date(2026, 10, 1))
    unknown = ev(2, when="2026-09-05T00:00:00+00:00", date=None, date_kind=EffectiveDateKind.UNKNOWN)
    related = ev(3, when="2026-09-06T00:00:00+00:00", date=dt.date(2030, 1, 1))
    members = [(MemberRole.ROOT, root), (MemberRole.EXTENSION, unknown), (MemberRole.RELATED, related)]
    assert fold(*members).date == dt.date(2026, 10, 1)
    assert fold(*reversed(members)) == fold(*members)


def test_identical_timestamps_resolve_by_id() -> None:
    a = ev(2, when="2026-09-05T00:00:00+00:00", date=dt.date(2027, 1, 1))
    b = ev(9, when="2026-09-05T00:00:00+00:00", date=dt.date(2027, 2, 1))
    for order in ((a, b), (b, a)):
        assert fold(*[(MemberRole.EXTENSION, e) for e in order]).source_event_id == b.id  # the later (id) wins, always


# --------------------------------------------------------------------------- similarity maths (§6.5)
CFG = SimilarityThresholds()


@pytest.mark.parametrize(
    ("cosine", "expected"),
    [(0.79, None), (0.80, 0.40), (0.875, 0.50), (0.95, 0.60), (0.99, 0.60)],
)
def test_similar_confidence_is_the_linear_map(cosine: float, expected: float | None) -> None:
    got = similarity.similar_confidence(cosine, CFG)
    assert got is None if expected is None else got == pytest.approx(expected)


def test_edge_selection_by_kind() -> None:
    old = ev(1, when="2026-09-01T00:00:00+00:00")
    new = ev(2, when="2026-09-02T00:00:00+00:00")
    src, dst, kind, conf = similarity.edge_for(new, old, 0.9, CFG)  # type: ignore[misc,arg-type]
    assert (src.id, dst.id, kind.value) == (old.id, new.id, "similar") and 0.4 < conf < 0.6  # stored older -> newer
    editorial = ev(3, source_type=SourceType.EDITORIAL, kind=DocKind.ARTICLE)
    community = ev(4, source_type=SourceType.COMMUNITY, kind=DocKind.POST)
    e = similarity.edge_for(old, editorial, 0.78, CFG)  # type: ignore[arg-type]
    assert e is not None and (e[0].id, e[1].id, e[2].value, e[3]) == (editorial.id, old.id, "reports_on", 0.45)
    assert similarity.edge_for(old, editorial, 0.77, CFG) is None  # type: ignore[arg-type]
    c = similarity.edge_for(community, old, 0.80, CFG)  # type: ignore[arg-type]
    assert c is not None and (c[2].value, c[3]) == ("discusses", 0.35)
    assert similarity.edge_for(community, old, 0.79, CFG) is None  # type: ignore[arg-type]
    assert similarity.edge_for(editorial, community, 0.99, CFG) is None  # type: ignore[arg-type]  # two leaves never link


# --------------------------------------------------------------------------- pairing maths (§6.3)
def test_title_tokens_drop_stop_words_and_issuer_names() -> None:
    assert pairing.tokens("RBI releases the Master Direction on Digital Lending") == {"releases", "digital", "lending"}
    assert pairing.jaccard("Digital lending directions", "RBI issues Digital Lending Directions, 2026") == pytest.approx(0.5)
    assert pairing.jaccard("", "anything") == 0.0


def test_a_cited_reference_scores_one_otherwise_title_overlap() -> None:
    circular = ev(1, title="Tokenisation of card transactions")
    circular.reference_number = "RBI/2026-27/9"
    pr = ev(2, kind=DocKind.PRESS_RELEASE, title="Unrelated words here")
    assert pairing.score(pr, circular) < 0.5  # type: ignore[arg-type]
    pr.references_out = ["RBI/2026-27/9"]
    assert pairing.score(pr, circular) == 1.0  # type: ignore[arg-type]
    alias = ev(3)
    alias.reference_aliases = ["DOR.X.1/2026-27"]
    pr.references_out = ["DOR.X.1/2026-27"]
    assert pairing.score(pr, alias) == 1.0  # type: ignore[arg-type]


def test_the_best_candidate_wins_then_the_nearest_in_time_then_the_id() -> None:
    cfg = load_linking().pairing
    pr = ev(1, when="2026-09-10T00:00:00+00:00", kind=DocKind.PRESS_RELEASE, title="Digital lending guidelines")
    near = ev(2, when="2026-09-10T06:00:00+00:00", title="Digital lending guidelines")
    far = ev(3, when="2026-09-12T00:00:00+00:00", title="Digital lending guidelines")
    other = ev(4, when="2026-09-10T01:00:00+00:00", title="Completely different subject")
    best = pairing.best_candidate(pr, [far, other, near], cfg)  # type: ignore[arg-type]
    assert best is not None and best[0].id == near.id and best[1] == 1.0
    assert pairing.best_candidate(pr, [other], cfg) is None  # type: ignore[arg-type]
    twin = ev(0, when="2026-09-10T06:00:00+00:00", title="Digital lending guidelines")
    assert pairing.best_candidate(pr, [near, twin], cfg)[0].id == twin.id  # type: ignore[index,arg-type]  # equal: lowest id


# --------------------------------------------------------------------------- linking.yaml
def test_the_shipped_linking_config_loads_with_the_spec_numbers() -> None:
    cfg = load_linking()
    assert cfg.threads.max_members == 60 and cfg.threads.strong_min_confidence == 0.8
    assert cfg.pairing.window_days == 3 and cfg.pairing.announces_confidence == 0.85
    assert (cfg.similarity.neighbours, cfg.similarity.window_days) == (20, 30)
    assert cfg.edges.supersedes_confidence == 0.90 and cfg.edges.implements_confidence == 0.80


def test_leaf_thresholds_are_per_link_type_and_community_can_attach() -> None:
    """F088: `discusses` is created at 0.35, so a flat 0.45 attach threshold would exclude community posts forever."""
    t = load_linking().threads
    assert t.leaf_threshold("discusses") == 0.35 and t.leaf_threshold("reports_on") == 0.45 and t.leaf_threshold("cites") == 0.45
    assert load_linking().similarity.discusses_confidence >= t.leaf_threshold("discusses")


@pytest.mark.parametrize(
    "bad",
    [
        {"threads": {"strong_min_confidence": 1.5}},
        {"threads": {"max_members": 1}},
        {"threads": {"leaf_attach_min_confidence": {"discusses": 0.3}}},  # no default
        {"threads": {"leaf_attach_min_confidence": {"default": 0.45, "gossip": 0.3}}},  # not a link type
        {"similarity": {"similar_cosine_min": 0.96}},
        {"similarity": {"neighbours": 0}},
        {"pairing": {"min_title_jaccard": -0.1}},
        {"edges": {"supersedes_confidence": 2}},
        {"nonsense": {}},
    ],
)
def test_linking_config_is_validated_at_load(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        LinkingFile(**bad)  # type: ignore[arg-type]


def test_a_malformed_linking_file_is_a_config_error(tmp_path) -> None:  # type: ignore[no-untyped-def]
    (tmp_path / "linking.yaml").write_text("threads: {max_members: 0}\n")
    with pytest.raises(ConfigError):
        load_linking(tmp_path)
    assert ThreadThresholds().max_members == 60


# --------------------------------------------------------------------------- the embedder contract (V13)
def test_importing_the_embed_package_never_imports_fastembed() -> None:
    code = "import sys, regthreads.embed.model, regthreads.embed.runner; assert 'fastembed' not in sys.modules, 'imported'"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).returncode == 0


def test_a_missing_model_means_no_embedder_not_a_crash_or_a_download(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[dict[str, object]] = []

    class Boom:
        def __init__(self, *a: object, **kw: object) -> None:
            created.append(kw)
            raise RuntimeError("model not found in cache")

    fake = types.ModuleType("fastembed")
    fake.TextEmbedding = Boom  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fastembed", fake)
    assert model.load_embedder() is None
    assert created == [{"cache_dir": "/app/data/models", "local_files_only": True}] or created[0]["local_files_only"] is True
    with pytest.raises(model.EmbedderUnavailable, match="model not found"):
        model.FastEmbedder("x/y", "/tmp/none")
    assert model.load_embedder(allow_download=True) is None
    assert "local_files_only" not in created[-1]  # only an explicit --download may reach the network


def test_the_real_embedder_prefixes_queries_but_not_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    class Stub:
        def __init__(self, **kw: object) -> None: ...

        def embed(self, texts: list[str]):  # type: ignore[no-untyped-def]
            seen.append(list(texts))
            return ([0.0] * 384 for _ in texts)

    fake = types.ModuleType("fastembed")
    fake.TextEmbedding = Stub  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fastembed", fake)
    embedder = model.FastEmbedder("BAAI/bge-small-en-v1.5", "/tmp/x", allow_download=True)
    embedder.embed_documents(["a circular"])
    embedder.embed_query("upi limits")
    assert seen[0] == ["a circular"] and seen[1] == [model.QUERY_PREFIX + "upi limits"]
    assert embedder.dim == model.DIMENSION == 384


def test_input_is_capped_for_the_512_token_limit() -> None:
    text = model.embedding_text("Title", None, "x" * 5000)
    assert text == "Title\n" + "x" * model.MAX_CHARS
    assert model.embedding_text("Title", "A summary.", "ignored body") == "Title\nA summary."
    assert model.embedding_text("Title", None, None, "an excerpt") == "Title\nan excerpt"


def test_the_fake_embedder_is_deterministic_and_384_dimensional() -> None:
    fake = FakeEmbedder()
    first, second = fake.embed_documents(["a", "a"])
    assert first == second and len(first) == 384 and first != hashed("b")
    model.set_query_embedder(fake)
    try:
        assert model.query_embedder() is fake
    finally:
        model.set_query_embedder()

"""§4.4-§4.8 registry validation. No network, no database."""

from __future__ import annotations

import textwrap
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from regthreads.config_loader import (
    ConfigBundle,
    ConfigError,
    EntityTypeConfig,
    KeywordsFile,
    SourceConfig,
    load_config,
)

# --------------------------------------------------------------------------- the shipped registries


def test_the_shipped_config_loads_and_cross_validates(repo_root: Path) -> None:
    """The one test that matters most: config/*.yaml as committed must be valid."""
    bundle = load_config(repo_root / "config")
    assert len(bundle.sources) == 21
    assert len(bundle.companies) == 19
    assert len(bundle.entity_types) == 51


def test_sources_needing_verification_ship_disabled(repo_root: Path) -> None:
    """Sources that are blocked, unverified, or forbidden must not ship enabled.

    The reasons differ and are worth keeping distinct: BSE is A-4/V8 (terms plus a 403 on the official
    feed); Moneycontrol still has a placeholder URL because its robots.txt 403s; the three Reddit
    sources are refused by `Disallow: /`; npci_netc and npci_bbps are §4.3's own v1 defaults.
    `editorial_et` is deliberately absent — its feed was verified on 2026-09-24 and it is now enabled.
    """
    by_key = {s.key: s for s in load_config(repo_root / "config").sources}
    must_be_off = (
        "bse_announcements",
        "npci_netc",
        "npci_bbps",
        "editorial_moneycontrol",
        "reddit_indiainvestments",
        "reddit_fintech",
        "reddit_developersindia",
    )
    for key in must_be_off:
        assert by_key[key].enabled is False, f"{key} must ship disabled"
    assert by_key["editorial_et"].enabled is True, "the ET feed was verified; it should be enabled"


def test_no_reddit_source_is_enabled(repo_root: Path) -> None:
    """§13.4: robots.txt is honoured. reddit.com/robots.txt is `User-agent: *` / `Disallow: /`.

    Re-enabling means the OAuth API and accepting Reddit's Developer Terms — a design decision that
    wants an ADR, so a stray `enabled: true` here should fail loudly.
    """
    for source in load_config(repo_root / "config").sources:
        if source.key.startswith("reddit_"):
            assert source.enabled is False, f"{source.key} is enabled but robots.txt forbids it"


def test_no_source_url_is_still_a_placeholder_while_enabled(repo_root: Path) -> None:
    for source in load_config(repo_root / "config").sources:
        if source.enabled:
            assert "REPLACE_WITH" not in source.url, f"{source.key} is enabled with a placeholder URL"


def test_companies_without_a_verified_scrip_code_ship_disabled(repo_root: Path) -> None:
    """Appendix A V9: groww and pinelabs carry `bse_scrip_code: "VERIFY"` in §4.5."""
    by_key = {c.key: c for c in load_config(repo_root / "config").companies}
    for key in ("groww", "pinelabs"):
        assert by_key[key].bse_scrip_code is None
        assert by_key[key].enabled is False


def test_the_defaults_block_is_not_present(repo_root: Path) -> None:
    """Finding F11: §4.4's `defaults:` has no home in the schema and its user_agent is a placeholder."""
    text = (repo_root / "config" / "sources.yaml").read_text()
    raw = yaml.safe_load(text)
    assert "defaults" not in raw
    # The hazard is the un-interpolated placeholder reaching a live regulator in a User-Agent header.
    assert "user_agent:" not in text
    assert "contact: CONTACT_EMAIL" not in text


# --------------------------------------------------------------------------- per-file validation

BASE_SOURCE: dict[str, Any] = {
    "key": "x",
    "name": "X",
    "source_type": "regulator",
    "issuer": "RBI",
    "fetch_kind": "rss",
    "url": "https://example.invalid/f.xml",
    "cadence_minutes": 30,
    "expected_max_gap_hours": 72,
}


def test_an_unknown_key_in_a_source_is_rejected() -> None:
    """extra='forbid': a typo must fail loudly, not configure nothing."""
    with pytest.raises(ValidationError, match="Extra inputs"):
        SourceConfig(**BASE_SOURCE, cadence_minutes_typo=5)  # type: ignore[arg-type]


@pytest.mark.parametrize("field", ["cadence_minutes", "expected_max_gap_hours"])
def test_non_positive_cadences_are_rejected(field: str) -> None:
    with pytest.raises(ValidationError):
        SourceConfig(**{**BASE_SOURCE, field: 0})


@pytest.mark.parametrize("source_type", ["editorial", "community"])
def test_non_fact_sources_must_say_so(source_type: str) -> None:
    """§13.4-5 / A-9: editorial and community items are never fact sources."""
    with pytest.raises(ValidationError, match="is_fact_source"):
        SourceConfig(**{**BASE_SOURCE, "source_type": source_type, "is_fact_source": True})


@pytest.mark.parametrize("source_type", ["editorial", "community"])
def test_non_fact_sources_may_not_retain_full_text(source_type: str) -> None:
    with pytest.raises(ValidationError, match="retention"):
        SourceConfig(
            **{**BASE_SOURCE, "source_type": source_type, "is_fact_source": False, "retention": "full"}
        )


def test_uppercase_entity_aliases_are_rejected() -> None:
    """§4.6 matches lowercased text; an uppercase alias silently never fires."""
    with pytest.raises(ValidationError, match="lowercase"):
        EntityTypeConfig(code="PA", label="Payment Aggregators", regulator="RBI", aliases=["Payment Aggregators"])


# --------------------------------------------------------------------------- cross-file validation

MINIMAL_KEYWORDS = KeywordsFile(
    payments={"high": ["upi"], "medium": ["payment"], "weights": {"high": 0.5, "medium": 0.2}},
    lending={"high": ["nbfc"], "medium": ["loan"], "weights": {"high": 0.5, "medium": 0.2}},
    negative={"terms": ["fema"], "weight": -0.4},
    department_hints={},
    applies_to_hints={"ad_bank_only": {"payments": -0.5}, "any_of": []},
    sebi_gate={"terms": ["upi"]},
    editorial_gate={"terms": ["rbi"]},
)


def bundle(**over: Any) -> ConfigBundle:
    base: dict[str, Any] = {
        "sources": [SourceConfig(**BASE_SOURCE)],
        "companies": [],
        "entity_types": [EntityTypeConfig(code="PA", label="Payment Aggregators", regulator="RBI")],
        "keywords": MINIMAL_KEYWORDS,
    }
    return ConfigBundle(**{**base, **over})


def test_a_valid_bundle_passes() -> None:
    assert bundle().entity_codes == {"PA"}


def test_dangling_parent_code_is_rejected() -> None:
    with pytest.raises(ValidationError, match="does not resolve"):
        bundle(entity_types=[EntityTypeConfig(code="PA", label="l", regulator="RBI", parent_code="NOPE")])


def test_a_parent_code_cycle_is_rejected() -> None:
    """§4.7 walks this graph at query time; a cycle would hang the API, not error."""
    with pytest.raises(ValidationError, match="cycle"):
        bundle(
            entity_types=[
                EntityTypeConfig(code="A", label="a", regulator="RBI", parent_code="B"),
                EntityTypeConfig(code="B", label="b", regulator="RBI", parent_code="A"),
            ]
        )


def test_a_self_referential_parent_code_is_rejected() -> None:
    with pytest.raises(ValidationError, match="cycle"):
        bundle(entity_types=[EntityTypeConfig(code="A", label="a", regulator="RBI", parent_code="A")])


def test_duplicate_source_keys_are_rejected() -> None:
    with pytest.raises(ValidationError, match="duplicate source keys"):
        bundle(sources=[SourceConfig(**BASE_SOURCE), SourceConfig(**BASE_SOURCE)])


def test_unknown_regulated_as_code_is_rejected() -> None:
    from regthreads.config_loader import CompanyConfig

    with pytest.raises(ValidationError, match="unknown entity_type codes"):
        bundle(companies=[CompanyConfig(key="c", name="C", regulated_as=["NOT_A_CODE"])])


def test_unknown_default_applies_to_code_is_rejected() -> None:
    with pytest.raises(ValidationError, match="unknown entity_type codes"):
        bundle(sources=[SourceConfig(**{**BASE_SOURCE, "config": {"default_applies_to": ["NOPE"]}})])


def test_unknown_code_in_keyword_hints_is_rejected() -> None:
    from regthreads.config_loader import AppliesToHintGroup

    keywords = MINIMAL_KEYWORDS.model_copy(deep=True)
    keywords.applies_to_hints.any_of.append(
        AppliesToHintGroup(codes=["NOPE"], scores={"payments": 0.4})
    )
    with pytest.raises(ValidationError, match="unknown entity_type codes"):
        bundle(keywords=keywords)


@pytest.mark.parametrize("bad", ["VERIFY", "54339X", "", " 543396"])
def test_a_non_numeric_scrip_code_is_rejected(bad: str) -> None:
    """Appendix A V9: the §4.5 placeholder would otherwise be sent to api.bseindia.com."""
    from regthreads.config_loader import CompanyConfig

    with pytest.raises(ValidationError, match="bse_scrip_code"):
        CompanyConfig(key="c", name="C", bse_scrip_code=bad)


# --------------------------------------------------------------------------- file handling


def test_a_missing_file_names_itself(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="missing config file"):
        load_config(tmp_path)


def test_malformed_yaml_names_the_file(tmp_path: Path, repo_root: Path) -> None:
    for name in ("watchlist.yaml", "entity_types.yaml", "keywords.yaml"):
        (tmp_path / name).write_text((repo_root / "config" / name).read_text())
    (tmp_path / "sources.yaml").write_text(textwrap.dedent("""
        sources:
          - key: x
           bad_indent: true
    """))
    with pytest.raises(ConfigError, match=r"sources\.yaml is not valid YAML"):
        load_config(tmp_path)

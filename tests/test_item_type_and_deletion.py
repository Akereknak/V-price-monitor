"""Tests for the type-aware LLM matcher path and deal deletion."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from vinted_discount_checker.config import PortfolioItem
from vinted_discount_checker.llm import MatchDecision
from vinted_discount_checker.matcher import PortfolioMatcher
from vinted_discount_checker.storage import Storage
from vinted_discount_checker.vinted import VintedListing


@dataclass
class _StubLLM:
    """Records confirm_match calls and returns pre-programmed decisions."""

    decisions: list[MatchDecision]
    calls: list[dict] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.calls = []

    def confirm_match(self, title: str, name: str, brand_terms: list[str], item_type: str | None = None) -> MatchDecision:
        self.calls.append({"title": title, "name": name, "brand_terms": brand_terms, "item_type": item_type})
        return self.decisions.pop(0)


def _listing(id_: int, title: str, brand: str = "Arc'teryx", price: float = 100.0) -> VintedListing:
    return VintedListing(
        id=id_, title=title, brand=brand, price=price, currency="EUR",
        size=None, url=f"https://x/{id_}", photo_url=None, raw={},
    )


# --------------------------------------------------------- item_type + LLM path

def test_high_fuzzy_score_sticker_rejected_when_item_type_set() -> None:
    """The core bug: 'Arc'teryx Beta AR sticker' scores ~97 but shouldn't match a jacket entry."""
    item = PortfolioItem(
        name="Arc'teryx Beta AR",
        brand="Arc'teryx",
        keywords=["Beta AR"],
        item_type="jacket",
    )
    # LLM says: brand yes, but wrong type -> reject.
    llm = _StubLLM(decisions=[MatchDecision(is_match=False, confidence=95)])
    matcher = PortfolioMatcher([item], llm=llm)  # type: ignore[arg-type]

    listing = _listing(1, "Arc'teryx Beta AR sticker set of 3")
    assert matcher.best_match(listing) is None
    # And crucially: we DID ask the LLM even though fuzzy score was high.
    assert len(llm.calls) == 1
    assert llm.calls[0]["item_type"] == "jacket"


def test_high_fuzzy_jacket_accepted_when_llm_confirms_type() -> None:
    item = PortfolioItem(
        name="Arc'teryx Beta AR",
        brand="Arc'teryx",
        keywords=["Beta AR"],
        item_type="jacket",
    )
    llm = _StubLLM(decisions=[MatchDecision(is_match=True, confidence=95)])
    matcher = PortfolioMatcher([item], llm=llm)  # type: ignore[arg-type]

    listing = _listing(1, "Arc'teryx Beta AR mens shell jacket size M")
    result = matcher.best_match(listing)
    assert result is not None
    assert "llm type-confirmed" in result.reason


def test_item_type_without_llm_falls_back_to_fuzzy() -> None:
    """No LLM means item_type is informational only; fuzzy still decides."""
    item = PortfolioItem(
        name="Arc'teryx Beta AR",
        brand="Arc'teryx",
        keywords=["Beta AR"],
        item_type="jacket",
    )
    matcher = PortfolioMatcher([item], llm=None)
    # High fuzzy score -> accepted despite being a sticker.
    result = matcher.best_match(_listing(1, "Arc'teryx Beta AR sticker"))
    assert result is not None  # documents the fallback: without LLM, users need exclude_keywords


def test_no_item_type_skips_llm_when_fuzzy_score_high() -> None:
    """Legacy behaviour: high fuzzy match short-circuits the LLM to keep it fast."""
    item = PortfolioItem(name="Beta AR", brand="Arc'teryx", keywords=["Beta AR"])
    llm = _StubLLM(decisions=[])  # would blow up if called
    matcher = PortfolioMatcher([item], llm=llm)  # type: ignore[arg-type]
    assert matcher.best_match(_listing(1, "Arc'teryx Beta AR jacket")) is not None
    assert llm.calls == []


# ---------------------------------------------------------------- catalog_ids

def test_portfolio_item_accepts_catalog_ids() -> None:
    item = PortfolioItem(name="X", brand="Y", catalog_ids=[1904, 2050])
    assert item.catalog_ids == [1904, 2050]


# ------------------------------------------------------------------- storage

def test_delete_deal_removes_row(tmp_path: Path) -> None:
    store = Storage(tmp_path / "db.sqlite3")
    store.record(1, "P", 10.0, "EUR", "https://x/1")
    store.record(2, "P", 20.0, "EUR", "https://x/2")
    assert store.count_deals() == 2
    assert store.delete_deal(1) is True
    assert store.count_deals() == 1
    assert store.delete_deal(999) is False  # nonexistent


def test_delete_all_deals_wipes_table(tmp_path: Path) -> None:
    store = Storage(tmp_path / "db.sqlite3")
    for i in range(5):
        store.record(i, "P", 10.0, "EUR", f"https://x/{i}")
    assert store.count_deals() == 5
    removed = store.delete_all_deals()
    assert removed == 5
    assert store.count_deals() == 0


# --------------------------------------------------------- preferred_sizes boost

def test_preferred_size_boosts_score() -> None:
    item = PortfolioItem(
        name="Beta AR",
        brand="Arc'teryx",
        keywords=["Beta AR"],
        preferred_sizes=["L"],
    )
    matcher = PortfolioMatcher([item])
    without_pref = matcher.best_match(
        VintedListing(1, "Arc'teryx Beta AR jacket", "Arc'teryx", 300, "EUR", "M", "https://x/1", None, {})
    )
    with_pref = matcher.best_match(
        VintedListing(2, "Arc'teryx Beta AR jacket", "Arc'teryx", 300, "EUR", "L", "https://x/2", None, {})
    )
    assert without_pref and with_pref
    assert with_pref.score > without_pref.score
    assert "size_bonus" in with_pref.reason


def test_preferred_size_does_not_reject_other_sizes() -> None:
    """Soft preference != hard filter: non-matching sizes must still match."""
    item = PortfolioItem(name="Beta AR", brand="Arc'teryx", keywords=["Beta AR"], preferred_sizes=["L"])
    matcher = PortfolioMatcher([item])
    result = matcher.best_match(
        VintedListing(1, "Arc'teryx Beta AR jacket", "Arc'teryx", 300, "EUR", "XS", "https://x/1", None, {})
    )
    assert result is not None


# --------------------------------------------------- storage sort + portfolio filter

def test_storage_sort_price_asc(tmp_path: Path) -> None:
    store = Storage(tmp_path / "db.sqlite3")
    store.record(1, "A", 50.0, "EUR", "https://x/1")
    store.record(2, "A", 10.0, "EUR", "https://x/2")
    store.record(3, "A", 30.0, "EUR", "https://x/3")
    prices = [d["last_price"] for d in store.recent_deals(sort="price_asc")]
    assert prices == [10.0, 30.0, 50.0]


def test_storage_portfolio_filter(tmp_path: Path) -> None:
    store = Storage(tmp_path / "db.sqlite3")
    store.record(1, "Alpha", 10.0, "EUR", "https://x/1")
    store.record(2, "Beta", 20.0, "EUR", "https://x/2")
    store.record(3, "Alpha", 30.0, "EUR", "https://x/3")
    only_alpha = store.recent_deals(portfolio="Alpha")
    assert {d["portfolio"] for d in only_alpha} == {"Alpha"}
    assert len(only_alpha) == 2


def test_storage_unknown_sort_falls_back_to_newest(tmp_path: Path) -> None:
    store = Storage(tmp_path / "db.sqlite3")
    store.record(1, "A", 10.0, "EUR", "https://x/1")
    store.record(2, "A", 20.0, "EUR", "https://x/2")
    deals = store.recent_deals(sort="does-not-exist")
    assert len(deals) == 2  # doesn't crash


def test_storage_distinct_portfolios(tmp_path: Path) -> None:
    store = Storage(tmp_path / "db.sqlite3")
    store.record(1, "Alpha", 1.0, "EUR", "https://x/1")
    store.record(2, "Beta", 2.0, "EUR", "https://x/2")
    store.record(3, "Alpha", 3.0, "EUR", "https://x/3")
    assert store.distinct_portfolios() == ["Alpha", "Beta"]

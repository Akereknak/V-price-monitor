"""End-to-end tests over matcher + analyzer with synthetic listings.

These cover the guarantees users rely on: exclusions kill matches, size
filters gate matches, discount thresholds are enforced, and the max_price
cap short-circuits a would-be deal.
"""

from __future__ import annotations

from vinted_discount_checker.analyzer import DealAnalyzer
from vinted_discount_checker.config import AppConfig, PortfolioItem, RunConfig
from vinted_discount_checker.matcher import PortfolioMatcher
from vinted_discount_checker.pricing import PriceBook
from vinted_discount_checker.vinted import VintedListing


def _listing(id_: int, title: str, brand: str | None, price: float, size: str | None = None) -> VintedListing:
    return VintedListing(
        id=id_,
        title=title,
        brand=brand,
        price=price,
        currency="EUR",
        size=size,
        url=f"https://x/{id_}",
        photo_url=None,
        raw={},
    )


def _cfg(items: list[PortfolioItem], default_pct: float = 30.0) -> AppConfig:
    return AppConfig(
        portfolio=items,
        run=RunConfig(default_min_discount_pct=default_pct),
    )


def test_brand_and_keyword_match_scores_high() -> None:
    item = PortfolioItem(
        name="Arc'teryx Beta AR",
        brand="Arc'teryx",
        keywords=["Beta AR"],
        reference_price=650,
        min_discount_pct=40,
    )
    matcher = PortfolioMatcher([item])
    listing = _listing(1, "Arc'teryx Beta AR jacket mens", "Arc'teryx", 300.0)
    result = matcher.best_match(listing)
    assert result is not None
    assert result.item.name == "Arc'teryx Beta AR"
    assert result.score >= 85


def test_exclude_keyword_kills_match() -> None:
    item = PortfolioItem(
        name="Arc'teryx Beta AR",
        brand="Arc'teryx",
        keywords=["Beta AR"],
        exclude_keywords=["kids"],
        reference_price=650,
    )
    matcher = PortfolioMatcher([item])
    listing = _listing(1, "Arc'teryx Beta AR kids jacket", "Arc'teryx", 100.0)
    assert matcher.best_match(listing) is None


def test_size_filter_excludes_wrong_size() -> None:
    item = PortfolioItem(
        name="Beta AR",
        brand="Arc'teryx",
        keywords=["Beta AR"],
        sizes=["M", "L"],
    )
    matcher = PortfolioMatcher([item])
    assert matcher.best_match(_listing(1, "Arc'teryx Beta AR jacket", "Arc'teryx", 300, size="XS")) is None
    assert matcher.best_match(_listing(2, "Arc'teryx Beta AR jacket", "Arc'teryx", 300, size="M")) is not None


def test_discount_below_threshold_does_not_pass() -> None:
    item = PortfolioItem(
        name="Nike Air Max 1",
        brand="Nike",
        keywords=["Air Max 1"],
        reference_price=150,
        min_discount_pct=50,
    )
    cfg = _cfg([item])
    analyzer = DealAnalyzer(cfg, PriceBook())
    matcher = PortfolioMatcher([item])
    listing = _listing(1, "Nike Air Max 1 sneakers", "Nike", 100.0)  # 33% off, below 50%
    match = matcher.best_match(listing)
    assert match is not None
    deal = analyzer.analyze(match, listing)
    assert deal.discount_pct is not None
    assert deal.discount_pct < 50
    assert not deal.passes_threshold


def test_max_price_cap_blocks_deal() -> None:
    item = PortfolioItem(
        name="Beta AR",
        brand="Arc'teryx",
        keywords=["Beta AR"],
        reference_price=650,
        min_discount_pct=10,  # trivially met
        max_price=400,
    )
    cfg = _cfg([item])
    analyzer = DealAnalyzer(cfg, PriceBook())
    matcher = PortfolioMatcher([item])
    listing = _listing(1, "Arc'teryx Beta AR", "Arc'teryx", 500.0)
    match = matcher.best_match(listing)
    assert match is not None
    deal = analyzer.analyze(match, listing)
    assert not deal.passes_threshold


def test_no_reference_price_means_no_deal() -> None:
    item = PortfolioItem(name="Random", brand="Foo", keywords=["bar"])
    cfg = _cfg([item])
    analyzer = DealAnalyzer(cfg, PriceBook())
    matcher = PortfolioMatcher([item])
    listing = _listing(1, "Foo bar item", "Foo", 5.0)
    match = matcher.best_match(listing)
    assert match is not None
    deal = analyzer.analyze(match, listing)
    assert deal.discount_pct is None
    assert not deal.passes_threshold


def test_unrelated_listing_does_not_match() -> None:
    item = PortfolioItem(name="Arc'teryx", brand="Arc'teryx", keywords=["Beta AR"])
    matcher = PortfolioMatcher([item])
    assert matcher.best_match(_listing(1, "Generic H&M hoodie", "H&M", 10)) is None


def test_max_price_only_item_passes_without_reference_price() -> None:
    item = PortfolioItem(
        name="Nike Air Max 1",
        brand="Nike",
        keywords=["Air Max 1"],
        max_price=80,
    )
    cfg = _cfg([item])
    analyzer = DealAnalyzer(cfg, PriceBook())
    matcher = PortfolioMatcher([item])
    listing = _listing(1, "Nike Air Max 1 sneakers", "Nike", 60.0)
    match = matcher.best_match(listing)
    assert match is not None
    deal = analyzer.analyze(match, listing)
    assert deal.reference_price is None
    assert deal.discount_pct is None
    assert deal.passes_threshold

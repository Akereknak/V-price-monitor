"""Turn (listing, matched portfolio entry) pairs into deal decisions."""

from __future__ import annotations

from dataclasses import dataclass

from .config import AppConfig, PortfolioItem
from .matcher import MatchResult
from .pricing import PriceBook
from .vinted import VintedListing


@dataclass(slots=True)
class Deal:
    listing: VintedListing
    item: PortfolioItem
    match_score: float
    match_reason: str
    reference_price: float | None
    discount_pct: float | None  # None if reference unknown
    threshold_pct: float
    passes_threshold: bool


class DealAnalyzer:
    def __init__(self, config: AppConfig, price_book: PriceBook) -> None:
        self.config = config
        self.price_book = price_book

    def analyze(self, match: MatchResult, listing: VintedListing) -> Deal:
        item = match.item
        threshold = (
            item.min_discount_pct
            if item.min_discount_pct is not None
            else self.config.run.default_min_discount_pct
        )
        reference = self.price_book.reference_price(item)

        # A max-price-only entry is a valid deal rule for new portfolio items.
        # Existing entries with a reference price keep their discount threshold.
        within_price_limit = (
            item.max_price is None or listing.price <= item.max_price
        )
        discount = _pct(reference, listing.price)
        if reference is None:
            passes = item.max_price is not None and within_price_limit
        else:
            passes = (
                within_price_limit
                and discount is not None
                and discount >= threshold
            )
        return Deal(
            listing=listing,
            item=item,
            match_score=match.score,
            match_reason=match.reason,
            reference_price=reference,
            discount_pct=discount,
            threshold_pct=threshold,
            passes_threshold=passes,
        )


def _pct(reference: float | None, price: float) -> float | None:
    if reference is None or reference <= 0:
        return None
    return max(0.0, (1 - price / reference) * 100.0)

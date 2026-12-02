"""Match a Vinted listing against a portfolio entry.

Two-stage design:
1. Cheap fuzzy scoring with rapidfuzz (WRatio) over brand terms + keywords.
2. If score falls in an ambiguous band and the LLM is enabled, ask the
   model to confirm. This keeps LLM calls rare and off the hot path.

A listing may match multiple portfolio entries; the caller chooses whether
to fan out or pick the best. See :func:`best_match`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from rapidfuzz import fuzz

from .config import PortfolioItem
from .llm import LLMUnavailable, OllamaAssistant
from .vinted import VintedListing

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class MatchResult:
    item: PortfolioItem
    score: float  # 0..100
    reason: str


def _title_and_brand(listing: VintedListing) -> str:
    parts = [listing.title]
    if listing.brand:
        parts.append(listing.brand)
    return " ".join(parts).lower()


def _fuzzy_score(haystack: str, needle: str) -> float:
    return float(fuzz.WRatio(needle.lower(), haystack))


def score_item(item: PortfolioItem, listing: VintedListing) -> tuple[float, str]:
    """Return a 0..100 score for how well ``listing`` matches ``item``.

    Score combines the best brand-term and best keyword hit. A listing is
    only considered a "brand match" if a brand term matches strongly; keywords
    then act as required disambiguators (any-of).
    """
    haystack = _title_and_brand(listing)

    # Exclusion first: any bad keyword kills the match.
    for bad in item.exclude_keywords:
        if bad.lower() in haystack:
            return 0.0, f"excluded by keyword '{bad}'"

    # Brand: best score across brand + aliases. If no brand terms configured,
    # treat brand as "always satisfied" so pure keyword-driven entries work.
    brand_terms = item.all_brand_terms
    if brand_terms:
        brand_score = max(_fuzzy_score(haystack, t) for t in brand_terms)
        # Exact brand field match is a strong signal.
        if listing.brand and any(t.lower() == listing.brand.lower() for t in brand_terms):
            brand_score = max(brand_score, 100.0)
    else:
        brand_score = 100.0

    # Keyword: any-of. If no keywords, this is also "satisfied".
    if item.keywords:
        keyword_score = max(_fuzzy_score(haystack, k) for k in item.keywords)
    else:
        keyword_score = 100.0

    # Size filter is a hard gate when configured.
    if item.sizes and listing.size:
        if not any(s.lower() == listing.size.lower() for s in item.sizes):
            return 0.0, f"size {listing.size!r} not in {item.sizes}"

    # Weighted blend: brand is the dominant signal.
    combined = 0.7 * brand_score + 0.3 * keyword_score

    # Soft size preference: nudge the score when the listing matches a
    # preferred size. Bounded to avoid a bad brand match squeezing through
    # just because the size is right.
    size_bonus = 0.0
    if item.preferred_sizes and listing.size:
        if any(s.lower() == listing.size.lower() for s in item.preferred_sizes):
            size_bonus = 8.0
            combined = min(100.0, combined + size_bonus)

    reason = f"brand={brand_score:.0f} keyword={keyword_score:.0f}"
    if size_bonus:
        reason += f" +size_bonus"
    return combined, reason


class PortfolioMatcher:
    """Applies scoring + optional LLM confirmation."""

    # Fuzzy scores below the LLM threshold but above this floor are ambiguous
    # and worth asking the model about. Below the floor we skip the LLM call
    # entirely -- the listing is almost certainly unrelated.
    LLM_FLOOR = 55.0

    def __init__(
        self,
        portfolio: list[PortfolioItem],
        llm: OllamaAssistant | None = None,
        llm_threshold: float = 75.0,
        hard_accept: float = 85.0,
    ) -> None:
        self.portfolio = portfolio
        self.llm = llm
        self.llm_threshold = llm_threshold
        self.hard_accept = hard_accept

    def match(self, listing: VintedListing) -> list[MatchResult]:
        """Return all portfolio entries that plausibly match ``listing``.

        Decision tree per portfolio entry:
        - Fuzzy score below ``LLM_FLOOR`` -> reject.
        - ``item_type`` set AND LLM available -> ALWAYS ask the LLM, even
          when the fuzzy score is high. This is the type-filter path that
          rejects "Arc'teryx Beta AR sticker" style false positives.
        - Otherwise: high fuzzy score -> accept; mid score + LLM -> confirm.
        """
        hits: list[MatchResult] = []
        for item in self.portfolio:
            score, reason = score_item(item, listing)
            if score < self.LLM_FLOOR:
                continue

            # Type-aware path: LLM is the only signal that reliably rejects
            # wrong-category items sharing the brand name.
            if item.item_type and self.llm is not None:
                try:
                    decision = self.llm.confirm_match(
                        listing.title, item.name, item.all_brand_terms, item.item_type
                    )
                except LLMUnavailable as exc:
                    logger.warning("LLM assist failed for %r: %s", item.name, exc)
                    continue
                if decision.is_match and decision.confidence >= self.llm_threshold:
                    hits.append(
                        MatchResult(
                            item,
                            max(score, decision.confidence),
                            f"llm type-confirmed (conf={decision.confidence:.0f}); {reason}",
                        )
                    )
                continue

            # Fuzzy-only path.
            if score >= self.llm_threshold:
                hits.append(MatchResult(item, score, f"fuzzy: {reason}"))
                continue
            if self.llm is not None:
                try:
                    decision = self.llm.confirm_match(
                        listing.title, item.name, item.all_brand_terms
                    )
                except LLMUnavailable as exc:
                    logger.warning("LLM assist failed for %r: %s", item.name, exc)
                    continue
                if decision.is_match and decision.confidence >= self.llm_threshold:
                    hits.append(
                        MatchResult(
                            item,
                            max(score, decision.confidence),
                            f"llm confirmed (conf={decision.confidence:.0f}); {reason}",
                        )
                    )
        return hits

    def best_match(self, listing: VintedListing) -> MatchResult | None:
        results = self.match(listing)
        if not results:
            return None
        return max(results, key=lambda r: r.score)

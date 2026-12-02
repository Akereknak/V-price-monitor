"""Reference (retail) price resolution.

Prefers, in order:
1. The `reference_price` the user set on the portfolio entry.
2. An LLM-estimated retail price, if `llm.estimate_missing_prices` is on.
   Estimates are memoised so we ask the model at most once per portfolio
   entry per process.

Returning ``None`` means "no reference available" -- the analyzer will skip
discount calculation for that listing rather than guess.
"""

from __future__ import annotations

import logging

from .config import PortfolioItem
from .llm import OllamaAssistant

logger = logging.getLogger(__name__)


class PriceBook:
    def __init__(
        self,
        llm: OllamaAssistant | None = None,
        estimate_missing: bool = False,
        currency: str = "EUR",
    ) -> None:
        self.llm = llm
        self.estimate_missing = estimate_missing
        self.currency = currency
        self._estimate_cache: dict[str, float | None] = {}

    def reference_price(self, item: PortfolioItem) -> float | None:
        if item.reference_price is not None:
            return item.reference_price
        if not (self.estimate_missing and self.llm is not None):
            return None
        if item.name in self._estimate_cache:
            return self._estimate_cache[item.name]
        estimate = self.llm.estimate_retail_price(item.name, self.currency)
        if estimate is not None:
            logger.info("LLM-estimated retail for %r: %.2f %s", item.name, estimate, self.currency)
        self._estimate_cache[item.name] = estimate
        return estimate

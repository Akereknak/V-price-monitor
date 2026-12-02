"""Orchestrates one full scraping pass and the periodic scheduler loop."""

from __future__ import annotations

import logging
import random
import threading
import time

from rich.console import Console

from .analyzer import Deal, DealAnalyzer
from .config import AppConfig
from .llm import LLMUnavailable, OllamaAssistant
from .matcher import PortfolioMatcher
from .notifier import Notifier
from .pricing import PriceBook
from .storage import Storage
from .vinted import VintedClient

logger = logging.getLogger(__name__)


class Runner:
    def __init__(self, config: AppConfig, console: Console | None = None) -> None:
        self.config = config
        self.console = console or Console()
        self.storage = Storage(config.run.db_path)
        self.llm = self._init_llm()
        self.price_book = PriceBook(
            llm=self.llm,
            estimate_missing=config.llm.enabled and config.llm.estimate_missing_prices,
            currency=config.search.currency,
        )
        self.matcher = PortfolioMatcher(
            portfolio=config.portfolio,
            llm=self.llm,
            llm_threshold=config.llm.match_confidence_threshold,
        )
        self.analyzer = DealAnalyzer(config, self.price_book)
        self.notifier = Notifier(config.notifier, console=self.console)

    def _init_llm(self) -> OllamaAssistant | None:
        if not self.config.llm.enabled:
            return None
        try:
            return OllamaAssistant(
                model=self.config.llm.model, host=self.config.llm.host
            )
        except LLMUnavailable as exc:
            logger.warning("LLM disabled: %s", exc)
            return None

    # ------------------------------------------------------------------ one pass
    def run_once(self) -> list[Deal]:
        """Search Vinted for every portfolio entry, analyze, notify, persist."""
        new_deals: list[Deal] = []
        with VintedClient(
            country=self.config.search.country,
            user_agent=self.config.run.user_agent,
            request_delay_seconds=self.config.run.request_delay_seconds,
        ) as client:
            for item in self.config.portfolio:
                # Build a broad search query from brand + first keyword so Vinted
                # narrows results server-side; portfolio matcher then re-checks.
                query_terms: list[str] = []
                if item.brand:
                    query_terms.append(item.brand)
                if item.keywords:
                    query_terms.append(item.keywords[0])
                search_text = " ".join(query_terms) or item.name

                # Per-item catalog IDs take precedence over the global list --
                # they're the strongest hard filter against wrong-category noise.
                catalog_ids = item.catalog_ids or self.config.search.catalog_ids or None

                logger.info("Searching Vinted for %r (query=%r)", item.name, search_text)
                try:
                    listings = list(
                        client.iter_search(
                            text=search_text,
                            max_pages=self.config.search.max_pages,
                            per_page=self.config.search.per_page,
                            order=self.config.search.order,
                            price_to=item.max_price,
                            currency=self.config.search.currency,
                            catalog_ids=catalog_ids,
                        )
                    )
                except Exception as exc:  # noqa: BLE001 -- keep other items running
                    logger.exception("Search failed for %r: %s", item.name, exc)
                    raise

                for listing in listings:
                    if listing.currency != self.config.search.currency:
                        continue
                    match = next((m for m in self.matcher.match(listing)
                                  if m.item.name == item.name), None)
                    if match is None:
                        continue
                    deal = self.analyzer.analyze(match, listing)
                    if not deal.passes_threshold:
                        continue
                    # Dedup: only notify if unseen, or if the price dropped.
                    prior = self.storage.last_price(listing.id)
                    if prior is not None and listing.price >= prior:
                        continue
                    new_deals.append(deal)
                    self.storage.record(
                        listing_id=listing.id,
                        portfolio=item.name,
                        price=listing.price,
                        currency=listing.currency,
                        url=listing.url,
                    )

        self.notifier.notify(new_deals)
        return new_deals

    # ------------------------------------------------------------------ loop
    def run_forever(self, stop_event: threading.Event | None = None) -> None:
        """Loop until ``stop_event`` is set (or forever, if not provided).

        The event lets the web UI cleanly cancel the scheduler mid-sleep
        without leaving a zombie thread.
        """
        interval = self.config.run.interval_seconds
        jitter = self.config.run.jitter_seconds
        stopper = stop_event or threading.Event()
        while not stopper.is_set():
            started = time.monotonic()
            try:
                deals = self.run_once()
                logger.info("Pass complete: %d new deal(s).", len(deals))
            except Exception:  # noqa: BLE001
                # Keep the scheduler alive and retry after the normal interval.
                # A failed retrieval never becomes a successful zero-deal run.
                logger.exception("Pass failed; will retry after the configured interval.")
            wait = interval + random.randint(0, jitter) - (time.monotonic() - started)
            if wait > 0:
                logger.info("Sleeping %.0fs until next pass.", wait)
                # `wait()` returns True if stopped, False on timeout -- either way
                # we loop back and the outer condition decides what to do.
                stopper.wait(wait)

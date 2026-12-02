"""Deal notification: console table or JSON POST to a webhook."""

from __future__ import annotations

import json
import logging
from typing import Iterable

import httpx
from rich.console import Console
from rich.table import Table

from .analyzer import Deal
from .config import NotifierConfig

logger = logging.getLogger(__name__)


class Notifier:
    def __init__(self, config: NotifierConfig, console: Console | None = None) -> None:
        self.config = config
        self.console = console or Console()

    def notify(self, deals: Iterable[Deal]) -> None:
        deals = list(deals)
        if not deals:
            return
        if self.config.kind == "console":
            self._console(deals)
        elif self.config.kind == "webhook":
            self._webhook(deals)

    def _console(self, deals: list[Deal]) -> None:
        table = Table(title=f"[bold green]{len(deals)} deal(s) found[/]", show_lines=False)
        table.add_column("Portfolio", style="cyan")
        table.add_column("Title")
        table.add_column("Price", justify="right")
        table.add_column("Ref", justify="right")
        table.add_column("Disc %", justify="right", style="green")
        table.add_column("URL", style="blue")
        for d in deals:
            table.add_row(
                d.item.name,
                _truncate(d.listing.title, 50),
                f"{d.listing.price:.2f} {d.listing.currency}",
                f"{d.reference_price:.2f}" if d.reference_price is not None else "—",
                f"{d.discount_pct:.0f}%" if d.discount_pct is not None else "—",
                d.listing.url,
            )
        self.console.print(table)

    def _webhook(self, deals: list[Deal]) -> None:
        assert self.config.webhook_url is not None
        payload = {"deals": [_deal_to_dict(d) for d in deals]}
        try:
            httpx.post(self.config.webhook_url, json=payload, timeout=15.0).raise_for_status()
        except httpx.HTTPError as exc:
            logger.error("Webhook delivery failed: %s\npayload=%s", exc, json.dumps(payload)[:500])


def _deal_to_dict(d: Deal) -> dict:
    return {
        "portfolio_name": d.item.name,
        "listing_id": d.listing.id,
        "title": d.listing.title,
        "brand": d.listing.brand,
        "size": d.listing.size,
        "price": d.listing.price,
        "currency": d.listing.currency,
        "url": d.listing.url,
        "photo_url": d.listing.photo_url,
        "reference_price": d.reference_price,
        "discount_pct": d.discount_pct,
        "threshold_pct": d.threshold_pct,
        "match_score": d.match_score,
        "match_reason": d.match_reason,
    }


def _truncate(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"

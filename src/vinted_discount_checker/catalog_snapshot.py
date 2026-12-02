"""Offline catalog HTML import and analysis; no network requests or DB writes."""
from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from .vinted import VintedListing


class _FlightScripts(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_script = False
        self.chunks: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.in_script = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False

    def handle_data(self, data):
        prefix = "self.__next_f.push("
        data = data.strip()
        if not self.in_script or not data.startswith(prefix):
            return
        try:
            frame = json.loads(data[len(prefix):].removesuffix(";").removesuffix(")"))
        except ValueError:
            return
        if isinstance(frame, list) and len(frame) > 1 and frame[0] == 1 and isinstance(frame[1], str):
            self.chunks.append(frame[1])


def parse_catalog_snapshot(html: str, base_url: str) -> list[VintedListing]:
    """Decode product records in a saved catalog response; fail on unknown format."""
    scripts = _FlightScripts()
    scripts.feed(html)
    payload = "".join(scripts.chunks)
    decoder = json.JSONDecoder()
    results: dict[int, VintedListing] = {}
    markers = list(re.finditer(r'"productItem"\s*:\s*', payload))
    if not markers:
        raise ValueError("No product records found; empty results or unsupported catalog format.")
    invalid = 0
    for marker in markers:
        try:
            item, _ = decoder.raw_decode(payload, marker.end())
            item_id = int(item["id"])
            title = item["title"]
            amount = float(item["price"]["amount"])
            currency = item["price"]["currencyCode"]
            path = item["url"]
            url = urljoin(base_url, path)
            if (not isinstance(title, str) or not title.strip()
                or not math.isfinite(amount) or amount < 0
                or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)
                or urlsplit(url).netloc != urlsplit(base_url).netloc
                or urlsplit(url).scheme != "https"
                or not re.match(rf"/items/{item_id}(?:-|/|$)", urlsplit(url).path)):
                raise ValueError("Invalid product fields")
            box = item.get("itemBox") or {}
            brand = box.get("firstLine")
            if not isinstance(brand, str) or brand.startswith("$"):
                brand = None
            label = box.get("accessibilityLabel") or ""
            size_match = re.search(r"(?:Størrelse|Size):\s*([^,]+)", label, re.IGNORECASE)
            size = size_match.group(1).strip() if size_match else None
            photo = item.get("thumbnailUrl")
            # Deliberately omit seller IDs and other unnecessary metadata.
            raw = {"id": item_id, "title": title, "brand_title": brand,
                   "price": {"amount": amount, "currency_code": currency},
                   "size_title": size, "url": url, "photo": {"url": photo}}
            results[item_id] = VintedListing.from_api(raw)
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            invalid += 1
    if invalid:
        raise ValueError(f"{invalid} malformed product record(s); refusing partial results.")
    if not results:
        raise ValueError("No valid catalog products found.")
    return list(results.values())


def main() -> None:
    from .analyzer import DealAnalyzer
    from .config import load_config
    from .matcher import PortfolioMatcher
    from .pricing import PriceBook

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html", type=Path)
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    parser.add_argument("--portfolio", help="Analyze only the specified portfolio entry.")
    args = parser.parse_args()
    config = load_config(args.config)
    portfolio = config.portfolio
    if args.portfolio:
        portfolio = [item for item in portfolio if item.name == args.portfolio]
        if len(portfolio) != 1:
            parser.error("--portfolio must match exactly one configured entry name.")
    listings = parse_catalog_snapshot(args.html.read_text(encoding="utf-8"),
                                      f"https://www.vinted.{config.search.country}/")
    matcher = PortfolioMatcher(portfolio, llm=None,
                               llm_threshold=config.llm.match_confidence_threshold)
    analyzer = DealAnalyzer(config, PriceBook(currency=config.search.currency))
    stats: Counter[str] = Counter()
    deals = []
    print(f"Parsed {len(listings)} distinct listings.")
    for listing in listings:
        if listing.currency != config.search.currency:
            stats["currency mismatch"] += 1
            continue
        match = matcher.best_match(listing)
        if match is None:
            stats["no match"] += 1
            continue
        deal = analyzer.analyze(match, listing)
        stats["analyzed"] += 1
        stats[f"matched: {match.item.name}"] += 1
        if deal.reference_price is None:
            stats["missing reference price"] += 1
        if deal.passes_threshold:
            deals.append(deal)
    print("Sample parsed listings:")
    for listing in listings[:5]:
        print(f"  {listing.title} | {listing.brand} | {listing.size} | {listing.price:.2f} {listing.currency}")
    print("Analysis:", dict(stats))
    print(f"Qualified deals: {len(deals)}")
    for deal in deals[:10]:
        print(f"  {deal.listing.title} | {deal.listing.price:.2f} {deal.listing.currency} | {deal.discount_pct:.1f}% off")
    print("Offline analysis only: no LLM, notifications or database writes.")


if __name__ == "__main__":
    main()

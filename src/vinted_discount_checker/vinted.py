"""Vinted catalogue client using an anonymous marketplace session.

The client first requests the configured marketplace homepage so the HTTP
session can receive its ordinary anonymous cookie, then requests catalogue
JSON from the matching ``api.<marketplace-domain>/svc-catalogue/items``
host. It does not load account credentials or browser session data.

The catalogue service is undocumented and may change. Keep request volume
within the permission granted for this use; the runner applies the configured
delay between pages.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Iterator
from urllib.parse import urljoin

import httpx

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class VintedListing:
    id: int
    title: str
    brand: str | None
    price: float
    currency: str
    size: str | None
    url: str
    photo_url: str | None
    raw: dict[str, Any]

    @classmethod
    def from_api(
        cls,
        item: dict[str, Any],
        marketplace_url: str = "https://www.vinted.com",
    ) -> VintedListing:
        price_info = item.get("price") or {}
        # Vinted returns price as {"amount": "12.34", "currency_code": "EUR"}
        # in newer responses; fall back to legacy top-level "price"/"currency" pair.
        if isinstance(price_info, dict):
            amount = float(price_info.get("amount", 0) or 0)
            currency = price_info.get("currency_code") or item.get("currency") or ""
        else:
            amount = float(price_info or 0)
            currency = item.get("currency") or ""

        item_id = int(item["id"])
        item_url = item.get("url") or f"/items/{item_id}"
        absolute_url = urljoin(f"{marketplace_url.rstrip('/')}/", str(item_url))

        photo = None
        photo_obj = item.get("photo")
        if isinstance(photo_obj, dict):
            photo = photo_obj.get("url")

        return cls(
            id=item_id,
            title=str(item.get("title") or ""),
            brand=item.get("brand_title") or (item.get("brand") or {}).get("title"),
            price=amount,
            currency=currency,
            size=item.get("size_title") or item.get("size"),
            url=absolute_url,
            photo_url=photo,
            raw=item,
        )


class VintedClient:
    """Synchronous client for Vinted's anonymous catalogue service."""

    def __init__(
        self,
        country: str = "de",
        user_agent: str | None = None,
        request_delay_seconds: float = 1.5,
        timeout: float = 20.0,
    ) -> None:
        self.country = country
        self.base_url = f"https://www.vinted.{country}"
        self.catalog_url = f"https://api.vinted.{country}/svc-catalogue/items"
        self.request_delay_seconds = request_delay_seconds
        self._client = httpx.Client(
            base_url=self.base_url,
            headers={
                "User-Agent": user_agent or "VintedDiscountChecker/0.1",
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "en",
                "Origin": self.base_url,
                "Referer": f"{self.base_url}/",
            },
            timeout=timeout,
            follow_redirects=True,
        )
        self._bootstrapped = False
        self._last_request_at: float = 0.0

    # ------------------------------------------------------------------ core
    def _bootstrap(self) -> None:
        """Open an anonymous marketplace session and retain its session cookie.

        The HTTP client's cookie jar handles cookies issued by this homepage
        request. No account login, browser profile, or manually supplied cookie
        is used.
        """
        if self._bootstrapped:
            return
        response = self._client.get(
            "/",
            headers={"Accept": "text/html,application/xhtml+xml"},
        )
        response.raise_for_status()
        anon_id = self._client.cookies.get("anon_id")
        if anon_id:
            # This value came from the anonymous session just created above.
            self._client.headers["X-Anon-Id"] = anon_id
        self._bootstrapped = True

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request_at
        wait = self.request_delay_seconds - elapsed
        if wait > 0:
            time.sleep(wait)
        self._last_request_at = time.monotonic()

    # ---------------------------------------------------------------- search
    def search(
        self,
        text: str | None = None,
        catalog_ids: list[int] | None = None,
        brand_ids: list[int] | None = None,
        price_from: float | None = None,
        price_to: float | None = None,
        currency: str | None = None,
        order: str = "newest_first",
        per_page: int = 96,
        page: int = 1,
    ) -> list[VintedListing]:
        """Fetch and parse one page from the catalogue JSON service."""
        import os

        if os.environ.get("VINTED_CATALOG_AUTHORIZED") != "1":
            raise RuntimeError(
                "Live catalog retrieval is disabled pending permission. Set "
                "VINTED_CATALOG_AUTHORIZED=1 only when automated access is authorized."
            )
        self._bootstrap()
        self._throttle()

        params: dict[str, Any] = {
            "page": page,
            "per_page": per_page,
            "order": order,
        }
        if text:
            params["search_text"] = text
        if catalog_ids:
            params["attribute_ids[catalog]"] = ",".join(map(str, catalog_ids))
        if brand_ids:
            params["attribute_ids[brand]"] = ",".join(map(str, brand_ids))
        if price_from is not None:
            params["price_from"] = price_from
        if price_to is not None:
            params["price_to"] = price_to
        if currency:
            params["currency"] = currency

        response = self._client.get(self.catalog_url, params=params)
        response.raise_for_status()
        try:
            data = response.json()
        except ValueError as exc:
            raise ValueError(
                f"Vinted catalogue returned non-JSON data (HTTP {response.status_code})."
            ) from exc
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ValueError("Vinted catalogue response did not contain an items list.")

        try:
            return [
                VintedListing.from_api(item, self.base_url)
                for item in data["items"][:per_page]
            ]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Vinted catalogue returned an invalid listing.") from exc

    def iter_search(
        self,
        text: str | None = None,
        max_pages: int = 2,
        **kwargs: Any,
    ) -> Iterator[VintedListing]:
        """Yield listings across up to ``max_pages`` pages, stopping early if empty."""
        for page in range(1, max_pages + 1):
            batch = self.search(text=text, page=page, **kwargs)
            if not batch:
                return
            yield from batch

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> VintedClient:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

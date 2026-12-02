"""Configuration schema and loader.

The user describes their watch portfolio in a YAML file. Each entry lists
brand aliases, matching keywords, an optional reference retail price, and a
minimum discount threshold that must be met before a listing is surfaced.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, PositiveInt, model_validator


class PortfolioItem(BaseModel):
    """A single watched item / brand / model."""

    name: str = Field(..., min_length=1, description="Human-readable identifier used in notifications.")
    brand: str | None = Field(None, description="Primary brand name (matched case-insensitively).")
    aliases: list[str] = Field(default_factory=list, description="Alternate spellings for brand/model.")
    keywords: list[str] = Field(
        default_factory=list,
        description="Substrings that must fuzzy-match the listing title (any-of).",
    )
    exclude_keywords: list[str] = Field(
        default_factory=list,
        description="If any of these appear in the title the listing is skipped.",
    )
    reference_price: float | None = Field(
        None,
        description="User-provided retail price used to compute the discount %.",
    )
    min_discount_pct: float | None = Field(
        None,
        ge=0,
        le=100,
        description="Minimum discount vs reference_price required to trigger a hit. "
        "Falls back to the portfolio-level default when omitted.",
    )
    max_price: float | None = Field(
        None,
        gt=0,
        description="Absolute price cap in DKK. Listings above are ignored.",
    )
    sizes: list[str] = Field(
        default_factory=list,
        description="HARD size filter (post-fetch). If set, listings whose size is not in this list are rejected.",
    )
    preferred_sizes: list[str] = Field(
        default_factory=list,
        description=(
            "SOFT size preference. Listings matching one of these sizes get a "
            "score boost in fuzzy matching, but non-matching sizes are still "
            "considered. Use this if you'll take other sizes but prefer some."
        ),
    )
    item_type: str | None = Field(
        None,
        description=(
            "Free-text product category ('jacket', 'sneakers', 'backpack'). "
            "When LLM assist is enabled, the model must confirm the listing "
            "matches this type -- filters out stickers, patches, keychains etc. "
            "that share the brand/model name."
        ),
    )
    catalog_ids: list[int] = Field(
        default_factory=list,
        description=(
            "Vinted category IDs to scope this item's search. Overrides the "
            "global search.catalog_ids when set. Best hard filter against "
            "wrong-category noise; find IDs by browsing Vinted (URL contains "
            "catalog[]=<id>)."
        ),
    )

    @property
    def all_brand_terms(self) -> list[str]:
        terms: list[str] = []
        if self.brand:
            terms.append(self.brand)
        terms.extend(self.aliases)
        return terms


class SearchConfig(BaseModel):
    """Where and how to search Vinted."""

    country: str = Field(
        "dk",
        description="Vinted country TLD, e.g. 'de', 'fr', 'nl', 'com' (US), 'co.uk'. "
        "Vinted does not expose finer-grained geo filters via the public catalog API.",
    )
    currency: Literal["DKK"] = Field("DKK", description="All search and price-cap values use Danish kroner.")
    per_page: PositiveInt = Field(96, le=200, description="Listings per API page.")
    max_pages: PositiveInt = Field(2, description="How many pages to walk per portfolio item.")
    order: Literal["newest_first", "price_low_to_high", "price_high_to_low", "relevance"] = "newest_first"
    catalog_ids: list[int] = Field(default_factory=list, description="Vinted category IDs to constrain to.")


class LLMConfig(BaseModel):
    """Optional local-model assist (Ollama)."""

    enabled: bool = False
    provider: Literal["ollama"] = "ollama"
    model: str = "llama3.2"
    host: str = "http://localhost:11434"
    match_confidence_threshold: float = Field(
        75.0,
        description="Fuzzy score below which we ask the LLM to confirm the match.",
    )
    estimate_missing_prices: bool = Field(
        False,
        description="If True and an item has no reference_price, ask the LLM for an estimate.",
    )


class RunConfig(BaseModel):
    """Scheduler + storage settings."""

    interval_seconds: PositiveInt = Field(3600, description="Delay between scraping passes.")
    jitter_seconds: int = Field(120, ge=0, description="Random 0..N seconds added to each interval.")
    db_path: Path = Field(Path("./vinted.sqlite3"), description="SQLite path for dedupe/history.")
    default_min_discount_pct: float = Field(30.0, ge=0, le=100)
    request_delay_seconds: float = Field(1.5, ge=0, description="Sleep between Vinted API calls.")
    user_agent: str = Field(
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )


class NotifierConfig(BaseModel):
    kind: Literal["console", "webhook"] = "console"
    webhook_url: str | None = None

    @model_validator(mode="after")
    def _check_webhook(self) -> NotifierConfig:
        if self.kind == "webhook" and not self.webhook_url:
            raise ValueError("notifier.webhook_url is required when kind='webhook'")
        return self


class AppConfig(BaseModel):
    search: SearchConfig = Field(default_factory=SearchConfig)
    run: RunConfig = Field(default_factory=RunConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    notifier: NotifierConfig = Field(default_factory=NotifierConfig)
    portfolio: list[PortfolioItem]

    @model_validator(mode="after")
    def _non_empty_portfolio(self) -> AppConfig:
        if not self.portfolio:
            raise ValueError("portfolio must contain at least one item")
        return self


def load_config(path: str | Path) -> AppConfig:
    raw = yaml.safe_load(Path(path).read_text())
    if not isinstance(raw, dict):
        raise ValueError(f"Config at {path} must be a YAML mapping at the top level.")
    return AppConfig.model_validate(raw)


def save_config(config: AppConfig, path: str | Path) -> None:
    """Serialize an AppConfig back to YAML.

    Comments in the original file are not preserved -- the web UI is the
    intended write path, so users should treat the file as machine-managed
    once they start editing via the frontend.
    """
    data = config.model_dump(mode="json", exclude_none=True)
    Path(path).write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))

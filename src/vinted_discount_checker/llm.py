"""Optional local-LLM assist (Ollama).

Kept intentionally tiny. The rest of the codebase must remain functional if
Ollama isn't installed or the LLM feature is disabled in config -- callers
should check :func:`is_available` first, or simply catch :class:`LLMUnavailable`.

Design notes:
- Uses Ollama exclusively (per requirement: prefer local models over API SaaS).
- The `ollama` Python package is an optional dependency (`pip install
  vinted-discount-checker[llm]`). Import is deferred so the base install works
  without it.
- Both helpers return conservative defaults on any failure so a broken
  LLM never causes the pipeline to false-positive.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)


class LLMUnavailable(RuntimeError):
    """Raised when the ollama client / server cannot be reached."""


@dataclass(slots=True)
class MatchDecision:
    is_match: bool
    confidence: float  # 0..100


class OllamaAssistant:
    def __init__(self, model: str = "llama3.2", host: str = "http://localhost:11434") -> None:
        try:
            import ollama  # type: ignore[import-not-found]
        except ImportError as exc:
            raise LLMUnavailable(
                "The `ollama` python package is not installed. "
                "Install with: pip install vinted-discount-checker[llm]"
            ) from exc
        self._client = ollama.Client(host=host)
        self.model = model

    # ------------------------------------------------------------------ chat
    def _chat(self, system: str, user: str) -> str:
        try:
            resp = self._client.chat(
                model=self.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                options={"temperature": 0.0},
            )
        except Exception as exc:  # noqa: BLE001 -- network/ollama errors are opaque
            raise LLMUnavailable(f"Ollama chat failed: {exc}") from exc
        return resp["message"]["content"]

    # ---------------------------------------------------------- match assist
    def confirm_match(
        self,
        listing_title: str,
        portfolio_name: str,
        brand_terms: list[str],
        item_type: str | None = None,
    ) -> MatchDecision:
        """Ask the model whether a listing title refers to a portfolio entry.

        When ``item_type`` is provided, the model MUST reject listings that
        share the brand/model name but are a different product category --
        this is the fix for "Arc'teryx Beta AR sticker" fuzzy-matching an
        Arc'teryx Beta AR jacket entry with a 97 score.

        Returns a conservative negative on any parse failure.
        """
        system = (
            "You determine whether a second-hand marketplace listing refers to a "
            "specific product. Match ONLY if BOTH the brand/model AND the product "
            "category match. Reject items that merely mention the brand in a "
            "different category (e.g. stickers, patches, keychains, posters, mugs, "
            "socks, hats, or accessories associated with the brand). Reply ONLY "
            'with compact JSON: {"match": true|false, "confidence": 0-100}. '
            "No prose."
        )
        type_line = (
            f"Required item type: {item_type} (reject anything else)\n"
            if item_type
            else ""
        )
        user = (
            f"Portfolio entry: {portfolio_name}\n"
            f"Brand terms: {', '.join(brand_terms) or '(none)'}\n"
            f"{type_line}"
            f"Listing title: {listing_title}\n"
            "Does the listing refer to the portfolio entry?"
        )
        try:
            text = self._chat(system, user)
        except LLMUnavailable:
            logger.warning("LLM unavailable during match confirmation; treating as no-match.")
            return MatchDecision(False, 0.0)

        data = _extract_json(text)
        if not isinstance(data, dict):
            return MatchDecision(False, 0.0)
        return MatchDecision(
            is_match=bool(data.get("match", False)),
            confidence=float(data.get("confidence", 0) or 0),
        )

    # -------------------------------------------------------- price estimate
    def estimate_retail_price(self, portfolio_name: str, currency: str) -> float | None:
        """Ask the model for a rough new-condition retail price.

        This is a best-effort fallback for entries the user did not tag with
        `reference_price`. LLMs hallucinate numbers; treat with skepticism and
        prefer user-supplied prices.
        """
        system = (
            "You estimate typical new-condition retail prices for consumer goods. "
            'Reply ONLY with JSON: {"price": <number>, "currency": "<ISO code>"}. '
            "If unsure, return {\"price\": null}."
        )
        user = f"Item: {portfolio_name}\nPreferred currency: {currency}"
        try:
            text = self._chat(system, user)
        except LLMUnavailable:
            return None
        data = _extract_json(text)
        if not isinstance(data, dict):
            return None
        raw = data.get("price")
        if raw in (None, "", "null"):
            return None
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None


_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


def _extract_json(text: str) -> object:
    """Best-effort JSON extraction from a model reply that may have prose around it."""
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = _JSON_RE.search(text)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None

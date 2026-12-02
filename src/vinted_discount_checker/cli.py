"""Typer-based CLI: `vinted-checker {run|once|init} ...`."""

from __future__ import annotations

import logging
from pathlib import Path

import typer
from rich.console import Console
from rich.logging import RichHandler

from .config import load_config
from .runner import Runner

app = typer.Typer(add_completion=False, help="Scrape Vinted for discounted portfolio items.")
console = Console()


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(message)s",
        datefmt="%H:%M:%S",
        handlers=[RichHandler(console=console, rich_tracebacks=True, show_path=False)],
    )


@app.command()
def once(
    config: Path = typer.Option("./config.yaml", "--config", "-c", exists=True, help="Path to YAML config."),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Run a single scraping pass and exit."""
    _setup_logging(verbose)
    cfg = load_config(config)
    Runner(cfg, console=console).run_once()


@app.command()
def run(
    config: Path = typer.Option("./config.yaml", "--config", "-c", exists=True, help="Path to YAML config."),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Run scraping passes forever on the configured interval."""
    _setup_logging(verbose)
    cfg = load_config(config)
    Runner(cfg, console=console).run_forever()


@app.command()
def serve(
    config: Path = typer.Option("./config.yaml", "--config", "-c", exists=True, help="Path to YAML config."),
    host: str = typer.Option("127.0.0.1", "--host", "-h"),
    port: int = typer.Option(8000, "--port", "-p"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Launch the web admin UI."""
    import uvicorn

    from .web.app import create_app

    _setup_logging(verbose)
    web_app = create_app(config)
    console.print(f"[bold green]Vinted Checker UI:[/] http://{host}:{port}")
    uvicorn.run(web_app, host=host, port=port, log_level="info" if verbose else "warning")


@app.command()
def init(
    path: Path = typer.Option("./config.yaml", "--path", "-p"),
    force: bool = typer.Option(False, "--force", "-f"),
) -> None:
    """Write an annotated example config to ``path``."""
    if path.exists() and not force:
        raise typer.BadParameter(f"{path} already exists (use --force to overwrite)")
    path.write_text(_EXAMPLE_CONFIG)
    console.print(f"[green]Wrote example config to[/] {path}")


_EXAMPLE_CONFIG = """\
# Vinted discount checker configuration
# Edit this file, then run: vinted-checker once -c config.yaml

search:
  # Vinted uses per-country domains. Pick the one you actually shop on;
  # results and currency depend on it.
  country: de           # de, fr, nl, it, es, pl, co.uk, com, ...
  currency: EUR
  per_page: 96
  max_pages: 2
  order: newest_first   # newest_first | price_low_to_high | price_high_to_low | relevance
  catalog_ids: []       # Optional Vinted category IDs

run:
  interval_seconds: 3600   # 1h between passes
  jitter_seconds: 120      # Randomize each interval to avoid a fixed cadence
  default_min_discount_pct: 30
  request_delay_seconds: 1.5
  db_path: ./vinted.sqlite3

llm:
  # Optional local-model assist. Requires: `pip install vinted-discount-checker[llm]`
  # and a running Ollama server.
  enabled: false
  model: llama3.2
  host: http://localhost:11434
  match_confidence_threshold: 75
  estimate_missing_prices: false

notifier:
  kind: console            # console | webhook
  # webhook_url: https://example.com/hook

portfolio:
  - name: "Arc'teryx Beta AR"
    brand: "Arc'teryx"
    aliases: ["Arcteryx", "Arc teryx"]
    keywords: ["Beta AR", "Beta-AR"]
    # Cheap fallback for the "sticker / patch / keychain" false-positive problem.
    # If you enable the local LLM below, `item_type` handles this more robustly.
    exclude_keywords: ["kids", "child", "sticker", "patch", "keychain", "poster", "print"]
    reference_price: 650
    min_discount_pct: 40
    max_price: 400
    sizes: ["M", "L"]
    item_type: "jacket"       # LLM will reject non-jacket listings if llm.enabled
    catalog_ids: []           # Hard-scope to specific Vinted categories (find on vinted.com URLs)

  - name: "Nike Air Max 1"
    brand: "Nike"
    keywords: ["Air Max 1"]
    reference_price: 150
    min_discount_pct: 50
    item_type: "sneakers"
"""

# vinted-discount-checker

Scrape Vinted on a schedule and surface listings that beat your target price for a user-defined portfolio of brands/items. Optional local-LLM (Ollama) assist for ambiguous matches and price estimation — no SaaS API keys required.

## Features

- **Portfolio-driven**: watch brands and models with a DKK maximum price, size filters and exclusion keywords.
- **Legacy reference pricing**: existing entries with a retail reference price continue to use their discount threshold.
- **Fuzzy matcher**: `rapidfuzz` for cheap in-process matching, escalating to a local model (Ollama) only when scores are ambiguous.
- **Scheduler**: configurable interval + jitter, plus a `once` command for one-shot runs.
- **Dedupe + history**: SQLite records what you've already been notified about, and re-alerts only if the price drops further.
- **Notifications**: Rich console table or JSON POST to any webhook.

## Install

```bash
uv sync
# Optional LLM support:
uv sync --extra llm
```

## Quickstart

```bash
uv run vinted-checker init          # writes ./config.yaml
$EDITOR config.yaml                 # or edit via the web UI (below)
VINTED_CATALOG_AUTHORIZED=1 uv run vinted-checker once
VINTED_CATALOG_AUTHORIZED=1 uv run vinted-checker run
VINTED_CATALOG_AUTHORIZED=1 uv run vinted-checker serve
```

## Web admin UI

`vinted-checker serve` boots a small FastAPI app with:

- **Dashboard**: scheduler status, run-now button, recent deals summary.
- **Portfolio**: add / edit / delete watched items via forms.
- **Settings**: edit country, schedule, LLM and notifier options; currency stays fixed at DKK. Changes persist to `config.yaml` and hot-reload the scheduler.
- **Deals**: full history from SQLite.

All mutations round-trip through pydantic validation and write back to the YAML file, so you can freely mix CLI and web edits.

## Configuration reference

See `vinted-checker init` for a fully annotated example. Key fields:

- `search.country` — marketplace domain suffix (the current setup uses `dk`).
- `search.currency` — fixed to DKK; each search requests results in Danish kroner.
- `run.interval_seconds` / `run.jitter_seconds` — polling cadence.
- `run.default_min_discount_pct` — retained for existing portfolio entries that use reference prices.
- `llm.enabled` — turn on Ollama-backed match confirmation and optional legacy price estimation.
- `portfolio[]` — watched items. New entries use a required `max_price` in DKK; older entries with `reference_price` keep their existing discount check.

## Local LLM (optional)

Set `llm.enabled: true` and point `llm.host` at your Ollama server. The model is only invoked when fuzzy matching lands in the ambiguous band (55–75 by default), so overhead stays low. Price estimation via LLM (`llm.estimate_missing_prices`) is off by default — user-supplied retail prices are much more reliable.

Install Ollama separately (see [ollama.com](https://ollama.com)), then:

```bash
ollama pull llama3.2
uv sync --extra llm
```

## Retrieval permission

The client opens an anonymous session on the configured marketplace and requests catalogue JSON from `https://api.<marketplace-domain>/svc-catalogue/items`. This endpoint is undocumented and may change. The code does not read browser profiles or require account cookies, access tokens, CSRF tokens, or Cloudflare cookies.

Live retrieval remains disabled unless `VINTED_CATALOG_AUTHORIZED=1` is present in the process environment. Set it only when your use is authorized. For example, prefix the command that starts the scan or web app with that variable. The client does not retry access-denied responses or attempt to bypass access controls.

## Testing

```bash
uv run --extra dev pytest
```

## Project layout

```
src/vinted_discount_checker/
    config.py       # pydantic schema + YAML loader
    vinted.py       # anonymous-session client for /svc-catalogue/items
    matcher.py      # rapidfuzz + optional LLM confirmation
    pricing.py      # reference-price resolution
    analyzer.py     # discount computation
    storage.py      # SQLite dedupe + price history
    notifier.py     # console table / webhook JSON POST
    llm.py          # Ollama wrapper (optional dep)
    runner.py       # one-pass + forever loop
    cli.py          # typer CLI
```

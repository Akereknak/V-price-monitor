"""FastAPI admin UI for the discount checker.

Design notes
------------
- Single-process app; all state lives in module-level ``AppState`` bound at
  startup via :func:`create_app`. This keeps routes trivially testable and
  avoids FastAPI's dependency-injection boilerplate for a small app.
- All mutating routes accept plain HTML form posts and redirect back
  (Post/Redirect/Get) so the UI works without any client-side JavaScript.
- Config changes go: form -> AppConfig validation -> save YAML -> reload
  in-memory + rebuild scheduler. Validation errors are re-rendered inline.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from ..config import (
    AppConfig,
    LLMConfig,
    NotifierConfig,
    PortfolioItem,
    RunConfig,
    SearchConfig,
    load_config,
    save_config,
)
from ..storage import Storage
from .scheduler import SchedulerService

logger = logging.getLogger(__name__)

_WEB_DIR = Path(__file__).parent
_TEMPLATES = Jinja2Templates(directory=str(_WEB_DIR / "templates"))


@dataclass
class AppState:
    config_path: Path
    config: AppConfig
    scheduler: SchedulerService

    def storage(self) -> Storage:
        # Cheap to re-open each call; SQLite handles it and this keeps us
        # honest across config reloads that change the db_path.
        return Storage(self.config.run.db_path)


def create_app(config_path: str | Path) -> FastAPI:
    config_path = Path(config_path).resolve()
    config = load_config(config_path)
    scheduler = SchedulerService(config)
    state = AppState(config_path=config_path, config=config, scheduler=scheduler)

    app = FastAPI(title="Vinted Discount Checker")
    app.state.vinted = state
    app.mount("/static", StaticFiles(directory=str(_WEB_DIR / "static")), name="static")
    _register_routes(app)
    return app


# --------------------------------------------------------------------- helpers
def _state(request: Request) -> AppState:
    return request.app.state.vinted  # type: ignore[no-any-return]


def _persist(state: AppState, new_config: AppConfig) -> None:
    """Save + swap in the new config, keeping the scheduler in sync."""
    save_config(new_config, state.config_path)
    state.config = new_config
    state.scheduler.replace_config(new_config)


def _parse_csv(text: str | None) -> list[str]:
    if not text:
        return []
    return [t.strip() for t in text.split(",") if t.strip()]


def _optional_float(text: str | None) -> float | None:
    if text is None or text == "":
        return None
    return float(text)


def _render(request: Request, template: str, **ctx: Any) -> HTMLResponse:
    state = _state(request)
    ctx.setdefault("scheduler_status", state.scheduler.status())
    ctx.setdefault("config", state.config)
    # Starlette >=0.29 requires request as the first positional arg to
    # TemplateResponse; older code that passes (name, context) breaks with
    # a confusing "unhashable type: dict" from Jinja's template cache.
    return _TEMPLATES.TemplateResponse(request, template, ctx)


def _validation_errors(exc: ValidationError) -> list[str]:
    return [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]


# ---------------------------------------------------------------------- routes
def _register_routes(app: FastAPI) -> None:
    # --------------------------------------------------------------- dashboard
    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request) -> HTMLResponse:
        state = _state(request)
        storage = state.storage()
        return _render(
            request,
            "dashboard.html",
            deal_count=storage.count_deals(),
            recent=storage.recent_deals(limit=10),
        )

    # ------------------------------------------------------ scheduler control
    @app.post("/scheduler/start")
    def scheduler_start(request: Request) -> RedirectResponse:
        _state(request).scheduler.start()
        return RedirectResponse(url="/", status_code=303)

    @app.post("/scheduler/stop")
    def scheduler_stop(request: Request) -> RedirectResponse:
        _state(request).scheduler.stop()
        return RedirectResponse(url="/", status_code=303)

    @app.post("/scheduler/run-now")
    def scheduler_run_now(request: Request) -> RedirectResponse:
        state = _state(request)
        try:
            state.scheduler.run_once()
        except Exception:  # noqa: BLE001 -- surfaced via status
            logger.exception("Manual run-once failed")
        return RedirectResponse(url="/", status_code=303)

    # --------------------------------------------------------------- portfolio
    @app.get("/portfolio", response_class=HTMLResponse)
    def portfolio_index(request: Request, error: str | None = None) -> HTMLResponse:
        return _render(request, "portfolio.html", error=error)

    @app.get("/portfolio/new", response_class=HTMLResponse)
    def portfolio_new(request: Request) -> HTMLResponse:
        return _render(request, "portfolio_form.html", item=None, index=None, errors=[])

    @app.get("/portfolio/{index}/edit", response_class=HTMLResponse)
    def portfolio_edit(request: Request, index: int) -> HTMLResponse:
        state = _state(request)
        if not 0 <= index < len(state.config.portfolio):
            raise HTTPException(404, "Portfolio item not found")
        return _render(
            request,
            "portfolio_form.html",
            item=state.config.portfolio[index],
            index=index,
            errors=[],
        )

    @app.post("/portfolio/save", response_model=None)
    def portfolio_save(
        request: Request,
        index: str = Form(""),
        name: str = Form(...),
        brand: str = Form(""),
        aliases: str = Form(""),
        keywords: str = Form(""),
        exclude_keywords: str = Form(""),
        max_price: str = Form(""),
        sizes: str = Form(""),
        preferred_sizes: str = Form(""),
        item_type: str = Form(""),
        catalog_ids: str = Form(""),
    ) -> HTMLResponse | RedirectResponse:
        state = _state(request)
        existing_item = None
        if index:
            try:
                existing_index = int(index)
            except ValueError as exc:
                raise HTTPException(404, "Portfolio item not found") from exc
            if not 0 <= existing_index < len(state.config.portfolio):
                raise HTTPException(404, "Portfolio item not found")
            existing_item = state.config.portfolio[existing_index]

        try:
            catalog_ids_list = [int(x) for x in _parse_csv(catalog_ids)]
            price_cap = _optional_float(max_price)
            if price_cap is None:
                raise ValueError("Max price is required (DKK).")
            item = PortfolioItem(
                name=name.strip(),
                brand=brand.strip() or None,
                aliases=_parse_csv(aliases),
                keywords=_parse_csv(keywords),
                exclude_keywords=_parse_csv(exclude_keywords),
                # Preserve old discount settings when editing an existing item.
                reference_price=existing_item.reference_price if existing_item else None,
                min_discount_pct=existing_item.min_discount_pct if existing_item else None,
                max_price=price_cap,
                sizes=_parse_csv(sizes),
                preferred_sizes=_parse_csv(preferred_sizes),
                item_type=item_type.strip() or None,
                catalog_ids=catalog_ids_list,
            )
        except (ValidationError, ValueError) as exc:
            errors = (
                _validation_errors(exc)
                if isinstance(exc, ValidationError)
                else [str(exc)]
            )
            return _render(
                request,
                "portfolio_form.html",
                item=None,
                index=index or None,
                errors=errors,
            )

        new_portfolio = list(state.config.portfolio)
        if index == "":
            new_portfolio.append(item)
        else:
            idx = int(index)
            if not 0 <= idx < len(new_portfolio):
                raise HTTPException(404, "Portfolio item not found")
            new_portfolio[idx] = item

        try:
            new_config = state.config.model_copy(update={"portfolio": new_portfolio})
            # Re-validate against the top-level schema (portfolio non-empty etc.)
            new_config = AppConfig.model_validate(new_config.model_dump())
        except ValidationError as exc:
            return _render(
                request,
                "portfolio_form.html",
                item=item,
                index=index or None,
                errors=_validation_errors(exc),
            )

        _persist(state, new_config)
        return RedirectResponse(url="/portfolio", status_code=303)

    @app.post("/portfolio/{index}/delete")
    def portfolio_delete(request: Request, index: int) -> RedirectResponse:
        state = _state(request)
        if not 0 <= index < len(state.config.portfolio):
            raise HTTPException(404, "Portfolio item not found")
        new_portfolio = list(state.config.portfolio)
        del new_portfolio[index]
        if not new_portfolio:
            # AppConfig requires >=1 entry; refuse and redirect with error.
            return RedirectResponse(
                url="/portfolio?error=Cannot+delete+the+last+portfolio+item",
                status_code=303,
            )
        new_config = state.config.model_copy(update={"portfolio": new_portfolio})
        _persist(state, new_config)
        return RedirectResponse(url="/portfolio", status_code=303)

    # ---------------------------------------------------------------- settings
    @app.get("/settings", response_class=HTMLResponse)
    def settings_view(request: Request, errors: str | None = None) -> HTMLResponse:
        return _render(
            request,
            "settings.html",
            errors=errors.split("\n") if errors else [],
        )

    @app.post("/settings/save", response_model=None)
    def settings_save(
        request: Request,
        # search
        country: str = Form(...),
        max_pages: int = Form(...),
        catalog_ids: str = Form(""),
        # run
        interval_seconds: int = Form(...),
        jitter_seconds: int = Form(...),
        default_min_discount_pct: float = Form(...),
        request_delay_seconds: float = Form(...),
        db_path: str = Form(...),
        # llm
        llm_enabled: str = Form(""),
        llm_model: str = Form(...),
        llm_host: str = Form(...),
        llm_match_threshold: float = Form(...),
        llm_estimate_prices: str = Form(""),
        # notifier
        notifier_kind: str = Form(...),
        notifier_webhook_url: str = Form(""),
    ) -> HTMLResponse | RedirectResponse:
        state = _state(request)
        try:
            catalog_ids_list = [int(x) for x in _parse_csv(catalog_ids)]
            # per_page and order are Vinted-API internals -- not user-facing
            # display controls. Keep the previously configured values.
            new_search = SearchConfig(
                country=country,
                currency="DKK",
                per_page=state.config.search.per_page,
                max_pages=max_pages,
                order=state.config.search.order,
                catalog_ids=catalog_ids_list,
            )
            new_run = RunConfig(
                interval_seconds=interval_seconds,
                jitter_seconds=jitter_seconds,
                default_min_discount_pct=default_min_discount_pct,
                request_delay_seconds=request_delay_seconds,
                db_path=Path(db_path),
                user_agent=state.config.run.user_agent,
            )
            new_llm = LLMConfig(
                enabled=bool(llm_enabled),
                model=llm_model,
                host=llm_host,
                match_confidence_threshold=llm_match_threshold,
                estimate_missing_prices=bool(llm_estimate_prices),
            )
            new_notifier = NotifierConfig(
                kind=notifier_kind,  # type: ignore[arg-type]
                webhook_url=notifier_webhook_url.strip() or None,
            )
            new_config = AppConfig(
                search=new_search,
                run=new_run,
                llm=new_llm,
                notifier=new_notifier,
                portfolio=state.config.portfolio,
            )
        except (ValidationError, ValueError) as exc:
            errors = (
                _validation_errors(exc)
                if isinstance(exc, ValidationError)
                else [str(exc)]
            )
            return _render(request, "settings.html", errors=errors)

        _persist(state, new_config)
        return RedirectResponse(url="/settings", status_code=303)

    # ------------------------------------------------------------------- deals
    @app.get("/deals", response_class=HTMLResponse)
    def deals_view(
        request: Request,
        sort: str = "newest",
        limit: int = 50,
        portfolio: str = "",
    ) -> HTMLResponse:
        storage = _state(request).storage()
        portfolio_filter = portfolio.strip() or None
        deals = storage.recent_deals(limit=limit, sort=sort, portfolio=portfolio_filter)
        return _render(
            request,
            "deals.html",
            deals=deals,
            sort=sort,
            limit=limit,
            portfolio_filter=portfolio_filter,
            available_portfolios=storage.distinct_portfolios(),
        )

    @app.post("/deals/{listing_id}/delete")
    def deal_delete(request: Request, listing_id: int) -> RedirectResponse:
        _state(request).storage().delete_deal(listing_id)
        return RedirectResponse(url="/deals", status_code=303)

    @app.post("/deals/delete-all")
    def deals_delete_all(request: Request) -> RedirectResponse:
        _state(request).storage().delete_all_deals()
        return RedirectResponse(url="/deals", status_code=303)

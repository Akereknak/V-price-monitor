import httpx
import pytest
from fastapi.testclient import TestClient

from vinted_discount_checker.config import AppConfig, PortfolioItem, SearchConfig, RunConfig, save_config
from vinted_discount_checker.vinted import VintedClient
from vinted_discount_checker.web.app import create_app


def response_catalog():
    return {
        "items": [{
            "id": 123,
            "title": "Nike Air Max 1",
            "url": "/items/123-nike",
            "brand_title": "Nike",
            "price": {"amount": "60", "currency_code": "DKK"},
            "photo": {"url": "https://images.example.test/nike.jpg"},
        }]
    }


def test_run_now_persists_and_displays_deal(monkeypatch, tmp_path):
    monkeypatch.setenv("VINTED_CATALOG_AUTHORIZED", "1")
    original_client = httpx.Client
    calls = []
    def handler(request):
        calls.append(request)
        if request.url.host == "www.vinted.dk":
            return httpx.Response(200, text="<html></html>", headers={"content-type": "text/html"})
        assert request.url.host == "api.vinted.dk"
        assert request.url.path == "/svc-catalogue/items"
        return httpx.Response(200, json=response_catalog())
    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return original_client(*args, **kwargs)
    cfg = AppConfig(
        search=SearchConfig(country="dk", currency="DKK", max_pages=1),
        run=RunConfig(db_path=tmp_path / "test.sqlite3", request_delay_seconds=0),
        portfolio=[PortfolioItem(name="nike", brand="Nike"),
                   PortfolioItem(name="Nike Air Max 1", brand="Nike", keywords=["Air Max 1"],
                                 reference_price=150, min_discount_pct=50)])
    path = tmp_path / "config.yaml"
    save_config(cfg, path)
    app = create_app(path)
    with TestClient(app) as web:
        new_item_form = web.get("/portfolio/new").text
        assert 'name="max_price"' in new_item_form
        assert "Max price (DKK)" in new_item_form
        assert 'name="reference_price"' not in new_item_form
        assert 'name="min_discount_pct"' not in new_item_form
        settings_page = web.get("/settings").text
        assert "always in Danish kroner" in settings_page

        with monkeypatch.context() as patch:
            patch.setattr(httpx, "Client", factory)
            page = web.post("/scheduler/run-now", follow_redirects=True)
            assert page.status_code == 200
            assert app.state.vinted.scheduler.status().last_run_deals == 1
            assert web.post("/scheduler/run-now").status_code == 200
            assert app.state.vinted.scheduler.status().last_run_deals == 0
        deals_page = web.get("/deals").text
        assert "60.00 DKK" in deals_page
        assert 'href="https://www.vinted.dk/items/123-nike"' in deals_page
        assert "127.0.0.1:8000/items/" not in deals_page
        assert app.state.vinted.storage().count_deals() == 1
    assert len(calls) == 6


def test_requires_permission(monkeypatch):
    monkeypatch.delenv("VINTED_CATALOG_AUTHORIZED", raising=False)
    with VintedClient(country="dk") as client:
        with pytest.raises(RuntimeError, match="permission"):
            client.search("Nike")



def test_scheduled_loop_retries_after_failed_pass(monkeypatch):
    from types import SimpleNamespace
    from vinted_discount_checker.runner import Runner

    class StopAfterRetry:
        stopped = False

        def is_set(self):
            return self.stopped

        def wait(self, timeout):
            return False

    runner = Runner.__new__(Runner)
    runner.config = SimpleNamespace(run=SimpleNamespace(interval_seconds=0, jitter_seconds=0))
    stop = StopAfterRetry()
    calls = []

    def run_once():
        calls.append(None)
        if len(calls) == 1:
            raise RuntimeError("temporary retrieval failure")
        stop.stopped = True
        return []

    runner.run_once = run_once
    monkeypatch.setattr("vinted_discount_checker.runner.random.randint", lambda *_: 0)
    runner.run_forever(stop_event=stop)

    assert len(calls) == 2


def test_search_forwards_filters_and_pagination(monkeypatch):
    monkeypatch.setenv("VINTED_CATALOG_AUTHORIZED", "1")
    original_client = httpx.Client
    requests = []

    def handler(request):
        if request.url.host == "www.vinted.dk":
            return httpx.Response(
                200,
                text="<html></html>",
                headers={
                    "content-type": "text/html",
                    "set-cookie": "anon_id=fixture-anon; Path=/",
                },
            )
        requests.append(request)
        return httpx.Response(200, json=response_catalog())

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return original_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", factory)
    client = VintedClient(country="dk", request_delay_seconds=0)
    try:
        results = client.search(
            text="Nike Air Max", catalog_ids=[123, 456], brand_ids=[7],
            price_from=10, price_to=80, currency="DKK",
            order="newest_first", per_page=1, page=3,
        )
    finally:
        client.close()

    assert len(results) == 1
    request = requests[0]
    assert request.url.host == "api.vinted.dk"
    assert request.url.path == "/svc-catalogue/items"
    assert request.headers["x-anon-id"] == "fixture-anon"
    params = request.url.params
    assert params["search_text"] == "Nike Air Max"
    assert params["attribute_ids[catalog]"] == "123,456"
    assert params["attribute_ids[brand]"] == "7"
    assert params["price_from"] == "10"
    assert params["price_to"] == "80"
    assert params["currency"] == "DKK"
    assert params["per_page"] == "1"
    assert params["order"] == "newest_first"
    assert params["page"] == "3"

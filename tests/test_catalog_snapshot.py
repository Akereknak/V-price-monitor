import json

import pytest

from vinted_discount_checker.catalog_snapshot import parse_catalog_snapshot


def snapshot(products):
    payload = json.dumps([{"productItem": p} for p in products], ensure_ascii=False)
    return "<script>self.__next_f.push(" + json.dumps([1, payload]) + ")</script>"


def product():
    return {
        "id": 123, "title": 'Nike "Air Max" 1', "url": "/items/123-nike",
        "price": {"amount": "250.50", "currencyCode": "DKK"},
        "thumbnailUrl": "https://images.example.com/photo.jpg",
        "itemBox": {"firstLine": "Nike", "accessibilityLabel": "Størrelse: 43, 250.50 kr"},
        "user": {"id": 999},
    }


def test_normalizes_and_deduplicates():
    p = product()
    results = parse_catalog_snapshot(snapshot([p, p]), "https://www.vinted.dk/")
    assert len(results) == 1
    x = results[0]
    assert (x.id, x.title, x.brand, x.size, x.price, x.currency) == (
        123, 'Nike "Air Max" 1', "Nike", "43", 250.5, "DKK")
    assert x.url == "https://www.vinted.dk/items/123-nike"
    assert x.photo_url == "https://images.example.com/photo.jpg"
    assert "user" not in x.raw


def test_rejects_bad_price():
    p = product()
    p["price"]["amount"] = "NaN"
    with pytest.raises(ValueError):
        parse_catalog_snapshot(snapshot([p]), "https://www.vinted.dk/")


def test_rejects_missing_payload():
    with pytest.raises(ValueError):
        parse_catalog_snapshot("<html>404</html>", "https://www.vinted.dk/")


def test_rejects_foreign_url():
    p = product()
    p["url"] = "https://example.com/items/123-nike"
    with pytest.raises(ValueError):
        parse_catalog_snapshot(snapshot([p]), "https://www.vinted.dk/")

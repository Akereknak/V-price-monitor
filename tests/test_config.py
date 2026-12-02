"""Config parsing edge cases."""

from __future__ import annotations

from pathlib import Path

import pytest

from vinted_discount_checker.config import load_config


def _write(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "config.yaml"
    p.write_text(body)
    return p


def test_minimal_config_loads(tmp_path: Path) -> None:
    p = _write(
        tmp_path,
        """
        portfolio:
          - name: Item
            brand: Foo
            keywords: [bar]
        """,
    )
    cfg = load_config(p)
    assert len(cfg.portfolio) == 1
    assert cfg.portfolio[0].name == "Item"
    # Defaults filled in
    assert cfg.search.country == "dk"
    assert cfg.search.currency == "DKK"
    assert cfg.run.interval_seconds == 3600


def test_empty_portfolio_rejected(tmp_path: Path) -> None:
    p = _write(tmp_path, "portfolio: []\n")
    with pytest.raises(Exception):  # noqa: PT011 -- pydantic ValidationError subclass
        load_config(p)


def test_webhook_requires_url(tmp_path: Path) -> None:
    p = _write(
        tmp_path,
        """
        notifier:
          kind: webhook
        portfolio:
          - name: Item
            brand: Foo
            keywords: [bar]
        """,
    )
    with pytest.raises(Exception):
        load_config(p)

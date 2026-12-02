"""SQLite dedupe + price history.

Two tiny tables:
- ``seen_listings``: listing_id -> first-seen timestamp. Used to skip
  re-notifying deals we've already announced.
- ``price_history``: rolling record of (listing_id, price, seen_at). Handy
  for spotting *further* price drops on listings we've already surfaced.

Kept dependency-free (stdlib `sqlite3`) and single-file so it's trivial to
back up or delete.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator


_SCHEMA = """
CREATE TABLE IF NOT EXISTS seen_listings (
    listing_id   INTEGER PRIMARY KEY,
    portfolio    TEXT    NOT NULL,
    first_seen   TEXT    NOT NULL,
    last_price   REAL    NOT NULL,
    currency     TEXT    NOT NULL,
    url          TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS price_history (
    listing_id   INTEGER NOT NULL,
    price        REAL    NOT NULL,
    seen_at      TEXT    NOT NULL,
    PRIMARY KEY (listing_id, seen_at)
);
"""


class Storage:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path)
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------ api
    def has_seen(self, listing_id: int) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM seen_listings WHERE listing_id = ?", (listing_id,)
            ).fetchone()
        return row is not None

    def last_price(self, listing_id: int) -> float | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT last_price FROM seen_listings WHERE listing_id = ?", (listing_id,)
            ).fetchone()
        return row[0] if row else None

    # Whitelisted to keep the SQL injection surface at zero.
    _SORT_COLUMNS = {
        "newest": ("first_seen", "DESC"),
        "oldest": ("first_seen", "ASC"),
        "price_asc": ("last_price", "ASC"),
        "price_desc": ("last_price", "DESC"),
        "portfolio": ("portfolio", "ASC"),
    }

    def recent_deals(
        self,
        limit: int = 50,
        sort: str = "newest",
        portfolio: str | None = None,
    ) -> list[dict]:
        """Return deals with optional sort + portfolio filter.

        ``sort`` must be one of :attr:`_SORT_COLUMNS` keys. Anything else falls
        back to ``newest`` rather than raising -- keeps the web layer forgiving
        of stale bookmarks.
        """
        column, direction = self._SORT_COLUMNS.get(sort, self._SORT_COLUMNS["newest"])
        params: list = []
        where = ""
        if portfolio:
            where = "WHERE portfolio = ?"
            params.append(portfolio)
        params.append(limit)
        sql = (
            f"SELECT listing_id, portfolio, first_seen, last_price, currency, url "
            f"FROM seen_listings {where} ORDER BY {column} {direction} LIMIT ?"
        )
        with self._conn() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [
            {
                "listing_id": r[0],
                "portfolio": r[1],
                "first_seen": r[2],
                "last_price": r[3],
                "currency": r[4],
                "url": r[5],
            }
            for r in rows
        ]

    def distinct_portfolios(self) -> list[str]:
        """All distinct portfolio names currently in the deals table, for filters."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT DISTINCT portfolio FROM seen_listings ORDER BY portfolio"
            ).fetchall()
        return [r[0] for r in rows]

    def count_deals(self) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) FROM seen_listings").fetchone()
        return int(row[0]) if row else 0

    def delete_deal(self, listing_id: int) -> bool:
        """Remove a single deal + its price history. Returns True if a row was deleted."""
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM seen_listings WHERE listing_id = ?", (listing_id,))
            conn.execute("DELETE FROM price_history WHERE listing_id = ?", (listing_id,))
            return cur.rowcount > 0

    def delete_all_deals(self) -> int:
        """Wipe every recorded deal and price-history row. Returns count deleted."""
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM seen_listings")
            conn.execute("DELETE FROM price_history")
            return cur.rowcount

    def record(
        self,
        listing_id: int,
        portfolio: str,
        price: float,
        currency: str,
        url: str,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO seen_listings (listing_id, portfolio, first_seen, last_price, currency, url)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(listing_id) DO UPDATE SET
                    last_price = excluded.last_price,
                    currency   = excluded.currency,
                    url        = excluded.url
                """,
                (listing_id, portfolio, now, price, currency, url),
            )
            conn.execute(
                "INSERT OR REPLACE INTO price_history (listing_id, price, seen_at) VALUES (?, ?, ?)",
                (listing_id, price, now),
            )

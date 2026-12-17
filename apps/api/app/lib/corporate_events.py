"""
Corporate events (splits, dividends, earnings dates) for chart markers and price adjustment.

Source: Postgres market_data.corporate_events, filled weekly from Yahoo by
apps/workers/jobs/fetch_events.py and keyed by the config symbol + exchange
(e.g. "BRK.B", "NYSE"). When Postgres is off (POSTGRES_ENABLED=false) or not
reachable, `available` is False and every lookup is empty, so widgets still work
on prices as stored.

All events are loaded in one query and kept for CACHE_SECONDS.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime

logger = logging.getLogger(__name__)

CACHE_SECONDS = 600


@dataclass
class Events:
    splits: list[tuple[date, float]] = field(default_factory=list)
    dividends: list[tuple[date, float]] = field(default_factory=list)
    earnings: list[date] = field(default_factory=list)


@dataclass
class EventsSnapshot:
    available: bool
    by_instrument: dict[tuple[str, str], Events]
    last_fetched: datetime | None = None   # newest fetched_at: when the events job last ran

    def get(self, symbol: str, exchange: str) -> Events:
        return self.by_instrument.get((symbol.upper(), exchange.upper()), Events())


def rows_to_snapshot(rows: list[tuple]) -> EventsSnapshot:
    """rows: (symbol, exchange, event_type, event_date, value)."""
    out: dict[tuple[str, str], Events] = {}
    for symbol, exchange, event_type, event_date, value in rows:
        ev = out.setdefault((str(symbol).upper(), str(exchange).upper()), Events())
        if event_type == "split" and value:
            ev.splits.append((event_date, float(value)))
        elif event_type == "dividend" and value:
            ev.dividends.append((event_date, float(value)))
        elif event_type == "earnings":
            ev.earnings.append(event_date)
    return EventsSnapshot(available=True, by_instrument=out)


class EventsSource:
    def __init__(self, settings) -> None:
        self._settings = settings
        self._snapshot: EventsSnapshot | None = None
        self._loaded_at = 0.0

    def snapshot(self) -> EventsSnapshot:
        if self._snapshot is not None and time.monotonic() - self._loaded_at < CACHE_SECONDS:
            return self._snapshot
        self._snapshot = self._load()
        self._loaded_at = time.monotonic()
        return self._snapshot

    def _load(self) -> EventsSnapshot:
        s = self._settings
        if not s.postgres_enabled:
            return EventsSnapshot(available=False, by_instrument={})
        try:
            import psycopg2
            conn = psycopg2.connect(host=s.postgres_host, port=s.postgres_port, dbname=s.postgres_db,
                                    user=s.postgres_user, password=s.postgres_password, connect_timeout=3)
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT symbol, exchange, event_type, event_date, value "
                        "FROM market_data.corporate_events ORDER BY event_date"
                    )
                    rows = cur.fetchall()
                    cur.execute("SELECT max(fetched_at) FROM market_data.corporate_events")
                    last_fetched = cur.fetchone()[0]
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("corporate events not available: %s", exc)
            return EventsSnapshot(available=False, by_instrument={})
        snapshot = rows_to_snapshot(rows)
        snapshot.available = bool(rows)
        snapshot.last_fetched = last_fetched
        return snapshot

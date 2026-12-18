"""
Fetch corporate events (dividends, splits, earnings dates) from yfinance
and upsert them into market_data.corporate_events.

Covers the stocks in config/nautilus_sync.yaml (indices have no corporate
events and are skipped). Run periodically (e.g. weekly) to keep events current.

Usage (from apps/workers):
    python -m jobs.fetch_events                     # every stock in the sync config
    python -m jobs.fetch_events --symbols AAPL MSFT # specific symbols
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone

import yfinance as yf
from psycopg2.extras import execute_values

from jobs.common import connect_postgres, filter_symbols, job_logger, load_sync

from app.core.config import settings
from data_sync.india import india_instruments
from data_sync.jsonl_logger import JsonlLogger
from data_sync.yahoo_fallback import yahoo_ticker


def _upsert_events(conn, rows: list[tuple]) -> int:
    """rows: (symbol, exchange, asset_class, event_type, event_date, value, currency, description)"""
    if not rows:
        return 0
    # Yahoo can list the same event twice (e.g. an earnings date in both the calendar and the history).
    # Postgres rejects an upsert batch that touches one row twice, so keep the last copy of each key.
    unique: dict[tuple, tuple] = {}
    for row in rows:
        unique[(row[0], row[1], row[3], row[4])] = row
    rows = list(unique.values())
    with conn.cursor() as cur:
        execute_values(
            cur,
            """
            INSERT INTO market_data.corporate_events
                (symbol, exchange, asset_class, event_type, event_date,
                 value, currency, description, fetched_at)
            VALUES %s
            ON CONFLICT (symbol, exchange, event_type, event_date)
            DO UPDATE SET
                value       = EXCLUDED.value,
                currency    = EXCLUDED.currency,
                description = EXCLUDED.description,
                fetched_at  = EXCLUDED.fetched_at;
            """,
            rows,
        )
    conn.commit()
    return len(rows)


def fetch_events_for_symbol(
    symbol: str,
    exchange: str,
    asset_class: str,
    logger: JsonlLogger,
    yf_symbol: str | None = None,
    currency: str = "USD",
) -> list[tuple]:
    rows: list[tuple] = []
    now = datetime.now(timezone.utc)
    yf_symbol = yf_symbol or symbol

    try:
        ticker = yf.Ticker(yf_symbol)

        # Dividends
        divs = ticker.dividends
        if divs is not None and not divs.empty:
            for ts, amount in divs.items():
                ev_date = ts.date() if hasattr(ts, "date") else ts
                rows.append((symbol, exchange, asset_class, "dividend",
                             ev_date, float(amount), currency,
                             f"Dividend {currency} {amount:.4f}", now))

        # Splits
        splits = ticker.splits
        if splits is not None and not splits.empty:
            for ts, ratio in splits.items():
                ev_date = ts.date() if hasattr(ts, "date") else ts
                rows.append((symbol, exchange, asset_class, "split",
                             ev_date, float(ratio), None,
                             f"Stock split {ratio:.2f}:1", now))

        # Earnings dates (upcoming + recent)
        try:
            earn = ticker.get_earnings_dates(limit=20)
            if earn is not None and not earn.empty:
                for ts in earn.index:
                    ev_date = ts.date() if hasattr(ts, "date") else ts
                    rows.append((symbol, exchange, asset_class, "earnings",
                                 ev_date, None, None,
                                 "Earnings date", now))
        except Exception:
            pass  # earnings dates not always available

        logger.log("events_fetched", symbol=symbol, exchange=exchange, rows=len(rows))

    except Exception as exc:
        logger.log("events_error", symbol=symbol, exchange=exchange, error=str(exc))

    return rows


def run_fetch_events(symbols_filter: list[str] | None = None) -> None:
    if not settings.postgres_enabled:
        print("Postgres not enabled (POSTGRES_ENABLED) - nothing to do.")
        return

    cfg, universe = load_sync()
    logger = job_logger("fetch_events", cfg)
    logger.run_id = f"events-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}"
    conn = connect_postgres()

    total = 0
    try:
        for item in filter_symbols(universe, symbols_filter):
            if item.asset_class != "equity":
                continue
            rows = fetch_events_for_symbol(
                symbol=item.symbol,
                exchange=item.exchange,
                asset_class=item.asset_class,
                logger=logger,
                yf_symbol=yahoo_ticker(item),
            )
            total += _upsert_events(conn, rows)

        # Indian stocks (ADR-020): Yahoo "RELIANCE.NS"; Yahoo lists bonus issues as splits, which is
        # what the chart adjustment needs for NSE's unadjusted prices.
        if cfg.india.enabled:
            for item in india_instruments(cfg.india):
                if item.asset_class != "equity" or (
                        symbols_filter and item.symbol not in {s.strip().upper() for s in symbols_filter}):
                    continue
                rows = fetch_events_for_symbol(
                    symbol=item.symbol,
                    exchange=item.exchange,
                    asset_class=item.asset_class,
                    logger=logger,
                    yf_symbol=item.yahoo,
                    currency="INR",
                )
                total += _upsert_events(conn, rows)

        print(f"fetch_events complete: {total} event rows upserted.")
        logger.log("job_end", total_rows=total)
    finally:
        conn.close()
        logger.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbols", nargs="*", help="Specific symbols to fetch (default: all)")
    args = parser.parse_args()
    run_fetch_events(symbols_filter=args.symbols)

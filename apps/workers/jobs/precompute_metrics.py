"""
Nightly pre-aggregation of rolling performance metrics per symbol.

For each instrument in config/nautilus_sync.yaml, reads the last N years of
daily bars from the NautilusTrader catalog and computes: total_return, CAGR,
max_drawdown, volatility, Sharpe and Sortino. Results are upserted into
market_data.rolling_metrics, which the API reads instead of computing on every
request.

Run it after the nightly price sync (apps/trading/data_sync).

Usage (from apps/workers):
    python -m jobs.precompute_metrics                      # every instrument
    python -m jobs.precompute_metrics --symbols AAPL MSFT  # specific symbols
    python -m jobs.precompute_metrics --windows 252 756    # specific windows

Also called as an ARQ cron task (see arq_worker.py).
"""
from __future__ import annotations

import argparse
import math
from datetime import datetime, timezone

import pandas as pd
from psycopg2.extras import execute_values

from jobs.common import bar_reader, connect_postgres, filter_symbols, job_logger, load_sync

from app.lib.metrics import compute_metrics

_DEFAULT_WINDOWS = [252, 504, 756, 1260]   # 1Y, 2Y, 3Y, 5Y
_MIN_BARS = 30


def closes_for(reader, bar_type: str, max_days: int) -> pd.Series:
    """Date-indexed close prices: the last `max_days` stored bars."""
    frame = reader.read_bar_type(bar_type)
    if frame.empty:
        return pd.Series(dtype=float)
    closes = frame.set_index("timestamp")["close"]
    return closes.iloc[-max_days:] if len(closes) > max_days else closes


def metric_rows(item, closes: pd.Series, windows: list[int], now: datetime) -> list[tuple]:
    """rows: (symbol, exchange, asset_class, frequency, as_of_date, window_days,
              total_return, cagr, max_drawdown, volatility, sharpe, sortino, computed_at)"""
    as_of_date = closes.index[-1].date()
    rows: list[tuple] = []
    for window in windows:
        window_closes = closes.iloc[-window:] if len(closes) >= window else closes
        if len(window_closes) < _MIN_BARS:
            continue
        m = compute_metrics(window_closes)
        rows.append((
            item.symbol, item.exchange, item.asset_class, "daily", as_of_date, window,
            _nan_to_none(m["total_return"]),
            _nan_to_none(m["cagr"]),
            _nan_to_none(m["max_drawdown"]),
            _nan_to_none(m["volatility"]),
            _nan_to_none(m["sharpe"]),
            _nan_to_none(m["sortino"]),
            now,
        ))
    return rows


def _upsert_metrics(conn, rows: list[tuple]) -> None:
    with conn.cursor() as cur:
        execute_values(
            cur,
            """
            INSERT INTO market_data.rolling_metrics
                (symbol, exchange, asset_class, frequency, as_of_date, window_days,
                 total_return, cagr, max_drawdown, volatility, sharpe, sortino, computed_at)
            VALUES %s
            ON CONFLICT (symbol, exchange, asset_class, frequency, as_of_date, window_days)
            DO UPDATE SET
                total_return = EXCLUDED.total_return,
                cagr         = EXCLUDED.cagr,
                max_drawdown = EXCLUDED.max_drawdown,
                volatility   = EXCLUDED.volatility,
                sharpe       = EXCLUDED.sharpe,
                sortino      = EXCLUDED.sortino,
                computed_at  = EXCLUDED.computed_at;
            """,
            rows,
        )
    conn.commit()


def run_precompute(
    symbols_filter: list[str] | None = None,
    windows: list[int] | None = None,
) -> None:
    windows = windows or _DEFAULT_WINDOWS
    cfg, universe = load_sync()
    reader = bar_reader(cfg)
    logger = job_logger("precompute_metrics", cfg)
    now = datetime.now(timezone.utc)
    logger.run_id = f"metrics-{now:%Y%m%dT%H%M%S}"

    conn = connect_postgres()
    total_rows = 0
    try:
        for item in filter_symbols(universe, symbols_filter):
            bar_type = str(item.bar_type(cfg.bars.bar_spec))
            closes = closes_for(reader, bar_type, max(windows) + 5)
            if len(closes) < _MIN_BARS:
                logger.log("skip_insufficient", symbol=item.symbol, bar_type=bar_type, bars=len(closes))
                continue

            rows = metric_rows(item, closes, windows, now)
            if rows:
                _upsert_metrics(conn, rows)
                total_rows += len(rows)
                logger.log("symbol_done", symbol=item.symbol, windows=len(rows))

        print(f"precompute_metrics complete: {total_rows} metric rows upserted.")
        logger.log("job_end", total_rows=total_rows)
    finally:
        conn.close()
        logger.close()


def _nan_to_none(v: float) -> float | None:
    return None if math.isnan(v) else v


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbols", nargs="*")
    parser.add_argument("--windows", nargs="*", type=int)
    args = parser.parse_args()
    run_precompute(symbols_filter=args.symbols, windows=args.windows)

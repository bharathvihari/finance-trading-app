"""
Calculations behind the comparison chart and the market overview table.
Pure functions on pandas data; no I/O.

Comparing instruments whose trading days differ (holidays, other exchanges):
  - every bar keeps its own exchange's trading date;
  - join "common": keep only dates on which every instrument traded
    (fair day-by-day comparison, correlation);
  - join "carry": keep every date on which any instrument traded and carry each
    instrument's last close forward over its holidays (continuous growth lines);
  - every line starts at 100 on the first date on which all instruments have a price.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

TRADING_DAYS = 252


def close_series(frame: pd.DataFrame) -> pd.Series:
    """Close prices indexed by trading date (tz-naive midnight)."""
    if frame.empty:
        return pd.Series(dtype=float)
    idx = pd.DatetimeIndex(frame["timestamp"]).tz_convert(None).normalize()
    return pd.Series(frame["close"].to_numpy(dtype=float), index=idx).groupby(level=0).last()


def align(closes: dict[str, pd.Series], join: str = "carry") -> pd.DataFrame:
    """One column per instrument on a shared date index, per the join rule."""
    if not closes:
        return pd.DataFrame()
    table = pd.concat(closes, axis=1).sort_index()
    if join == "common":
        table = table.dropna(how="any")
    else:
        table = table.ffill()
        table = table.dropna(how="any")   # before the youngest instrument's first day
    return table


def rebase(table: pd.DataFrame, base: float = 100.0) -> pd.DataFrame:
    if table.empty:
        return table
    return table / table.iloc[0] * base


def series_stats(values: pd.Series) -> dict:
    """Total return, yearly growth rate (CAGR), worst drop (max drawdown) and yearly volatility, in %."""
    values = values.dropna()
    if len(values) < 2 or values.iloc[0] <= 0:
        return {"total_return": None, "cagr": None, "max_drawdown": None, "volatility": None}
    total = values.iloc[-1] / values.iloc[0] - 1
    days = (values.index[-1] - values.index[0]).days
    cagr = (values.iloc[-1] / values.iloc[0]) ** (365.25 / days) - 1 if days >= 30 else None
    drawdown = (values / values.cummax() - 1).min()
    daily = values.pct_change().dropna()
    vol = daily.std() * math.sqrt(TRADING_DAYS) if len(daily) > 2 else None
    pct = lambda x: None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x) * 100, 2)
    return {"total_return": pct(total), "cagr": pct(cagr), "max_drawdown": pct(drawdown), "volatility": pct(vol)}


def _change(closes: pd.Series, last: float, on_or_before: pd.Timestamp) -> float | None:
    earlier = closes[closes.index <= on_or_before]
    if earlier.empty or earlier.iloc[-1] <= 0:
        return None
    return round((last / earlier.iloc[-1] - 1) * 100, 2)


def overview_row(closes: pd.Series) -> dict:
    """Last close, changes over 1D/1W/1M/3M/YTD/1Y, distance from the 52-week high and from the 200-day average."""
    empty = {"last_date": None, "last_close": None, "chg_1d": None, "chg_1w": None, "chg_1m": None,
             "chg_3m": None, "chg_ytd": None, "chg_1y": None, "from_52w_high": None, "vs_sma200": None}
    closes = closes.dropna()
    if closes.empty:
        return empty
    last_day = closes.index[-1]
    last = float(closes.iloc[-1])
    row = dict(empty)
    row["last_date"] = last_day.strftime("%Y-%m-%d")
    row["last_close"] = round(last, 4)
    if len(closes) >= 2 and closes.iloc[-2] > 0:
        row["chg_1d"] = round((last / closes.iloc[-2] - 1) * 100, 2)
    row["chg_1w"] = _change(closes, last, last_day - pd.Timedelta(days=7))
    row["chg_1m"] = _change(closes, last, last_day - pd.DateOffset(months=1))
    row["chg_3m"] = _change(closes, last, last_day - pd.DateOffset(months=3))
    row["chg_ytd"] = _change(closes, last, pd.Timestamp(last_day.year - 1, 12, 31))
    row["chg_1y"] = _change(closes, last, last_day - pd.DateOffset(years=1))
    year = closes[closes.index > last_day - pd.DateOffset(years=1)]
    high = float(year.max())
    if high > 0:
        row["from_52w_high"] = round((last / high - 1) * 100, 2)
    if len(closes) >= 200:
        sma = float(closes.iloc[-200:].mean())
        row["vs_sma200"] = round((last / sma - 1) * 100, 2)
    return row


HIGH_WINDOWS = {"52w": pd.DateOffset(years=1), "3m": pd.DateOffset(months=3),
                "1m": pd.DateOffset(months=1), "1w": pd.Timedelta(days=7)}


def high_low_distances(closes: pd.Series) -> dict:
    """Last close and how far it is from the highest and lowest close of the last 52 weeks, 3 months, 1 month, 1 week.

    Each window ends on the last trading day and includes it, so a close at a new high (low) shows 0%.
    For each window: from_<w>_high (%, zero or negative), <w>_high, <w>_high_date,
    and from_<w>_low (%, zero or positive), <w>_low, <w>_low_date.
    """
    row: dict = {"last_date": None, "last_close": None}
    for key in HIGH_WINDOWS:
        for side in ("high", "low"):
            row.update({f"from_{key}_{side}": None, f"{key}_{side}": None, f"{key}_{side}_date": None})
    closes = closes.dropna()
    if closes.empty:
        return row
    last_day = closes.index[-1]
    last = float(closes.iloc[-1])
    row["last_date"] = last_day.strftime("%Y-%m-%d")
    row["last_close"] = round(last, 4)
    for key, span in HIGH_WINDOWS.items():
        window = closes[closes.index > last_day - span]
        for side, day in (("high", window.idxmax()), ("low", window.idxmin())):
            value = float(window.loc[day])
            if value > 0:
                row[f"from_{key}_{side}"] = round((last / value - 1) * 100, 2)
                row[f"{key}_{side}"] = round(value, 4)
                row[f"{key}_{side}_date"] = day.strftime("%Y-%m-%d")
    return row


def to_float_or_none(value) -> float | None:
    if value is None:
        return None
    value = float(value)
    return None if np.isnan(value) else value

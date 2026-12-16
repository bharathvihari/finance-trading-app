"""Fill trading days IB doesn't have with Yahoo Finance bars, scaled to IB's numbers.

IB and Yahoo adjust old prices for stock splits differently, so a Yahoo price is
not directly comparable to IB's. For each missing day we take the trading days
around it that both sources have, compute the median IB/Yahoo ratio for price
and for volume, and scale Yahoo's bar by those ratios. If the price ratio is
not steady (spread above ``max_factor_spread_pct``), the day is left blank.

Every filled bar is recorded in ``supplemental_bars.csv`` next to the catalog so
it is always clear which bars did not come from IB.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

import pandas as pd
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.objects import Price, Quantity

from .state import utc_now_iso
from .universe import UniverseInstrument

DAY_NS = 86_400_000_000_000

# IB index symbol -> Yahoo ticker
_YAHOO_INDEX = {"NDX": "^NDX", "SPX": "^GSPC", "INDU": "^DJI"}

YahooFetcher = Callable[[str, date, date], pd.DataFrame]


def yahoo_ticker(item: UniverseInstrument) -> str:
    if item.asset_class == "index":
        return _YAHOO_INDEX.get(item.ib_symbol, f"^{item.ib_symbol}")
    return item.symbol.replace(".", "-").replace(" ", "-")


def fetch_yahoo(ticker: str, start: date, end: date) -> pd.DataFrame:
    """Daily bars from Yahoo, split-adjusted but not dividend-adjusted.

    Returns a frame indexed by session date with open/high/low/close/volume columns.
    ``end`` is inclusive.
    """
    import yfinance as yf

    raw = yf.download(
        ticker,
        start=start.isoformat(),
        end=(end + timedelta(days=1)).isoformat(),
        progress=False,
        auto_adjust=False,
        actions=False,
    )
    if raw is None or raw.empty:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    frame = raw.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]].copy()
    frame.index = [pd.Timestamp(ix).date() for ix in frame.index]
    return frame


@dataclass
class FillResult:
    bars: list[Bar]
    records: list[dict]
    blank: dict[str, str]  # day -> reason it stayed blank


def build_fill_bars(
    item: UniverseInstrument,
    bar_type: BarType,
    missing_days: list[date],
    ib_frame: pd.DataFrame,
    yahoo_frame: pd.DataFrame,
    price_precision: int,
    size_precision: int,
    window_days: int = 30,
    max_factor_spread_pct: float = 3.0,
) -> FillResult:
    """Turn Yahoo rows into IB-scaled Nautilus bars for the missing days.

    ``ib_frame`` has columns timestamp/open/high/low/close/volume (stored IB bars).
    """
    ib = ib_frame.copy()
    ib["d"] = pd.to_datetime(ib["timestamp"], utc=True).dt.date
    ib = ib.set_index("d")

    bars: list[Bar] = []
    records: list[dict] = []
    blank: dict[str, str] = {}

    for day in missing_days:
        key = day.isoformat()
        if day not in yahoo_frame.index:
            blank[key] = "Yahoo has no bar for this day"
            continue
        y = yahoo_frame.loc[day]
        if float(y["volume"]) <= 0:
            blank[key] = "Yahoo shows no trading (zero volume)"
            continue

        lo, hi = day - timedelta(days=window_days), day + timedelta(days=window_days)
        common = [d for d in ib.index if lo <= d <= hi and d != day and d in yahoo_frame.index]
        if len(common) < 5:
            blank[key] = f"only {len(common)} nearby days in both sources to compare prices"
            continue
        ib_near = ib.loc[common]
        y_near = yahoo_frame.loc[common]
        price_ratio = (ib_near["close"].astype(float) / y_near["close"].astype(float)).dropna()
        spread_pct = (price_ratio.max() / price_ratio.min() - 1.0) * 100.0
        if spread_pct > max_factor_spread_pct:
            blank[key] = f"IB/Yahoo price ratio not steady nearby ({spread_pct:.1f}% spread)"
            continue
        price_factor = float(price_ratio.median())
        vol_ratio = (ib_near["volume"].astype(float) / y_near["volume"].astype(float).where(lambda s: s > 0)).dropna()
        volume_factor = float(vol_ratio.median()) if len(vol_ratio) else 1.0

        o, h, l, c = (round(float(y[f]) * price_factor, price_precision) for f in ("open", "high", "low", "close"))
        h = max(h, o, c, l)
        l = min(l, o, c, h)
        v = round(float(y["volume"]) * volume_factor, size_precision)

        ts_event = pd.Timestamp(day, tz="UTC").value
        bars.append(
            Bar(
                bar_type,
                Price(o, price_precision),
                Price(h, price_precision),
                Price(l, price_precision),
                Price(c, price_precision),
                Quantity(v, size_precision),
                ts_event,
                ts_event + DAY_NS - 1,
            )
        )
        records.append(
            {
                "instrument_id": item.instrument_id.value,
                "date": key,
                "source": "yahoo",
                "yahoo_ticker": yahoo_ticker(item),
                "yahoo_open": float(y["open"]),
                "yahoo_high": float(y["high"]),
                "yahoo_low": float(y["low"]),
                "yahoo_close": float(y["close"]),
                "yahoo_volume": float(y["volume"]),
                "price_factor": round(price_factor, 6),
                "volume_factor": round(volume_factor, 6),
                "factor_days_compared": len(common),
                "factor_spread_pct": round(spread_pct, 3),
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
                "added_utc": utc_now_iso(),
            }
        )
    return FillResult(bars=bars, records=records, blank=blank)


class SupplementalLog:
    """Append-only record of bars that came from a source other than IB."""

    FIELDS = [
        "instrument_id", "date", "source", "yahoo_ticker",
        "yahoo_open", "yahoo_high", "yahoo_low", "yahoo_close", "yahoo_volume",
        "price_factor", "volume_factor", "factor_days_compared", "factor_spread_pct",
        "open", "high", "low", "close", "volume", "added_utc",
    ]

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def append(self, records: list[dict]) -> None:
        if not records:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new_file = not self.path.exists()
        with self.path.open("a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=self.FIELDS)
            if new_file:
                writer.writeheader()
            writer.writerows(records)

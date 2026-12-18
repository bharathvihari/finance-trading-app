"""
Bar data reader for the API and workers.

Reads price bars from the NautilusTrader data catalog (data/nautilus_catalog),
the only price store. The catalog is written by apps/trading/data_sync (see
docs/data-sync/how-it-works.md and ADR-013); this module only reads it.

Lookup
------
The API addresses an instrument by (symbol, exchange, frequency), e.g.
("AAPL", "NASDAQ", "daily"). The catalog names each series by its Nautilus
bar type, e.g. "AAPL.NASDAQ-1-DAY-LAST-EXTERNAL". `resolve_bar_type` maps one
to the other by looking at the bar types actually stored:
    - share classes: "BRK.B" -> "BRK-B.NYSE-..."
    - indices are stored with a caret: "NDX" -> "^NDX.NASDAQ-..."
    - indices whose IB name differs (config `local_symbol`, e.g. INDU -> DJI)
      are looked up in config/nautilus_sync.yaml.

Timestamps
----------
The IB adapter stores a daily bar with ts_event = session date 00:00 UTC and
ts_init = the end of that day. The `timestamp` column returned here is ts_event,
so a daily bar's timestamp is its trading date.

Cache layer
-----------
If a RedisBarCache is injected, read() checks the cache first and populates it
on a miss. latest_price() is never cached.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)

COLUMNS = ["symbol", "exchange", "asset_class", "frequency",
           "timestamp", "open", "high", "low", "close", "volume"]

# API frequency name -> Nautilus bar specification (LAST = IB TRADES, unadjusted)
FREQUENCY_TO_BAR_SPEC = {
    "daily": "1-DAY-LAST",
    "1d": "1-DAY-LAST",
    "4h": "4-HOUR-LAST",
    "1h": "1-HOUR-LAST",
}


@lru_cache(maxsize=4)
def _catalog(path: str):
    from nautilus_trader.persistence.catalog import ParquetDataCatalog
    return ParquetDataCatalog(path)


@lru_cache(maxsize=4)
def _index_aliases(sync_config_path: str) -> dict[tuple[str, str], str]:
    """(SYMBOL, EXCHANGE) -> IB local symbol, for indices configured with one."""
    try:
        import yaml
        with open(sync_config_path, encoding="utf-8") as handle:
            raw = yaml.safe_load(handle) or {}
    except (OSError, ImportError) as exc:
        logger.debug("sync config not readable (%s); no index aliases", exc)
        return {}
    aliases: dict[tuple[str, str], str] = {}
    for entry in (raw.get("universe") or {}).get("indices") or []:
        local = str(entry.get("local_symbol") or "").strip().upper()
        if local:
            aliases[(str(entry["symbol"]).strip().upper(), str(entry["exchange"]).strip().upper())] = local
    return aliases


def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=COLUMNS)


class BarReader:
    """Reads bars from the Nautilus catalog. Holds no FastAPI dependencies."""

    def __init__(self, catalog_path: str, sync_config_path: str | None = None, cache=None) -> None:
        self._catalog_path = str(catalog_path)
        self._sync_config_path = sync_config_path
        self._cache = cache   # RedisBarCache | None

    # ------------------------------------------------------------------
    # Lookup
    # ------------------------------------------------------------------

    def stored_bar_types(self) -> list[str]:
        directory = Path(self._catalog_path) / "data" / "bar"
        if not directory.is_dir():
            return []
        return sorted(p.name for p in directory.iterdir() if p.is_dir())

    def resolve_bar_type(self, symbol: str, exchange: str, frequency: str = "daily") -> str | None:
        spec = FREQUENCY_TO_BAR_SPEC.get(frequency.lower())
        if spec is None:
            return None
        base = symbol.strip().upper().replace(".", "-").replace(" ", "-").replace("&", "_")   # "M&M" -> "M_M"
        venue = exchange.strip().upper()
        names = [base, f"^{base}"]
        if self._sync_config_path:
            local = _index_aliases(self._sync_config_path).get((symbol.strip().upper(), venue))
            if local:
                names.append(f"^{local}")
        stored = set(self.stored_bar_types())
        for name in names:
            candidate = f"{name}.{venue}-{spec}-EXTERNAL"
            if candidate in stored:
                return candidate
        return None

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    def read_bar_type(
        self,
        bar_type: str,
        start_utc: datetime | None = None,
        end_utc: datetime | None = None,
    ) -> pd.DataFrame:
        """timestamp/open/high/low/close/volume for one stored bar type, oldest first."""
        # The catalog filters on ts_init (end of the bar's day), so widen the query
        # by a day on each side and filter on ts_event afterwards.
        query_start = pd.Timestamp(start_utc) - pd.Timedelta(days=1) if start_utc else None
        query_end = pd.Timestamp(end_utc) + pd.Timedelta(days=1) if end_utc else None
        try:
            bars = _catalog(self._catalog_path).bars(
                bar_types=[bar_type], start=query_start, end=query_end
            )
        except Exception as exc:   # missing/corrupt files must not take the API down
            logger.warning("catalog read failed for %s: %s", bar_type, exc)
            return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume"])

        frame = pd.DataFrame(
            {
                "timestamp": pd.to_datetime([bar.ts_event for bar in bars], utc=True),
                "open": [bar.open.as_double() for bar in bars],
                "high": [bar.high.as_double() for bar in bars],
                "low": [bar.low.as_double() for bar in bars],
                "close": [bar.close.as_double() for bar in bars],
                "volume": [bar.volume.as_double() for bar in bars],
            }
        )
        if start_utc is not None:
            frame = frame[frame["timestamp"] >= pd.Timestamp(start_utc)]
        if end_utc is not None:
            frame = frame[frame["timestamp"] <= pd.Timestamp(end_utc)]
        return (
            frame.drop_duplicates(subset=["timestamp"], keep="last")
            .sort_values("timestamp")
            .reset_index(drop=True)
        )

    def read_bar_types(
        self,
        bar_types: list[str],
        start_utc: datetime | None = None,
    ) -> dict[str, pd.DataFrame]:
        """Several bar types in one catalog query: {bar_type: timestamp/open/high/low/close/volume}."""
        if not bar_types:
            return {}
        query_start = pd.Timestamp(start_utc) - pd.Timedelta(days=1) if start_utc else None
        try:
            bars = _catalog(self._catalog_path).bars(bar_types=list(bar_types), start=query_start)
        except Exception as exc:   # one bad file must not take the API down
            logger.warning("catalog bulk read failed (%s); reading one by one", exc)
            return {bt: self.read_bar_type(bt, start_utc, None) for bt in bar_types}
        columns: dict[str, dict[str, list]] = {}
        for bar in bars:
            col = columns.setdefault(str(bar.bar_type), {k: [] for k in
                                     ("timestamp", "open", "high", "low", "close", "volume")})
            col["timestamp"].append(bar.ts_event)
            col["open"].append(bar.open.as_double())
            col["high"].append(bar.high.as_double())
            col["low"].append(bar.low.as_double())
            col["close"].append(bar.close.as_double())
            col["volume"].append(bar.volume.as_double())
        out: dict[str, pd.DataFrame] = {}
        for bt in bar_types:
            col = columns.get(bt)
            if not col:
                out[bt] = pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume"])
                continue
            frame = pd.DataFrame(col)
            frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
            if start_utc is not None:
                frame = frame[frame["timestamp"] >= pd.Timestamp(start_utc)]
            out[bt] = (frame.drop_duplicates(subset=["timestamp"], keep="last")
                       .sort_values("timestamp").reset_index(drop=True))
        return out

    def last_bar_dates(self) -> dict[str, pd.Timestamp]:
        """Last stored trading date per bar type, from file intervals only (no data is read)."""
        catalog = _catalog(self._catalog_path)
        from nautilus_trader.model.data import Bar
        out: dict[str, pd.Timestamp] = {}
        for bt in self.stored_bar_types():
            try:
                intervals = catalog.get_intervals(Bar, bt)
            except Exception:
                continue
            if intervals:
                # File names use ts_init (end of the bar's day); the trading date is that day.
                out[bt] = pd.Timestamp(max(end for _, end in intervals), tz="UTC").normalize()
        return out

    def read(
        self,
        symbol: str,
        exchange: str,
        asset_class: str,
        frequency: str,
        start_utc: datetime | None = None,
        end_utc: datetime | None = None,
    ) -> pd.DataFrame:
        """
        Bars for one instrument and optional date range, oldest first, with columns
        symbol, exchange, asset_class, frequency, timestamp, open, high, low, close, volume.
        Empty DataFrame if the instrument is not in the catalog.
        """
        cache_key: str | None = None
        if self._cache is not None:
            from app.lib.cache import RedisBarCache
            cache_key = RedisBarCache.build_key(
                symbol, exchange, asset_class, frequency, start_utc, end_utc
            )
            cached = self._cache.get(cache_key)
            if cached is not None:
                logger.debug("cache hit: %s", cache_key)
                return cached

        bar_type = self.resolve_bar_type(symbol, exchange, frequency)
        if bar_type is None:
            return _empty()

        frame = self.read_bar_type(bar_type, start_utc, end_utc)
        if frame.empty:
            return _empty()
        frame.insert(0, "frequency", frequency)
        frame.insert(0, "asset_class", asset_class)
        frame.insert(0, "exchange", exchange)
        frame.insert(0, "symbol", symbol)
        frame = frame[COLUMNS]

        if self._cache is not None and cache_key:
            self._cache.set(cache_key, frame, end_utc)
        return frame

    def latest_price(
        self,
        symbol: str,
        exchange: str,
        asset_class: str,
        frequency: str = "daily",
    ) -> float | None:
        """Most recent close. Reads only the last 10 calendar days; never cached."""
        bar_type = self.resolve_bar_type(symbol, exchange, frequency)
        if bar_type is None:
            return None
        start = datetime.now(timezone.utc) - timedelta(days=10)
        frame = self.read_bar_type(bar_type, start, None)
        if frame.empty:
            return None
        return float(frame["close"].iloc[-1])

"""
The instrument list from config/nautilus_sync.yaml, as the API sees it.

Each instrument gets its catalog id, the name Nautilus stores it under:
    stocks   "AAPL.NASDAQ", "BRK-B.NYSE"   (a dot or space in the ticker becomes a dash)
    indices  "^NDX.NASDAQ", "^DJI.CME"     (caret; IB's local symbol when the config has one)
The same ids key data/nautilus_catalog/sync_state.json, so catalog, sync state and
corporate events (keyed by config symbol + exchange) can be joined.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache

import yaml


@dataclass(frozen=True)
class Instrument:
    id: str            # catalog id, e.g. "BRK-B.NYSE"
    symbol: str        # as written in the config, e.g. "BRK.B" (corporate events use this)
    exchange: str
    asset_class: str   # "equity" | "index" | "commodity" (spot gold) | "fx" (dollar-rupee)
    priority: bool
    currency: str = "USD"   # price currency: INR for the Indian list (ADR-020)
    yahoo: str = ""         # live-price tickers when not derived from the symbol (Indian indices, ADR-021)
    google: str = ""

    @property
    def label(self) -> str:
        return instrument_label(self.id)


MARKET_LABELS = {"XAUUSD.SPOT": "Gold spot (USD per ounce)", "USDINR.FX": "USD/INR (rupees per dollar)"}
MARKET_VENUES = ("SPOT", "FX")


def instrument_label(instrument_id: str) -> str:
    if instrument_id in MARKET_LABELS:
        return MARKET_LABELS[instrument_id]
    symbol, _, venue = instrument_id.rpartition(".")
    if symbol.startswith("^"):
        return f"{symbol[1:]} index ({venue})"
    if venue in INDIAN_VENUES:   # NSE symbols keep their dash ("BAJAJ-AUTO"); "_" is a stored "&" ("M_M")
        return f"{symbol.replace('_', '&')} ({venue})"
    return f"{symbol.replace('-', '.')} ({venue})"


def catalog_base(symbol: str) -> str:
    # "&" is stored as "_" (the catalog's queries cannot take "&"): NSE's "M&M" is "M_M.NSE"
    return symbol.strip().upper().replace(".", "-").replace(" ", "-").replace("&", "_")


INDIAN_VENUES = ("NSE", "BSE")


def _india_items(india: dict) -> list[Instrument]:
    """The `india` section (ADR-020), when enabled: NSE stocks "RELIANCE.NSE", indices "^NIFTY50.NSE", in INR."""
    if not india.get("enabled"):
        return []
    items: list[Instrument] = []
    equities = india.get("equities") or {}
    for key, priority in (("priority_symbols", True), ("symbols", False)):
        for symbol in equities.get(key) or []:
            sym = str(symbol).strip().upper()
            if sym:
                items.append(Instrument(f"{catalog_base(sym)}.NSE", sym, "NSE", "equity", priority, "INR"))
    for entry in india.get("indices") or []:
        sym = str(entry["symbol"]).strip().upper().replace(" ", "")
        venue = str(entry.get("exchange") or "NSE").strip().upper()
        items.append(Instrument(f"^{sym}.{venue}", sym, venue, "index", bool(entry.get("priority")), "INR",
                                str(entry.get("yahoo") or ""), str(entry.get("google") or "")))
    return items


def _market_items(markets: dict) -> list[Instrument]:
    """The `markets` section (ADR-022), when enabled: spot gold "XAUUSD.SPOT" and the rate "USDINR.FX"."""
    if not markets.get("enabled"):
        return []
    items: list[Instrument] = []
    if (markets.get("gold") or {}).get("enabled", True):
        items.append(Instrument("XAUUSD.SPOT", "XAUUSD", "SPOT", "commodity", True, "USD"))
    fx = markets.get("usdinr") or {}
    if fx.get("enabled", True):
        items.append(Instrument("USDINR.FX", "USDINR", "FX", "fx", True, "INR",
                                str(fx.get("yahoo") or "INR=X"), "CURRENCY:USDINR"))
    return items


def load_universe(config_path: str) -> list[Instrument]:
    """Priority instruments first, config order kept, duplicates dropped. [] if the file is unreadable."""
    try:
        mtime = os.path.getmtime(config_path)
    except OSError:
        return []
    return list(_load(config_path, mtime))


@lru_cache(maxsize=4)
def _load(config_path: str, _mtime: float) -> tuple[Instrument, ...]:
    with open(config_path, encoding="utf-8") as handle:
        raw_all = yaml.safe_load(handle) or {}
    raw = raw_all.get("universe") or {}
    items: list[Instrument] = []
    for exchange, lists in (raw.get("equities") or {}).items():
        venue = str(exchange).strip().upper()
        for key, priority in (("priority_symbols", True), ("symbols", False)):
            for symbol in (lists or {}).get(key) or []:
                sym = str(symbol).strip().upper()
                if sym:
                    items.append(Instrument(f"{catalog_base(sym)}.{venue}", sym, venue, "equity", priority))
    for entry in raw.get("indices") or []:
        sym = str(entry["symbol"]).strip().upper()
        venue = str(entry["exchange"]).strip().upper()
        local = str(entry.get("local_symbol") or "").strip().upper()
        items.append(Instrument(f"^{local or sym}.{venue}", sym, venue, "index", bool(entry.get("priority"))))
    items += _india_items(raw_all.get("india") or {})
    items += _market_items(raw_all.get("markets") or {})
    ordered = [i for i in items if i.priority] + [i for i in items if not i.priority]
    seen: dict[str, Instrument] = {}
    for item in ordered:
        seen.setdefault(item.id, item)
    return tuple(seen.values())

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
    asset_class: str   # "equity" | "index"
    priority: bool

    @property
    def label(self) -> str:
        return instrument_label(self.id)


def instrument_label(instrument_id: str) -> str:
    symbol, _, venue = instrument_id.rpartition(".")
    if symbol.startswith("^"):
        return f"{symbol[1:]} index ({venue})"
    return f"{symbol.replace('-', '.')} ({venue})"


def catalog_base(symbol: str) -> str:
    return symbol.strip().upper().replace(".", "-").replace(" ", "-")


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
        raw = (yaml.safe_load(handle) or {}).get("universe") or {}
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
    ordered = [i for i in items if i.priority] + [i for i in items if not i.priority]
    seen: dict[str, Instrument] = {}
    for item in ordered:
        seen.setdefault(item.id, item)
    return tuple(seen.values())

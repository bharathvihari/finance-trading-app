"""
Broker importers for the trade history (ADR-018).

  ibkr_flex       IBKR Flex Query statement (web service or saved XML file): trades + open positions
  ibkr_positions  IBKR live positions through NautilusTrader's IB client (IB Gateway / TWS)
  etoro           eToro account statement (.xlsx downloaded from eToro)

Each returns plain dicts: trades as app/lib/trade_store.insert_trades() takes them,
positions as replace_broker_positions() takes them.
"""
from __future__ import annotations


def exchange_lookup(universe) -> dict[str, str]:
    """SYMBOL -> exchange from the stock list in config/nautilus_sync.yaml (stocks only)."""
    found: dict[str, str] = {}
    for item in universe:
        if getattr(item, "asset_class", "equity") == "equity":
            found.setdefault(item.symbol.upper(), item.exchange.upper())
    return found


def normalize_symbol(symbol: str) -> str:
    """Broker spellings to the stock list's: 'BRK B' / 'BRK-B' -> 'BRK.B'."""
    sym = symbol.strip().upper()
    if " " in sym:
        sym = sym.replace(" ", ".")
    if "-" in sym and len(sym.split("-")[-1]) == 1:
        sym = sym.replace("-", ".")
    return sym

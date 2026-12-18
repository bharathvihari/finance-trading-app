"""NautilusTrader instrument definitions for the series not synced through IBKR's contract details.

The IBKR sync writes each US instrument's definition (currency, exchange, price decimals) from IBKR's
contract details. Indian stocks and indices (ADR-020), spot gold and the dollar-rupee rate (ADR-022) come
from other sources, so their definitions are built here and written next to their bars. A NautilusTrader
backtest needs both: the bars and the instrument they belong to.

    Indian stock   Equity           "RELIANCE.NSE"   INR, 2 decimals, lot 1
    Indian index   IndexInstrument  "^NIFTY50.NSE"   INR, 2 decimals
    Spot gold      CurrencyPair     "XAUUSD.SPOT"    XAU/USD, 2 decimals (ounces in 0.01)
    Dollar-rupee   CurrencyPair     "USDINR.FX"      USD/INR, 4 decimals
"""
from __future__ import annotations

from nautilus_trader.model.currencies import INR, USD, XAU
from nautilus_trader.model.identifiers import InstrumentId, Symbol
from nautilus_trader.model.instruments import CurrencyPair, Equity, IndexInstrument, Instrument
from nautilus_trader.model.objects import Price, Quantity

from .catalog_store import CatalogStore


def india_definition(instrument_id: str, symbol: str, asset_class: str) -> Instrument:
    iid = InstrumentId.from_str(instrument_id)
    if asset_class == "index":
        return IndexInstrument(iid, Symbol(symbol), INR, 2, 0, Price(0.01, 2), Quantity(1, 0), 0, 0)
    return Equity(iid, Symbol(symbol), INR, 2, Price(0.01, 2), Quantity(1, 0), 0, 0)


def gold_definition(instrument_id: str = "XAUUSD.SPOT") -> Instrument:
    return CurrencyPair(InstrumentId.from_str(instrument_id), Symbol("XAU/USD"), XAU, USD, 2, 2,
                        Price(0.01, 2), Quantity(0.01, 2), 0, 0)


def usdinr_definition(instrument_id: str = "USDINR.FX") -> Instrument:
    return CurrencyPair(InstrumentId.from_str(instrument_id), Symbol("USD/INR"), USD, INR, 4, 0,
                        Price(0.0001, 4), Quantity(1, 0), 0, 0)


def ensure_definitions(store: CatalogStore, instruments: list[Instrument]) -> int:
    """Write the definitions the catalog does not have yet. Returns how many were written."""
    return store.write_instruments(instruments)

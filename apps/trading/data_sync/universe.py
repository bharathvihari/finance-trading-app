"""Universe of instruments to sync, expressed as IB contracts and Nautilus identifiers."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from nautilus_trader.adapters.interactive_brokers.common import IBContract
from nautilus_trader.adapters.interactive_brokers.config import SymbologyMethod
from nautilus_trader.adapters.interactive_brokers.parsing.instruments import (
    ib_contract_to_instrument_id,
)
from nautilus_trader.model.data import BarSpecification, BarType
from nautilus_trader.model.enums import AggregationSource
from nautilus_trader.model.identifiers import InstrumentId

from .config import UniverseConfig

AssetClass = Literal["equity", "index"]


def to_ib_symbol(symbol: str) -> str:
    """Map a ticker as written in config to IB's symbol spelling.

    IB writes share classes with a space ("BRK B"), most data vendors with a dot
    ("BRK.B"). Nautilus then renders the space as a dash in the instrument id
    ("BRK-B.NYSE").
    """
    return symbol.strip().upper().replace(".", " ")


@dataclass(frozen=True)
class UniverseInstrument:
    symbol: str
    exchange: str
    asset_class: AssetClass
    priority: bool = False
    currency: str = "USD"
    local_symbol: str = ""

    @property
    def ib_symbol(self) -> str:
        return to_ib_symbol(self.symbol)

    def to_ib_contract(self) -> IBContract:
        if self.asset_class == "equity":
            return IBContract(
                secType="STK",
                symbol=self.ib_symbol,
                exchange="SMART",
                primaryExchange=self.exchange,
                currency=self.currency,
            )
        return IBContract(
            secType="IND",
            symbol=self.ib_symbol,
            localSymbol=self.local_symbol,
            exchange=self.exchange,
            currency=self.currency,
        )

    @property
    def venue(self) -> str:
        # Mirrors InteractiveBrokersInstrumentProvider.determine_venue_from_contract
        # with convert_exchange_to_mic_venue=False.
        contract = self.to_ib_contract()
        return contract.primaryExchange if contract.exchange == "SMART" else contract.exchange

    @property
    def instrument_id(self) -> InstrumentId:
        return ib_contract_to_instrument_id(
            self.to_ib_contract(),
            self.venue,
            SymbologyMethod.IB_SIMPLIFIED,
        )

    def bar_type(self, bar_spec: str) -> BarType:
        return BarType(
            self.instrument_id,
            BarSpecification.from_str(bar_spec),
            AggregationSource.EXTERNAL,
        )


def build_universe(config: UniverseConfig) -> list[UniverseInstrument]:
    """Priority instruments first, then the rest; de-duplicated; config order preserved."""
    seen: dict[tuple[str, str, str], UniverseInstrument] = {}

    def add(item: UniverseInstrument) -> None:
        key = (item.asset_class, item.exchange.upper(), item.ib_symbol)
        existing = seen.get(key)
        if existing is None:
            seen[key] = item
        elif item.priority and not existing.priority:
            seen[key] = item

    for exchange, equities in config.equities.items():
        for symbol in equities.priority_symbols:
            if symbol and str(symbol).strip():
                add(UniverseInstrument(str(symbol).strip().upper(), exchange.upper(), "equity", True))
        for symbol in equities.symbols:
            if symbol and str(symbol).strip():
                add(UniverseInstrument(str(symbol).strip().upper(), exchange.upper(), "equity", False))

    for index in config.indices:
        add(
            UniverseInstrument(
                index.symbol.strip().upper(),
                index.exchange.upper(),
                "index",
                index.priority,
                index.currency,
                index.local_symbol.strip().upper(),
            )
        )

    items = list(seen.values())
    priority = [item for item in items if item.priority]
    rest = [item for item in items if not item.priority]
    return [*priority, *rest]


def filter_universe(universe: list[UniverseInstrument], symbols: list[str] | None) -> list[UniverseInstrument]:
    """Keep only the given symbols (config spelling or Nautilus id, case-insensitive)."""
    if not symbols:
        return universe
    wanted = {s.strip().upper() for s in symbols if s.strip()}
    out = []
    for item in universe:
        candidates = {item.symbol.upper(), item.ib_symbol, item.instrument_id.value.upper()}
        if candidates & wanted:
            out.append(item)
    return out

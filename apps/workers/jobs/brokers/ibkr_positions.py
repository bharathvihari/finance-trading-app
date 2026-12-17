"""
IBKR live positions through NautilusTrader's Interactive Brokers client.

Uses the same IB Gateway / TWS connection settings as the price sync
(config/nautilus_sync.yaml `tws:`), with its own client id (sync client id + 1)
so it never clashes with a running sync. Asks IB for the open positions of every
account the login manages (reqPositions); quantities and IB's average cost per share
(commissions included) go to the broker_positions table, where the portfolio
widget compares them with the trade history.

IB's API only returns today's executions, so the trade history itself comes from
the Flex statement (ibkr_flex.py).
"""
from __future__ import annotations

import asyncio

from jobs.brokers import normalize_symbol

STOCK_TYPES = {"STK"}


async def fetch_positions(tws, exchanges: dict[str, str], timeout_seconds: float = 60.0) -> list[dict]:
    """[{account_ref, symbol, exchange, currency, quantity, avg_cost}] for stocks; `tws` is the sync's TwsConfig."""
    from ibapi.common import MarketDataTypeEnum
    from nautilus_trader.adapters.interactive_brokers.historical.client import HistoricInteractiveBrokersClient

    client = HistoricInteractiveBrokersClient(
        host=tws.host, port=tws.port, client_id=tws.client_id + 1,
        market_data_type=getattr(MarketDataTypeEnum, tws.market_data_type),
        log_level=tws.nautilus_log_level,
    )
    try:
        await asyncio.wait_for(client.connect(), timeout=tws.connect_timeout_seconds)
        inner = client._client
        out: list[dict] = []
        for account in sorted(inner.accounts()):
            found = await asyncio.wait_for(inner.get_positions(account), timeout=timeout_seconds) or []
            out += positions_from_ib(found, exchanges)
        return out
    finally:
        inner = getattr(client, "_client", None)
        if inner is not None and hasattr(inner, "stop"):
            inner.stop()
        await asyncio.sleep(0.5)


def positions_from_ib(found, exchanges: dict[str, str]) -> list[dict]:
    """Nautilus IBPosition tuples (account_id, contract, quantity, avg_cost) -> position dicts, stocks only."""
    out = []
    for pos in found:
        contract = pos.contract
        if (contract.secType or "").upper() not in STOCK_TYPES or not pos.quantity:
            continue
        symbol = normalize_symbol(contract.localSymbol or contract.symbol)
        out.append({"account_ref": pos.account_id, "symbol": symbol,
                    "exchange": (exchanges.get(symbol) or contract.primaryExchange or "").upper(),
                    "currency": (contract.currency or "USD").upper(), "quantity": float(pos.quantity),
                    "avg_cost": float(pos.avg_cost) if pos.avg_cost else None})
    return out

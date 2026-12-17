"""
Trade history maths (ADR-018): holdings, average cost, realized profit, and
the portfolio's value day by day, worked out from the `trades` table.

Trades are stored as executed. Before any maths they are put on today's share
basis with the split events of ADR-017 (3 shares bought before a 2:1 split count
as 6 at half the price), the same basis as the split-adjusted closes they are
valued with. Cash dividends are not counted yet.

Cost method: average cost. A buy adds its amount plus fees to the cost; a sell
takes out quantity x average cost, and realized profit = proceeds - fees - that cost.
Selling more than is held is allowed (the quantity goes below zero) and reported.

A trade is a dict with: symbol, exchange, currency, side ("BUY"/"SELL"), quantity,
price, fees, traded_at (datetime), and optionally source, portfolio, external_id.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

import pandas as pd

Key = tuple[str, str, str]   # (SYMBOL, EXCHANGE, CURRENCY)


def trade_key(trade: dict) -> Key:
    return (trade["symbol"].upper(), (trade.get("exchange") or "").upper(), (trade.get("currency") or "USD").upper())


def trade_day(trade: dict) -> date:
    ts = trade["traded_at"]
    return ts.date() if isinstance(ts, datetime) else pd.Timestamp(ts).date()


def split_factor(day: date, splits: list[tuple[date, float]]) -> float:
    """Shares held on `day` become this many times as many by today (splits after `day`)."""
    factor = 1.0
    for split_day, ratio in splits:
        if split_day > day and ratio and ratio > 0:
            factor *= ratio
    return factor


@dataclass
class Holding:
    symbol: str
    exchange: str
    currency: str
    quantity: float = 0.0
    cost: float = 0.0            # average-cost basis of what is held, fees included
    realized: float = 0.0
    bought: float = 0.0          # money paid for buys, fees included
    sold: float = 0.0            # money received for sells, after fees
    fees: float = 0.0
    trades: int = 0
    first_trade: date | None = None
    last_trade: date | None = None
    oversold: bool = False
    portfolios: set = field(default_factory=set)

    @property
    def avg_cost(self) -> float | None:
        return self.cost / self.quantity if self.quantity > 1e-9 else None


def replay(trades: list[dict], splits_for=None) -> tuple[dict[Key, Holding], list[dict]]:
    """
    Run the trades in time order. `splits_for(symbol, exchange)` -> [(date, ratio)] (may be None).
    Returns (holdings by key, trades annotated with adj_quantity, adj_price, amount, realized,
    quantity_after and avg_cost_after, oldest first).
    """
    holdings: dict[Key, Holding] = {}
    annotated: list[dict] = []
    for t in sorted(trades, key=lambda t: (pd.Timestamp(t["traded_at"]), t.get("external_id") or "")):
        key = trade_key(t)
        h = holdings.get(key) or holdings.setdefault(key, Holding(*key))
        day = trade_day(t)
        factor = split_factor(day, splits_for(key[0], key[1]) if splits_for else [])
        qty, price, fees = float(t["quantity"]), float(t["price"]), float(t.get("fees") or 0.0)
        adj_qty, amount = qty * factor, qty * price
        realized = None
        if t["side"].upper() == "BUY":
            h.cost += amount + fees
            h.quantity += adj_qty
            h.bought += amount + fees
        else:
            held = max(h.quantity, 0.0)
            avg = h.cost / held if held > 1e-9 else 0.0
            matched = min(adj_qty, held)
            if adj_qty > held + 1e-9:
                h.oversold = True
            realized = amount - fees - matched * avg
            h.cost -= matched * avg
            h.quantity -= adj_qty
            h.realized += realized
            h.sold += amount - fees
        if abs(h.quantity) < 1e-9:
            h.quantity, h.cost = 0.0, 0.0
        h.fees += fees
        h.trades += 1
        h.first_trade = h.first_trade or day
        h.last_trade = day
        if t.get("portfolio"):
            h.portfolios.add(t["portfolio"])
        annotated.append({
            **t, "date": day.isoformat(), "side": t["side"].upper(), "symbol": key[0], "exchange": key[1],
            "currency": key[2], "quantity": qty, "price": price, "fees": fees, "amount": amount,
            "adj_quantity": adj_qty, "adj_price": price / factor, "split_factor": factor,
            "realized": realized, "quantity_after": h.quantity, "avg_cost_after": h.avg_cost,
        })
    return holdings, annotated


def as_positions(holdings: dict[Key, Holding]) -> list[dict]:
    """Held quantities as the lots app/lib/portfolio_view.holdings() expects (one lot per key)."""
    return [{"symbol": h.symbol, "exchange": h.exchange, "asset_class": "equity", "quantity": h.quantity,
             "cost_basis": h.avg_cost or 0.0, "currency": h.currency,
             "portfolio": ", ".join(sorted(h.portfolios))}
            for h in holdings.values() if h.quantity > 1e-9]


def daily_history(annotated: list[dict], closes: dict[Key, pd.Series]) -> pd.DataFrame:
    """
    Day by day from the first trade: market value, net money put in (buys - sells), profit
    (value - net put in), buy and sell amounts that day, realized profit so far, and how many
    held instruments had no price that day.

    `closes`: key -> split-adjusted daily closes indexed by tz-naive dates. Trade days that are
    not trading days count on the next trading day (the last one if after all prices).
    """
    columns = ["value", "invested", "pnl", "buys", "sells", "realized", "unpriced"]
    if not annotated:
        return pd.DataFrame(columns=columns)
    first = pd.Timestamp(min(t["date"] for t in annotated))
    dates = pd.DatetimeIndex(sorted({d for s in closes.values() for d in s.index if d >= first}))
    trade_dates = pd.DatetimeIndex(sorted({pd.Timestamp(t["date"]) for t in annotated}))
    if dates.empty:
        dates = trade_dates
    elif trade_dates.max() > dates.max():
        dates = dates.append(pd.DatetimeIndex([d for d in trade_dates if d > dates.max()])).sort_values()

    def snap(day: str) -> pd.Timestamp:
        pos = min(dates.searchsorted(pd.Timestamp(day)), len(dates) - 1)
        return dates[pos]

    flows = pd.DataFrame(0.0, index=dates, columns=["buys", "sells", "realized"])
    qty_moves: dict[Key, pd.Series] = {}
    for t in annotated:
        day = snap(t["date"])
        key = (t["symbol"], t["exchange"], t["currency"])
        moves = qty_moves.setdefault(key, pd.Series(0.0, index=dates))
        if t["side"] == "BUY":
            moves[day] += t["adj_quantity"]
            flows.loc[day, "buys"] += t["amount"] + t["fees"]
        else:
            moves[day] -= t["adj_quantity"]
            flows.loc[day, "sells"] += t["amount"] - t["fees"]
            flows.loc[day, "realized"] += t["realized"] or 0.0

    value = pd.Series(0.0, index=dates)
    unpriced = pd.Series(0, index=dates)
    for key, moves in qty_moves.items():
        held = moves.cumsum().round(9)
        price = closes.get(key)
        price = price.reindex(dates.union(price.index)).ffill().reindex(dates) if price is not None \
            else pd.Series(float("nan"), index=dates)
        part = held * price
        unpriced += ((held.abs() > 1e-9) & part.isna()).astype(int)
        value += part.fillna(0.0)

    invested = (flows["buys"] - flows["sells"]).cumsum()
    out = pd.DataFrame({"value": value, "invested": invested, "pnl": value - invested,
                        "buys": flows["buys"], "sells": flows["sells"],
                        "realized": flows["realized"].cumsum(), "unpriced": unpriced})
    return out[columns]

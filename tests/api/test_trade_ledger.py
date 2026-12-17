"""Trade history maths: average cost, realized profit, splits, day-by-day value."""
from datetime import date, datetime, timezone

import pandas as pd
import pytest

from app.lib import trade_ledger as tl


def trade(side, qty, price, day, fees=0.0, symbol="AAPL", exchange="NASDAQ"):
    return {"symbol": symbol, "exchange": exchange, "currency": "USD", "side": side, "quantity": qty,
            "price": price, "fees": fees, "traded_at": datetime.fromisoformat(day).replace(tzinfo=timezone.utc),
            "portfolio": "Main"}


SPLITS = {("AAPL", "NASDAQ"): [(date(2023, 6, 1), 2.0)]}


def splits_for(symbol, exchange):
    return SPLITS.get((symbol, exchange), [])


def test_average_cost_realized_and_split_basis() -> None:
    trades = [trade("SELL", 6, 72, "2023-08-01", fees=1),            # out of order on purpose
              trade("BUY", 10, 100, "2023-03-01", fees=1),            # before the 2:1 split: 20 shares today
              trade("BUY", 5, 70, "2023-07-01")]
    held, annotated = tl.replay(trades, splits_for)
    h = held[("AAPL", "NASDAQ", "USD")]
    assert [t["side"] for t in annotated] == ["BUY", "BUY", "SELL"]
    assert annotated[0]["adj_quantity"] == 20 and annotated[0]["adj_price"] == 50
    assert h.quantity == pytest.approx(19)
    avg = 1351 / 25
    assert annotated[2]["realized"] == pytest.approx(6 * 72 - 1 - 6 * avg)
    assert h.cost == pytest.approx(1351 - 6 * avg)
    assert h.bought == pytest.approx(1351) and h.sold == pytest.approx(431)
    assert h.avg_cost == pytest.approx(avg) and not h.oversold
    lots = tl.as_positions(held)
    assert lots == [{"symbol": "AAPL", "exchange": "NASDAQ", "asset_class": "equity", "quantity": pytest.approx(19),
                     "cost_basis": pytest.approx(avg), "currency": "USD", "portfolio": "Main"}]


def test_selling_everything_and_overselling() -> None:
    held, _ = tl.replay([trade("BUY", 3, 10, "2024-01-02"), trade("SELL", 3, 12, "2024-01-03")])
    h = held[("AAPL", "NASDAQ", "USD")]
    assert h.quantity == 0 and h.cost == 0 and h.realized == pytest.approx(6) and tl.as_positions(held) == []
    held, _ = tl.replay([trade("BUY", 1, 10, "2024-01-02"), trade("SELL", 2, 12, "2024-01-03")])
    assert held[("AAPL", "NASDAQ", "USD")].oversold


def test_daily_history_values_and_cash_flows() -> None:
    days = pd.date_range("2024-01-02", periods=5, freq="D")
    closes = {("AAPL", "NASDAQ", "USD"): pd.Series([10.0, 11.0, 12.0, 13.0, 14.0], index=days)}
    _, annotated = tl.replay([trade("BUY", 10, 10, "2024-01-01"),      # a holiday: counts on Jan 2
                              trade("SELL", 4, 12, "2024-01-04", fees=1),
                              trade("BUY", 1, 5, "2024-01-05", symbol="ZZZZ")])
    hist = tl.daily_history(annotated, closes)
    assert list(hist.index) == list(days)
    assert hist.loc["2024-01-02", "value"] == pytest.approx(100) and hist.loc["2024-01-02", "buys"] == 100
    assert hist.loc["2024-01-04", "value"] == pytest.approx(6 * 12)
    assert hist.loc["2024-01-04", "sells"] == pytest.approx(47)
    assert hist.loc["2024-01-04", "invested"] == pytest.approx(53)
    assert hist.loc["2024-01-04", "realized"] == pytest.approx(47 - 40)
    assert hist.loc["2024-01-05", "unpriced"] == 1                  # ZZZZ has no prices
    assert hist.loc["2024-01-06", "pnl"] == pytest.approx(6 * 14 - 58)
    assert tl.daily_history([], closes).empty

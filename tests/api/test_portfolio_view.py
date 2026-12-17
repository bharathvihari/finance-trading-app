"""Portfolio holdings: lots combined, value, profit/loss, day change, weights."""
import pytest

from app.lib.portfolio_view import holdings


def lot(symbol, qty, cost, portfolio="Main", exchange="NASDAQ", currency="USD"):
    return {"symbol": symbol, "exchange": exchange, "asset_class": "equity", "quantity": qty,
            "cost_basis": cost, "currency": currency, "portfolio": portfolio}


def test_lots_are_combined_and_valued() -> None:
    positions = [lot("AAPL", 10, 100.0), lot("AAPL", 10, 200.0, "Paper"), lot("MSFT", 5, 300.0)]
    prices = {("AAPL", "NASDAQ"): (180.0, 170.0, "2026-12-16"), ("MSFT", "NASDAQ"): (400.0, 400.0, "2026-12-16")}
    rows, totals = holdings(positions, prices)
    aapl = next(r for r in rows if r["symbol"] == "AAPL")
    assert aapl["quantity"] == 20 and aapl["avg_cost"] == 150.0
    assert aapl["market_value"] == 3600.0 and aapl["unrealized_pnl"] == 600.0 and aapl["unrealized_pct"] == 20.0
    assert aapl["day_pnl"] == 200.0 and aapl["portfolios"] == "Main, Paper"
    assert totals["market_value"] == 5600.0 and totals["unrealized_pnl"] == 1100.0
    assert totals["day_pnl"] == 200.0 and totals["day_pct"] == pytest.approx(3.7, abs=0.01)
    assert sum(r["weight_pct"] for r in rows) == pytest.approx(100.0, abs=0.01)
    assert rows[0]["symbol"] == "AAPL"                     # biggest position first


def test_unpriced_and_mixed_currencies() -> None:
    rows, totals = holdings([lot("AAPL", 1, 1.0), lot("SAP", 1, 1.0, exchange="IBIS", currency="EUR")],
                            {("AAPL", "NASDAQ"): (2.0, None, "2026-12-16")})
    assert totals["unpriced"] == 1 and totals["mixed_currencies"]
    assert next(r for r in rows if r["symbol"] == "SAP")["market_value"] is None

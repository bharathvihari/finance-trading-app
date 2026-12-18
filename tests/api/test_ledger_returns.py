"""Ledger (double entry), currency conversion and XIRR (ADR-023)."""
from datetime import date, datetime, timezone

import pandas as pd
import pytest

from app.lib import ledger as lg
from app.lib import returns as rt
from app.lib.fx import AED_PER_USD, Fx


def accounts_for(person="Me"):
    accts = {}

    def add(aid, name, kind, ccy=None, group=None, portfolio=None):
        accts[aid] = lg.Account(aid, person, f"{person}:{name}", kind, ccy, group, portfolio)

    for i, (suffix, kind) in enumerate(lg.STANDARD_ACCOUNTS):
        add(f"{person}-std-{i}", suffix, kind)
    add(f"{person}-adcb", "Bank:ADCB", "bank", "AED")
    add(f"{person}-ib-cash", "IBKR:Cash USD", "cash", "USD", "IBKR")
    add(f"{person}-ib-transit", "IBKR:In transit USD", "transit", "USD", "IBKR")
    add(f"{person}-ib-hold", "IBKR:Holdings", "holdings", None, "IBKR", f"{person}-p-ibkr")
    add(f"{person}-et-cash", "eToro:Cash USD", "cash", "USD", "eToro")
    return accts


def std(accts, person, suffix):
    return lg.person_account(accts, person, suffix)


def trade(side, qty, price, day, fees=0.0, symbol="AAPL", exchange="NASDAQ", portfolio_id="Me-p-ibkr", tid=None,
          currency="USD"):
    return {"id": tid or f"{symbol}-{day}-{side}", "portfolio_id": portfolio_id, "portfolio": "IBKR",
            "symbol": symbol, "exchange": exchange, "currency": currency, "side": side, "quantity": qty,
            "price": price, "fees": fees, "source": "ibkr",
            "traded_at": datetime.fromisoformat(day).replace(tzinfo=timezone.utc)}


# ------------------------------------------------------------------------------------------------

def test_fx_peg_and_rupee_series() -> None:
    fx = Fx(pd.Series([83.0, 84.0], index=pd.to_datetime(["2024-01-02", "2024-01-05"])))
    assert fx.convert(AED_PER_USD, "AED", "USD", date(2020, 1, 1)) == pytest.approx(1.0)
    assert fx.per_usd("INR", date(2024, 1, 1)) is None                  # before the first stored rate
    assert fx.per_usd("INR", date(2024, 1, 4)) == 83.0                   # the last rate before the day
    assert fx.convert(840, "INR", "USD", date(2024, 1, 9)) == pytest.approx(10.0)
    assert fx.convert(1, "USD", "EUR", date(2024, 1, 9)) is None


def test_entries_must_balance_and_keep_people_apart() -> None:
    accts = accounts_for() | accounts_for("Wife")
    fx = Fx()
    ok = lg.Entry("e1", date(2024, 1, 1), "money_in", "Salary",
                  [lg.Line("Me-adcb", 100, "AED"), lg.Line(std(accts, "Me", "Equity:Money from outside").id, -100, "AED")])
    lg.validate_entry(ok, accts, fx)
    bad = lg.Entry("e2", date(2024, 1, 1), "money_in", "", [lg.Line("Me-adcb", 100, "AED"),
                                                           lg.Line(std(accts, "Me", "Equity:Money from outside").id, -90, "AED")])
    with pytest.raises(lg.LedgerError, match="add up to"):
        lg.validate_entry(bad, accts, fx)
    mixed = lg.Entry("e3", date(2024, 1, 1), "transfer", "", [lg.Line("Me-adcb", -100, "AED"),
                                                             lg.Line("Wife-adcb", 100, "AED")])
    with pytest.raises(lg.LedgerError, match="mix people"):
        lg.validate_entry(mixed, accts, fx)
    wrong_ccy = lg.Entry("e4", date(2024, 1, 1), "other", "", [lg.Line("Me-adcb", 1, "USD"),
                                                              lg.Line("Me-ib-cash", -1, "USD")])
    with pytest.raises(lg.LedgerError, match="holds AED"):
        lg.validate_entry(wrong_ccy, accts, fx)


def test_transfer_books_the_cost_against_the_market_rate() -> None:
    accts, fx = accounts_for(), Fx()
    entry = lg.move_entry("t1", date(2024, 1, 3), "transfer", "ADCB to IBKR", accts["Me-adcb"], 3700,
                          accts["Me-ib-transit"], 1000, std(accts, "Me", "Expenses:Transfer costs"), fx)
    lg.validate_entry(entry, accts, fx)
    cost = [line for line in entry.lines if line.account_id == std(accts, "Me", "Expenses:Transfer costs").id]
    assert cost[0].amount == pytest.approx(3700 - 1000 * AED_PER_USD) and cost[0].currency == "AED"


def scenario():
    """Me: ADCB opens at 0, salary in, 36,725 AED sent to IBKR (9,990 USD arrive), a buy, a dividend and its tax."""
    accts, fx = accounts_for(), Fx()
    equity = std(accts, "Me", "Equity:Opening balances")
    entries = [
        lg.opening_entry("o1", date(2024, 1, 1), accts["Me-adcb"], 0, equity),
        lg.opening_entry("o2", date(2024, 1, 1), accts["Me-ib-cash"], 0, equity),
        lg.Entry("m1", date(2024, 1, 2), "money_in", "Salary",
                 [lg.Line("Me-adcb", 40000, "AED"), lg.Line(std(accts, "Me", "Equity:Money from outside").id, -40000, "AED")]),
        lg.move_entry("t1", date(2024, 1, 3), "transfer", "ADCB to IBKR", accts["Me-adcb"], 36725,
                      accts["Me-ib-transit"], 9990, std(accts, "Me", "Expenses:Transfer costs"), fx),
    ]
    broker, problems = lg.broker_cash_entries([
        {"day": date(2024, 1, 5), "kind": "deposit", "amount": 9990, "currency": "USD", "external_id": "d1",
         "source": "ibkr", "description": "Deposit"},
        {"day": date(2024, 6, 1), "kind": "dividend", "amount": 10, "currency": "USD", "external_id": "v1",
         "source": "ibkr", "symbol": "AAPL", "exchange": "NASDAQ"},
        {"day": date(2024, 6, 1), "kind": "tax", "amount": -3, "currency": "USD", "external_id": "w1",
         "source": "ibkr", "symbol": "AAPL"},
    ], accts, "Me", "IBKR")
    assert not problems
    entries += broker
    trades = [trade("BUY", 10, 100, "2024-01-10", fees=1)]
    booked, issues, annotated = lg.book_trades(accts, trades)
    assert not issues
    entries += booked
    for e in entries:
        lg.validate_entry(e, accts, fx)
    return accts, fx, entries, annotated


def test_cash_account_history_and_balances() -> None:
    accts, fx, entries, _ = scenario()
    rows = lg.account_history(entries, "Me-ib-cash")
    assert [r["kind"] for r in rows] == ["opening", "deposit", "trade", "dividend", "tax"]
    assert rows[-1]["balance"] == pytest.approx(9990 - 1001 + 10 - 3)
    totals = lg.balances(entries)
    assert totals[("Me-adcb", "AED")] == pytest.approx(40000 - 36725)
    assert totals[("Me-ib-transit", "USD")] == pytest.approx(0)
    assert totals[("Me-ib-hold", "USD")] == pytest.approx(1001)
    checks = lg.check_balances(entries, accts, [
        {"account_id": "Me-ib-cash", "as_of": date(2024, 6, 30), "amount": 8996.0, "currency": "USD"},
        {"account_id": "Me-ib-cash", "as_of": date(2024, 1, 31), "amount": 9000.0, "currency": "USD"}])
    assert [c["status"] for c in checks] == ["ok", "check"] and checks[1]["difference"] == pytest.approx(-11)


def test_account_return_counts_the_bank_side_of_each_transfer() -> None:
    accts, fx, entries, _ = scenario()
    inside = lg.group_accounts(accts, person="Me", group="IBKR")
    flows = lg.external_flows(entries, accts, inside)
    assert flows == [(date(2024, 1, 1), 0.0, "USD"), (date(2024, 1, 3), -36725.0, "AED")]   # broker deposit is inside
    end = date(2025, 1, 10)
    result = rt.money_result("IBKR", entries, accts, inside, [(10 * 120.0, "USD")], end, fx, "USD")
    assert result.put_in == pytest.approx(10000)                      # 36,725 AED at the peg
    assert result.value == pytest.approx(8996 + 1200)
    assert result.profit == pytest.approx(196)
    assert result.dividends == pytest.approx(10)
    row = result.row()
    assert row["transfer_costs"] == pytest.approx(10.0)               # 36.725 AED = 10 USD
    assert row["tax_withheld"] == pytest.approx(3.0) and row["first"] == "2024-01-03"   # the 0 opening is no flow
    expected = (10196 / 10000) ** (365 / (end - date(2024, 1, 3)).days) - 1
    assert result.xirr == pytest.approx(expected, rel=1e-4)
    aed = rt.money_result("IBKR", entries, accts, inside, [(1200.0, "USD")], end, fx, "AED")
    assert aed.put_in == pytest.approx(36725) and aed.xirr == pytest.approx(result.xirr, rel=1e-6)


def test_trades_without_a_cash_account_are_reported() -> None:
    accts = accounts_for()
    _, issues, _ = lg.book_trades(accts, [trade("BUY", 1, 10, "2024-01-10", currency="INR")])
    assert issues and "no INR cash account" in issues[0]


def test_xirr_edge_cases() -> None:
    assert rt.xirr([(date(2024, 1, 1), -100)]) is None
    assert rt.xirr([(date(2024, 1, 1), -100), (date(2024, 6, 1), -5)]) is None
    assert rt.xirr([(date(2023, 1, 1), -100), (date(2024, 1, 1), 110)]) == pytest.approx(0.10)


def test_trade_sets_by_stock_and_tag() -> None:
    trades = [trade("BUY", 10, 100, "2023-01-02", symbol="AAPL", tid="a1"),
              trade("BUY", 5, 200, "2023-01-02", symbol="MSFT", tid="m1"),
              trade("SELL", 5, 260, "2024-01-02", symbol="MSFT", tid="m2")]
    stock_tags = {("AAPL", "NASDAQ"): {"tech", "core"}}
    trade_tags = {"m1": {"tech"}, "m2": {"tech"}}
    assert {t["id"] for t in rt.select_trades(trades, set(), {"tech"}, "any", stock_tags, trade_tags)} == {"a1", "m1", "m2"}
    assert {t["id"] for t in rt.select_trades(trades, set(), {"tech", "core"}, "all", stock_tags, trade_tags)} == {"a1"}
    assert {t["id"] for t in rt.select_trades(trades, {("MSFT", "NASDAQ")}, set(), "any", stock_tags, trade_tags)} \
        == {"m1", "m2"}
    groups = rt.group_trades(trades, "tag", stock_tags, trade_tags)
    assert set(groups) == {"tech", "core"} and len(groups["tech"]) == 3

    prices = {("AAPL", "NASDAQ"): (121.0, 120.0, "2024-01-02")}
    msft = rt.trade_set_result("MSFT", [t for t in trades if t["symbol"] == "MSFT"], None, prices, Fx(), "USD")
    assert msft.put_in == pytest.approx(1000) and msft.taken_out == pytest.approx(1300) and msft.value == 0
    assert msft.xirr == pytest.approx(0.30, abs=1e-3)
    aapl = rt.trade_set_result("AAPL", trades[:1], None, prices, Fx(), "USD",
                               dividends_for=lambda s, e: [(date(2023, 6, 1), 1.0)], dividend_mode="after_tax")
    assert aapl.value == pytest.approx(1210) and aapl.dividends == pytest.approx(10 * 0.7)
    assert aapl.row()["trades"] == 1
    oversold = rt.trade_set_result("x", [trades[2]], None, prices, Fx(), "USD")
    assert any("more sold than bought" in p for p in oversold.problems)

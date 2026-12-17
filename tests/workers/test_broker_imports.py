"""Broker importers: IBKR Flex XML, IBKR live positions (Nautilus IBPosition), eToro account statement."""
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pandas as pd
import pytest

from jobs.brokers import etoro, exchange_lookup, ibkr_flex, ibkr_positions, normalize_symbol
from jobs.import_trades import _portfolio_names

EXCHANGES = {"AAPL": "NASDAQ", "BRK.B": "NYSE", "MSFT": "NASDAQ"}

FLEX = """<FlexQueryResponse queryName="trades" type="AF"><FlexStatements count="1">
<FlexStatement accountId="U1234567" fromDate="20240101" toDate="20241231">
<Trades>
  <Trade accountId="U1234567" assetCategory="STK" symbol="AAPL" listingExchange="NASDAQ" currency="USD"
         dateTime="20240102;093500" tradeDate="20240102" quantity="10" tradePrice="185.5" ibCommission="-1"
         buySell="BUY" tradeID="111" levelOfDetail="EXECUTION"/>
  <Trade accountId="U1234567" assetCategory="STK" symbol="AAPL" listingExchange="NASDAQ" currency="USD"
         dateTime="20240102;093500" quantity="10" tradePrice="185.5" buySell="BUY" levelOfDetail="ORDER"/>
  <Trade accountId="U1234567" assetCategory="STK" symbol="BRK B" listingExchange="NYSE" currency="USD"
         dateTime="2024-03-04;10:00:00" quantity="-2" tradePrice="400" ibCommission="-0.5" buySell="SELL"
         tradeID="112" levelOfDetail="EXECUTION"/>
  <Trade accountId="U1234567" assetCategory="OPT" symbol="AAPL 240119C00190000" quantity="1" tradePrice="2"
         buySell="BUY" tradeID="113" levelOfDetail="EXECUTION" dateTime="20240103;100000"/>
</Trades>
<OpenPositions>
  <OpenPosition accountId="U1234567" assetCategory="STK" symbol="AAPL" listingExchange="NASDAQ" currency="USD"
                position="10" costBasisPrice="185.6" levelOfDetail="SUMMARY"/>
</OpenPositions>
</FlexStatement></FlexStatements></FlexQueryResponse>"""


def test_symbols_and_exchange_lookup() -> None:
    assert normalize_symbol("BRK B") == "BRK.B" and normalize_symbol("brk-b") == "BRK.B"
    assert normalize_symbol("AAPL") == "AAPL"
    universe = [SimpleNamespace(symbol="AAPL", exchange="NASDAQ", asset_class="equity"),
                SimpleNamespace(symbol="NDX", exchange="NASDAQ", asset_class="index")]
    assert exchange_lookup(universe) == {"AAPL": "NASDAQ"}


def test_flex_statement_trades_and_positions() -> None:
    trades, positions, warnings = ibkr_flex.parse_statement(FLEX, EXCHANGES)
    assert [(t["symbol"], t["side"], t["quantity"], t["external_id"]) for t in trades] == [
        ("AAPL", "BUY", 10, "111"), ("BRK.B", "SELL", 2, "112")]
    assert trades[0]["fees"] == 1 and trades[1]["exchange"] == "NYSE"
    assert trades[1]["traded_at"] == datetime(2024, 3, 4, 10, tzinfo=timezone.utc)
    assert positions == [{"account_ref": "U1234567", "symbol": "AAPL", "exchange": "NASDAQ", "currency": "USD",
                          "quantity": 10, "avg_cost": 185.6}]
    assert "1 non-stock" in warnings[0]


def test_flex_web_service_waits_for_the_statement() -> None:
    calls = []

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        if "SendRequest" in str(request.url):
            return httpx.Response(200, text="<FlexStatementResponse><Status>Success</Status>"
                                            "<ReferenceCode>42</ReferenceCode><Url>https://ib.test/Get</Url>"
                                            "</FlexStatementResponse>")
        if len(calls) == 2:
            return httpx.Response(200, text="<FlexStatementResponse><Status>Warn</Status><ErrorCode>1019</ErrorCode>"
                                            "<ErrorMessage>in progress</ErrorMessage></FlexStatementResponse>")
        return httpx.Response(200, text=FLEX)

    client = httpx.Client(transport=httpx.MockTransport(answer))
    assert "<FlexQueryResponse" in ibkr_flex.fetch_statement("tok", "99", wait_seconds=0, client=client)
    assert calls[-1].params["q"] == "42"
    bad = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(
        200, text="<FlexStatementResponse><Status>Fail</Status><ErrorCode>1012</ErrorCode>"
                  "<ErrorMessage>Token has expired.</ErrorMessage></FlexStatementResponse>")))
    with pytest.raises(ibkr_flex.FlexError, match="expired"):
        ibkr_flex.fetch_statement("tok", "99", client=bad)


def test_live_positions_from_nautilus() -> None:
    def pos(sec, symbol, local, qty, cost):
        contract = SimpleNamespace(secType=sec, symbol=symbol, localSymbol=local, primaryExchange="", currency="USD")
        return SimpleNamespace(account_id="U1", contract=contract, quantity=Decimal(qty), avg_cost=cost)

    out = ibkr_positions.positions_from_ib([pos("STK", "BRK B", "BRK B", "3", 401.2), pos("OPT", "AAPL", "", "1", 2),
                                            pos("STK", "MSFT", "MSFT", "0", 0)], EXCHANGES)
    assert out == [{"account_ref": "U1", "symbol": "BRK.B", "exchange": "NYSE", "currency": "USD",
                    "quantity": 3.0, "avg_cost": 401.2}]


def etoro_book() -> dict[str, pd.DataFrame]:
    summary = pd.DataFrame([["Account Summary", None], ["Name", "me"]])
    activity = pd.DataFrame([
        ["Date", "Type", "Details", "Amount", "Units", "Realized Equity Change", "Position ID", "Asset type"],
        ["02/01/2024 15:30:00", "Open Position", "AAPL/USD", "1000", "5", "0", "2001", "Stocks"],
        ["03/01/2024 15:30:00", "Open Position", "MSFT/USD", "740", "2", "0", "2002", "Stocks"],
        ["04/01/2024 15:30:00", "Open Position", "TSLA/USD", "500", "2", "0", "2003", "CFD"],
        ["05/02/2024 16:00:00", "Position closed", "AAPL/USD", "1050", "5", "50", "2001", "Stocks"],
        ["06/02/2024 16:00:00", "Position closed", "BRK.B/USD", "800", "2", "20", "1999", "Stocks"],
        ["07/02/2024 10:00:00", "Deposit", None, "5000", "-", "0", None, None],
    ])
    closed = pd.DataFrame([
        ["Position ID", "Action", "Long / Short", "Amount", "Units", "Open Date", "Close Date", "Leverage",
         "Open Rate", "Close Rate", "Type"],
        ["2001", "Buy Apple", "Long", "1000", "5", "02/01/2024 15:30:00", "05/02/2024 16:00:00", "1", "200", "210",
         "Stocks"],
        ["1999", "Buy Berkshire", "Long", "780", "2", "15/12/2023 15:30:00", "06/02/2024 16:00:00", "1", "390", "400",
         "Stocks"],
        ["2004", "Sell Nvidia", "Short", "300", "1", "10/01/2024 15:30:00", "12/01/2024 16:00:00", "1", "500", "490",
         "Stocks"],
    ])
    return {"Account Summary": summary, "Account Activity": activity, "Closed Positions": closed}


def test_etoro_statement_to_trades() -> None:
    trades, warnings = etoro.parse_statement(etoro_book(), EXCHANGES, "me")
    got = [(t["external_id"], t["symbol"], t["side"], t["quantity"], t["price"], t["traded_at"].date().isoformat())
           for t in trades]
    assert got == [
        ("1999-open", "BRK.B", "BUY", 2, 390, "2023-12-15"),     # opened before the statement: from Closed Positions
        ("2001-open", "AAPL", "BUY", 5, 200, "2024-01-02"),
        ("2002-open", "MSFT", "BUY", 2, 370, "2024-01-03"),      # still open
        ("2001-close", "AAPL", "SELL", 5, 210, "2024-02-05"),
        ("1999-close", "BRK.B", "SELL", 2, 400, "2024-02-06"),
    ]
    assert {t["exchange"] for t in trades} == {"NASDAQ", "NYSE"} and trades[0]["account_ref"] == "me"
    assert "2 short, leveraged or CFD" in warnings[0]
    assert etoro.units_held(trades) == {"MSFT": 2}


def test_etoro_workbook_round_trip(tmp_path) -> None:
    path = tmp_path / "statement.xlsx"
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        for name, frame in etoro_book().items():
            frame.to_excel(writer, sheet_name=name, header=False, index=False)
    trades, _ = etoro.parse_statement(etoro.read_workbook(str(path)), EXCHANGES)
    assert len(trades) == 5


def test_portfolio_names_per_account() -> None:
    assert _portfolio_names("IBKR", ["U1"], None) == {"U1": "IBKR"}
    assert _portfolio_names("IBKR", ["U1", "U2"], None) == {"U1": "IBKR U1", "U2": "IBKR U2"}
    assert _portfolio_names("IBKR", ["U1", "U2"], "Mine") == {"U1": "Mine", "U2": "Mine"}

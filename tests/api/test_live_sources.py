"""Free live-price sources (ADR-021): Alpaca, Finnhub, Google Sheet, and the order they are asked in."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pandas as pd

from app.lib import live_prices as lp

AAPL = lp.Quote("AAPL.NASDAQ", "AAPL", "NASDAQ", "equity")
BRK = lp.Quote("BRK-B.NYSE", "BRK.B", "NYSE", "equity")
NDX = lp.Quote("^NDX.NASDAQ", "NDX", "NASDAQ", "index")
RELIANCE = lp.Quote("RELIANCE.NSE", "RELIANCE", "NSE", "equity")
MM = lp.Quote("M_M.NSE", "M&M", "NSE", "equity")
NIFTY = lp.Quote("^NIFTY50.NSE", "NIFTY50", "NSE", "index", yahoo="^NSEI")


class FakeResponse:
    def __init__(self, body=None, status: int = 200) -> None:
        self.body, self.status_code = body, status

    def json(self):
        return self.body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_tickers_for_each_source() -> None:
    assert [lp.google_ticker(q) for q in (AAPL, BRK, NDX, RELIANCE, MM, NIFTY)] == [
        "NASDAQ:AAPL", "NYSE:BRK.B", "INDEXNASDAQ:NDX", "NSE:RELIANCE", "NSE:M&M", "INDEXNSE:NIFTY_50"]
    assert lp.google_ticker(lp.Quote("SPY.ARCA", "SPY", "ARCA", "equity")) == "NYSEARCA:SPY"
    assert [lp.yahoo_ticker(q) for q in (RELIANCE, MM, NIFTY)] == ["RELIANCE.NS", "M&M.NS", "^NSEI"]
    assert RELIANCE.calendar == "XBOM" and AAPL.calendar == "XNYS"


def test_alpaca_one_request_for_all_stocks() -> None:
    asked = {}

    class Http:
        def get(self, url, params, headers, timeout):
            asked.update(url=url, params=params, headers=headers)
            return FakeResponse({"AAPL": {"latestTrade": {"p": 201.5, "t": "2026-12-17T19:59:58.1Z"}},
                                 "BRK.B": {"latestTrade": {}}})

    got = lp.fetch_alpaca([AAPL, BRK], "id", "secret", http=Http())
    assert asked["params"] == {"symbols": "AAPL,BRK.B", "feed": "iex"}
    assert asked["headers"] == {"APCA-API-KEY-ID": "id", "APCA-API-SECRET-KEY": "secret"}
    assert set(got) == {"AAPL.NASDAQ"} and got["AAPL.NASDAQ"].price == 201.5
    assert got["AAPL.NASDAQ"].session == pd.Timestamp("2026-12-17") and got["AAPL.NASDAQ"].source == "Alpaca"


def test_finnhub_stops_at_the_free_limit() -> None:
    calls = []

    class Http:
        def get(self, url, params, timeout):
            calls.append(params["symbol"])
            if len(calls) == 2:
                return FakeResponse({}, 429)
            return FakeResponse({"c": 100.0, "t": 1797537600})

    got = lp.fetch_finnhub([AAPL, BRK, NDX], "key", http=Http())
    assert calls == ["AAPL", "BRK.B"] and set(got) == {"AAPL.NASDAQ"} and got["AAPL.NASDAQ"].source == "Finnhub"


class FakeSheets:
    """Stands in for the Sheets API: records calls, answers with the rows a test sets."""

    def __init__(self, rows, tabs=("Sheet1",)) -> None:
        self.rows, self.tabs, self.calls = rows, tabs, []

    def get(self, url, params=None):
        self.calls.append(("GET", url))
        if "/values/" in url:
            return FakeResponse({"values": self.rows})
        return FakeResponse({"properties": {"timeZone": "Asia/Kolkata"},
                             "sheets": [{"properties": {"title": t}} for t in self.tabs]})

    def post(self, url, json=None):
        self.calls.append(("POST", url, json))
        return FakeResponse({})

    def put(self, url, params=None, json=None):
        self.calls.append(("PUT", url, json))
        return FakeResponse({})


def test_google_sheet_writes_formulas_and_reads_prices() -> None:
    # 46373.5 = 2026-12-17 12:00 in the sheet's time zone (India) = 06:30 UTC
    sheets = FakeSheets([["RELIANCE.NSE", 1259.3, 46373.5], ["M_M.NSE", "#N/A"], ["AAPL.NASDAQ", 201.0]])
    got = lp.GoogleSheetPrices("sheet-1", "key.json", session=sheets, wait_seconds=0)([RELIANCE, MM, AAPL])
    assert set(got) == {"RELIANCE.NSE", "AAPL.NASDAQ"}                    # "#N/A" counts as no price
    assert got["RELIANCE.NSE"].time_utc == datetime(2026, 12, 17, 6, 30, tzinfo=timezone.utc)
    assert got["RELIANCE.NSE"].session == pd.Timestamp("2026-12-17") and got["RELIANCE.NSE"].source == "Google Finance"
    written = next(c for c in sheets.calls if c[0] == "PUT")[2]["values"]
    assert written[1] == ["M_M.NSE", '=GOOGLEFINANCE("NSE:M&M","price")', '=GOOGLEFINANCE("NSE:M&M","tradetime")']
    assert any(c[0] == "POST" and c[1].endswith(":batchUpdate") for c in sheets.calls)   # the tab is created once


def test_order_ib_free_sources_yahoo_then_google_sheet(tmp_path) -> None:
    asked = {}

    def source(name, answers):
        def fetch(quotes):
            asked[name] = [q.id for q in quotes]
            return {q.id: lp.LivePrice(1.0, datetime(2026, 12, 17, tzinfo=timezone.utc),
                                       pd.Timestamp("2026-12-17"), name) for q in quotes if q.id in answers}
        return fetch

    sources = [lp.Source("Alpaca", source("Alpaca", {"BRK-B.NYSE"}), lp.us_stock),
               lp.Source("Google Finance", source("Google Finance", {"^NIFTY50.NSE", "^NDX.NASDAQ"}),
                         lambda q: True, after_yahoo=True)]
    live = lp.LivePrices(str(tmp_path), None, ib=source("IBKR", {"AAPL.NASDAQ"}),
                         yahoo=source("Yahoo", {"RELIANCE.NSE"}), sources=sources)
    got = live.get([AAPL, BRK, NDX, RELIANCE, NIFTY])
    assert asked["IBKR"] == ["AAPL.NASDAQ", "BRK-B.NYSE", "^NDX.NASDAQ"]          # no Indian instruments
    assert asked["Alpaca"] == ["BRK-B.NYSE"]                                     # stocks only, not indices
    assert asked["Yahoo"] == ["^NDX.NASDAQ", "RELIANCE.NSE", "^NIFTY50.NSE"]
    assert asked["Google Finance"] == ["^NDX.NASDAQ", "^NIFTY50.NSE"]            # last backup: what is left
    assert {k: v.source for k, v in got.items()} == {
        "AAPL.NASDAQ": "IBKR", "BRK-B.NYSE": "Alpaca", "RELIANCE.NSE": "Yahoo",
        "^NDX.NASDAQ": "Google Finance", "^NIFTY50.NSE": "Google Finance"}


def test_only_sources_with_keys_are_used() -> None:
    none = SimpleNamespace(alpaca_api_key_id="", alpaca_api_secret_key="", finnhub_api_key="",
                           live_prices_sheet_id="", google_sheets_key_file="")
    assert [s.name for s in lp.free_sources(none)] == ["gold-api.com"]
    some = SimpleNamespace(alpaca_api_key_id="a", alpaca_api_secret_key="b", finnhub_api_key="",
                           live_prices_sheet_id="s", google_sheets_key_file="k.json")
    assert [(s.name, s.after_yahoo) for s in lp.free_sources(some)] == [("Alpaca", False), ("Google Finance", True), ("gold-api.com", True)]


def test_indian_session() -> None:
    # Friday 2026-12-18 05:00 UTC = 10:30 in India: open, today's session.
    assert lp.current_session(datetime(2026, 12, 18, 5, 0, tzinfo=timezone.utc), "XBOM") == (pd.Timestamp("2026-12-18"), True)
    # 03:00 UTC = 08:30 in India: before the open, prices belong to Thursday.
    assert lp.current_session(datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc), "XBOM")[0] == pd.Timestamp("2026-12-17")


# ------------------------------------------------------------------ gold and dollar-rupee (ADR-022)

def test_gold_and_rupee_take_their_own_paths() -> None:
    gold = lp.Quote("XAUUSD.SPOT", "XAUUSD", "SPOT", "commodity")
    inr = lp.Quote("USDINR.FX", "USDINR", "FX", "fx", yahoo="INR=X", google="CURRENCY:USDINR")
    aapl = lp.Quote("AAPL.NASDAQ", "AAPL", "NASDAQ", "equity")
    asked = {}

    def fake(name, answers):
        def fetch(quotes):
            asked[name] = sorted(q.id for q in quotes)
            return {q.id: lp.LivePrice(1.0, datetime(2026, 12, 17, tzinfo=timezone.utc),
                                       pd.Timestamp("2026-12-17"), name) for q in quotes if q.id in answers}
        return fetch

    sources = [lp.Source("Google Finance", fake("Google", {"USDINR.FX"}), lambda q: lp.google_ticker(q) is not None, True),
               lp.Source("gold-api.com", fake("gold-api", {"XAUUSD.SPOT"}), lambda q: q.asset_class == "commodity", True)]
    prices = lp.LivePrices(None, None, ib=fake("IB", set()), yahoo=fake("Yahoo", set()), sources=sources)
    got = prices.get([gold, inr, aapl])
    assert asked["IB"] == ["AAPL.NASDAQ", "XAUUSD.SPOT"]          # no rupee at IBKR
    assert asked["Yahoo"] == ["AAPL.NASDAQ", "USDINR.FX"]         # never Yahoo's gold (a futures price)
    assert asked["Google"] == ["AAPL.NASDAQ", "USDINR.FX"]        # no spot gold in Google Finance
    assert asked["gold-api"] == ["XAUUSD.SPOT"]
    assert got["XAUUSD.SPOT"].source == "gold-api" and got["USDINR.FX"].source == "Google"
    assert lp.google_ticker(gold) is None and lp.google_ticker(inr) == "CURRENCY:USDINR"
    assert lp._ib_contract(gold).secType == "CMDTY"


def test_gold_api_parsing() -> None:
    class Http:
        def get(self, url, **kw):
            return SimpleNamespace(raise_for_status=lambda: None,
                                   json=lambda: {"price": 3673.68, "updatedAt": "2026-12-18T05:56:09Z"})

    got = lp.fetch_gold_api([lp.Quote("XAUUSD.SPOT", "XAUUSD", "SPOT", "commodity")], http=Http())
    assert got["XAUUSD.SPOT"].price == 3673.68 and got["XAUUSD.SPOT"].source == "gold-api.com"


def test_universe_lists_gold_and_rupee(tmp_path) -> None:
    from app.lib.universe import load_universe

    cfg = tmp_path / "sync.yaml"
    cfg.write_text("universe: {}\nmarkets:\n  enabled: true\n", encoding="utf-8")
    items = {i.id: i for i in load_universe(str(cfg))}
    assert items["XAUUSD.SPOT"].asset_class == "commodity" and items["XAUUSD.SPOT"].label == "Gold spot (USD per ounce)"
    assert items["USDINR.FX"].currency == "INR" and items["USDINR.FX"].google == "CURRENCY:USDINR"


def test_live_source_rows_from_the_nightly_check(tmp_path) -> None:
    import json
    from app.lib import sync_health as sh

    (tmp_path / "live_sources_check.json").write_text(json.dumps({"checked_utc": "2026-12-18T23:00:00+00:00", "sources": [
        {"source": "Yahoo", "checked_utc": "2026-12-18T23:00:00+00:00", "set_up": True, "asked": 7, "answered": 7, "seconds": 1.2},
        {"source": "Finnhub", "checked_utc": "2026-12-18T23:00:00+00:00", "set_up": True, "asked": 2, "answered": 0,
         "error": "HTTPError: 401 invalid key"},
        {"source": "Alpaca", "checked_utc": "2026-12-18T23:00:00+00:00", "set_up": False}]}), encoding="utf-8")
    rows = {r["label"]: r for r in sh.live_source_rows(str(tmp_path), datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc))}
    assert rows["Live prices: Yahoo"]["status"] == "ok"
    assert rows["Live prices: Finnhub"]["status"] == "problem" and "401" in rows["Live prices: Finnhub"]["notes"]
    assert rows["Live prices: Alpaca"]["status"] == "check"
    old = sh.live_source_rows(str(tmp_path), datetime(2026, 12, 25, 8, 0, tzinfo=timezone.utc))
    assert {r["label"]: r["status"] for r in old}["Live prices: Yahoo"] == "stale"

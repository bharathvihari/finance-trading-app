"""Indian stocks in the dashboard widgets (ADR-020): listing, the NSE group, bonus adjustment, health."""
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.persistence.catalog import ParquetDataCatalog

from app.api.routes import workspace
from app.lib import sync_health as sh
from app.lib.bar_reader import BarReader
from app.lib.corporate_events import rows_to_snapshot
from app.lib.universe import load_universe
from app.workspace_backend import app

DAY_NS = 86_400_000_000_000
BONUS_AT = 40          # RELIANCE: a 1:1 bonus issue (Yahoo lists it as a 2:1 split) halves the stored price


def bars(bar_type: str, first_day: str, n: int, price: float, halve_at: int | None = None) -> list[Bar]:
    bt = BarType.from_str(bar_type)
    start = pd.Timestamp(first_day, tz="UTC").value
    out = []
    for i in range(n):
        p = price + i
        if halve_at is not None and i >= halve_at:
            p /= 2
        ts = start + i * DAY_NS
        out.append(Bar(bt, Price(p, 2), Price(p + 1, 2), Price(p - 1, 2), Price(p, 2), Quantity(1000, 0),
                       ts, ts + DAY_NS - 1))
    return out


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    catalog_path = tmp_path / "catalog"
    catalog = ParquetDataCatalog(str(catalog_path))
    catalog.write_data(bars("RELIANCE.NSE-1-DAY-LAST-EXTERNAL", "2024-09-18", 60, 2900.0, halve_at=BONUS_AT))
    catalog.write_data(bars("M_M.NSE-1-DAY-LAST-EXTERNAL", "2024-11-01", 30, 3000.0))
    catalog.write_data(bars("^NIFTY50.NSE-1-DAY-LAST-EXTERNAL", "2024-11-01", 30, 24000.0))
    catalog.write_data(bars("AAPL.NASDAQ-1-DAY-LAST-EXTERNAL", "2024-11-01", 30, 220.0))
    (catalog_path / "india_state.json").write_text(json.dumps({
        "instruments": {"M_M.NSE": {"history_complete": True, "overlap_mismatch": [{"day": "2024-11-20"}],
                                    "overlap_mismatch_utc": "2024-11-30T03:00:00Z"}},
        "runs": {"india_daily": {"last_status": "success", "last_run_utc": "2024-12-01T03:00:00Z"}}}),
        encoding="utf-8")
    config = tmp_path / "nautilus_sync.yaml"
    config.write_text(
        "universe:\n  equities:\n    NASDAQ:\n      priority_symbols: [AAPL]\n"
        "india:\n  enabled: true\n  equities:\n    priority_symbols: [RELIANCE, M&M]\n    symbols: [TCS]\n"
        "  indices:\n    - { symbol: NIFTY50, nse_name: \"Nifty 50\", yahoo: \"^NSEI\", priority: true }\n",
        encoding="utf-8")
    bonus_day = (pd.Timestamp("2024-09-18") + pd.Timedelta(days=BONUS_AT)).date()
    events = rows_to_snapshot([("RELIANCE", "NSE", "split", bonus_day, 2.0)])
    reader = BarReader(str(catalog_path))
    monkeypatch.setattr(workspace.settings, "nautilus_catalog_path", str(catalog_path))
    monkeypatch.setattr(workspace.settings, "workspace_backend_key", "")
    workspace._overview_cache.clear()

    class FakeLive:
        def __init__(self) -> None:
            self.asked, self.quotes, self.prices = [], [], {}

        def get(self, quotes):
            quotes = list(quotes)
            self.asked.append([q.id for q in quotes])
            self.quotes += quotes
            return {q.id: self.prices[q.id] for q in quotes if q.id in self.prices}

    live = FakeLive()
    app.dependency_overrides[workspace.get_reader] = lambda: reader
    app.dependency_overrides[workspace.get_events] = lambda: events
    app.dependency_overrides[workspace.get_universe] = lambda: load_universe(str(config))
    app.dependency_overrides[workspace.get_pg] = lambda: None
    app.dependency_overrides[workspace.get_live_prices] = lambda: live
    app.dependency_overrides[workspace.get_session] = lambda: (pd.Timestamp("2024-12-20"), False)
    # RELIANCE is stored up to Saturday 2024-11-16; the Indian session is Monday 2024-11-18, market open.
    app.dependency_overrides[workspace.get_india_session] = lambda: (pd.Timestamp("2024-11-18"), True)
    test_client = TestClient(app)
    test_client.live = live
    yield test_client
    app.dependency_overrides.clear()


def test_indian_instruments_are_listed_in_inr(tmp_path: Path) -> None:
    config = tmp_path / "c.yaml"
    config.write_text("india:\n  enabled: true\n  equities:\n    priority_symbols: [M&M, BAJAJ-AUTO]\n"
                      "  indices:\n    - { symbol: SENSEX, exchange: BSE, yahoo: \"^BSESN\" }\n", encoding="utf-8")
    items = {i.id: i for i in load_universe(str(config))}
    assert set(items) == {"M_M.NSE", "BAJAJ-AUTO.NSE", "^SENSEX.BSE"}
    assert items["M_M.NSE"].symbol == "M&M" and items["M_M.NSE"].currency == "INR"
    assert items["M_M.NSE"].label == "M&M (NSE)" and items["BAJAJ-AUTO.NSE"].label == "BAJAJ-AUTO (NSE)"
    off = tmp_path / "off.yaml"   # a new file: the list is cached by file change time
    off.write_text("india:\n  enabled: false\n  equities:\n    priority_symbols: [TCS]\n", encoding="utf-8")
    assert load_universe(str(off)) == []


def test_nse_group_and_bonus_adjustment(client: TestClient) -> None:
    rows = client.get("/market_overview", params={"group": "NSE", "raw": "true"}).json()
    assert {r["instrument"] for r in rows} == {"RELIANCE.NSE", "M_M.NSE", "^NIFTY50.NSE"}
    options = client.get("/instrument_options").json()
    assert {"label": "M&M (NSE)", "value": "M_M.NSE"} in options
    adjusted = client.get("/price_chart", params={"instrument": "RELIANCE.NSE", "period": "ALL",
                                                  "adjust": "splits", "raw": "true"}).json()
    assert adjusted[BONUS_AT - 1]["close"] == pytest.approx(adjusted[BONUS_AT]["close"], rel=0.01)
    stored = client.get("/price_chart", params={"instrument": "RELIANCE.NSE", "period": "ALL",
                                                "adjust": "none", "raw": "true"}).json()
    assert stored[0]["close"] == pytest.approx(2900.0) and adjusted[0]["close"] == pytest.approx(1450.0)


def test_snapshot_uses_the_indian_session_for_indian_live_prices(client: TestClient) -> None:
    from app.lib import live_prices as lp
    stamp = datetime(2024, 11, 18, 6, 0, tzinfo=timezone.utc)   # 11:30 in India
    client.live.prices["RELIANCE.NSE"] = lp.LivePrice(1290.0, stamp, pd.Timestamp("2024-11-18"), "Google Finance")
    rows = {r["id"]: r for r in client.get("/market_snapshot", params={
        "instruments": "RELIANCE.NSE,AAPL.NASDAQ", "raw": "true"}).json()}
    assert rows["RELIANCE.NSE"]["live"] is True
    assert rows["RELIANCE.NSE"]["price_source"] == "Google Finance" and rows["RELIANCE.NSE"]["price_time"] == "11:30 IST"
    quote = next(q for q in client.live.quotes if q.id == "RELIANCE.NSE")
    assert quote.calendar == "XBOM" and lp.yahoo_ticker(quote) == "RELIANCE.NS" and lp.google_ticker(quote) == "NSE:RELIANCE"
    assert rows["AAPL.NASDAQ"]["live"] is False                     # asked too, against the New York session


def test_health_uses_the_indian_trading_day_and_india_state(client: TestClient, monkeypatch) -> None:
    # 2024-12-02 12:00 in India: the latest Indian day expected stored is Friday 2024-11-29.
    monkeypatch.setattr(sh, "utc_now", lambda: datetime(2024, 12, 2, 6, 30, tzinfo=timezone.utc))
    assert sh.expected_last_session_india(sh.utc_now()) == pd.Timestamp("2024-11-29")
    rows = {r["instrument"]: r for r in client.get("/data_health", params={"show": "all", "raw": "true"}).json()}
    assert rows["TCS.NSE"]["status"] == "problem"                      # listed, nothing stored
    assert rows["M_M.NSE"]["status"] == "check" and "differ from NSE's file" in rows["M_M.NSE"]["notes"]
    assert rows["M_M.NSE"]["history_complete"] is True
    assert rows["RELIANCE.NSE"]["status"] == "stale"                   # last stored day 2024-11-16

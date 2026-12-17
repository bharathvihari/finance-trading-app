"""FINOS Workspace data backend: widgets.json, apps.json, options, and every widget."""
import json
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.persistence.catalog import ParquetDataCatalog

from app.api.routes import workspace
from app.lib.bar_reader import BarReader
from app.lib.corporate_events import rows_to_snapshot
from app.lib.universe import load_universe
from app.workspace_backend import app

DAY_NS = 86_400_000_000_000
SPLIT_AT = 350   # AAPL index where a 2:1 split shows in the stored data


def daily_bars(bar_type: str, first_day: str, n: int, price: float = 100.0, split_at: int | None = None) -> list[Bar]:
    bt = BarType.from_str(bar_type)
    start = pd.Timestamp(first_day, tz="UTC").value
    out = []
    for i in range(n):
        p = price + i * 0.1
        if split_at is not None and i >= split_at:
            p /= 2
        ts = start + i * DAY_NS
        out.append(Bar(bt, Price.from_str(f"{p:.2f}"), Price.from_str(f"{p + 1:.2f}"),
                       Price.from_str(f"{p - 1:.2f}"), Price.from_str(f"{p + 0.5:.2f}"),
                       Quantity.from_str("1000"), ts, ts + DAY_NS - 1))
    return out


@pytest.fixture()
def catalog_path(tmp_path: Path) -> Path:
    path = tmp_path / "catalog"
    catalog = ParquetDataCatalog(str(path))
    catalog.write_data(daily_bars("AAPL.NASDAQ-1-DAY-LAST-EXTERNAL", "2023-01-01", 400, split_at=SPLIT_AT))
    catalog.write_data(daily_bars("MSFT.NASDAQ-1-DAY-LAST-EXTERNAL", "2023-06-01", 250, 300.0))
    catalog.write_data(daily_bars("BRK-B.NYSE-1-DAY-LAST-EXTERNAL", "2024-01-01", 5, 400.0))
    catalog.write_data(daily_bars("^NDX.NASDAQ-1-DAY-LAST-EXTERNAL", "2024-01-01", 5, 17000.0))
    (path / "sync_state.json").write_text(json.dumps({
        "instruments": {"BRK-B.NYSE": {"overlap_mismatch": "close differs", "overlap_mismatch_utc": "2024-01-05T03:00:00Z"}},
        "runs": {"backfill": {"last_status": "success", "last_run_utc": "2024-02-05T03:00:00Z",
                              "last_success_utc": "2024-02-05T03:30:00Z", "last_summary": {}}}}), encoding="utf-8")
    return path


@pytest.fixture()
def sync_config(tmp_path: Path) -> Path:
    path = tmp_path / "nautilus_sync.yaml"
    path.write_text(
        "universe:\n  equities:\n    NASDAQ:\n      priority_symbols: [AAPL]\n      symbols: [MSFT, EA]\n"
        "    NYSE:\n      priority_symbols: [BRK.B]\n  indices:\n    - { symbol: NDX, exchange: NASDAQ, priority: true }\n",
        encoding="utf-8")
    return path


@pytest.fixture()
def events():
    split_day = (pd.Timestamp("2023-01-01") + pd.Timedelta(days=SPLIT_AT)).date()
    return rows_to_snapshot([
        ("AAPL", "NASDAQ", "split", split_day, 2.0),
        ("AAPL", "NASDAQ", "dividend", date(2023, 6, 1), 0.5),
        ("AAPL", "NASDAQ", "earnings", date(2024, 1, 25), None),
    ])


@pytest.fixture()
def client(catalog_path, sync_config, events, monkeypatch: pytest.MonkeyPatch):
    reader = BarReader(str(catalog_path))
    monkeypatch.setattr(workspace.settings, "nautilus_catalog_path", str(catalog_path))
    monkeypatch.setattr(workspace.settings, "workspace_backend_key", "")
    workspace._overview_cache.clear()
    app.dependency_overrides[workspace.get_reader] = lambda: reader
    app.dependency_overrides[workspace.get_events] = lambda: events
    app.dependency_overrides[workspace.get_universe] = lambda: load_universe(str(sync_config))
    app.dependency_overrides[workspace.get_pg] = lambda: None
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_widgets_and_apps_json(client: TestClient) -> None:
    widgets = client.get("/widgets.json").json()
    assert set(widgets) == {"price_chart", "comparison_chart", "market_overview", "portfolio_overview",
                            "portfolio_history", "stock_trades", "trades_table", "data_health"}
    assert all(w["type"] == "html" and w["raw"] for w in widgets.values())
    apps = client.get("/apps.json").json()
    placed = {item["i"] for tab in apps[0]["tabs"].values() for item in tab["layout"]}
    assert placed == set(widgets)


def test_instrument_options(client: TestClient) -> None:
    options = client.get("/instrument_options").json()
    assert {"label": "BRK.B (NYSE)", "value": "BRK-B.NYSE"} in options
    assert {"label": "NDX index (NASDAQ)", "value": "^NDX.NASDAQ"} in options


def test_price_chart_adjusts_the_split_and_marks_events(client: TestClient) -> None:
    raw = client.get("/price_chart", params={"instrument": "AAPL.NASDAQ", "period": "ALL", "adjust": "splits",
                                             "overlays": "sma50", "raw": "true"}).json()
    assert len(raw) == 400
    # Before the split stored ~100, after ~67.5: adjusted, the day before the split is near the day after.
    assert raw[SPLIT_AT - 1]["close"] == pytest.approx(raw[SPLIT_AT]["close"], rel=0.01)
    stored = client.get("/price_chart", params={"instrument": "AAPL.NASDAQ", "period": "ALL",
                                                "adjust": "none", "raw": "true"}).json()
    assert stored[0]["close"] == pytest.approx(100.5) and raw[0]["close"] == pytest.approx(50.25)
    page = client.get("/price_chart", params={"instrument": "AAPL.NASDAQ", "period": "ALL",
                                              "markers": "splits,dividends,earnings", "theme": "light"}).text
    assert "LightweightCharts" in page and "#ffffff" in page and "splits adjusted" in page
    assert '"text":"S"' in page and '"text":"D"' in page and '"text":"E"' in page


def test_chart_frame_uses_warmup_history(catalog_path: Path) -> None:
    now = datetime(2024, 2, 4, tzinfo=timezone.utc)
    frame, _ = workspace.chart_frame(BarReader(str(catalog_path)), "AAPL.NASDAQ", "1M", ["sma200"], now=now)
    assert frame["timestamp"].min() >= pd.Timestamp("2024-01-04", tz="UTC")
    assert not frame["sma200"].isna().any()


def test_comparison_chart(client: TestClient) -> None:
    rows = client.get("/comparison_chart", params={"instruments": "AAPL.NASDAQ,MSFT.NASDAQ,NOPE.NASDAQ",
                                                   "period": "ALL", "raw": "true"}).json()
    assert set(rows[0]) == {"date", "AAPL.NASDAQ", "MSFT.NASDAQ"}
    assert rows[0]["date"] == "2023-06-01"                       # MSFT's first day: both have prices
    assert rows[0]["AAPL.NASDAQ"] == 100.0 and rows[0]["MSFT.NASDAQ"] == 100.0
    page = client.get("/comparison_chart", params={"instruments": "AAPL.NASDAQ,MSFT.NASDAQ", "period": "ALL"}).text
    assert "Total return" in page and "MSFT (NASDAQ)" in page
    assert client.get("/comparison_chart", params={"join": "sideways"}).status_code == 422


def test_market_overview(client: TestClient) -> None:
    rows = client.get("/market_overview", params={"raw": "true"}).json()
    assert {r["instrument"] for r in rows} == {"AAPL.NASDAQ", "MSFT.NASDAQ", "BRK-B.NYSE", "^NDX.NASDAQ"}
    aapl = next(r for r in rows if r["instrument"] == "AAPL.NASDAQ")
    assert aapl["last_date"] == "2024-02-04" and aapl["chg_1d"] is not None
    indices = client.get("/market_overview", params={"group": "indices", "raw": "true"}).json()
    assert [r["instrument"] for r in indices] == ["^NDX.NASDAQ"]
    page = client.get("/market_overview").text
    assert "Market overview" in page and "From 52w high" in page


def test_data_health(client: TestClient) -> None:
    rows = client.get("/data_health", params={"show": "all", "raw": "true"}).json()
    by_id = {r["instrument"]: r for r in rows}
    assert by_id["EA.NASDAQ"]["status"] == "problem"             # in the list, nothing stored
    assert by_id["BRK-B.NYSE"]["status"] in ("check", "stale")   # overlap mismatch flagged
    assert "overlap mismatch" in by_id["BRK-B.NYSE"]["notes"]
    problems = client.get("/data_health", params={"raw": "true"}).json()
    assert all(r["status"] != "ok" for r in problems)
    assert "Data health" in client.get("/data_health").text


def _utc(day: str) -> datetime:
    return datetime.fromisoformat(day).replace(tzinfo=timezone.utc)


# Portfolio p-1 "Main" has a trade history (AAPL around its 2:1 split on 2023-12-17);
# portfolio p-2 "Other" only has a typed-in MSFT position.
TRADES = [
    ("t1", "p-1", "Main", "ibkr", "111", "U1", "AAPL", "NASDAQ", "equity", "USD", "BUY", 10, 100.0, 1.0,
     _utc("2023-03-01"), None),
    ("t2", "p-1", "Main", "ibkr", "112", "U1", "AAPL", "NASDAQ", "equity", "USD", "BUY", 5, 70.0, 0.0,
     _utc("2024-01-10"), None),
    ("t3", "p-1", "Main", "ibkr", "113", "U1", "AAPL", "NASDAQ", "equity", "USD", "SELL", 6, 72.0, 1.0,
     _utc("2024-01-20"), None),
]
POSITIONS = [("MSFT", "NASDAQ", "equity", 2, 300.0, "USD", "Other", "p-2"),
             ("AAPL", "NASDAQ", "equity", 99, 1.0, "USD", "Main", "p-1")]     # ignored: p-1 has trades
BROKER = [("p-1", "ibkr", "U1", "AAPL", "NASDAQ", "USD", 19, 54.0, _utc("2024-02-04")),
          ("p-1", "ibkr", "U1", "TSLA", "NASDAQ", "USD", 3, 200.0, _utc("2024-02-04"))]


class FakeConn:
    """Answers the portfolio widgets' queries."""
    def __init__(self, trades=TRADES):
        self.sql = []
        self.trades = trades

    def cursor(self):
        conn = self

        class Cur:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def execute(self, sql, params=None): conn.sql.append((sql, params)); self.last = sql
            def fetchone(self): return ("u-1",) if "FROM users" in self.last else None
            def fetchall(self):
                if "FROM trades" in self.last:
                    return conn.trades
                if "FROM broker_positions" in self.last:
                    return BROKER
                if "FROM positions" in self.last:
                    return POSITIONS
                return [("p-1", "Main", "live", "USD", True), ("p-2", "Other", "live", "USD", False)]
        return Cur()


@pytest.fixture()
def portfolio_client(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(workspace.settings, "workspace_backend_key", "k")
    fake = FakeConn()
    app.dependency_overrides[workspace.get_pg] = lambda: fake
    client.headers.update({"X-Workspace-Key": "k", "X-Workspace-User": "me@x"})
    client.fake = fake
    return client


def test_portfolio_needs_key_user_and_database(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    for path in ("/portfolio_overview", "/portfolio_history", "/stock_trades", "/trades_table"):
        assert "WORKSPACE_BACKEND_KEY" in client.get(path).text
    assert client.get("/traded_options").json() == []
    monkeypatch.setattr(workspace.settings, "workspace_backend_key", "k")
    headers = {"X-Workspace-Key": "k"}
    assert "did not say who" in client.get("/portfolio_overview", headers=headers).text
    assert "Postgres" in client.get("/portfolio_history", headers={**headers, "X-Workspace-User": "me@x"}).text


def test_portfolio_overview_from_trades_and_positions(portfolio_client: TestClient) -> None:
    client = portfolio_client
    assert {"label": "Main (live)", "value": "p-1"} in client.get("/portfolio_options").json()
    rows = client.get("/portfolio_overview", params={"raw": "true"}).json()
    by_symbol = {r["symbol"]: r for r in rows}
    assert set(by_symbol) == {"AAPL", "MSFT"}                 # typed-in AAPL lot of p-1 ignored (it has trades)
    aapl = by_symbol["AAPL"]
    avg = 1351 / 25                                           # 10 bought before the split count as 20
    assert aapl["quantity"] == pytest.approx(19) and aapl["avg_cost"] == pytest.approx(avg)
    assert aapl["last_close"] == pytest.approx(70.45) and aapl["market_value"] == pytest.approx(19 * 70.45)
    assert aapl["realized_pnl"] == pytest.approx(round(6 * 72 - 1 - 6 * avg, 2))
    assert aapl["broker_qty"] == 19 and aapl["check"] == "ok"
    page = client.get("/portfolio_overview").text
    assert "Realized P&amp;L" in page or "Realized P&L" in page
    assert "TSLA (3)" in page                                  # held at the broker, not in the history
    assert "not yours" in client.get("/portfolio_overview", params={"portfolio": "p-9"}).text
    for sql, params in client.fake.sql:
        if any(f"FROM {table}" in sql for table in ("positions", "trades", "broker_positions")):
            assert params[:2] == ["u-1", "u-1"]


def test_portfolio_history(portfolio_client: TestClient) -> None:
    rows = portfolio_client.get("/portfolio_history", params={"raw": "true"}).json()
    assert rows[0]["date"] == "2023-03-01" and rows[0]["bought"] == 1001
    assert rows[0]["value"] == pytest.approx(20 * (100 + 59 * 0.1 + 0.5) / 2)      # 20 shares on today's basis
    last = rows[-1]
    assert last["date"] == "2024-02-04"
    assert last["invested"] == pytest.approx(1001 + 350 - 431)
    assert last["value"] == pytest.approx(19 * 70.45)
    assert last["pnl"] == pytest.approx(last["value"] - last["invested"], abs=0.02)
    day_before_split = next(r for r in rows if r["date"] == "2023-12-16")
    assert day_before_split["value"] == pytest.approx(20 * (100 + 349 * 0.1 + 0.5) / 2, rel=1e-3)
    page = portfolio_client.get("/portfolio_history").text
    assert "Net put in" in page and "Qty bought" in page and "LightweightCharts" in page
    assert portfolio_client.get("/portfolio_history", params={"period": "1M", "raw": "true"}).json()[0]["date"] \
        == "2024-01-04"                                                       # 1M = 31 days before the last day


def test_stock_trades(portfolio_client: TestClient) -> None:
    client = portfolio_client
    assert client.get("/traded_options").json() == [{"label": "AAPL (NASDAQ)", "value": "AAPL|NASDAQ"}]
    rows = client.get("/stock_trades", params={"stock": "AAPL|NASDAQ", "raw": "true"}).json()
    assert [r["side"] for r in rows] == ["SELL", "BUY", "BUY"]                 # newest first
    assert rows[-1]["quantity"] == 10 and rows[-1]["split_factor"] == 2
    assert rows[0]["quantity_after"] == pytest.approx(19)
    page = client.get("/stock_trades").text                                    # defaults to the latest traded stock
    assert '"text":"B 10"' in page and '"text":"S 6"' in page and "Average cost" in page
    assert "No trades for this stock" in client.get("/stock_trades", params={"stock": "MSFT|NASDAQ"}).text


def test_trades_table(portfolio_client: TestClient) -> None:
    rows = portfolio_client.get("/trades_table", params={"raw": "true"}).json()
    assert len(rows) == 3 and rows[0]["date"] == "2024-01-20"
    page = portfolio_client.get("/trades_table").text
    assert "All portfolios: trades" in page and "Held after" in page


def test_unknown_instrument_bad_params_preflight_and_key(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert client.get("/price_chart", params={"instrument": "../etc", "raw": "true"}).json() == []
    assert "No daily bars" in client.get("/price_chart", params={"instrument": "MSFT.NYSE"}).text
    assert client.get("/price_chart", params={"period": "10Y"}).status_code == 422
    assert client.get("/price_chart", params={"adjust": "magic"}).status_code == 422
    assert client.options("/market_overview").status_code == 204
    assert client.options("/nothing").status_code == 404
    monkeypatch.setattr(workspace.settings, "workspace_backend_key", "s3cret")
    assert client.get("/widgets.json").status_code == 401
    assert client.get("/widgets.json", headers={"X-Workspace-Key": "s3cret"}).status_code == 200

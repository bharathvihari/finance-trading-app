"""FINOS Workspace data backend: widgets.json, instrument options, and the price chart widget."""
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.persistence.catalog import ParquetDataCatalog

from app.api.routes import workspace
from app.lib.bar_reader import BarReader
from app.workspace_backend import app

DAY_NS = 86_400_000_000_000


def daily_bars(bar_type: str, first_day: str, n: int, price: float = 100.0) -> list[Bar]:
    bt = BarType.from_str(bar_type)
    start = pd.Timestamp(first_day, tz="UTC").value
    out = []
    for i in range(n):
        p = price + i * 0.1
        ts = start + i * DAY_NS
        out.append(Bar(bt, Price.from_str(f"{p:.2f}"), Price.from_str(f"{p + 1:.2f}"),
                       Price.from_str(f"{p - 1:.2f}"), Price.from_str(f"{p + 0.5:.2f}"),
                       Quantity.from_str("1000"), ts, ts + DAY_NS - 1))
    return out


@pytest.fixture()
def reader(tmp_path: Path) -> BarReader:
    path = tmp_path / "catalog"
    catalog = ParquetDataCatalog(str(path))
    catalog.write_data(daily_bars("AAPL.NASDAQ-1-DAY-LAST-EXTERNAL", "2023-01-01", 400))
    catalog.write_data(daily_bars("BRK-B.NYSE-1-DAY-LAST-EXTERNAL", "2024-01-01", 5, 400.0))
    catalog.write_data(daily_bars("^NDX.NASDAQ-1-DAY-LAST-EXTERNAL", "2024-01-01", 5, 17000.0))
    return BarReader(str(path))


@pytest.fixture()
def client(reader: BarReader):
    app.dependency_overrides[workspace.get_reader] = lambda: reader
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_widgets_json_offers_the_price_chart(client: TestClient) -> None:
    body = client.get("/widgets.json").json()
    chart = body["price_chart"]
    assert chart["type"] == "html" and chart["endpoint"] == "price_chart" and chart["raw"] is True
    names = [p["paramName"] for p in chart["params"][0]]
    assert names == ["instrument", "period", "overlays", "volume"]
    assert client.get("/apps.json").json() == []


def test_instrument_options_list_stored_daily_series(client: TestClient) -> None:
    options = client.get("/instrument_options").json()
    assert {"label": "AAPL (NASDAQ)", "value": "AAPL.NASDAQ"} in options
    assert {"label": "BRK.B (NYSE)", "value": "BRK-B.NYSE"} in options
    assert {"label": "NDX index (NASDAQ)", "value": "^NDX.NASDAQ"} in options


def test_chart_frame_uses_warmup_history_for_averages(reader: BarReader) -> None:
    now = datetime(2024, 2, 4, tzinfo=timezone.utc)          # last stored AAPL day
    frame = workspace.chart_frame(reader, "AAPL.NASDAQ", "1M", ["sma200"], now=now)
    assert frame["timestamp"].min() >= pd.Timestamp("2024-01-04", tz="UTC")
    assert not frame["sma200"].isna().any()                   # valid from the first shown day


def test_raw_rows_and_html(client: TestClient) -> None:
    rows = client.get("/price_chart", params={"instrument": "AAPL.NASDAQ", "period": "ALL",
                                              "overlays": "sma50", "raw": "true"}).json()
    assert len(rows) == 400
    assert rows[0]["date"] == "2023-01-01" and rows[0]["sma50"] is None
    assert rows[-1]["sma50"] is not None

    page = client.get("/price_chart", params={"instrument": "AAPL.NASDAQ", "period": "ALL",
                                              "theme": "light"})
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert "LightweightCharts" in page.text and "AAPL (NASDAQ)" in page.text
    assert "#ffffff" in page.text                             # light theme


def test_unknown_instrument_and_bad_period(client: TestClient) -> None:
    assert client.get("/price_chart", params={"instrument": "../etc", "raw": "true"}).json() == []
    assert "No daily bars" in client.get("/price_chart", params={"instrument": "MSFT.NASDAQ"}).text
    assert client.get("/price_chart", params={"period": "10Y"}).status_code == 422


def test_preflight_and_access_key(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert client.options("/widgets.json").status_code == 204
    assert client.options("/nothing").status_code == 404
    monkeypatch.setattr(workspace.settings, "workspace_backend_key", "s3cret")
    assert client.get("/widgets.json").status_code == 401
    assert client.get("/widgets.json", headers={"X-Workspace-Key": "s3cret"}).status_code == 200

"""BarReader reads what the price sync writes: a NautilusTrader ParquetDataCatalog."""
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.persistence.catalog import ParquetDataCatalog

from app.lib.bar_reader import BarReader

DAY_NS = 86_400_000_000_000


def bars(bar_type: str, first_day: str, n: int, price: float = 100.0) -> list[Bar]:
    """Daily bars the way the IB adapter stores them: ts_event 00:00 UTC, ts_init end of day."""
    bt = BarType.from_str(bar_type)
    start = pd.Timestamp(first_day, tz="UTC").value
    out = []
    for i in range(n):
        p = price + i
        ts_event = start + i * DAY_NS
        out.append(Bar(bt, Price.from_str(f"{p:.2f}"), Price.from_str(f"{p + 1:.2f}"),
                       Price.from_str(f"{p - 1:.2f}"), Price.from_str(f"{p + 0.5:.2f}"),
                       Quantity.from_str("1000"), ts_event, ts_event + DAY_NS - 1))
    return out


@pytest.fixture()
def catalog_dir(tmp_path: Path) -> Path:
    path = tmp_path / "catalog"
    catalog = ParquetDataCatalog(str(path))
    catalog.write_data(bars("AAPL.NASDAQ-1-DAY-LAST-EXTERNAL", "2024-01-01", 10))
    catalog.write_data(bars("BRK-B.NYSE-1-DAY-LAST-EXTERNAL", "2024-01-01", 3, 400.0))
    catalog.write_data(bars("^NDX.NASDAQ-1-DAY-LAST-EXTERNAL", "2024-01-01", 3, 17000.0))
    catalog.write_data(bars("^DJI.CME-1-DAY-LAST-EXTERNAL", "2024-01-01", 3, 38000.0))
    return path


@pytest.fixture()
def sync_config(tmp_path: Path) -> Path:
    path = tmp_path / "nautilus_sync.yaml"
    path.write_text(
        "universe:\n  indices:\n    - { symbol: INDU, exchange: CME, local_symbol: DJI }\n",
        encoding="utf-8",
    )
    return path


def test_read_returns_api_columns_and_trading_dates(catalog_dir: Path) -> None:
    df = BarReader(str(catalog_dir)).read("AAPL", "NASDAQ", "equity", "daily")
    assert list(df.columns) == ["symbol", "exchange", "asset_class", "frequency",
                                "timestamp", "open", "high", "low", "close", "volume"]
    assert len(df) == 10
    assert df["timestamp"].iloc[0] == pd.Timestamp("2024-01-01", tz="UTC")
    assert df["close"].iloc[-1] == pytest.approx(109.5)
    assert df["timestamp"].is_monotonic_increasing


def test_date_range_is_inclusive_on_trading_dates(catalog_dir: Path) -> None:
    reader = BarReader(str(catalog_dir))
    df = reader.read("AAPL", "NASDAQ", "equity", "daily",
                     start_utc=datetime(2024, 1, 3, tzinfo=timezone.utc),
                     end_utc=datetime(2024, 1, 5, 23, 59, 59, tzinfo=timezone.utc))
    assert [t.day for t in df["timestamp"]] == [3, 4, 5]


def test_share_classes_and_indices_resolve(catalog_dir: Path, sync_config: Path) -> None:
    reader = BarReader(str(catalog_dir), sync_config_path=str(sync_config))
    assert reader.resolve_bar_type("BRK.B", "NYSE") == "BRK-B.NYSE-1-DAY-LAST-EXTERNAL"
    assert reader.resolve_bar_type("NDX", "NASDAQ") == "^NDX.NASDAQ-1-DAY-LAST-EXTERNAL"
    assert reader.resolve_bar_type("INDU", "CME") == "^DJI.CME-1-DAY-LAST-EXTERNAL"
    assert reader.resolve_bar_type("AAPL", "NYSE") is None
    assert reader.resolve_bar_type("AAPL", "NASDAQ", "weekly") is None


def test_unknown_symbol_and_missing_catalog_give_empty(tmp_path: Path, catalog_dir: Path) -> None:
    assert BarReader(str(catalog_dir)).read("MSFT", "NASDAQ", "equity", "daily").empty
    assert BarReader(str(tmp_path / "nothing")).read("AAPL", "NASDAQ", "equity", "daily").empty
    assert BarReader(str(tmp_path / "nothing")).latest_price("AAPL", "NASDAQ", "equity") is None


def test_latest_price_reads_recent_close(tmp_path: Path) -> None:
    path = tmp_path / "catalog"
    today = pd.Timestamp.now(tz="UTC").normalize()
    ParquetDataCatalog(str(path)).write_data(
        bars("AAPL.NASDAQ-1-DAY-LAST-EXTERNAL", str((today - pd.Timedelta(days=4)).date()), 3)
    )
    assert BarReader(str(path)).latest_price("AAPL", "NASDAQ", "equity") == pytest.approx(102.5)

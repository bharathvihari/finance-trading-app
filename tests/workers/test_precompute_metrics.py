"""precompute_metrics reads closes from the Nautilus catalog and turns them into metric rows."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pandas as pd
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.persistence.catalog import ParquetDataCatalog

from jobs.precompute_metrics import closes_for, metric_rows
from app.lib.bar_reader import BarReader

DAY_NS = 86_400_000_000_000
BT = "AAPL.NASDAQ-1-DAY-LAST-EXTERNAL"


def write_bars(path, n: int) -> None:
    bt = BarType.from_str(BT)
    start = pd.Timestamp("2020-01-01", tz="UTC").value
    out = []
    for i in range(n):
        p = f"{100 + i * 0.1:.2f}"
        out.append(Bar(bt, Price.from_str(p), Price.from_str(p), Price.from_str(p), Price.from_str(p),
                       Quantity.from_str("10"), start + i * DAY_NS, start + (i + 1) * DAY_NS - 1))
    ParquetDataCatalog(str(path)).write_data(out)


def test_closes_for_keeps_last_n(tmp_path) -> None:
    write_bars(tmp_path, 60)
    closes = closes_for(BarReader(str(tmp_path)), BT, 40)
    assert len(closes) == 40
    assert closes.index[-1] == pd.Timestamp("2020-02-29", tz="UTC")


def test_metric_rows_skip_short_windows_and_use_last_bar_date(tmp_path) -> None:
    write_bars(tmp_path, 60)
    closes = closes_for(BarReader(str(tmp_path)), BT, 300)
    item = SimpleNamespace(symbol="AAPL", exchange="NASDAQ", asset_class="equity")
    rows = metric_rows(item, closes, [20, 252], datetime(2026, 1, 1, tzinfo=timezone.utc))
    # window 20 < 30 bars minimum is skipped; 252 uses all 60 bars
    assert [row[5] for row in rows] == [252]
    assert rows[0][:5] == ("AAPL", "NASDAQ", "equity", "daily", pd.Timestamp("2020-02-29").date())
    assert rows[0][6] > 0   # total return of a rising series

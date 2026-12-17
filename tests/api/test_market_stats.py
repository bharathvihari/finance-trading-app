"""Comparison alignment across different trading days, stats, and overview rows."""
import pandas as pd
import pytest

from app.lib import market_stats as ms


def series(values: dict[str, float]) -> pd.Series:
    return pd.Series(list(values.values()), index=pd.to_datetime(list(values.keys())))


def test_carry_and_common_joins_differ_on_holidays() -> None:
    us = series({"2025-01-02": 100, "2025-01-03": 102, "2025-01-06": 104})
    other = series({"2025-01-02": 50, "2025-01-06": 55})          # closed on 01-03
    carry = ms.align({"us": us, "other": other}, "carry")
    common = ms.align({"us": us, "other": other}, "common")
    assert list(carry.index.strftime("%m-%d")) == ["01-02", "01-03", "01-06"]
    assert carry.loc["2025-01-03", "other"] == 50                   # carried forward
    assert list(common.index.strftime("%m-%d")) == ["01-02", "01-06"]


def test_rebase_starts_when_all_have_prices() -> None:
    old = series({"2025-01-02": 10, "2025-01-03": 11, "2025-01-06": 12})
    young = series({"2025-01-03": 200, "2025-01-06": 220})
    table = ms.rebase(ms.align({"old": old, "young": young}, "carry"))
    assert table.index[0] == pd.Timestamp("2025-01-03")
    assert table.iloc[0].tolist() == [100.0, 100.0]
    assert table.loc["2025-01-06", "young"] == pytest.approx(110.0)


def test_series_stats() -> None:
    s = series({"2024-01-01": 100, "2024-07-01": 50, "2025-01-01": 150})
    stats = ms.series_stats(s)
    assert stats["total_return"] == 50.0
    assert stats["max_drawdown"] == -50.0
    assert stats["cagr"] == pytest.approx(50.0, abs=0.5)


def test_overview_row() -> None:
    days = pd.bdate_range("2024-01-01", "2025-06-30")
    closes = pd.Series(range(100, 100 + len(days)), index=days, dtype=float)
    row = ms.overview_row(closes)
    assert row["last_date"] == "2025-06-30"
    assert row["chg_1d"] > 0 and row["chg_1y"] > 0 and row["chg_ytd"] > 0
    assert row["from_52w_high"] == 0.0                              # rising series: at its high
    assert row["vs_sma200"] > 0
    assert ms.overview_row(pd.Series(dtype=float))["last_close"] is None

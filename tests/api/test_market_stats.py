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


def test_high_distances_per_window() -> None:
    days = pd.bdate_range("2024-01-01", "2024-12-31")
    closes = pd.Series(100.0, index=days)
    closes[pd.Timestamp("2024-03-15")] = 150.0   # 52-week high, older than 3 months
    closes[pd.Timestamp("2024-11-04")] = 125.0   # 3-month high
    closes[pd.Timestamp("2024-12-16")] = 110.0   # 1-month high
    closes[pd.Timestamp("2024-12-27")] = 105.0   # 1-week high
    closes[pd.Timestamp("2024-12-31")] = 100.0
    row = ms.high_low_distances(closes)
    assert row["last_close"] == 100.0 and row["last_date"] == "2024-12-31"
    assert row["52w_high"] == 150.0 and row["52w_high_date"] == "2024-03-15"
    assert row["from_52w_high"] == round((100 / 150 - 1) * 100, 2)
    assert row["3m_high"] == 125.0 and row["from_3m_high"] == -20.0
    assert row["1m_high"] == 110.0 and row["from_1m_high"] == round((100 / 110 - 1) * 100, 2)
    assert row["1w_high"] == 105.0 and row["1w_high_date"] == "2024-12-27"


def test_high_distances_new_high_and_empty() -> None:
    closes = pd.Series([10.0, 11.0, 12.0], index=pd.bdate_range("2024-06-03", periods=3))
    row = ms.high_low_distances(closes)
    assert row["from_52w_high"] == 0.0 and row["from_1w_high"] == 0.0
    assert ms.high_low_distances(pd.Series(dtype=float))["last_close"] is None


def test_low_distances() -> None:
    days = pd.bdate_range("2024-01-01", "2024-12-31")
    closes = pd.Series(100.0, index=days)
    closes[pd.Timestamp("2024-02-15")] = 50.0    # 52-week low
    closes[pd.Timestamp("2024-12-26")] = 80.0    # 1-week (and 1-month, 3-month) low
    row = ms.high_low_distances(closes)
    assert row["52w_low"] == 50.0 and row["from_52w_low"] == 100.0
    assert row["1w_low"] == 80.0 and row["1w_low_date"] == "2024-12-26" and row["from_1w_low"] == 25.0

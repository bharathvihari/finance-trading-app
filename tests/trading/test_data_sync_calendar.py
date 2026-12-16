from datetime import date
from pathlib import Path

import pandas as pd

from data_sync.trading_calendar import calendar_code_for, export_calendars, sessions_between


def test_known_closures_and_sessions() -> None:
    days = set(sessions_between("NASDAQ", date(2001, 9, 1), date(2001, 9, 30)))
    assert date(2001, 9, 10) in days
    assert not any(date(2001, 9, d) in days for d in (11, 12, 13, 14))  # 9/11 closure
    assert date(2004, 1, 29) in set(sessions_between("NASDAQ", date(2004, 1, 26), date(2004, 1, 30)))
    assert date(2012, 10, 29) not in set(sessions_between("NYSE", date(2012, 10, 26), date(2012, 10, 31)))  # Sandy
    assert sessions_between("NYSE", date(2024, 1, 5), date(2024, 1, 1)) == []


def test_index_venues_use_nyse_calendar() -> None:
    assert calendar_code_for("CBOE") == "XNYS"
    assert calendar_code_for("NASDAQ") == "XNAS"


def test_export_writes_parquet_and_holiday_csv(tmp_path: Path) -> None:
    paths = export_calendars(tmp_path, codes=("XNYS",))
    frame = pd.read_parquet(paths[0])
    xmas = frame[frame["date"] == date(2024, 12, 25)].iloc[0]
    assert not xmas["is_trading_day"] and "Christmas" in xmas["holiday_name"]
    assert frame[frame["date"] == date(2001, 9, 11)].iloc[0]["holiday_name"] == "Special closure"
    assert (tmp_path / "XNYS_holidays.csv").exists()

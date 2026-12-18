"""NSE's trading-holiday list: when it is asked for, how it is kept, and Diwali Muhurat days. No network."""
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from data_sync import nse_holidays as nh
from data_sync.config import SyncConfig
from data_sync.nse_archive import candidate_days
from data_sync.scheduler import after_sync_commands

BODY = {"CM": [
    {"tradingDate": "26-Jan-2027", "description": "Republic Day", "morning_session": None, "evening_session": None},
    {"tradingDate": "29-Oct-2027", "description": "Diwali Laxmi Pujan*", "morning_session": None,
     "evening_session": "18:15-19:15"},
], "FO": []}


def test_parse_and_diwali() -> None:
    got = nh.parse_nse(BODY)
    assert got[date(2027, 1, 26)] == "Republic Day"
    assert got[date(2027, 10, 29)] == "Diwali Laxmi Pujan* (evening session 18:15-19:15)"
    assert nh.diwali_days(got) == [date(2027, 10, 29)]
    assert nh.diwali_days({date(2026, 11, 10): "Diwali-Balipratipada"}) == []   # no session on that one


def test_when_nse_is_asked() -> None:
    have_2026 = {date(2026, 1, 26): "Republic Day"}
    # Mid-year with the current year kept: never.
    assert nh.due(date(2026, 6, 1), have_2026, None) is None
    # December: on the 1st, 8th, 15th, 22nd and 29th (or the first night after), until next year is there.
    assert nh.due(date(2026, 12, 1), have_2026, None)
    assert nh.due(date(2026, 12, 5), have_2026, date(2026, 12, 1)) is None
    assert nh.due(date(2026, 12, 9), have_2026, date(2026, 12, 1))          # the 8th was missed: caught up
    assert nh.due(date(2026, 12, 9), have_2026, date(2026, 12, 8)) is None
    assert nh.due(date(2026, 12, 30), have_2026, date(2026, 12, 22))
    assert nh.due(date(2026, 12, 15), {**have_2026, date(2027, 1, 26): "x"}, date(2026, 12, 8)) is None
    # A new install without the current year: asked, then at most once a week.
    assert nh.due(date(2027, 3, 1), have_2026, None)
    assert nh.due(date(2027, 3, 4), have_2026, date(2027, 3, 1)) is None
    assert nh.due(date(2027, 3, 8), have_2026, date(2027, 3, 1))


def test_update_keeps_the_list_and_remembers_the_ask(tmp_path) -> None:
    path, check = tmp_path / "nse_holidays.csv", tmp_path / "check.json"
    nh.save_holidays({date(2026, 1, 26): "Republic Day"}, path)
    calls = []

    def fetch():
        calls.append(1)
        return nh.parse_nse(BODY)

    result = nh.update(date(2026, 12, 1), check, fetch, path, log=lambda *_: None)
    assert result["asked"] and result["years"] == [2026, 2027] and len(calls) == 1
    assert nh.load_holidays(path)[date(2027, 10, 29)].startswith("Diwali Laxmi Pujan*")
    # Next December date: next year is there now, so NSE is not asked again.
    assert nh.update(date(2026, 12, 8), check, fetch, path, log=lambda *_: None)["asked"] is False
    assert len(calls) == 1


def test_a_refusal_stops(tmp_path) -> None:
    http = SimpleNamespace(get=lambda *a, **k: SimpleNamespace(status_code=403))
    with pytest.raises(nh.NseRefusedHolidays):
        nh.fetch_nse(http)


def test_kept_2026_list_matches_and_adds_sunday_muhurat() -> None:
    kept = nh.load_holidays()
    assert kept[date(2026, 1, 15)].startswith("Municipal Corporation Election")
    assert nh.diwali_days(kept) == [date(2026, 11, 8)]
    # Sunday 8 Nov 2026 (Muhurat) is tried by the price download; the Saturday after is not.
    days = candidate_days(date(2026, 11, 2), date(2026, 11, 14))
    assert date(2026, 11, 8) in days and date(2026, 11, 14) not in days


def test_app_treats_an_nse_only_holiday_as_closed() -> None:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "api"))
    from app.lib import live_prices as lp
    from app.lib import sync_health as sh

    # Pretend NSE announced Wednesday 2026-12-16 as a holiday that the free calendar does not know.
    extra = {pd.Timestamp("2026-12-16")}
    noon_ist = datetime(2026, 12, 16, 6, 30, tzinfo=timezone.utc)
    assert lp.current_session(noon_ist, "XBOM") == (pd.Timestamp("2026-12-16"), True)
    assert lp.current_session(noon_ist, "XBOM", extra) == (pd.Timestamp("2026-12-15"), False)
    next_morning = datetime(2026, 12, 17, 6, 30, tzinfo=timezone.utc)
    assert sh.expected_last_session_india(next_morning) == pd.Timestamp("2026-12-16")
    assert sh.expected_last_session_india(next_morning, extra) == pd.Timestamp("2026-12-15")
    assert pd.Timestamp("2026-01-15") in sh.load_nse_holidays(str(Path(__file__).resolve().parents[2] / "config" / "nautilus_sync.yaml"))


def test_nightly_step_only_with_india() -> None:
    names = [n for n, _ in after_sync_commands(SyncConfig.model_validate({"india": {"enabled": True}}))]
    assert names.index("nse_holidays") < names.index("india_daily")
    assert "nse_holidays" not in [n for n, _ in after_sync_commands(SyncConfig())]

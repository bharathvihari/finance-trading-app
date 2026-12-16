"""Exchange trading calendars (trading days, holidays, one-off closures).

IB does not publish historical holidays (contract details only carry trading
hours for the next few days), so the calendar comes from the open-source
``exchange_calendars`` package, which covers NYSE and NASDAQ back to 1970,
including one-off closures such as 9/11 (2001) and Hurricane Sandy (2012).
"""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path

import pandas as pd

CALENDAR_START = "1970-01-01"

# IB venue -> exchange_calendars code. US indices follow the NYSE session calendar.
VENUE_TO_CALENDAR = {
    "NASDAQ": "XNAS",
    "NYSE": "XNYS",
    "ARCA": "XNYS",
    "AMEX": "XNYS",
    "CBOE": "XNYS",
    "CME": "XNYS",
}


def calendar_code_for(exchange: str) -> str:
    return VENUE_TO_CALENDAR.get(exchange.upper(), "XNYS")


@lru_cache(maxsize=8)
def _calendar(code: str):
    import exchange_calendars as xcals

    return xcals.get_calendar(code, start=CALENDAR_START)


def sessions_between(exchange: str, first: date, last: date) -> list[date]:
    """Trading days from ``first`` to ``last`` inclusive for the exchange."""
    if last < first:
        return []
    cal = _calendar(calendar_code_for(exchange))
    lo = max(pd.Timestamp(first), cal.first_session)
    hi = min(pd.Timestamp(last), cal.last_session)
    if hi < lo:
        return []
    return [ts.date() for ts in cal.sessions_in_range(lo, hi)]


def calendar_frame(code: str) -> pd.DataFrame:
    """Every weekday from 1970 to the calendar's end: trading day or closed, and why."""
    cal = _calendar(code)
    days = pd.bdate_range(cal.first_session, cal.last_session)
    sessions = set(cal.sessions)

    names: dict[pd.Timestamp, str] = {}
    regular = cal.regular_holidays
    if regular is not None:
        named = regular.holidays(days[0], days[-1], return_name=True)
        names.update({pd.Timestamp(k).normalize(): str(v) for k, v in named.items()})
    for adhoc in cal.adhoc_holidays or []:
        names.setdefault(pd.Timestamp(adhoc).tz_localize(None).normalize(), "Special closure")

    rows = []
    for day in days:
        is_session = day in sessions
        rows.append(
            {
                "date": day.date(),
                "year": day.year,
                "is_trading_day": is_session,
                "holiday_name": None if is_session else names.get(day.normalize(), "Closed"),
            }
        )
    return pd.DataFrame(rows)


def export_calendars(directory: Path, codes: tuple[str, ...] = ("XNYS", "XNAS")) -> list[Path]:
    """Save each calendar as data/calendars/<CODE>.parquet (+ a holidays-only CSV for reading)."""
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for code in codes:
        frame = calendar_frame(code)
        parquet_path = directory / f"{code}.parquet"
        frame.to_parquet(parquet_path, index=False)
        frame[~frame["is_trading_day"]].to_csv(directory / f"{code}_holidays.csv", index=False)
        written.append(parquet_path)
    return written

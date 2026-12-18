"""
Health of the price sync, for the data health widget.

Joins three sources by catalog id (e.g. "AAPL.NASDAQ"):
  - the instrument list: config/nautilus_sync.yaml (app.lib.universe);
  - what is stored: the catalog's file intervals (no bar data is read);
  - what the sync remembers: data/nautilus_catalog/sync_state.json
    (unresolved symbols, overlap mismatches, IB-missing days, Yahoo-filled days, errors, run times).

Status per instrument, worst first:
  problem  - not available at IB, nothing stored, or the last run failed for it
  stale    - last stored day is older than the last trading day the nightly sync should have stored
  check    - stored and current, but a flag needs a look (overlap mismatch, blank days)
  ok
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from app.lib.universe import Instrument

NEW_YORK = ZoneInfo("America/New_York")
KOLKATA = ZoneInfo("Asia/Kolkata")
STATUS_ORDER = {"problem": 0, "stale": 1, "check": 2, "ok": 3}


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError):
        return {}


def load_sync_state(catalog_path: str) -> dict:
    """sync_state.json (IB sync), with india_state.json (Indian stocks, ADR-020) merged in."""
    state = _read_json(Path(catalog_path) / "sync_state.json")
    # Indian stocks (ADR-020) and gold / dollar-rupee (ADR-022) keep their own state files.
    for name in ("india_state.json", "markets_state.json"):
        extra = _read_json(Path(catalog_path) / name)
        if extra:
            state.setdefault("instruments", {}).update(extra.get("instruments") or {})
            state.setdefault("runs", {}).update(extra.get("runs") or {})
    return state


def load_nse_holidays(sync_config_path: str | None) -> set:
    """Weekday dates in NSE's holiday list (config/calendars/nse_holidays.csv next to the sync config), as
    midnight Timestamps; empty if there is no list. Kept by `python -m data_sync.nse_holidays`."""
    if not sync_config_path:
        return set()
    path = Path(sync_config_path).parent / "calendars" / "nse_holidays.csv"
    try:
        frame = pd.read_csv(path, dtype=str)
    except (OSError, ValueError):
        return set()
    days = {pd.Timestamp(d).normalize() for d in frame.get("date", [])}
    return {d for d in days if d.weekday() < 5}


def expected_last_session_india(now_utc: datetime, nse_holidays: set | None = None) -> pd.Timestamp:
    """The latest Indian trading day whose bar should be stored by `now_utc`.

    The nightly step (after the US sync, about 08:30 in India) stores the previous Indian day, so a day's
    bar is expected from 10:00 India time the next day. Uses the Bombay calendar (XBOM), else weekdays.
    """
    local = now_utc.astimezone(KOLKATA)
    cutoff = (local - timedelta(hours=10)).date() - timedelta(days=1)
    try:
        import exchange_calendars as xcals
        cal = xcals.get_calendar("XBOM")
        sessions = cal.sessions_in_range(pd.Timestamp(cutoff) - pd.Timedelta(days=14), pd.Timestamp(cutoff))
        # NSE's own list wins where it has a holiday the free calendar does not know yet.
        sessions = [s for s in (pd.Timestamp(x).tz_localize(None).normalize() for x in sessions)
                    if s not in (nse_holidays or set())]
        if sessions:
            return sessions[-1]
    except Exception:
        pass
    day = pd.Timestamp(cutoff)
    while day.weekday() >= 5:
        day -= pd.Timedelta(days=1)
    return day.normalize()


def expected_last_session(now_utc: datetime, sync_hour_ny: int = 22) -> pd.Timestamp:
    """The latest US trading day whose bar the nightly sync should have stored by `now_utc`.

    A session's bar is expected once New York time has passed the sync hour (+1h margin)
    on that day. Uses the NYSE calendar from `exchange_calendars` when installed,
    otherwise weekdays only.
    """
    ny = now_utc.astimezone(NEW_YORK)
    cutoff = ny.date() if ny.hour >= sync_hour_ny + 1 else (ny - timedelta(days=1)).date()
    try:
        import exchange_calendars as xcals
        cal = xcals.get_calendar("XNYS")
        sessions = cal.sessions_in_range(pd.Timestamp(cutoff) - pd.Timedelta(days=14), pd.Timestamp(cutoff))
        if len(sessions):
            return pd.Timestamp(sessions[-1]).tz_localize(None).normalize()
    except Exception:
        pass
    day = pd.Timestamp(cutoff)
    while day.weekday() >= 5:
        day -= pd.Timedelta(days=1)
    return day.normalize()


def health_rows(universe: list[Instrument], last_dates: dict[str, pd.Timestamp], state: dict,
                expected: pd.Timestamp, bar_suffix: str,
                expected_by_exchange: dict[str, pd.Timestamp] | None = None) -> list[dict]:
    instruments_state = state.get("instruments") or {}
    rows = []
    for item in universe:
        expected_day = (expected_by_exchange or {}).get(item.exchange, expected)
        st = instruments_state.get(item.id) or {}
        last = last_dates.get(item.id + bar_suffix)
        last_day = last.tz_localize(None).normalize() if last is not None and last.tzinfo else last
        notes: list[str] = []
        status = "ok"
        if st.get("unresolved"):
            status = "problem"
            notes.append("not available at IB" + (f": {st['unresolved_reason']}" if st.get("unresolved_reason") else ""))
        elif last_day is None:
            status = "problem"
            notes.append("nothing stored yet")
        elif last_day < expected_day:
            status = "stale"
            notes.append(f"{len(pd.bdate_range(last_day + pd.Timedelta(days=1), expected_day))} trading day(s) behind")
        if st.get("last_error"):
            status = "problem" if status == "ok" else status
            notes.append(f"last error: {st['last_error']}")
        if st.get("overlap_mismatch"):
            source = {"NSE": "NSE's file", "BSE": "Yahoo", "FX": "the Fed's rate", "SPOT": "IBKR"}.get(item.exchange, "IB")
            notes.append(f"overlap mismatch {str(st.get('overlap_mismatch_utc') or '')[:10]}: "
                         f"stored days differ from {source} (often a split); re-download this stock")
            status = "check" if status == "ok" else status
        if st.get("blank_days"):
            notes.append(f"{len(st['blank_days'])} day(s) left blank")
            status = "check" if status == "ok" else status
        rows.append({
            "instrument": item.id,
            "label": item.label,
            "exchange": item.exchange,
            "priority": item.priority,
            "status": status,
            "last_bar": last_day.strftime("%Y-%m-%d") if last_day is not None else None,
            "history_complete": bool(st.get("history_complete")),
            "ib_missing_days": len(st.get("ib_missing_days") or []),
            "yahoo_filled_days": len(st.get("yahoo_filled_days") or []),
            "notes": "; ".join(notes),
        })
    rows.sort(key=lambda r: (STATUS_ORDER[r["status"]], not r["priority"], r["instrument"]))
    return rows


LIVE_CHECK_FILE = "live_sources_check.json"   # written nightly by scripts/check_live_prices.py --save
LIVE_CHECK_MAX_AGE_DAYS = 3


def live_source_rows(catalog_path: str, now_utc: datetime | None = None) -> list[dict]:
    """One data health row per live-price source, from the last nightly check; [] if it never ran."""
    data = _read_json(Path(catalog_path) / LIVE_CHECK_FILE)
    now_utc = now_utc or utc_now()
    rows = []
    for src in data.get("sources") or []:
        checked = pd.Timestamp(src.get("checked_utc") or data.get("checked_utc"))
        checked = checked.tz_localize("UTC") if checked.tzinfo is None else checked
        if not src.get("set_up"):
            status, note = "check", "not set up: no key in .env"
        elif not src.get("answered"):
            status, note = "problem", "no prices" + (f": {src['error']}" if src.get("error") else "")
        elif src["answered"] < src.get("asked", 0):
            status, note = "check", f"{src['answered']}/{src['asked']} prices"
        else:
            status, note = "ok", f"{src['answered']}/{src['asked']} prices in {src.get('seconds', 0)}s"
        if (now_utc - checked.to_pydatetime()).days > LIVE_CHECK_MAX_AGE_DAYS:
            status = "stale" if status == "ok" else status
            note += f"; last checked {checked.date()}"
        rows.append({"instrument": f"live:{src['source']}", "label": f"Live prices: {src['source']}",
                     "exchange": "live", "priority": False, "status": status,
                     "last_bar": checked.strftime("%Y-%m-%d"), "history_complete": True,
                     "ib_missing_days": 0, "yahoo_filled_days": 0, "notes": note})
    return rows


def run_summary(state: dict) -> list[dict]:
    out = []
    for mode, run in (state.get("runs") or {}).items():
        out.append({
            "mode": mode,
            "last_status": run.get("last_status"),
            "last_run_utc": run.get("last_run_utc"),
            "last_success_utc": run.get("last_success_utc"),
            "errors": len((run.get("last_summary") or {}).get("errors") or []),
        })
    return out


def utc_now() -> datetime:
    return datetime.now(timezone.utc)

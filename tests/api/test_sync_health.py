"""Data health: expected trading day and per-instrument status."""
from datetime import datetime, timezone

import pandas as pd

from app.lib import sync_health as sh
from app.lib.universe import Instrument

SUFFIX = "-1-DAY-LAST-EXTERNAL"


def test_expected_last_session_waits_for_the_nightly_sync() -> None:
    # Thu 2026-12-17 15:00 New York (20:00 UTC): today's bar not expected yet -> Wed 12-16.
    assert sh.expected_last_session(datetime(2026, 12, 17, 20, 0, tzinfo=timezone.utc)) == pd.Timestamp("2026-12-16")
    # Fri 2026-12-18 00:30 New York (05:30 UTC) is after Thursday's 22:00 sync -> Thu 12-17.
    assert sh.expected_last_session(datetime(2026, 12, 18, 5, 30, tzinfo=timezone.utc)) == pd.Timestamp("2026-12-17")
    # Sunday -> Friday.
    assert sh.expected_last_session(datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)) == pd.Timestamp("2026-12-18")


def test_health_rows_statuses() -> None:
    universe = [Instrument("AAPL.NASDAQ", "AAPL", "NASDAQ", "equity", True),
                Instrument("MSFT.NASDAQ", "MSFT", "NASDAQ", "equity", True),
                Instrument("KO.NYSE", "KO", "NYSE", "equity", False),
                Instrument("EA.NASDAQ", "EA", "NASDAQ", "equity", False),
                Instrument("V.NYSE", "V", "NYSE", "equity", False)]
    expected = pd.Timestamp("2026-12-16")
    last = {"AAPL.NASDAQ" + SUFFIX: pd.Timestamp("2026-12-16", tz="UTC"),
            "MSFT.NASDAQ" + SUFFIX: pd.Timestamp("2026-12-14", tz="UTC"),
            "KO.NYSE" + SUFFIX: pd.Timestamp("2026-12-16", tz="UTC")}
    state = {"instruments": {
        "KO.NYSE": {"overlap_mismatch": "close 60.1 vs 30.05", "overlap_mismatch_utc": "2026-12-16T03:00:00Z"},
        "EA.NASDAQ": {"unresolved": True, "unresolved_reason": "delisted"}}}
    rows = {r["instrument"]: r for r in sh.health_rows(universe, last, state, expected, SUFFIX)}
    assert rows["AAPL.NASDAQ"]["status"] == "ok"
    assert rows["MSFT.NASDAQ"]["status"] == "stale" and "2 trading day" in rows["MSFT.NASDAQ"]["notes"]
    assert rows["KO.NYSE"]["status"] == "check" and "split" in rows["KO.NYSE"]["notes"]
    assert rows["EA.NASDAQ"]["status"] == "problem" and "delisted" in rows["EA.NASDAQ"]["notes"]
    assert rows["V.NYSE"]["status"] == "problem" and "nothing stored" in rows["V.NYSE"]["notes"]
    order = [r["status"] for r in sh.health_rows(universe, last, state, expected, SUFFIX)]
    assert order == sorted(order, key=lambda s: sh.STATUS_ORDER[s])


def test_run_summary() -> None:
    state = {"runs": {"backfill": {"last_status": "success", "last_run_utc": "2026-12-17T03:00:00Z",
                                   "last_success_utc": "2026-12-17T03:40:00Z",
                                   "last_summary": {"errors": ["x", "y"]}}}}
    assert sh.run_summary(state) == [{"mode": "backfill", "last_status": "success",
                                      "last_run_utc": "2026-12-17T03:00:00Z",
                                      "last_success_utc": "2026-12-17T03:40:00Z", "errors": 2}]

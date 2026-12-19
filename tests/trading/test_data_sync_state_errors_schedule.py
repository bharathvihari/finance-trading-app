from datetime import datetime, timezone
from pathlib import Path

from data_sync.config import ScheduleConfig
from data_sync.ib_errors import IbErrorKind, IbErrorRecorder, classify
from data_sync.scheduler import compute_next_run, missed_run, most_recent_scheduled
from data_sync.state import SyncStateStore


def test_state_round_trip(tmp_path: Path) -> None:
    store = SyncStateStore(tmp_path / "catalog" / "sync_state.json")
    state = store.load()
    state.instrument("AAPL.NASDAQ").history_complete = True
    state.instrument("AAPL.NASDAQ").earliest_year_checked = 1985
    state.mark_run_started("daily")
    state.mark_run_finished("daily", ok=True, summary={"bars_written": 3})
    store.save(state)

    loaded = store.load()
    assert loaded.instrument("AAPL.NASDAQ").history_complete is True
    assert loaded.instrument("AAPL.NASDAQ").earliest_year_checked == 1985
    assert loaded.run("daily").last_status == "success"
    assert loaded.run("daily").last_success_utc is not None
    assert not list((tmp_path / "catalog").glob(".sync_state-*.tmp"))


def test_classify_ib_errors() -> None:
    assert classify(162, "Historical Market Data Service error message:HMDS query returned no data") is IbErrorKind.NO_DATA
    assert classify(162, "Historical data request pacing violation") is IbErrorKind.PACING
    assert classify(162, "No market data permissions for ISLAND STK") is IbErrorKind.NO_PERMISSION
    assert classify(200, "No security definition has been found for the request") is IbErrorKind.NO_SECURITY_DEFINITION
    assert classify(2104, "Market data farm connection is OK") is IbErrorKind.INFO
    assert classify(1100, "Connectivity between IB and TWS has been lost") is IbErrorKind.CONNECTIVITY
    assert classify(10314, "End Date/Time is invalid") is IbErrorKind.OTHER


class _FakeIbClient:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def process_error(self, *, req_id, error_code, error_string, advanced_order_reject_json=""):
        self.calls.append((req_id, error_code, error_string))


def test_recorder_wraps_and_drains() -> None:
    import asyncio

    client = _FakeIbClient()
    recorder = IbErrorRecorder(client)
    assert recorder.install() is True
    asyncio.run(client.process_error(req_id=5, error_code=162, error_string="pacing violation"))
    asyncio.run(client.process_error(req_id=-1, error_code=2104, error_string="farm OK"))
    assert client.calls[0][1] == 162  # original still invoked
    drained = recorder.drain()
    assert [e.kind for e in drained] == [IbErrorKind.PACING]  # INFO filtered out
    assert recorder.drain() == []


def test_schedule_math_weekdays_only() -> None:
    schedule = ScheduleConfig(time="22:00", timezone="America/New_York", weekdays_only=True)
    friday_late = datetime(2026, 12, 19, 4, 30, tzinfo=timezone.utc)  # Fri 23:30 ET
    assert compute_next_run(friday_late, schedule) == datetime(2026, 12, 22, 3, 0, tzinfo=timezone.utc)  # Mon 22:00 ET
    assert most_recent_scheduled(friday_late, schedule) == datetime(2026, 12, 19, 3, 0, tzinfo=timezone.utc)
    assert missed_run(None, friday_late, schedule)
    assert not missed_run(datetime(2026, 12, 19, 3, 5, tzinfo=timezone.utc), friday_late, schedule)
    assert missed_run(datetime(2026, 12, 18, 3, 5, tzinfo=timezone.utc), friday_late, schedule)


def test_schedule_same_day_when_before_time() -> None:
    schedule = ScheduleConfig(time="22:00", timezone="UTC", weekdays_only=False)
    now = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
    assert compute_next_run(now, schedule) == datetime(2026, 12, 16, 22, 0, tzinfo=timezone.utc)


def test_invalid_end_time_means_no_older_data() -> None:
    from data_sync.ib_errors import IbErrorKind, classify
    assert classify(162, "Historical Market Data Service error message:Invalid end time") is IbErrorKind.NO_DATA
    assert classify(162, "Historical Market Data Service error message:API historical data query cancelled") is IbErrorKind.OTHER


def test_parse_head_timestamp_formats() -> None:
    from data_sync.head_timestamp import parse_head_timestamp
    assert parse_head_timestamp("345479400").date().isoformat() == "1980-12-12"
    assert parse_head_timestamp("19801212-14:30:00").date().isoformat() == "1980-12-12"
    assert parse_head_timestamp("19801212 14:30:00").date().isoformat() == "1980-12-12"
    assert parse_head_timestamp("") is None


def test_after_sync_fetches_events_from_repo_root() -> None:
    import os

    from data_sync.config import AfterSyncConfig, SyncConfig
    from data_sync.scheduler import after_sync_commands, after_sync_env

    steps = after_sync_commands(SyncConfig())
    assert [name for name, _ in steps] == ["fetch_events", "check_live_sources"]
    assert steps[0][1][-2:] == ["-m", "jobs.fetch_events"]
    assert after_sync_env()["PYTHONPATH"].split(os.pathsep)[0].replace("\\", "/").endswith("apps/workers")
    assert [n for n, _ in after_sync_commands(SyncConfig(after_sync=AfterSyncConfig(fetch_events=False)))] == ["check_live_sources"]


def test_after_sync_ibkr_import_only_when_turned_on() -> None:
    from data_sync.config import AfterSyncConfig, SyncConfig
    from data_sync.scheduler import after_sync_commands

    steps = after_sync_commands(SyncConfig(after_sync=AfterSyncConfig(import_ibkr=True)))
    assert [name for name, _ in steps] == ["fetch_events", "import_ibkr", "check_live_sources"]
    assert steps[1][1][-3:] == ["-m", "jobs.import_trades", "ibkr"]


def test_state_save_retries_while_file_is_locked(tmp_path, monkeypatch) -> None:
    """Windows: replacing sync_state.json fails while another process reads it."""
    import os as _os

    from data_sync import state as state_mod

    store = state_mod.SyncStateStore(tmp_path / "sync_state.json")
    st = store.load()
    st.instrument("AAPL.NASDAQ").history_complete = True
    real_replace = _os.replace
    calls = {"n": 0}

    def locked_twice(src, dst):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError(5, "Access is denied")
        return real_replace(src, dst)

    monkeypatch.setattr(state_mod.os, "replace", locked_twice)
    monkeypatch.setattr(state_mod, "REPLACE_WAIT_SECONDS", 0.0)
    store.save(st)
    assert calls["n"] == 3
    assert store.load().instrument("AAPL.NASDAQ").history_complete is True
    assert not list(tmp_path.glob(".sync_state-*.tmp"))  # temp file cleaned up


def test_no_instrument_uses_a_windows_reserved_name() -> None:
    """The catalog makes one folder per instrument; Windows refuses CON, PRN, AUX, NUL, COM1-9, LPT1-9
    (2026-12-19: CON.NYSE stopped the whole backfill)."""
    import re

    from data_sync.config import default_config_path, load_sync_config
    from data_sync.universe import build_universe

    reserved = re.compile(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", re.I)
    universe = build_universe(load_sync_config(default_config_path()).universe)
    bad = [i.instrument_id.value for i in universe if reserved.fullmatch(i.instrument_id.symbol.value.split("-")[0])]
    assert bad == []

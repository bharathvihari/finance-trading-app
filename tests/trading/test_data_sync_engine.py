"""Exercise backfill/daily logic against a fake Nautilus historic client (no TWS)."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pandas as pd
import pytest
from nautilus_trader.model.data import Bar
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.providers import TestInstrumentProvider

from data_sync.catalog_store import CatalogStore
from data_sync.config import ExchangeEquities, SyncConfig, UniverseConfig
from data_sync.ib_errors import IbError
from data_sync.jsonl_logger import JsonlLogger
from data_sync.state import SyncStateStore
from data_sync.sync import NautilusIbSync
from data_sync.universe import build_universe

DAY_NS = 86_400_000_000_000


def _bar(bar_type, day: pd.Timestamp) -> Bar:
    ts_event = day.normalize().value
    return Bar(
        bar_type,
        Price.from_str("100.00"),
        Price.from_str("101.00"),
        Price.from_str("99.00"),
        Price.from_str("100.50"),
        Quantity.from_str("1000"),
        ts_event,
        ts_event + DAY_NS - 1,
    )


class FakeRecorder:
    def __init__(self) -> None:
        self.pending: list[list[IbError]] = []

    def drain(self) -> list[IbError]:
        return self.pending.pop(0) if self.pending else []

    def peek(self) -> list[IbError]:
        return list(self.pending[0]) if self.pending else []

    def peek_connectivity_lost(self) -> bool:
        return False


class FakeHistoricClient:
    """Serves weekday bars between `available_from` and `available_to`."""

    def __init__(self, bar_type, available_from: str, available_to: str) -> None:
        self.bar_type = bar_type
        self.available = pd.bdate_range(available_from, available_to, tz="UTC")
        self.requests: list[dict] = []
        self.fail_next: list[list[IbError]] = []

    async def request_instruments(self, contracts=None, **_):
        return [TestInstrumentProvider.equity(c.symbol, "NASDAQ") for c in (contracts or [])]

    async def request_bars(self, *, bar_specifications, end_date_time, tz_name, start_date_time=None, duration=None, contracts=None, **_):
        end = pd.Timestamp(end_date_time, tz="UTC")
        symbol = contracts[0].symbol if contracts else None
        self.requests.append({"end": end, "start": start_date_time, "duration": duration, "symbol": symbol})
        if symbol not in (None, self.bar_type.instrument_id.symbol.value):
            return []  # the fake only has data for its own stock
        if start_date_time is not None:
            start = pd.Timestamp(start_date_time, tz="UTC")
        else:
            qty, unit = duration.split()
            delta = {"D": pd.Timedelta(days=int(qty)), "Y": pd.Timedelta(days=365 * int(qty))}[unit]
            start = end - delta
        days = [d for d in self.available if start <= d < end]
        return [_bar(self.bar_type, d) for d in days]


@pytest.fixture
def harness(tmp_path: Path):
    cfg = SyncConfig.model_validate(
        {
            "pacing": {"request_delay_seconds": 0.0, "pacing_backoff_seconds": [0.0, 0.0], "max_retries": 2},
            "backfill": {"start_year": 2019, "empty_years_to_stop": 2},
            "topup": {"overlap_days": 3},
            "catalog": {"consolidate_after_run": True},
            "universe": {"equities": {"NASDAQ": ExchangeEquities(symbols=["AAPL"]).model_dump()}},
        }
    )
    store = CatalogStore(tmp_path / "catalog")
    state_store = SyncStateStore(tmp_path / "catalog" / "sync_state.json")
    logger = JsonlLogger("test_sync", tmp_path / "logs", echo=False)
    sync = NautilusIbSync(cfg, store, state_store, logger)
    universe = build_universe(UniverseConfig.model_validate(cfg.universe.model_dump()))
    bar_type = universe[0].bar_type(cfg.bars.bar_spec)
    fake = FakeHistoricClient(bar_type, "2021-03-01", "2024-06-14")
    sync._client = fake
    sync._recorder = FakeRecorder()
    sync.yahoo_fetcher = lambda ticker, start, end: pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    return sync, store, universe, bar_type, fake


def test_backfill_walks_back_to_listing_and_marks_complete(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))

    summary = asyncio.run(sync.backfill(universe))

    assert summary.instruments_ok == 1
    assert summary.instruments_failed == 0
    frame = store.bars_to_frame(store.read_bars(bar_type))
    assert len(frame) == len(fake.available)
    assert frame["timestamp"].min().date().isoformat() == "2021-03-01"
    assert frame["timestamp"].max().date().isoformat() == "2024-06-14"
    assert len(store.intervals(bar_type)) == 1  # consolidated
    st = sync.state.instrument("AAPL.NASDAQ")
    assert st.history_complete is True
    assert st.consecutive_empty_years == 2  # stopped because IB had nothing older
    # Next run: history is finished and the stock is already up to date, so no requests at all.
    before = len(fake.requests)
    asyncio.run(sync.backfill(universe))
    assert len(fake.requests) == before


def _finished_history(sync, store, bar_type, last_day="2024-06-07"):
    """A stock whose history walk is done, with bars up to `last_day` (as on a normal night)."""
    store.write_bars([_bar(bar_type, d) for d in pd.bdate_range("2024-05-01", last_day, tz="UTC")])
    sync.state.instrument("AAPL.NASDAQ").history_complete = True


def test_finished_stock_is_still_topped_up(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    _finished_history(sync, store, bar_type)
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))

    summary = asyncio.run(sync.backfill(universe))

    assert summary.instruments_ok == 1
    assert summary.topped_up == 1
    assert summary.history_walks == 0  # history already finished: no year walk
    assert len(fake.requests) == 1 and fake.requests[0]["duration"].endswith(" D")
    assert summary.bars_written == 5  # Mon 10 .. Fri 14 June
    assert store.last_bar_ts(bar_type).date().isoformat() == "2024-06-14"
    # Same night again: already up to date, nothing requested or written.
    summary2 = asyncio.run(sync.backfill(universe))
    assert summary2.bars_written == 0 and summary2.topped_up == 0


def test_new_stock_gets_full_history_after_priority_stocks(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))
    _finished_history(sync, store, bar_type)
    universe = build_universe(
        UniverseConfig(equities={"NASDAQ": ExchangeEquities(priority_symbols=["AAPL"], symbols=["MSFT"])})
    )

    summary = asyncio.run(sync.backfill(universe))

    symbols = [r["symbol"] for r in fake.requests]
    assert symbols[0] == "AAPL" and set(symbols[1:]) == {"MSFT"}  # priority stock first, new stock after
    assert summary.history_walks == 1  # only the new stock walks its history
    assert sync.state.instrument("MSFT.NASDAQ").history_complete is True


def test_new_stock_with_no_data_walks_from_today(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))
    summary = asyncio.run(sync.backfill(universe))
    assert fake.requests[0]["duration"] == "1 Y"
    assert store.first_bar_ts(bar_type).date().isoformat() == "2021-03-01"


def test_pacing_error_retries_then_succeeds(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    _finished_history(sync, store, bar_type)  # one top-up request, so only the retry is counted
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))

    original = fake.request_bars
    calls = {"n": 0}

    async def flaky(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            sync._recorder.pending.append([IbError(1, 162, "Historical data request pacing violation")])
            return []
        return await original(**kwargs)

    fake.request_bars = flaky
    summary = asyncio.run(sync.backfill(universe))
    assert summary.instruments_ok == 1
    assert calls["n"] == 2


def test_no_security_definition_marks_unresolved(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))

    async def unknown(**kwargs):
        sync._recorder.pending.append([IbError(1, 200, "No security definition has been found for the request")])
        return []

    fake.request_bars = unknown
    summary = asyncio.run(sync.backfill(universe))
    assert summary.instruments_unresolved == 1
    assert sync.state.instrument("AAPL.NASDAQ").unresolved is True


def test_unfinished_session_bar_is_not_written() -> None:
    from data_sync.sync import drop_unfinished_bars, last_final_session_date
    from nautilus_trader.model.data import BarType

    bt = BarType.from_str("AAPL.NASDAQ-1-DAY-LAST-EXTERNAL")
    bars = [_bar(bt, pd.Timestamp("2026-12-15", tz="UTC")), _bar(bt, pd.Timestamp("2026-12-16", tz="UTC"))]
    during = pd.Timestamp("2026-12-16 16:39", tz="UTC")  # 11:39 New York, market open
    after = pd.Timestamp("2026-12-16 23:00", tz="UTC")   # 18:00 New York, session final
    assert last_final_session_date(during).isoformat() == "2026-12-15"
    assert len(drop_unfinished_bars(bars, during)) == 1
    assert len(drop_unfinished_bars(bars, after)) == 2


def _bar_with(bar_type, day: pd.Timestamp, close: str = "100.50", volume: str = "1000") -> Bar:
    ts_event = day.normalize().value
    return Bar(
        bar_type,
        Price.from_str("100.00"),
        Price.from_str("101.00"),
        Price.from_str("99.00"),
        Price.from_str(close),
        Quantity.from_str(volume),
        ts_event,
        ts_event + DAY_NS - 1,
    )


def test_compare_overlap_rules() -> None:
    from data_sync.sync import compare_overlap
    from nautilus_trader.model.data import BarType

    bt = BarType.from_str("AAPL.NASDAQ-1-DAY-LAST-EXTERNAL")
    day = pd.Timestamp("2024-06-10", tz="UTC")
    stored = {b.ts_init: b for b in [_bar_with(bt, day)]}

    assert compare_overlap([_bar_with(bt, day)], stored, 0.0001, 1.0) == (1, [])
    compared, problems = compare_overlap([_bar_with(bt, day, close="100.75")], stored, 0.0001, 1.0)
    assert compared == 1 and "close stored=100.5 ib=100.75" in problems[0]
    # 0.5% volume revision is tolerated, 5% is not
    assert compare_overlap([_bar_with(bt, day, volume="1005")], stored, 0.0001, 1.0)[1] == []
    assert "volume" in compare_overlap([_bar_with(bt, day, volume="1050")], stored, 0.0001, 1.0)[1][0]
    # A day that isn't stored yet is new data, not compared
    assert compare_overlap([_bar_with(bt, day + pd.Timedelta(days=1))], stored, 0.0001, 1.0) == (0, [])


def test_topup_flags_overlap_mismatch_without_overwriting(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    _finished_history(sync, store, bar_type)
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))

    original = fake.request_bars

    async def changed_history(**kwargs):
        bars = await original(**kwargs)
        # IB now reports a different close for a day we already stored (Thu 2024-06-06)
        return [
            _bar_with(bar_type, pd.Timestamp(b.ts_event, tz="UTC"), close="100.90")
            if pd.Timestamp(b.ts_event, tz="UTC").date().isoformat() == "2024-06-06"
            else b
            for b in bars
        ]

    fake.request_bars = changed_history
    summary = asyncio.run(sync.backfill(universe))

    assert summary.overlap_mismatches == 1
    assert summary.overlap_checked_bars >= 3
    assert summary.bars_written == 5  # new days still saved
    st = sync.state.instrument("AAPL.NASDAQ")
    assert "2024-06-06" in st.overlap_mismatch and "close" in st.overlap_mismatch
    stored = store.bars_to_frame(store.read_bars(bar_type))
    assert stored.loc[stored["timestamp"].dt.date.astype(str) == "2024-06-06", "close"].iloc[0] == 100.5  # not overwritten


def test_topup_overlap_ok_when_consistent(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    _finished_history(sync, store, bar_type)
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))
    summary = asyncio.run(sync.backfill(universe))
    assert summary.overlap_mismatches == 0
    assert summary.overlap_checked_bars >= 3
    assert sync.state.instrument("AAPL.NASDAQ").overlap_mismatch is None


def test_gap_repair_fills_days_ib_sends_later(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))
    days = pd.bdate_range("2024-05-01", "2024-06-14", tz="UTC")
    hole = {pd.Timestamp("2024-05-15", tz="UTC"), pd.Timestamp("2024-05-16", tz="UTC")}
    store.write_bars([_bar(bar_type, d) for d in days if d not in hole])

    from data_sync.sync import RunSummary
    sync._summary = RunSummary(mode="test")
    assert [d.isoformat() for d in sync.find_missing_days(universe[0])] == ["2024-05-15", "2024-05-16"]

    still = asyncio.run(sync.repair_gaps(universe[0]))
    assert still == []
    assert sync._summary.gap_days_filled == 2
    assert fake.requests[-1]["duration"].endswith(" D")
    assert sync.state.instrument("AAPL.NASDAQ").ib_missing_days == []


def test_days_ib_never_sends_are_recorded_and_not_reasked(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))
    hole = pd.Timestamp("2024-05-15", tz="UTC")
    store.write_bars([_bar(bar_type, d) for d in pd.bdate_range("2024-05-01", "2024-06-14", tz="UTC") if d != hole])
    fake.available = fake.available[fake.available != hole]  # IB doesn't have that day either

    from data_sync.sync import RunSummary
    sync._summary = RunSummary(mode="test")
    still = asyncio.run(sync.repair_gaps(universe[0]))
    assert [d.isoformat() for d in still] == ["2024-05-15"]
    assert sync.state.instrument("AAPL.NASDAQ").ib_missing_days == ["2024-05-15"]

    asked = len(fake.requests)
    asyncio.run(sync.repair_gaps(universe[0]))
    assert len(fake.requests) == asked  # known-missing day is not re-asked
    asyncio.run(sync.repair_gaps(universe[0], force=True))
    assert len(fake.requests) == asked + 1  # unless forced


def _yahoo_frame(days, scale=0.5, volume_scale=2.0, zero_volume_days=()):
    """Yahoo-like frame: prices half of IB's, volume double (as if split-adjusted differently)."""
    rows = {}
    for d in days:
        vol = 0.0 if d in zero_volume_days else 1000 * volume_scale
        rows[d] = {"open": 100.00 * scale, "high": 101.00 * scale, "low": 99.00 * scale, "close": 100.50 * scale, "volume": vol}
    return pd.DataFrame.from_dict(rows, orient="index")


def test_yahoo_fills_days_ib_lacks_scaled_to_ib(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))
    all_days = pd.bdate_range("2024-04-01", "2024-06-14", tz="UTC")
    holes = {pd.Timestamp("2024-05-15", tz="UTC"), pd.Timestamp("2024-05-16", tz="UTC")}
    no_trade = pd.Timestamp("2024-05-16", tz="UTC").date()
    store.write_bars([_bar(bar_type, d) for d in all_days if d not in holes])
    fake.available = fake.available[~fake.available.isin(list(holes))]  # IB lacks both days
    sync.yahoo_fetcher = lambda ticker, start, end: _yahoo_frame(
        [d.date() for d in all_days], zero_volume_days=(no_trade,)
    )

    from data_sync.sync import RunSummary
    sync._summary = RunSummary(mode="test")
    still = asyncio.run(sync.repair_gaps(universe[0]))

    assert [d.isoformat() for d in still] == ["2024-05-16"]  # Yahoo shows no trading -> blank
    st = sync.state.instrument("AAPL.NASDAQ")
    assert st.yahoo_filled_days == ["2024-05-15"]
    assert "zero volume" in st.blank_days["2024-05-16"]
    frame = store.bars_to_frame(store.read_bars(bar_type)).set_index("timestamp")
    filled = frame.loc[pd.Timestamp("2024-05-15", tz="UTC")]
    assert filled["close"] == 100.50  # Yahoo 50.25 scaled back to IB's numbers
    assert filled["volume"] == 1000.0  # Yahoo 2000 scaled by IB/Yahoo volume ratio 0.5
    rows = (sync.supplemental.path).read_text(encoding="utf-8").splitlines()
    assert len(rows) == 2 and "2024-05-15" in rows[1] and "yahoo" in rows[1]


def test_yahoo_blank_when_price_ratio_unsteady(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))
    all_days = pd.bdate_range("2024-04-01", "2024-06-14", tz="UTC")
    hole = pd.Timestamp("2024-05-15", tz="UTC")
    store.write_bars([_bar(bar_type, d) for d in all_days if d != hole])
    fake.available = fake.available[fake.available != hole]
    frame = _yahoo_frame([d.date() for d in all_days])
    frame.loc[pd.Timestamp("2024-05-14").date(), "close"] = 60.0  # a nearby day disagrees badly
    sync.yahoo_fetcher = lambda ticker, start, end: frame

    from data_sync.sync import RunSummary
    sync._summary = RunSummary(mode="test")
    still = asyncio.run(sync.repair_gaps(universe[0]))
    assert [d.isoformat() for d in still] == ["2024-05-15"]
    assert "not steady" in sync.state.instrument("AAPL.NASDAQ").blank_days["2024-05-15"]


def test_yahoo_ticker_mapping() -> None:
    from data_sync.universe import UniverseInstrument
    from data_sync.yahoo_fallback import yahoo_ticker

    assert yahoo_ticker(UniverseInstrument("BRK.B", "NYSE", "equity")) == "BRK-B"
    assert yahoo_ticker(UniverseInstrument("SPX", "CBOE", "index")) == "^GSPC"
    assert yahoo_ticker(UniverseInstrument("INDU", "CME", "index")) == "^DJI"
    assert yahoo_ticker(UniverseInstrument("NDX", "NASDAQ", "index")) == "^NDX"


class FakeHead:
    """Stands in for HeadTimestampRequester: answers with a fixed earliest date."""

    def __init__(self, raw: str | None) -> None:
        self.raw = raw
        self.calls = 0

    async def request(self, contract, use_rth, timeout, what_to_show="TRADES"):
        self.calls += 1
        return 1, self.raw


def test_walk_stops_at_ib_earliest_date_without_empty_years(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))
    sync._head = FakeHead(str(int(pd.Timestamp("2021-03-01 14:30", tz="UTC").timestamp())))

    asyncio.run(sync.backfill(universe))

    frame = store.bars_to_frame(store.read_bars(bar_type))
    assert len(frame) == len(fake.available)  # whole history, nothing missed at the start
    history = [r for r in fake.requests if r["duration"] == "1 Y"]
    assert all(r["end"] > pd.Timestamp("2021-03-01", tz="UTC") for r in history)  # never asks before IB's first day
    st = sync.state.instrument("AAPL.NASDAQ")
    assert st.history_complete and st.consecutive_empty_years == 0
    assert st.head_timestamp.startswith("2021-03-01")
    assert sync._head.calls == 1


def test_stored_history_already_at_earliest_date_needs_no_walk(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))
    store.write_bars([_bar(bar_type, d) for d in fake.available])  # e.g. AAPL already back to its first day
    sync._head = FakeHead("20210301-14:30:00")

    asyncio.run(sync.backfill(universe))

    assert [r for r in fake.requests if r["duration"] == "1 Y"] == []
    assert sync.state.instrument("AAPL.NASDAQ").history_complete is True


def test_ib_error_stops_waiting_without_full_timeout(harness) -> None:
    sync, store, universe, bar_type, fake = harness
    sync._recorder.pending = [[IbError(1, 162, "Historical Market Data Service error message:Invalid end time")]]

    async def never_answers():
        await asyncio.sleep(60)
        return ["late"]

    async def run():
        loop = asyncio.get_running_loop()
        started = loop.time()
        result = await sync._await_watching_errors(never_answers(), default=[])
        return result, loop.time() - started

    result, elapsed = asyncio.run(run())
    assert result == [] and elapsed < 5


# --- fixes from 2026-12-18: FISV (repair span, error 321) and ORLY (unanswered year) ---


def test_gap_repair_requests_never_exceed_365_days(harness) -> None:
    sync, *_ = harness
    # A missing day every 5 days for two years chains into one cluster without the cap.
    days = [d.date() for d in pd.date_range("2020-01-01", "2021-12-31", freq="5D")]
    clusters = sync._clusters(days)
    assert len(clusters) > 1
    for cluster in clusters:
        span = (cluster[-1] - cluster[0]).days + 3  # what repair_gaps asks IB for
        assert span <= 365
    assert [d for c in clusters for d in c] == days  # nothing dropped or reordered


def test_invalid_request_error_is_not_retried(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    _finished_history(sync, store, bar_type)  # a single top-up request
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))
    calls = {"n": 0}

    async def rejected(**kwargs):
        calls["n"] += 1
        sync._recorder.pending.append([IbError(1, 321, "Error validating request.-'bH' : cause - Historical data requests for durations longer than 365 days must be made in years.")])
        return []

    fake.request_bars = rejected
    summary = asyncio.run(sync.backfill(universe))
    assert calls["n"] == 1  # max_retries is 2, but a rejected request is not sent again
    assert summary.instruments_failed == 1
    assert "321" in sync.state.instrument("AAPL.NASDAQ").last_error


def test_unanswered_year_is_asked_in_pieces_and_walk_continues(harness, monkeypatch) -> None:
    from data_sync.sync import RequestTimedOut

    sync, store, universe, bar_type, fake = harness
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))
    dead = pd.Timestamp("2022-06-15", tz="UTC")  # IB never answers a window containing this day
    original = sync._request
    asked = []

    async def request(item, end, duration=None, start=None, max_retries=None):
        qty, unit = duration.split()
        begin = end - (pd.Timedelta(days=365 * int(qty)) if unit == "Y" else pd.Timedelta(days=int(qty)))
        asked.append(duration)
        if begin <= dead < end:
            raise RequestTimedOut("Request failed after retries: timeout")
        return await original(item, end=end, duration=duration, start=start, max_retries=max_retries)

    monkeypatch.setattr(sync, "_request", request)
    summary = asyncio.run(sync.backfill(universe))

    assert summary.instruments_ok == 1 and summary.instruments_failed == 0
    st = sync.state.instrument("AAPL.NASDAQ")
    assert st.history_complete is True
    assert "92 D" in asked  # the unanswered year was split into 3-month pieces
    frame = store.bars_to_frame(store.read_bars(bar_type))
    stored = set(frame["timestamp"].dt.normalize())
    # History older than the dead piece was still reached, back to the first day IB has.
    assert frame["timestamp"].min().date().isoformat() == "2021-03-01"
    assert dead not in stored  # the unanswered stretch stays blank (Yahoo had nothing here)
    missing = [d for d in fake.available if d not in stored]
    assert 0 < len(missing) <= 70  # only about one 3-month piece is lost


def test_missing_market_data_subscription_is_a_permission_error() -> None:
    from data_sync.ib_errors import IbErrorKind, classify

    msg = ("Historical Market Data Service error message:The required market data packages are not subscribed. "
           "Please login with live username to Portal to subscribe")
    assert classify(162, msg) is IbErrorKind.NO_PERMISSION  # not retried; instrument reported unavailable


# --- reconnect after IB Gateway drops its link to IBKR (2026-12-18) ---


def _fake_reconnects(sync, monkeypatch, succeed_after: int | None):
    """Swap connect/close for fakes; connect works from attempt `succeed_after` (None: never)."""
    from data_sync import sync as sync_mod

    monkeypatch.setattr(sync_mod, "RECONNECT_POLL_SECONDS", 0)
    client = sync._client
    attempts = {"n": 0}

    async def close():
        sync._client = None

    async def connect():
        attempts["n"] += 1
        if succeed_after is None or attempts["n"] < succeed_after:
            raise sync_mod.SyncError("Could not connect to TWS at 127.0.0.1:4002")
        sync._client = client

    monkeypatch.setattr(sync, "close", close)
    monkeypatch.setattr(sync, "connect", connect)
    return attempts


def test_connection_drop_waits_for_reconnect_and_retries_the_stock(harness, monkeypatch) -> None:
    sync, store, universe, bar_type, fake = harness
    _finished_history(sync, store, bar_type)
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))
    original = fake.request_bars
    calls = {"n": 0}

    async def drops_once(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            sync._recorder.pending.append([IbError(-1, 1100, "Connectivity between IBKR and Trader Workstation has been lost.")])
            return []
        return await original(**kwargs)

    fake.request_bars = drops_once
    attempts = _fake_reconnects(sync, monkeypatch, succeed_after=2)  # first reconnect attempt fails
    summary = asyncio.run(sync.backfill(universe))

    assert attempts["n"] == 2
    assert summary.instruments_ok == 1 and summary.instruments_failed == 0
    assert summary.bars_written == 5  # the stock was tried again and topped up


def test_connection_that_never_returns_still_stops_the_run(harness, monkeypatch) -> None:
    from data_sync import sync as sync_mod

    sync, store, universe, bar_type, fake = harness
    _finished_history(sync, store, bar_type)
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2024-06-15", tz="UTC")))
    monkeypatch.setattr(sync_mod, "RECONNECT_WAIT_SECONDS", 0.05)

    async def lost(**kwargs):
        sync._recorder.pending.append([IbError(-1, 1100, "Connectivity between IBKR and Trader Workstation has been lost.")])
        return []

    fake.request_bars = lost
    _fake_reconnects(sync, monkeypatch, succeed_after=None)
    with pytest.raises(sync_mod.SyncError, match="Connection to TWS lost"):
        asyncio.run(sync.backfill(universe))


def test_connectivity_restored_messages_are_not_failures() -> None:
    from data_sync.ib_errors import IbErrorKind, classify

    assert classify(1102, "Connectivity between IBKR and Trader Workstation has been restored - data maintained.") is IbErrorKind.INFO
    assert classify(1101, "Connectivity between IBKR and Trader Workstation has been restored - data lost.") is IbErrorKind.INFO
    assert classify(1100, "Connectivity between IBKR and Trader Workstation has been lost.") is IbErrorKind.CONNECTIVITY


def test_reconnect_does_not_set_up_nautilus_logging_twice(monkeypatch) -> None:
    """2026-12-18 23:45: a reconnect built a second client, Nautilus' logging was set up again
    and the Rust core aborted the process. Later clients must reuse the first logging guard."""
    import nautilus_trader.adapters.interactive_brokers.historical.client as hc

    from data_sync import sync as sync_mod

    calls = {"init": 0}

    def fake_init_logging(*args, **kwargs):
        calls["init"] += 1
        if calls["init"] > 1:
            raise RuntimeError("attempted to set a logger after the logging system was already initialized")
        return "guard"

    class FakeClient:
        def __init__(self, **kwargs):
            self._log_guard = hc.init_logging(level_stdout=None)

    monkeypatch.setattr(hc, "init_logging", fake_init_logging)
    monkeypatch.setattr(sync_mod, "_NAUTILUS_LOG_GUARD", None)
    first = sync_mod._new_historic_client(FakeClient, host="h")
    second = sync_mod._new_historic_client(FakeClient, host="h")
    assert calls["init"] == 1
    assert first._log_guard == second._log_guard == "guard"
    assert hc.init_logging is fake_init_logging  # restored after the second client

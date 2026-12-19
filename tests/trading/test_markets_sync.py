"""Spot gold and the dollar-rupee rate (ADR-022). No network and no IB Gateway: every source is faked."""
from datetime import date, datetime, timedelta, timezone

import pytest

from data_sync.catalog_store import CatalogStore
from data_sync.config import MarketsConfig, SyncConfig
from data_sync.markets import (GOLD, USDINR, FxSources, IbUnavailable, MarketsState, close_only, last_finished_fx_day,
                               last_finished_gold_day, make_bar, parse_ecb_csv, parse_fred_csv, run_gold_daily,
                               run_gold_history, run_usdinr, stored_closes)
from data_sync.scheduler import after_sync_commands

LOG: list = []


def log(event, **fields):
    LOG.append((event, fields))


def days(start: date, n: int) -> list[date]:
    """n weekdays from start."""
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


@pytest.fixture()
def env(tmp_path):
    LOG.clear()
    return CatalogStore(tmp_path / "catalog"), MarketsState(tmp_path / "catalog" / "markets_state.json")


# ------------------------------------------------------------------ parsers and day rules

def test_parsers() -> None:
    fred = parse_fred_csv("observation_date,DEXINUS\n1973-01-02,8.0200\n2026-12-25,\n2026-12-11,92.3300\n")
    assert fred == {date(1973, 1, 2): 8.02, date(2026, 12, 11): 92.33}
    ecb = parse_ecb_csv("KEY,CURRENCY,TIME_PERIOD,OBS_VALUE\nx,INR,2026-12-11,100.0040\nx,USD,2026-12-11,1.0820\n"
                        "x,INR,2026-12-12,99.0\n")
    assert list(ecb) == [date(2026, 12, 11)] and ecb[date(2026, 12, 11)] == pytest.approx(92.4251, abs=1e-4)


def test_finished_days() -> None:
    # Friday 2026-12-18 16:00 New York (21:00 UTC): Friday's gold day is not over yet.
    assert last_finished_gold_day(datetime(2026, 12, 18, 21, 0, tzinfo=timezone.utc)) == date(2026, 12, 17)
    # 17:30 New York: it is.
    assert last_finished_gold_day(datetime(2026, 12, 18, 22, 30, tzinfo=timezone.utc)) == date(2026, 12, 18)
    # Sunday and Monday morning: Friday.
    assert last_finished_gold_day(datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)) == date(2026, 12, 18)
    assert last_finished_gold_day(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)) == date(2026, 12, 18)
    assert last_finished_fx_day(datetime(2026, 12, 18, 1, 0, tzinfo=timezone.utc)) == date(2026, 12, 17)


def test_replace_bars_swaps_a_stored_day(env) -> None:
    store, _ = env
    d = days(date(2026, 12, 1), 5)
    store.write_bars([make_bar(GOLD, x, 100, 100, 100, 100) for x in d])
    store.replace_bars([make_bar(GOLD, d[2], 101, 105, 99, 103), make_bar(GOLD, date(2026, 12, 8), 1, 1, 1, 1)])
    closes = stored_closes(store, GOLD)
    assert closes[d[2]] == 103 and closes[d[0]] == 100 and closes[date(2026, 12, 8)] == 1 and len(closes) == 6


# ------------------------------------------------------------------ dollar-rupee

def test_usdinr_history_then_standins_replaced_by_the_fed(env) -> None:
    store, state = env
    cfg = MarketsConfig(enabled=True)
    fed = {d: 90 + i / 100 for i, d in enumerate(days(date(2026, 11, 2), 30))}   # to 2026-12-11
    sources = FxSources(fred=lambda: dict(fed), yahoo=lambda s, e: {}, ecb=lambda s: {})
    now = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)

    run_usdinr(cfg, store, state, sources, log, "history", now)
    assert len(stored_closes(store, USDINR)) == 30
    assert state.instrument(USDINR.instrument_id)["history_complete"] is True

    # Nightly: the Fed is a week behind; Yahoo gives 14-17 Dec as stand-ins.
    yahoo = {date(2026, 12, 14): 92.0, date(2026, 12, 15): 92.1, date(2026, 12, 16): 92.2, date(2026, 12, 17): 92.3,
             date(2026, 12, 18): 99.0}   # today, not finished: ignored
    sources.yahoo = lambda s, e: dict(yahoo)
    summary = run_usdinr(cfg, store, state, sources, log, "daily", now)
    assert summary["standins"] == 4 and summary["errors"] == []
    closes = stored_closes(store, USDINR)
    assert closes[date(2026, 12, 17)] == 92.3 and date(2026, 12, 18) not in closes
    assert set(state.provisional(USDINR)) == {"2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17"}

    # A week later the Fed publishes 14-16 Dec; 15 Dec is 1% off Yahoo's figure: replaced and logged.
    fed.update({date(2026, 12, 14): 92.01, date(2026, 12, 15): 93.03, date(2026, 12, 16): 92.2})
    sources.yahoo = lambda s, e: {}
    summary = run_usdinr(cfg, store, state, sources, log, "daily", now)
    closes = stored_closes(store, USDINR)
    assert closes[date(2026, 12, 15)] == 93.03 and closes[date(2026, 12, 14)] == 92.01
    assert summary["mismatches"] == 1 and summary["replaced"] == 3
    assert set(state.provisional(USDINR)) == {"2026-12-17"}
    mismatch = state.instrument(USDINR.instrument_id)["overlap_mismatch"][0]
    assert mismatch["day"] == "2026-12-15" and mismatch["stored_from"] == "Yahoo"


def test_usdinr_falls_back_to_the_ecb_and_survives_a_fed_outage(env) -> None:
    store, state = env
    cfg = MarketsConfig(enabled=True)

    def fred_down():
        raise ConnectionError("FRED down")

    def yahoo_down(s, e):
        raise ConnectionError("Yahoo down")

    sources = FxSources(fred=fred_down, yahoo=yahoo_down, ecb=lambda s: {date(2026, 12, 16): 92.4, date(2026, 12, 17): 92.5})
    summary = run_usdinr(cfg, store, state, sources, log, "daily", datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc))
    assert summary["standins"] == 2 and summary["errors"]     # the Fed failure is reported
    assert state.provisional(USDINR)["2026-12-17"] == "ECB"


# ------------------------------------------------------------------ gold

class FakeGold:
    def __init__(self, prices: dict, head: date | None = None, fail: bool = False) -> None:
        self.prices, self.head, self.fail, self.asked, self.closed = prices, head, fail, [], False

    def head_day(self):
        return self.head

    def bars(self, end_utc, duration):
        if self.fail:
            raise IbUnavailable("not connected")
        self.asked.append((end_utc.date(), duration))
        if duration == "1 Y":   # like IBKR: days up to the end time (a midnight end leaves that day out)
            end = end_utc.date() if end_utc.time() != datetime.min.time() else end_utc.date() - timedelta(days=1)
            return {d: p for d, p in self.prices.items() if end - timedelta(days=365) < d <= end}
        return {d: p for d, p in self.prices.items() if d <= end_utc.date()}

    def close(self):
        self.closed = True


def gold_prices(first: date, last: date) -> dict:
    out, d, i = {}, first, 0
    while d <= last:
        if d.weekday() < 5:
            out[d] = (2000 + i, 2005 + i, 1995 + i, 2001 + i)
            i += 1
        d += timedelta(days=1)
    return out


def test_gold_history_walks_back_to_ibkrs_first_day(env) -> None:
    store, state = env
    prices = gold_prices(date(2023, 3, 1), date(2026, 12, 18))
    feed = FakeGold(prices, head=date(2023, 3, 1))
    now = datetime(2026, 12, 18, 23, 0, tzinfo=timezone.utc)   # 18:00 New York: Friday is over
    run_gold_history(MarketsConfig(enabled=True), store, state, feed, log, now)
    closes = stored_closes(store, GOLD)
    assert min(closes) == date(2023, 3, 1) and max(closes) == date(2026, 12, 18) and len(closes) == len(prices)
    assert state.instrument(GOLD.instrument_id)["ib_first_day"] == "2023-03-01"


def test_gold_backup_stand_in_then_replaced_by_ibkr(env) -> None:
    store, state = env
    cfg = MarketsConfig(enabled=True)
    prices = gold_prices(date(2026, 12, 1), date(2026, 12, 18))
    store.write_bars([make_bar(GOLD, d, *p) for d, p in prices.items() if d <= date(2026, 12, 17)])
    friday_night = datetime(2026, 12, 19, 1, 0, tzinfo=timezone.utc)   # 20:00 New York Friday

    # IBKR down: gold-api.com's price becomes a close-only stand-in for Friday.
    down = FakeGold(prices, fail=True)
    summary = run_gold_daily(cfg, store, state, lambda: down, lambda: (2080.0, friday_night), log, friday_night)
    assert summary["standins"] == 1 and summary["errors"] == []
    assert stored_closes(store, GOLD)[date(2026, 12, 18)] == 2080.0
    assert state.provisional(GOLD)["2026-12-18"].startswith("gold-api.com (price at 2026-12-18 20:00 New York")
    assert down.closed

    # Next night IBKR answers: its real Friday bar replaces the stand-in, and the gap is logged.
    up = FakeGold(prices)
    monday_night = datetime(2026, 12, 22, 1, 0, tzinfo=timezone.utc)
    summary = run_gold_daily(cfg, store, state, lambda: up, lambda: pytest.fail("backup not needed"), log, monday_night)
    real = prices[date(2026, 12, 18)][3]
    assert stored_closes(store, GOLD)[date(2026, 12, 18)] == real
    assert summary["replaced"] == 1 and state.provisional(GOLD) == {}
    assert summary["mismatches"] == (1 if abs(2080 / real - 1) * 100 > 0.5 else 0)


def test_gold_backup_skipped_when_the_day_is_stored_and_both_failing_is_an_error(env) -> None:
    store, state = env
    cfg = MarketsConfig(enabled=True)
    prices = gold_prices(date(2026, 12, 1), date(2026, 12, 18))
    store.write_bars([make_bar(GOLD, d, *p) for d, p in prices.items()])
    sunday = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    summary = run_gold_daily(cfg, store, state, lambda: FakeGold({}, fail=True),
                             lambda: pytest.fail("Friday already stored"), log, sunday)
    assert summary["errors"] == [] and summary["standins"] == 0

    def backup_down():
        raise ConnectionError("gold-api.com down")

    later = datetime(2026, 12, 22, 23, 0, tzinfo=timezone.utc)
    summary = run_gold_daily(cfg, store, state, lambda: FakeGold({}, fail=True), backup_down, log, later)
    assert summary["errors"] and "backup" in state.instrument(GOLD.instrument_id)["last_error"]


def test_nightly_step_switch() -> None:
    cfg = SyncConfig.model_validate({"markets": {"enabled": True}})
    assert ("markets_daily", ) == tuple(n for n, _ in after_sync_commands(cfg) if n == "markets_daily")
    cfg = SyncConfig.model_validate({"markets": {"enabled": False}})
    assert all(n != "markets_daily" for n, _ in after_sync_commands(cfg))


def test_close_only() -> None:
    assert close_only({date(2026, 1, 2): 5.0}) == {date(2026, 1, 2): (5.0, 5.0, 5.0, 5.0)}


def test_instrument_definitions_are_stored_for_backtests(tmp_path) -> None:
    """Indian stocks and indices, gold and the rupee get NautilusTrader instrument definitions next to their bars."""
    from data_sync.instrument_defs import ensure_definitions, gold_definition, india_definition, usdinr_definition

    store = CatalogStore(tmp_path / "catalog")
    defs = [india_definition("M_M.NSE", "M_M", "equity"), india_definition("^NIFTY50.NSE", "NIFTY50", "index"),
            gold_definition(), usdinr_definition()]
    assert ensure_definitions(store, defs) == 4
    assert ensure_definitions(store, defs) == 0          # written once
    found = {i.id.value: i for i in store.catalog.instruments()}
    assert set(found) == {"M_M.NSE", "^NIFTY50.NSE", "XAUUSD.SPOT", "USDINR.FX"}
    assert str(found["M_M.NSE"].quote_currency) == "INR" and found["USDINR.FX"].price_precision == 4
    assert str(found["XAUUSD.SPOT"].base_currency) == "XAU"


# ------------------------------------------------------------------ gold before IBKR from Stooq (ADR-024)

def stooq_csv(prices: dict) -> str:
    lines = ["Date,Open,High,Low,Close"]
    lines += [f"{d.isoformat()},{o},{h},{l},{c}" for d, (o, h, l, c) in sorted(prices.items())]
    return "\n".join(lines) + "\n"


def test_stooq_import_fills_only_days_before_ibkr(env) -> None:
    from data_sync.markets import import_gold_stooq
    store, state = env
    ib = gold_prices(date(2010, 6, 9), date(2010, 7, 30))
    store.write_bars([make_bar(GOLD, d, *p) for d, p in ib.items()])
    # Stooq: 1969 (before the start), 1970-2010, and days that overlap IBKR with a different price.
    stooq = {d: (1.0, 2.0, 0.5, 1.5) for d in days(date(1969, 12, 1), 40)}
    stooq.update({d: (100.0, 101.0, 99.0, 100.5) for d in days(date(2010, 5, 3), 40)})
    stooq[date(2010, 6, 1)] = (0, 0, 0, 0)    # bad row: dropped
    result = import_gold_stooq(MarketsConfig(enabled=True), store, state, stooq_csv(stooq), log, "x.csv")
    closes = stored_closes(store, GOLD)
    assert result["ibkr_from"] == "2010-06-09"
    assert min(closes) == date(1970, 1, 1)
    assert date(1969, 12, 31) not in closes and date(2010, 6, 1) not in closes
    assert closes[date(2010, 6, 8)] == 100.5                     # Stooq fills up to the day before IBKR
    assert all(closes[d] == ib[d][3] for d in ib)               # IBKR days untouched
    st = state.instrument(GOLD.instrument_id)["stooq"]
    assert st["first_day"] == "1970-01-01" and st["last_day"] == "2010-06-08" and st["ibkr_from"] == "2010-06-09"
    assert st["overlap_with_ibkr"]["days"] > 0
    # Running it again writes nothing and still knows where IBKR starts.
    again = import_gold_stooq(MarketsConfig(enabled=True), store, state, stooq_csv(stooq), log, "x.csv")
    assert again["written"] == 0 and again["ibkr_from"] == "2010-06-09"


def test_stooq_import_needs_ibkr_first_and_a_real_file(env) -> None:
    from data_sync.markets import import_gold_stooq
    store, state = env
    with pytest.raises(ValueError, match="no IBKR gold"):
        import_gold_stooq(MarketsConfig(enabled=True), store, state, "Date,Open,High,Low,Close\n", log)
    store.write_bars([make_bar(GOLD, date(2010, 6, 9), 1, 1, 1, 1)])
    with pytest.raises(ValueError, match="not a Stooq price file"):
        import_gold_stooq(MarketsConfig(enabled=True), store, state, "Access denied\n", log)


def test_bars_fit_the_instrument_definitions_for_backtests(env) -> None:
    """A NautilusTrader backtest refuses bars whose volume precision differs from the instrument's size precision."""
    from nautilus_trader.model.data import Bar
    from nautilus_trader.model.objects import Price, Quantity
    from data_sync.instrument_defs import gold_definition, usdinr_definition
    from data_sync.markets import DAY_NS, fix_volume_precision
    store, _ = env
    for series, definition in ((GOLD, gold_definition()), (USDINR, usdinr_definition())):
        assert make_bar(series, date(2020, 1, 2), 1, 1, 1, 1).volume.precision == definition.size_precision
    # An old gold bar with volume precision 0 is rewritten; prices stay the same.
    ts = int(datetime(2020, 1, 2, tzinfo=timezone.utc).timestamp() * 1e9)
    old = Bar(GOLD.bar_type, Price(1500.5, 2), Price(1501, 2), Price(1499, 2), Price(1500.25, 2), Quantity(0, 0), ts,
              ts + DAY_NS - 1)
    store.write_bars([old])
    assert fix_volume_precision(store, GOLD) == 1
    (bar,) = store.read_bars(GOLD.bar_type)
    assert bar.volume.precision == 2 and bar.close.as_double() == 1500.25
    assert fix_volume_precision(store, GOLD) == 0

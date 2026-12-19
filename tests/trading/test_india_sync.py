"""Indian stocks: NSE daily files (history) and Yahoo (nightly), ADR-020. No network: downloads are faked."""
import io
import json
import urllib.error
import zipfile
from datetime import date, datetime, timezone

import pandas as pd
import pytest

from data_sync import nse_archive as na
from data_sync.catalog_store import CatalogStore
from data_sync.config import IndiaConfig, SyncConfig
from data_sync.india import (IndiaState, filter_items, india_instruments, last_settled_day, run_daily,
                             run_history)
from data_sync.scheduler import after_sync_commands

OLD_HEADER = "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\n"
NEW_HEADER = ("TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,"
              "StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,"
              "SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks,"
              "Rsvd1,Rsvd2,Rsvd3,Rsvd4\n")
INDEX_HEADER = ("Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,"
                "Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield\n")


def old_row(symbol, series, close, volume=1000):
    return f"{symbol},{series},{close - 1},{close + 2},{close - 2},{close},{close},{close},{volume},1,01-JAN-2024,5,INE0,\n"


def new_row(symbol, series, close, kind="STK", volume=1000):
    return (f"2024-07-08,2024-07-08,CM,NSE,{kind},1,INE0,{symbol},{series},,,,,NAME,{close - 1},{close + 2},"
            f"{close - 2},{close},{close},{close},,{close},,,{volume},1,1,F1,1,,,,,\n")


def zipped(text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("bhav.csv", text)
    return buffer.getvalue()


# --------------------------------------------------------------------------- reading NSE's files

def test_old_and_new_stock_files_are_read() -> None:
    old = na.parse_equity_file(OLD_HEADER + old_row("RELIANCE", "EQ", 100) + old_row("RELIANCE", "BE", 50)
                               + old_row("XYZ", "N3", 10) + old_row("ABC", "BE", 20))
    assert old["RELIANCE"].close == 100 and old["RELIANCE"].high == 102 and old["RELIANCE"].volume == 1000
    assert "XYZ" not in old              # bonds and other series are left out
    assert old["ABC"].close == 20        # trade-for-trade series when there is no EQ row
    new = na.parse_equity_file(NEW_HEADER + new_row("TCS", "EQ", 4000) + new_row("SGB", "GB", 1, kind="STK")
                               + new_row("NIFTYFUT", "EQ", 1, kind="FUT"))
    assert set(new) == {"TCS"} and new["TCS"].close == 4000 and new["TCS"].low == 3998


def test_index_file_is_read_with_missing_volume() -> None:
    rows = na.parse_index_file(INDEX_HEADER + "Nifty 50,16-12-2026,25791.15,25880.4,25637,25666.7,-233.9,-.9,262854467,1,1,1,1\n"
                               + "India VIX,16-12-2026,14.245,14.8025,13.88,14.58,0.33,2.33,-,-,-,-,-\n")
    assert rows["NIFTY 50"].close == 25666.7 and rows["INDIA VIX"].volume == 0


def test_renamed_stocks_are_followed_back() -> None:
    changes = na.parse_symbol_changes("NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE\n"
                                      "ETERNAL LIMITED,ZOMATO,ETERNAL,09-APR-2025\n"
                                      "X Ltd,AAA,BBB,01-JAN-2010\nX Ltd,BBB,CCC,01-JAN-2020\n")
    assert na.symbol_on("ETERNAL", date(2025, 4, 8), changes) == "ZOMATO"
    assert na.symbol_on("ETERNAL", date(2025, 4, 9), changes) == "ETERNAL"
    assert na.symbol_on("CCC", date(2009, 6, 1), changes) == "AAA"
    assert na.symbol_on("CCC", date(2015, 6, 1), changes) == "BBB"


def test_file_addresses_follow_the_format_change() -> None:
    assert na.equity_url(date(2005, 1, 3)).endswith("historical/EQUITIES/2005/JAN/cm03JAN2005bhav.csv.zip")
    assert na.equity_url(date(2026, 12, 17)).endswith("cm/BhavCopy_NSE_CM_0_0_0_20261217_F_0000.csv.zip")
    assert len(na.equity_urls(date(2024, 7, 5))) == 2 and len(na.equity_urls(date(2020, 1, 1))) == 1
    assert na.index_url(date(2026, 12, 16)).endswith("indices/ind_close_all_16122026.csv")


def test_trading_days_use_the_bombay_calendar() -> None:
    days = na.candidate_days(date(1996, 12, 27), date(2025, 2, 3))
    assert date(1996, 12, 27) in days and date(1996, 12, 28) not in days     # weekdays before 1997
    assert date(2025, 2, 1) in days                                           # budget-day Saturday session
    diwali = na.candidate_days(date(2024, 10, 28), date(2024, 11, 3))
    assert date(2024, 11, 1) in diwali and date(2024, 11, 2) not in diwali    # Muhurat session; Saturday


class FakeNse:
    """Serves files from a dict of url -> bytes; anything else is "no such file"."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files, self.asked = files, []

    def __call__(self, url: str):
        self.asked.append(url)
        return self.files.get(url)


def test_archive_keeps_files_and_remembers_old_holidays(tmp_path) -> None:
    day, holiday, recent = date(2020, 1, 2), date(2020, 1, 3), date(2026, 12, 16)
    fake = FakeNse({na.equity_url(day): zipped(OLD_HEADER + old_row("TCS", "EQ", 2000))})
    archive = na.Archive(tmp_path, "test-agent", fetch=fake, today=date(2026, 12, 18))
    assert "TCS" in na.parse_equity_file(archive.day_text("equities", day))
    assert archive.day_text("equities", holiday) is None and archive.day_text("equities", recent) is None
    archive.save_missing()
    again = na.Archive(tmp_path, "test-agent", fetch=fake, today=date(2026, 12, 18))
    asked = len(fake.asked)
    again.day_text("equities", day)
    again.day_text("equities", holiday)
    assert len(fake.asked) == asked                       # kept file and remembered holiday: no download
    again.day_text("equities", recent)
    assert len(fake.asked) == asked + 1                   # a recent missing day is asked again
    assert json.loads((tmp_path / "missing.json").read_text())["equities"] == ["2020-01-03"]


def test_a_refusal_stops_the_run(tmp_path, monkeypatch) -> None:
    def refuse(request, timeout):
        assert request.get_header("User-agent") == "test-agent"
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)

    monkeypatch.setattr(na.urllib.request, "urlopen", refuse)
    archive = na.Archive(tmp_path, "test-agent", delay_seconds=0)
    with pytest.raises(na.NseRefused):
        archive.day_text("equities", date(2020, 1, 2))


# --------------------------------------------------------------------------- history and daily

def india_config(**extra) -> IndiaConfig:
    return IndiaConfig.model_validate({
        "enabled": True, "history_start": "2025-04-07", "index_history_start": "2025-04-07",
        "equities": {"priority_symbols": ["ETERNAL", "M&M"], "symbols": ["NOPE"]},
        "indices": [{"symbol": "NIFTY50", "nse_name": "Nifty 50", "yahoo": "^NSEI", "priority": True},
                    {"symbol": "SENSEX", "exchange": "BSE", "yahoo": "^BSESN"}],
        **extra})


def yahoo_frame(rows: dict[str, float], volume: float = 1000.0) -> pd.DataFrame:
    frame = pd.DataFrame({"open": rows.values(), "high": rows.values(), "low": rows.values(),
                          "close": rows.values(), "volume": volume})
    frame.index = [date.fromisoformat(d) for d in rows]
    return frame


def test_instruments_from_the_config() -> None:
    items = india_instruments(india_config())
    assert [i.instrument_id for i in items] == ["ETERNAL.NSE", "M_M.NSE", "^NIFTY50.NSE", "NOPE.NSE", "^SENSEX.BSE"]
    assert items[1].yahoo == "M&M.NS" and items[2].yahoo == "^NSEI"
    assert [i.instrument_id for i in filter_items(items, ["m&m", "NIFTY50"])] == ["M_M.NSE", "^NIFTY50.NSE"]


def test_history_from_nse_files_follows_renames_and_fills_index_years_from_yahoo(tmp_path) -> None:
    days = [date(2025, 4, 7), date(2025, 4, 8), date(2025, 4, 9)]
    files = {na.SYMBOL_CHANGE_URL: b"NAME,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE\nEternal,ZOMATO,ETERNAL,09-APR-2025\n"}
    for n, day in enumerate(days):
        name = "ZOMATO" if day < date(2025, 4, 9) else "ETERNAL"
        files[na.equity_url(day)] = zipped(NEW_HEADER + new_row(name, "EQ", 200 + n) + new_row("M&M", "EQ", 3000 + n))
        files[na.index_url(day)] = (INDEX_HEADER + f"Nifty 50,x,1,1,1,{22000 + n},0,0,-,-,-,-,-\n").encode()
    fake = FakeNse(files)
    store = CatalogStore(tmp_path / "catalog")
    state = IndiaState(tmp_path / "catalog" / "india_state.json")
    india = india_config()
    items = india_instruments(india)
    yahoo_asked = []

    def yahoo(ticker, start, end):
        yahoo_asked.append((ticker, end))
        return yahoo_frame({"2025-04-03": 21000.0, "2025-04-04": 21100.0}) if ticker == "^NSEI" else \
            yahoo_frame({"2025-04-08": 75000.0, "2025-04-09": 75100.0})

    archive = na.Archive(tmp_path / "nse", "test-agent", fetch=fake, today=date(2025, 4, 20))
    summary = run_history(india, store, archive, state, items, log=lambda *a, **k: None,
                          end=date(2025, 4, 9), yahoo=yahoo)
    closes = {i.instrument_id: [b.close.as_double() for b in store.read_bars(i.bar_type())] for i in items}
    assert closes["ETERNAL.NSE"] == [200.0, 201.0, 202.0]          # ZOMATO's days kept under ETERNAL
    assert closes["M_M.NSE"] == [3000.0, 3001.0, 3002.0]
    assert closes["^NIFTY50.NSE"] == [21000.0, 21100.0, 22000.0, 22001.0, 22002.0]   # Yahoo before NSE's files
    assert ("^NSEI", date(2025, 4, 6)) in yahoo_asked
    assert closes["^SENSEX.BSE"] == [75000.0, 75100.0]               # Yahoo-only index
    assert summary["errors"] == ["NOPE.NSE"] and "check the symbol" in state.instrument("NOPE.NSE")["last_error"]
    assert state.instrument("M_M.NSE")["history_through"] == "2025-04-09"

    # A second run reads nothing new: every instrument is done up to that day.
    asked = len(fake.asked)
    run_history(india, store, archive, state, [i for i in items if i.symbol != "NOPE"], log=lambda *a, **k: None,
                end=date(2025, 4, 9), yahoo=yahoo)
    assert len(fake.asked) == asked


def stored_by_day(store, item) -> dict[int, float]:
    return {pd.Timestamp(b.ts_event, tz="UTC").date().day: b.close.as_double() for b in store.read_bars(item.bar_type())}


def test_daily_takes_nse_files_with_yahoo_standing_in_until_nse_has_the_day(tmp_path) -> None:
    from data_sync.india import make_bar
    from data_sync.nse_archive import DayBar
    india = india_config(daily_overlap_days=3)
    items = india_instruments(india)
    mm = next(i for i in items if i.symbol == "M&M")
    nifty = next(i for i in items if i.symbol == "NIFTY50")
    sensex = next(i for i in items if i.symbol == "SENSEX")
    store = CatalogStore(tmp_path / "catalog")
    state = IndiaState(tmp_path / "catalog" / "india_state.json")
    store.write_bars([make_bar(mm.bar_type(), date(2026, 12, d), DayBar(100, 101, 99, 100 + d, 10)) for d in (14, 15, 16)])
    store.write_bars([make_bar(nifty.bar_type(), date(2026, 12, d), DayBar(1, 1, 1, 26000 + d, 0)) for d in (14, 15, 16)])
    store.write_bars([make_bar(sensex.bar_type(), date(2026, 12, 16), DayBar(1, 1, 1, 85000, 0))])

    def eq(rows):
        return zipped(NEW_HEADER + "".join(new_row(s, "EQ", c) for s, c in rows))

    files = {na.SYMBOL_CHANGE_URL: b"NAME,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE\n",
             na.equity_url(date(2026, 12, 15)): eq([("M&M", 115)]),
             na.equity_url(date(2026, 12, 16)): eq([("M&M", 150)]),        # 150 vs stored 116: a difference
             na.equity_url(date(2026, 12, 17)): eq([("M&M", 117)]),
             na.index_url(date(2026, 12, 17)): (INDEX_HEADER + "Nifty 50,x,1,1,1,26017,0,0,-,-,-,-,-\n").encode()}
    fake = FakeNse(files)
    archive = na.Archive(tmp_path / "nse", "test-agent", fetch=fake, today=date(2026, 12, 19))
    yahoo_asked = []

    def yahoo(ticker, start, end):
        yahoo_asked.append((ticker, start, end))
        return yahoo_frame({"2026-12-17": 85100.0, "2026-12-18": 85200.0} if ticker == "^BSESN" else
                           {"2026-12-18": 118.0} if ticker == "M&M.NS" else {"2026-12-18": 26018.0})

    # Saturday 19 Dec morning: Friday the 18th is settled, but NSE's file for it is not there yet.
    now = datetime(2026, 12, 19, 3, 0, tzinfo=timezone.utc)
    quiet = dict(log=lambda *a, **k: None, now_utc=now)
    summary = run_daily(india, store, archive, state, [mm, nifty, sensex], yahoo, **quiet)
    assert stored_by_day(store, mm) == {14: 114.0, 15: 115.0, 16: 116.0, 17: 117.0, 18: 118.0}
    assert state.instrument("M_M.NSE")["provisional"] == {"2026-12-18": "Yahoo"}
    assert state.instrument("M_M.NSE")["overlap_mismatch"][0]["day"] == "2026-12-16"   # recorded, not overwritten
    assert stored_by_day(store, nifty)[17] == 26017.0 and stored_by_day(store, nifty)[18] == 26018.0
    assert stored_by_day(store, sensex) == {16: 85000.0, 17: 85100.0, 18: 85200.0}    # BSE index: Yahoo
    assert ("M&M.NS", date(2026, 12, 18), date(2026, 12, 18)) in yahoo_asked
    assert summary["standins"] == {"M_M.NSE": 1, "^NIFTY50.NSE": 1} and summary["errors"] == []

    # Next night NSE has Friday's file: its close replaces Yahoo's, and the gap is logged.
    fake.files[na.equity_url(date(2026, 12, 18))] = eq([("M&M", 119)])
    fake.files[na.index_url(date(2026, 12, 18))] = (INDEX_HEADER + "Nifty 50,x,1,1,1,26018.5,0,0,-,-,-,-,-\n").encode()
    archive = na.Archive(tmp_path / "nse", "test-agent", fetch=fake, today=date(2026, 12, 20))
    summary = run_daily(india, store, archive, state, [mm, nifty], yahoo, log=lambda *a, **k: None,
                        now_utc=datetime(2026, 12, 20, 3, 0, tzinfo=timezone.utc))
    assert stored_by_day(store, mm)[18] == 119.0 and stored_by_day(store, nifty)[18] == 26018.5
    assert "provisional" not in state.instrument("M_M.NSE")
    assert summary["replaced"] == {"M_M.NSE": 1, "^NIFTY50.NSE": 1}
    assert any(d["day"] == "2026-12-18" and d["stored_from"] == "Yahoo"
               for d in state.instrument("M_M.NSE")["overlap_mismatch"])


def test_daily_keeps_going_with_yahoo_when_nse_refuses(tmp_path) -> None:
    india = india_config()
    mm = next(i for i in india_instruments(india) if i.symbol == "M&M")
    store = CatalogStore(tmp_path / "catalog")
    state = IndiaState(tmp_path / "catalog" / "india_state.json")

    def refuse(url):
        raise na.NseRefused("NSE answered 403")

    archive = na.Archive(tmp_path / "nse", "test-agent", fetch=refuse, today=date(2026, 12, 19))
    summary = run_daily(india, store, archive, state, [mm], lambda t, s, e: yahoo_frame({"2026-12-17": 117.0, "2026-12-18": 118.0}),
                        log=lambda *a, **k: None, now_utc=datetime(2026, 12, 19, 3, 0, tzinfo=timezone.utc))
    assert summary["nse_refused"] and stored_by_day(store, mm) == {17: 117.0, 18: 118.0}
    assert set(state.instrument("M_M.NSE")["provisional"]) == {"2026-12-17", "2026-12-18"}


def test_today_counts_only_after_the_close_settles() -> None:
    assert last_settled_day(datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)) == date(2026, 12, 17)   # 15:30 IST
    assert last_settled_day(datetime(2026, 12, 18, 11, 30, tzinfo=timezone.utc)) == date(2026, 12, 18)
    assert last_settled_day(datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)) == date(2026, 12, 17)


def test_nightly_step_only_when_india_is_on() -> None:
    assert "india_daily" not in [n for n, _ in after_sync_commands(SyncConfig())]
    steps = dict(after_sync_commands(SyncConfig(india=india_config())))
    assert steps["india_daily"][-4:] == ["-m", "data_sync.india", "--quiet", "daily"]


def test_one_file_that_never_arrives_is_skipped_not_fatal(tmp_path) -> None:
    """2026-12-18: NSE never served ind_close_all_24022017.csv and the whole history run stopped."""
    good, stuck, after = date(2017, 2, 23), date(2017, 2, 24), date(2017, 2, 27)
    asked = []

    def fetch(url):
        asked.append(url)
        if url == na.index_url(stuck):
            raise na.NseTimeout(f"NSE did not answer for {url} after 3 tries: timed out")
        return b"Index Name,Index Date\n"

    archive = na.Archive(tmp_path, "test-agent", fetch=fetch, today=date(2026, 12, 18))
    assert archive.day_text("indices", good) is not None
    assert archive.day_text("indices", stuck) is None          # skipped, run goes on
    assert archive.day_text("indices", after) is not None
    assert archive.skipped["indices"] == ["2017-02-24"]
    archive.save_missing()
    assert "2017-02-24" not in json.loads((tmp_path / "missing.json").read_text())["indices"]  # asked again next run


def test_many_timeouts_in_a_row_still_stop_the_run(tmp_path) -> None:
    def down(url):
        raise na.NseTimeout(f"NSE did not answer for {url} after 3 tries: timed out")

    archive = na.Archive(tmp_path, "test-agent", fetch=down, today=date(2026, 12, 18))
    days = [date(2017, 3, d) for d in range(1, 10)]
    with pytest.raises(na.NseRefused, match="in a row"):
        for d in days:
            archive.day_text("indices", d)
    assert len(archive.skipped["indices"]) == na.MAX_TIMEOUTS_IN_A_ROW - 1

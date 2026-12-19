"""Spot gold and the dollar-rupee rate into the Nautilus catalog (ADR-022).

    cd apps/trading
    python -m data_sync.markets history [--only gold|usdinr]
    python -m data_sync.markets daily   [--only gold|usdinr]
    python -m data_sync.markets status
    python -m data_sync.markets import-stooq [--file PATH]

Two daily series, stored like the stock bars so every widget can read them:

    "XAUUSD.SPOT-1-DAY-LAST-EXTERNAL"   spot gold, US dollars per troy ounce (2 decimals)
    "USDINR.FX-1-DAY-LAST-EXTERNAL"     rupees for one US dollar (4 decimals)

("LAST" keeps the same name as the stock bars; for gold it is the midpoint of bid and ask, for the
rupee the day's reference rate.)

Gold, spot only (never futures or gold funds):
  history  IBKR's London spot gold (XAUUSD, a commodity contract), daily midpoint bars, walked back a
           year at a time to the earliest day IBKR has.
  daily    The newest days from IBKR. If IBKR does not answer, the free spot price from gold-api.com is
           stored as a close-only stand-in for the gold day that just ended (17:00 New York time);
           the next night IBKR's real bar replaces it, and any difference is logged.

  import-stooq  Gold before IBKR's first stored day, from Stooq's daily XAUUSD file (ADR-024). The file
           is downloaded by hand in a browser (Stooq blocks scripts); days from 1970 up to the day before
           IBKR's first bar are added, IBKR days are never touched. Re-running adds nothing new.

Dollar-rupee:
  history  The US Federal Reserve's daily rate (FRED series DEXINUS, from 1973).
  daily    The Fed again (it publishes weekly, a few days late); days it has not published yet come
           from Yahoo ("INR=X"), or the European Central Bank's euro rates if Yahoo fails. Those days
           are stand-ins: the Fed's figure replaces them once published, and a difference above
           `markets.mismatch_tolerance_pct` is logged. A day the Fed never publishes (a US holiday)
           keeps its stand-in.

Run state is kept in <catalog>/markets_state.json; the data health widget reads it.
Exit codes: 0 success, 1 something failed, 3 bad usage or markets disabled.
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Protocol
from zoneinfo import ZoneInfo

import pandas as pd
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.objects import Price, Quantity

from .catalog_store import CatalogStore
from .config import MarketsConfig, SyncConfig, default_config_path, load_sync_config, repo_root, resolve_path
from .jsonl_logger import JsonlLogger
from .state import _replace_with_retry, utc_now_iso

DAY_NS = 86_400_000_000_000
NEW_YORK = ZoneInfo("America/New_York")
GOLD_DAY_END = 17          # the gold day ends at 17:00 New York time (IBKR's daily bars follow it)
BAR_SPEC = "1-DAY-LAST"


@dataclass(frozen=True)
class Series:
    key: str              # "gold" | "usdinr"
    instrument_id: str    # catalog id
    precision: int
    # Must equal the instrument definition's size precision (instrument_defs), or a NautilusTrader
    # backtest refuses the bars ("bar.volume.precision did not match instrument.size_precision").
    size_precision: int = 0

    @property
    def bar_type(self) -> BarType:
        return BarType.from_str(f"{self.instrument_id}-{BAR_SPEC}-EXTERNAL")


GOLD = Series("gold", "XAUUSD.SPOT", 2, size_precision=2)
USDINR = Series("usdinr", "USDINR.FX", 4)
SERIES = {"gold": GOLD, "usdinr": USDINR}

# day -> (open, high, low, close)
DayPrices = dict[date, tuple[float, float, float, float]]


def make_bar(series: Series, day: date, o: float, h: float, l: float, c: float) -> Bar:
    p = series.precision
    o, h, l, c = (round(float(x), p) for x in (o, h, l, c))
    ts_event = pd.Timestamp(day, tz="UTC").value
    return Bar(series.bar_type, Price(o, p), Price(max(o, h, l, c), p), Price(min(o, h, l, c), p), Price(c, p),
               Quantity(0, series.size_precision), ts_event, ts_event + DAY_NS - 1)


def close_only(prices: dict[date, float]) -> DayPrices:
    return {d: (c, c, c, c) for d, c in prices.items()}


def stored_closes(store: CatalogStore, series: Series, since: date | None = None) -> dict[date, float]:
    start = pd.Timestamp(since, tz="UTC") if since else None
    return {pd.Timestamp(b.ts_event, tz="UTC").date(): b.close.as_double()
            for b in store.read_bars(series.bar_type, start, None)}


def last_stored_day(store: CatalogStore, series: Series) -> date | None:
    ts = store.last_bar_ts(series.bar_type)
    return None if ts is None else pd.Timestamp(ts).tz_convert("UTC").date()


def first_stored_day(store: CatalogStore, series: Series) -> date | None:
    ts = store.first_bar_ts(series.bar_type)
    return None if ts is None else ts.date()


def differs(a: float, b: float, tolerance_pct: float) -> bool:
    return abs(a / b - 1) * 100 > tolerance_pct if b else a != b


# --------------------------------------------------------------------------- state

class MarketsState:
    """<catalog>/markets_state.json: {"instruments": {id: {...}}, "runs": {"markets_daily": {...}, ...}}.

    Per instrument, "provisional" maps a day (ISO) to the backup source that gave it, until the main
    source replaces it.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}
        self.data.setdefault("instruments", {})
        self.data.setdefault("runs", {})

    def instrument(self, instrument_id: str) -> dict:
        return self.data["instruments"].setdefault(instrument_id, {})

    def provisional(self, series: Series) -> dict[str, str]:
        return self.instrument(series.instrument_id).setdefault("provisional", {})

    def run_start(self, mode: str) -> None:
        self.data["runs"].setdefault(mode, {}).update(last_status="running", last_run_utc=utc_now_iso())
        self.save()

    def run_end(self, mode: str, summary: dict) -> None:
        run = self.data["runs"].setdefault(mode, {})
        ok = not summary.get("errors")
        run.update(last_status="success" if ok else "failed", last_summary=summary)
        if ok:
            run["last_success_utc"] = utc_now_iso()
        self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, default=str), encoding="utf-8")
        _replace_with_retry(str(tmp), self.path)  # Windows: the data health widget may be reading it


# --------------------------------------------------------------------------- storing with stand-ins

def store_main(store: CatalogStore, state: MarketsState, series: Series, prices: DayPrices,
               tolerance_pct: float, log: Callable, source: str) -> dict:
    """Store the main source's days: new days added, stand-in days replaced, other stored days compared only."""
    if not prices:
        return {"written": 0, "replaced": 0, "mismatches": []}
    provisional = state.provisional(series)
    stored = stored_closes(store, series, min(prices))
    new, replace, mismatches = [], [], []
    for day, (o, h, l, c) in sorted(prices.items()):
        old = stored.get(day)
        if old is None:
            new.append(make_bar(series, day, o, h, l, c))
            continue
        if differs(c, old, tolerance_pct):
            mismatches.append({"day": day.isoformat(), "stored": old, source: round(c, series.precision),
                               "stored_from": provisional.get(day.isoformat(), "main source")})
        if day.isoformat() in provisional:
            replace.append(make_bar(series, day, o, h, l, c))
            provisional.pop(day.isoformat(), None)
    written = store.write_bars(new) if new else 0
    replaced = store.replace_bars(replace) if replace else 0
    if written or replaced:
        store.consolidate_bars(series.bar_type)
    st = state.instrument(series.instrument_id)
    if mismatches:
        st.update(overlap_mismatch=mismatches[-20:], overlap_mismatch_utc=utc_now_iso())
        log("markets_mismatch", instrument=series.instrument_id, source=source, days=mismatches[-20:])
    log("markets_stored", instrument=series.instrument_id, source=source, written=written, replaced=replaced)
    return {"written": written, "replaced": replaced, "mismatches": mismatches}


def store_standins(store: CatalogStore, state: MarketsState, series: Series, prices: DayPrices,
                   source: str, log: Callable, note: str = "") -> int:
    """Store backup-source days that are not stored yet, marked as stand-ins."""
    stored = stored_closes(store, series, min(prices)) if prices else {}
    bars = [make_bar(series, d, *p) for d, p in sorted(prices.items()) if d not in stored]
    if not bars:
        return 0
    written = store.write_bars(bars)
    store.consolidate_bars(series.bar_type)
    provisional = state.provisional(series)
    for bar in bars:
        provisional[pd.Timestamp(bar.ts_event, tz="UTC").date().isoformat()] = source + (f" ({note})" if note else "")
    log("markets_standin_stored", instrument=series.instrument_id, source=source, days=len(bars), note=note)
    return written


def finish(store: CatalogStore, state: MarketsState, series: Series) -> None:
    st = state.instrument(series.instrument_id)
    newest = last_stored_day(store, series)
    st.update(last_day=newest.isoformat() if newest else None, last_daily_utc=utc_now_iso())


# --------------------------------------------------------------------------- dollar-rupee sources

def _get(url: str, user_agent: str, http=None) -> str:
    import requests

    http = http or requests
    response = http.get(url, timeout=60, headers={"User-Agent": user_agent})
    response.raise_for_status()
    return response.text


def parse_fred_csv(text: str) -> dict[date, float]:
    """FRED's CSV (observation_date,DEXINUS); days without a rate ("." or empty) are skipped."""
    frame = pd.read_csv(io.StringIO(text), dtype=str)
    out: dict[date, float] = {}
    for day, value in zip(frame.iloc[:, 0], frame.iloc[:, 1]):
        try:
            rate = float(value)
        except (TypeError, ValueError):
            continue
        if rate > 0:
            out[date.fromisoformat(str(day).strip())] = rate
    return out


def parse_ecb_csv(text: str) -> dict[date, float]:
    """ECB euro rates for INR and USD -> rupees per dollar (rupees per euro / dollars per euro)."""
    frame = pd.read_csv(io.StringIO(text))
    by = {cur: dict(zip(rows["TIME_PERIOD"], rows["OBS_VALUE"])) for cur, rows in frame.groupby("CURRENCY")}
    inr, usd = by.get("INR", {}), by.get("USD", {})
    return {date.fromisoformat(d): float(inr[d]) / float(usd[d]) for d in inr if d in usd and float(usd[d]) > 0}


def yahoo_closes(frame: pd.DataFrame) -> dict[date, float]:
    out: dict[date, float] = {}
    if frame is None or frame.empty:
        return out
    for day, close in frame["close"].items():
        try:
            c = float(close)
        except (TypeError, ValueError):
            continue
        if c > 0 and c == c:
            out[day if isinstance(day, date) else pd.Timestamp(day).date()] = c
    return out


@dataclass
class FxSources:
    fred: Callable[[], dict[date, float]]
    yahoo: Callable[[date, date], dict[date, float]]
    ecb: Callable[[date], dict[date, float]]


def default_fx_sources(cfg: MarketsConfig) -> FxSources:
    from .yahoo_fallback import fetch_yahoo

    fx = cfg.usdinr
    return FxSources(
        fred=lambda: parse_fred_csv(_get(fx.fred_url.format(series=fx.fred_series), cfg.user_agent)),
        yahoo=lambda start, end: yahoo_closes(fetch_yahoo(fx.yahoo, start, end)),
        ecb=lambda start: parse_ecb_csv(_get(fx.ecb_url.format(start=start.isoformat()), cfg.user_agent)),
    )


def last_finished_fx_day(now_utc: datetime) -> date:
    """Currency markets trade around the clock on weekdays: a day is finished once it is over in UTC."""
    return now_utc.astimezone(timezone.utc).date() - timedelta(days=1)


def run_usdinr(cfg: MarketsConfig, store: CatalogStore, state: MarketsState, sources: FxSources,
               log: Callable, mode: str, now_utc: datetime | None = None) -> dict:
    """history: every Fed day. daily: the Fed's newest days, then stand-ins for the days after it."""
    series = USDINR
    st = state.instrument(series.instrument_id)
    summary: dict = {"errors": [], "mismatches": 0, "written": 0, "replaced": 0, "standins": 0}
    now_utc = now_utc or datetime.now(timezone.utc)
    end = last_finished_fx_day(now_utc)

    fed: dict[date, float] = {}
    try:
        fed = {d: r for d, r in sources.fred().items() if d <= end}
    except Exception as exc:  # noqa: BLE001 - the stand-ins still run
        st["last_error"] = f"Fed (FRED): {exc}"
        summary["errors"].append(f"{series.instrument_id}: Fed: {exc}")
        log("markets_source_error", instrument=series.instrument_id, source="Fed", error=str(exc))
    if fed:
        if mode == "daily":
            last = last_stored_day(store, series)
            since = (last - timedelta(days=cfg.daily_overlap_days + 14)) if last else None
            pending = [date.fromisoformat(d) for d in state.provisional(series)]
            if pending:
                since = min([since or min(pending), *pending])
            fed_part = {d: r for d, r in fed.items() if since is None or d >= since}
        else:
            fed_part = fed
        result = store_main(store, state, series, close_only(fed_part), cfg.mismatch_tolerance_pct, log, "Fed")
        summary["written"] += result["written"]
        summary["replaced"] += result["replaced"]
        summary["mismatches"] += len(result["mismatches"])
        fed_last = max(fed)
        # A stand-in day before the Fed's newest day that the Fed skipped (a US holiday) stays as it is.
        provisional = state.provisional(series)
        for day in [d for d in provisional if date.fromisoformat(d) < fed_last]:
            st.setdefault("kept_standins", {})[day] = provisional.pop(day)
        st["fed_last_day"] = fed_last.isoformat()
        if mode == "history":
            st.update(history_complete=True, history_first_day=min(fed).isoformat())

    if mode == "daily":
        after = last_stored_day(store, series)
        start = (after + timedelta(days=1)) if after else end - timedelta(days=10)
        if start <= end:
            got: dict[date, float] = {}
            source = "Yahoo"
            try:
                got = {d: c for d, c in sources.yahoo(start, end).items() if start <= d <= end}
            except Exception as exc:  # noqa: BLE001
                log("markets_source_error", instrument=series.instrument_id, source="Yahoo", error=str(exc))
            if not got:
                source = "ECB"
                try:
                    got = {d: c for d, c in sources.ecb(start).items() if start <= d <= end}
                except Exception as exc:  # noqa: BLE001
                    log("markets_source_error", instrument=series.instrument_id, source="ECB", error=str(exc))
            if got:
                summary["standins"] += store_standins(store, state, series, close_only(got), source, log)
    if not summary["errors"]:
        st["last_error"] = None
    finish(store, state, series)
    return summary


# --------------------------------------------------------------------------- gold sources

class GoldFeed(Protocol):
    def head_day(self) -> date | None: ...
    def bars(self, end_utc: datetime, duration: str) -> DayPrices: ...
    def close(self) -> None: ...


class IbUnavailable(RuntimeError):
    """IB Gateway not reachable, or it refused the request."""


class IbGold:
    """IBKR's spot gold (CMDTY XAUUSD on SMART), daily MIDPOINT bars, through the plain IBKR API client.

    One connection for the whole run, one request at a time, with a pause between requests.
    """

    NOTICES = {2103, 2104, 2105, 2106, 2107, 2108, 2119, 2157, 2158, 2174, 2176, 10167}
    NO_DATA = {162, 366}          # "no data for that window"
    REFUSED = {200, 354, 10089, 10090, 10168, 321}   # unknown contract, no permission, bad request
    DISCONNECTED = {502, 504, 1100, 1300}

    def __init__(self, host: str, port: int, client_id: int, symbol: str = "XAUUSD",
                 timeout: float = 60.0, pause: float = 2.0) -> None:
        from ibapi.client import EClient
        from ibapi.contract import Contract
        from ibapi.wrapper import EWrapper

        self.timeout, self.pause = timeout, pause
        self.contract = Contract()
        self.contract.secType, self.contract.symbol = "CMDTY", symbol
        self.contract.exchange, self.contract.currency = "SMART", "USD"
        feed = self

        class App(EWrapper, EClient):
            def __init__(self) -> None:
                EClient.__init__(self, self)

            def nextValidId(self, orderId: int) -> None:  # noqa: N802 - IBKR API name
                feed._ready.set()

            def headTimestamp(self, reqId, headTimestamp) -> None:  # noqa: N802
                feed._head = str(headTimestamp)
                feed._done.set()

            def historicalData(self, reqId, bar) -> None:  # noqa: N802
                feed._rows.append(bar)

            def historicalDataEnd(self, reqId, start, end) -> None:  # noqa: N802
                feed._done.set()

            def error(self, reqId, *args) -> None:
                code = next((a for a in args if isinstance(a, int)), 0)
                text = next((a for a in args if isinstance(a, str)), "")
                if code in feed.NOTICES:
                    return
                feed._errors.append((code, text))
                if reqId != -1 or code in feed.DISCONNECTED:
                    feed._done.set()

        self._ready, self._done = threading.Event(), threading.Event()
        self._rows: list = []
        self._errors: list[tuple[int, str]] = []
        self._head: str | None = None
        self._next_id = 1
        self.app = App()
        try:
            self.app.connect(host, port, client_id)
        except Exception as exc:  # noqa: BLE001
            raise IbUnavailable(f"cannot connect to IB Gateway at {host}:{port}: {exc}") from exc
        if not self.app.isConnected():
            raise IbUnavailable(f"cannot connect to IB Gateway at {host}:{port}")
        threading.Thread(target=self.app.run, daemon=True).start()
        if not self._ready.wait(15):
            self.close()
            raise IbUnavailable("IB Gateway did not answer the connection")

    def _start(self) -> int:
        self._done.clear()
        self._rows, self._errors, self._head = [], [], None
        self._next_id += 1
        return self._next_id

    def _finish(self, what: str) -> None:
        if not self._done.wait(self.timeout):
            raise IbUnavailable(f"IBKR did not answer the {what} request within {self.timeout:.0f} s")
        codes = {code for code, _ in self._errors}
        if codes & (self.REFUSED | self.DISCONNECTED):
            raise IbUnavailable("; ".join(f"{c}: {t}" for c, t in self._errors))
        time.sleep(self.pause)

    def head_day(self) -> date | None:
        req = self._start()
        self.app.reqHeadTimeStamp(req, self.contract, "MIDPOINT", 0, 1)
        self._finish("earliest-date")
        self.app.cancelHeadTimeStamp(req)
        if not self._head:
            return None
        return pd.Timestamp(self._head.strip().replace("-", " ").split(" ")[0]).date()

    def bars(self, end_utc: datetime, duration: str) -> DayPrices:
        req = self._start()
        end = end_utc.astimezone(timezone.utc).strftime("%Y%m%d-%H:%M:%S")
        self.app.reqHistoricalData(req, self.contract, end, duration, "1 day", "MIDPOINT", 0, 1, False, [])
        self._finish("price history")
        out: DayPrices = {}
        for bar in self._rows:
            day = pd.Timestamp(str(bar.date).strip().split(" ")[0]).date()
            if bar.close and bar.close > 0:
                out[day] = (float(bar.open), float(bar.high), float(bar.low), float(bar.close))
        return out

    def close(self) -> None:
        try:
            self.app.disconnect()
        except Exception:  # noqa: BLE001
            pass


def fetch_gold_backup(url: str, user_agent: str, http=None) -> tuple[float, datetime]:
    """gold-api.com's current spot price: (US dollars per ounce, when it was updated, UTC)."""
    body = json.loads(_get(url, user_agent, http))
    price = float(body["price"])
    if not price > 0:
        raise ValueError(f"no gold price in the answer: {body}")
    stamp = pd.Timestamp(body.get("updatedAt") or datetime.now(timezone.utc))
    stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
    return price, stamp.to_pydatetime()


def last_finished_gold_day(now_utc: datetime) -> date:
    """The newest gold day that has ended: weekdays end at 17:00 New York time."""
    local = now_utc.astimezone(NEW_YORK)
    day = local.date() if local.hour >= GOLD_DAY_END else local.date() - timedelta(days=1)
    while day.weekday() >= 5:      # no gold day on Saturday or Sunday
        day -= timedelta(days=1)
    return day


def finished_only(prices: DayPrices, now_utc: datetime) -> DayPrices:
    last = last_finished_gold_day(now_utc)
    return {d: p for d, p in prices.items() if d <= last}


def run_gold_history(cfg: MarketsConfig, store: CatalogStore, state: MarketsState, feed: GoldFeed,
                     log: Callable, now_utc: datetime | None = None, empty_years_to_stop: int = 2) -> dict:
    """Walk back a year at a time from the oldest stored day (or now) to the earliest day IBKR has."""
    series = GOLD
    st = state.instrument(series.instrument_id)
    now_utc = now_utc or datetime.now(timezone.utc)
    summary: dict = {"errors": [], "written": 0, "replaced": 0, "mismatches": 0}
    head = feed.head_day()
    if head:
        st["ib_first_day"] = head.isoformat()
    log("markets_gold_head", earliest=head.isoformat() if head else None)
    first = first_stored_day(store, series)
    cursor = datetime.combine(first, datetime.min.time(), timezone.utc) if first else now_utc
    floor = max(head or date(cfg.gold.history_start_year, 1, 1), date(cfg.gold.history_start_year, 1, 1))
    empty = 0
    while cursor.date() > floor and empty < empty_years_to_stop:
        prices = finished_only(feed.bars(cursor, "1 Y"), now_utc)
        result = store_main(store, state, series, prices, cfg.mismatch_tolerance_pct, log, "IBKR")
        summary["written"] += result["written"]
        summary["replaced"] += result["replaced"]
        summary["mismatches"] += len(result["mismatches"])
        log("markets_gold_year", window_end=cursor.date().isoformat(), days=len(prices), written=result["written"])
        if prices:
            empty = 0
            oldest = min(prices)
            nxt = datetime.combine(oldest, datetime.min.time(), timezone.utc)
            cursor = nxt if nxt < cursor else cursor - timedelta(days=365)
        else:
            empty += 1
            cursor -= timedelta(days=365)
        state.save()
    first = first_stored_day(store, series)
    st.update(history_complete=True, history_first_day=first.isoformat() if first else None, last_error=None)
    finish(store, state, series)
    return summary


def run_gold_daily(cfg: MarketsConfig, store: CatalogStore, state: MarketsState,
                   feed_factory: Callable[[], GoldFeed], backup: Callable[[], tuple[float, datetime]],
                   log: Callable, now_utc: datetime | None = None) -> dict:
    """The newest days from IBKR; if IBKR fails, the backup's price as a stand-in for the day just ended."""
    series = GOLD
    st = state.instrument(series.instrument_id)
    now_utc = now_utc or datetime.now(timezone.utc)
    summary: dict = {"errors": [], "written": 0, "replaced": 0, "mismatches": 0, "standins": 0}
    last = last_stored_day(store, series)
    pending = [date.fromisoformat(d) for d in state.provisional(series)]
    since = min([*(pending or []), (last - timedelta(days=cfg.daily_overlap_days)) if last else
                 now_utc.date() - timedelta(days=30)])
    days = max((now_utc.date() - since).days + 2, 2)
    feed = None
    try:
        feed = feed_factory()
        prices = finished_only(feed.bars(now_utc, f"{days} D"), now_utc)
        if not prices:
            raise IbUnavailable("IBKR sent no gold bars")
        result = store_main(store, state, series, prices, cfg.mismatch_tolerance_pct, log, "IBKR")
        summary.update(written=result["written"], replaced=result["replaced"], mismatches=len(result["mismatches"]))
        st["last_error"] = None
    except Exception as exc:  # noqa: BLE001 - IBKR down: fall back to the stand-in
        st["last_error"] = f"IBKR: {exc}"
        log("markets_source_error", instrument=series.instrument_id, source="IBKR", error=str(exc))
        day = last_finished_gold_day(now_utc)
        if last is not None and day <= last:
            log("markets_gold_backup_skipped", reason="day already stored", day=day.isoformat())
        else:
            try:
                price, stamp = backup()
                taken = stamp.astimezone(NEW_YORK).strftime("%Y-%m-%d %H:%M New York")
                summary["standins"] = store_standins(store, state, series, close_only({day: price}),
                                                     "gold-api.com", log, note=f"price at {taken}")
            except Exception as exc2:  # noqa: BLE001
                summary["errors"].append(f"{series.instrument_id}: IBKR: {exc}; backup: {exc2}")
                st["last_error"] = f"IBKR: {exc}; backup: {exc2}"
                log("markets_source_error", instrument=series.instrument_id, source="gold-api.com", error=str(exc2))
    finally:
        if feed is not None:
            feed.close()
    finish(store, state, series)
    return summary


# --------------------------------------------------------------------------- backtest fit

def fix_volume_precision(store: CatalogStore, series: Series) -> int:
    """Rewrite stored bars whose volume precision differs from the series (bars made before the fix)."""
    bad = [b for b in store.read_bars(series.bar_type) if b.volume.precision != series.size_precision]
    if not bad:
        return 0
    fixed = [make_bar(series, pd.Timestamp(b.ts_event, tz="UTC").date(), b.open.as_double(), b.high.as_double(),
                      b.low.as_double(), b.close.as_double()) for b in bad]
    written = store.replace_bars(fixed)
    store.consolidate_bars(series.bar_type)
    return written


# --------------------------------------------------------------------------- gold before IBKR (Stooq)

STOOQ_SOURCE = "Stooq"


def parse_stooq_csv(text: str) -> DayPrices:
    """Stooq's daily file: Date,Open,High,Low,Close[,Volume]. Rows without positive prices are dropped."""
    frame = pd.read_csv(io.StringIO(text))
    cols = {c.strip().lower(): c for c in frame.columns}
    missing = [c for c in ("date", "open", "high", "low", "close") if c not in cols]
    if missing:
        raise ValueError(f"not a Stooq price file: missing column(s) {', '.join(missing)}"
                         f" (first line: {text.splitlines()[0][:80] if text else 'empty'!r})")
    out: DayPrices = {}
    for row in frame.itertuples(index=False):
        rec = row._asdict()
        try:
            day = pd.Timestamp(rec[cols["date"]]).date()
            o, h, l, c = (float(rec[cols[k]]) for k in ("open", "high", "low", "close"))
        except (TypeError, ValueError):
            continue
        if min(o, h, l, c) > 0:
            out[day] = (o, h, l, c)
    return out


def ibkr_first_day(store: CatalogStore, state: MarketsState) -> date | None:
    """The first gold day that came from IBKR: the oldest stored day after any Stooq days."""
    st = state.instrument(GOLD.instrument_id)
    stooq = st.get("stooq") or {}
    since = date.fromisoformat(stooq["last_day"]) + timedelta(days=1) if stooq.get("last_day") else None
    days = sorted(stored_closes(store, GOLD, since))
    return days[0] if days else None


def import_gold_stooq(cfg: MarketsConfig, store: CatalogStore, state: MarketsState, text: str,
                      log: Callable, file_label: str = "") -> dict:
    """Add Stooq's days from cfg.gold.stooq_start up to the day before IBKR's first stored day."""
    series = GOLD
    st = state.instrument(series.instrument_id)
    ib_first = ibkr_first_day(store, state)
    if ib_first is None:
        raise ValueError("no IBKR gold stored yet: run `markets history --only gold` first, so the switch-over "
                         "day is known")
    prices = parse_stooq_csv(text)
    start = cfg.gold.stooq_start
    wanted = {d: p for d, p in prices.items() if start <= d < ib_first}
    if not wanted:
        raise ValueError(f"the Stooq file has no days between {start} and {ib_first}")
    # How well Stooq matches IBKR where both have the day (reported, not stored).
    ib = stored_closes(store, series, ib_first)
    diffs = sorted(abs(prices[d][3] / c - 1) * 100 for d, c in ib.items() if d in prices and c)
    overlap = {"days": len(diffs),
               "median_abs_diff_pct": round(diffs[len(diffs) // 2], 3) if diffs else None,
               "max_abs_diff_pct": round(diffs[-1], 3) if diffs else None}
    stored = stored_closes(store, series)
    bars = [make_bar(series, d, *p) for d, p in sorted(wanted.items()) if d not in stored]
    written = store.write_bars(bars) if bars else 0
    if written:
        store.consolidate_bars(series.bar_type)
    first, last = min(wanted), max(wanted)
    st["stooq"] = {"source": STOOQ_SOURCE, "first_day": first.isoformat(), "last_day": last.isoformat(),
                   "days": len(wanted), "file": file_label, "imported_utc": utc_now_iso(),
                   "ibkr_from": ib_first.isoformat(), "overlap_with_ibkr": overlap}
    newest_first = first_stored_day(store, series)
    st["history_first_day"] = newest_first.isoformat() if newest_first else None
    log("markets_stooq_imported", instrument=series.instrument_id, first_day=first.isoformat(),
        last_day=last.isoformat(), days=len(wanted), written=written, ibkr_from=ib_first.isoformat(),
        overlap=overlap)
    return {"errors": [], "written": written, "days": len(wanted), "first_day": first.isoformat(),
            "last_day": last.isoformat(), "ibkr_from": ib_first.isoformat(), "overlap": overlap}


# --------------------------------------------------------------------------- command line

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="data_sync.markets", description="Spot gold and the dollar-rupee rate")
    parser.add_argument("--config", default=str(default_config_path()))
    parser.add_argument("--catalog", help="Catalog folder (default: catalog.path from the config)")
    parser.add_argument("--quiet", action="store_true", help="Do not echo JSON log lines")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("history", "Fill all history (restartable)"), ("daily", "Newest days (nightly)")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--only", choices=sorted(SERIES), help="Just one of the two series")
    sub.add_parser("status", help="What is stored")
    p = sub.add_parser("import-stooq", help="Gold before IBKR's first day, from Stooq's daily file (ADR-024)")
    p.add_argument("--file", help="Stooq CSV (default: markets.gold.stooq_file from the config)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg: SyncConfig = load_sync_config(args.config)
    markets = cfg.markets
    if not markets.enabled:
        print("markets.enabled is false in the config: nothing to do.", file=sys.stderr)
        return 0 if args.command == "daily" else 3
    root = repo_root()
    catalog_path = Path(args.catalog) if args.catalog else resolve_path(root, cfg.catalog.path)
    store = CatalogStore(catalog_path)
    state = MarketsState(catalog_path / "markets_state.json")

    if args.command == "status":
        for series in SERIES.values():
            st = state.instrument(series.instrument_id)
            first, last = first_stored_day(store, series), last_stored_day(store, series)
            stooq = st.get("stooq") or {}
            print(f"{series.instrument_id:14} {first or '-'} .. {last or '-'}"
                  + (f"  (Stooq {stooq['first_day']}..{stooq['last_day']}, IBKR from {stooq['ibkr_from']})"
                     if stooq else "")
                  + (f"  stand-ins: {len(st.get('provisional') or {})}" if st.get("provisional") else "")
                  + (f"  ERROR: {st['last_error']}" if st.get("last_error") else ""))
        return 0

    wanted = ["gold"] if args.command == "import-stooq" else (
        [args.only] if args.only else [k for k in SERIES if getattr(markets, k).enabled])
    # Instrument definitions next to the bars, so NautilusTrader backtests can load them (instrument_defs).
    from .instrument_defs import ensure_definitions, gold_definition, usdinr_definition
    builders = {"gold": gold_definition, "usdinr": usdinr_definition}
    ensure_definitions(store, [builders[k](SERIES[k].instrument_id) for k in wanted])
    for k in wanted:   # bars written before the volume-precision fix
        fix_volume_precision(store, SERIES[k])
    logger = JsonlLogger("markets_sync", resolve_path(root, cfg.logging.log_dir), echo=not args.quiet)
    logger.run_id = uuid.uuid4().hex[:12]
    mode = f"markets_{args.command}"
    state.run_start(mode)
    errors: list[str] = []
    try:
        if args.command == "import-stooq":
            path = Path(args.file) if args.file else resolve_path(root, markets.gold.stooq_file)
            try:
                summary = import_gold_stooq(markets, store, state, path.read_text(encoding="utf-8-sig"),
                                            logger.log, file_label=path.name)
                print(f"Stooq gold {summary['first_day']}..{summary['last_day']}: {summary['days']} days, "
                      f"{summary['written']} newly written; IBKR from {summary['ibkr_from']}; "
                      f"overlap with IBKR {summary['overlap']}")
            except (OSError, ValueError) as exc:
                summary = {"errors": [f"{GOLD.instrument_id}: Stooq import: {exc}"]}
            errors += summary["errors"]
        if "usdinr" in wanted and args.command != "import-stooq":
            summary = run_usdinr(markets, store, state, default_fx_sources(markets), logger.log, args.command)
            errors += summary["errors"]
            logger.log("markets_usdinr_done", **{k: v for k, v in summary.items() if k != "errors"})
        if "gold" in wanted and args.command != "import-stooq":
            tws = cfg.tws

            def feed() -> IbGold:
                return IbGold(tws.host, tws.port, markets.gold.ib_client_id, markets.gold.ib_symbol,
                              timeout=float(cfg.bars.request_timeout_seconds), pause=cfg.pacing.request_delay_seconds)

            if args.command == "history":
                try:
                    ib = feed()
                    try:
                        summary = run_gold_history(markets, store, state, ib, logger.log)
                    finally:
                        ib.close()
                except IbUnavailable as exc:
                    summary = {"errors": [f"{GOLD.instrument_id}: {exc}"]}
                    state.instrument(GOLD.instrument_id)["last_error"] = str(exc)
            else:
                summary = run_gold_daily(markets, store, state, feed,
                                         lambda: fetch_gold_backup(markets.gold.backup_url, markets.user_agent),
                                         logger.log)
            errors += summary["errors"]
            logger.log("markets_gold_done", **{k: v for k, v in summary.items() if k != "errors"})
        state.run_end(mode, {"errors": errors})
        logger.log("markets_run_end", mode=mode, errors=errors)
        for line in errors:
            print(line, file=sys.stderr)
        return 1 if errors else 0
    finally:
        state.save()
        logger.close()


if __name__ == "__main__":
    sys.exit(main())

"""
Latest traded price (LTP) for the widgets while the stored daily bars are behind.

The price catalog only holds finished trading days: the nightly sync saves today's bar after the
close. During the session (and between the close and the sync) the widgets would otherwise miss
today's move. This module gets the last traded price of the few instruments on screen:

1. IBKR first: a market data snapshot through IB Gateway, on its own API client id so it does not
   disturb the sync's connection. Snapshots are not historical requests, so they do not use the
   historical pacing budget the sync works under. If the account has no real-time subscription
   for an instrument, IB sends its 15-minute delayed price instead, and the price is marked so.
2. Yahoo only as a backup, for instruments IB did not answer (gateway down, logged off, no
   permission).

Rules:
- Prices are cached for CACHE_SECONDS (15 minutes), so reloading a widget does not call IB again.
- While a widget asks IB, a marker file in the catalog folder tells the sync to hold its next
  historical request (apps/trading/data_sync/priority.py), so widget requests go first.
- Any failure returns no price: the widget then shows the stored closes only.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

import pandas as pd
import yaml

CACHE_SECONDS = 15 * 60
PRIORITY_FILE = ".widget_priority"      # same name as apps/trading/data_sync/priority.py
PRIORITY_HOLD_SECONDS = 30              # the sync waits at most this long per marker
IB_SNAPSHOT_TIMEOUT = 13.0              # IB ends a snapshot within ~11 s
IB_CONNECT_TIMEOUT = 5.0
DEFAULT_IB_CLIENT_ID = 1103             # sync 1101, manual probes 1102

_INDEX_TICKERS = {"NDX": "^NDX", "SPX": "^GSPC", "INDU": "^DJI", "DJI": "^DJI"}
# IB tick types: 4 last, 68 delayed last; 45 / 88 last trade time (unix seconds, as text).
_LAST, _DELAYED_LAST, _LAST_TIME, _DELAYED_LAST_TIME = 4, 68, 45, 88


@dataclass(frozen=True)
class Quote:
    """What the live-price lookup needs to know about one instrument."""
    id: str                 # catalog id, e.g. "BRK-B.NYSE"
    symbol: str             # config spelling, e.g. "BRK.B"
    exchange: str           # "NASDAQ", "NYSE", "ARCA", "CBOE", ...
    asset_class: str        # "equity" | "index"
    local_symbol: str = ""  # IB local symbol for indices (e.g. "DJI")


@dataclass(frozen=True)
class LivePrice:
    price: float
    time_utc: datetime          # last trade time (or when it was fetched, if IB gave no time)
    session: pd.Timestamp       # NYSE trading date it belongs to (tz-naive midnight)
    source: str                 # "IBKR", "IBKR (15 min delayed)" or "Yahoo"


# --------------------------------------------------------------------------- sessions

def current_session(now: datetime | None = None) -> tuple[pd.Timestamp, bool]:
    """(the NYSE session today's prices belong to, whether the market is open right now)."""
    import exchange_calendars as xcals

    cal = xcals.get_calendar("XNYS")
    now_ts = pd.Timestamp(now or datetime.now(timezone.utc))
    now_ts = (now_ts.tz_localize("UTC") if now_ts.tzinfo is None else now_ts.tz_convert("UTC")).floor("min")
    is_open = bool(cal.is_open_on_minute(now_ts))
    today = now_ts.tz_convert("America/New_York").normalize().tz_localize(None)
    if cal.is_session(today):
        # Before today's open, prices still belong to the previous session.
        return (today if now_ts >= cal.session_open(today) else cal.previous_session(today)), is_open
    return cal.date_to_session(today, direction="previous"), is_open


def _session_of(stamp: datetime) -> pd.Timestamp:
    ts = pd.Timestamp(stamp)
    ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
    return ts.tz_convert("America/New_York").normalize().tz_localize(None)


# --------------------------------------------------------------------------- priority marker

def mark_widget_request(catalog_path: str | None) -> Callable[[], None]:
    """Write the marker that makes the sync hold its next request; returns the function that clears it."""
    if not catalog_path:
        return lambda: None
    marker = Path(catalog_path) / PRIORITY_FILE
    try:
        marker.write_text(f"{time.time() + PRIORITY_HOLD_SECONDS:.0f}", encoding="utf-8")
    except OSError:
        return lambda: None

    def clear() -> None:
        try:
            marker.unlink()
        except OSError:
            pass
    return clear


# --------------------------------------------------------------------------- IBKR

def ib_settings(sync_config_path: str | None) -> tuple[str, int, int]:
    """Host, port and client id for widget requests: the sync's gateway, a client id of their own."""
    host, port = "127.0.0.1", 4002
    try:
        with open(sync_config_path or "", encoding="utf-8") as handle:
            tws = (yaml.safe_load(handle) or {}).get("tws") or {}
        host, port = str(tws.get("host", host)), int(tws.get("port", port))
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        pass
    host = os.environ.get("TWS_HOST", host)
    port = int(os.environ.get("TWS_PORT", port))
    client_id = int(os.environ.get("WORKSPACE_IB_CLIENT_ID", DEFAULT_IB_CLIENT_ID))
    return host, port, client_id


def _ib_contract(q: Quote):
    from ibapi.contract import Contract

    c = Contract()
    c.currency = "USD"
    if q.asset_class == "index":
        c.secType, c.symbol, c.exchange = "IND", q.symbol.upper(), q.exchange
        if q.local_symbol:
            c.localSymbol = q.local_symbol
    else:
        c.secType, c.symbol, c.exchange = "STK", q.symbol.upper().replace(".", " "), "SMART"
        c.primaryExchange = q.exchange
    return c


def fetch_ib(quotes: list[Quote], host: str, port: int, client_id: int) -> dict[str, LivePrice]:
    """One snapshot per instrument over a short-lived connection. {} if the gateway is not reachable."""
    from ibapi.client import EClient
    from ibapi.wrapper import EWrapper

    class App(EWrapper, EClient):
        def __init__(self) -> None:
            EClient.__init__(self, self)
            self.ready = threading.Event()
            self.ticks: dict[int, dict[int, float]] = {}
            self.times: dict[int, float] = {}
            self.finished: dict[int, threading.Event] = {}

        def nextValidId(self, orderId: int) -> None:  # noqa: N802 - IB API name
            self.ready.set()

        def tickPrice(self, reqId, tickType, price, attrib) -> None:  # noqa: N802
            if price and price > 0:
                self.ticks.setdefault(reqId, {})[tickType] = float(price)

        def tickString(self, reqId, tickType, value) -> None:  # noqa: N802
            if tickType in (_LAST_TIME, _DELAYED_LAST_TIME):
                try:
                    self.times[reqId] = float(value)
                except ValueError:
                    pass

        def tickSnapshotEnd(self, reqId) -> None:  # noqa: N802
            if reqId in self.finished:
                self.finished[reqId].set()

        def error(self, reqId, *args) -> None:
            # (errorCode, errorString[, advancedOrderRejectJson]); 2104/2106/2158 are farm notices.
            code = next((a for a in args if isinstance(a, int)), 0)
            if reqId in self.finished and code not in (2104, 2106, 2158, 10167):
                # 10167 = "displaying delayed market data": not an error, the snapshot continues.
                self.finished[reqId].set()

    app = App()
    try:
        app.connect(host, port, client_id)
    except Exception:  # noqa: BLE001
        return {}
    if not app.isConnected():
        return {}
    thread = threading.Thread(target=app.run, daemon=True)
    thread.start()
    out: dict[str, LivePrice] = {}
    try:
        if not app.ready.wait(IB_CONNECT_TIMEOUT):
            return {}
        app.reqMarketDataType(3)   # live where subscribed, otherwise IB's delayed price
        ids: dict[int, Quote] = {}
        for n, q in enumerate(quotes, start=1):
            ids[n] = q
            app.finished[n] = threading.Event()
            app.reqMktData(n, _ib_contract(q), "", True, False, [])   # snapshot, not regulatory (free)
        deadline = time.monotonic() + IB_SNAPSHOT_TIMEOUT
        for n in ids:
            app.finished[n].wait(max(0.0, deadline - time.monotonic()))
        fetched = datetime.now(timezone.utc)
        for n, q in ids.items():
            ticks = app.ticks.get(n, {})
            price, delayed = (ticks[_LAST], False) if _LAST in ticks else (ticks.get(_DELAYED_LAST), True)
            if not price:
                continue
            stamp = (datetime.fromtimestamp(app.times[n], timezone.utc) if n in app.times else fetched)
            out[q.id] = LivePrice(price, stamp, _session_of(stamp),
                                  "IBKR (15 min delayed)" if delayed else "IBKR")
    finally:
        try:
            app.disconnect()
        except Exception:  # noqa: BLE001
            pass
    return out


# --------------------------------------------------------------------------- Yahoo (backup)

def yahoo_ticker(q: Quote) -> str:
    if q.asset_class == "index":
        return _INDEX_TICKERS.get((q.local_symbol or q.symbol).upper(), "^" + q.symbol.upper())
    return q.symbol.upper().replace(".", "-").replace(" ", "-")


def fetch_yahoo(quotes: list[Quote]) -> dict[str, LivePrice]:
    import yfinance as yf

    tickers = {yahoo_ticker(q): q for q in quotes}
    frame = yf.download(list(tickers), period="1d", interval="1m", auto_adjust=False, progress=False,
                        group_by="ticker", threads=False)
    out: dict[str, LivePrice] = {}
    for ticker, q in tickers.items():
        try:
            closes = (frame[ticker]["Close"] if len(tickers) > 1 else frame["Close"]).dropna()
        except KeyError:
            continue
        if isinstance(closes, pd.DataFrame):
            closes = closes.iloc[:, 0]
        if closes.empty:
            continue
        stamp = pd.Timestamp(closes.index[-1])
        stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
        out[q.id] = LivePrice(float(closes.iloc[-1]), stamp.to_pydatetime(), _session_of(stamp), "Yahoo")
    return out


# --------------------------------------------------------------------------- the lookup

class LivePrices:
    """IBKR first, Yahoo as backup, 15-minute cache. One instance per backend process."""

    def __init__(self, catalog_path: str | None, sync_config_path: str | None,
                 ib: Callable[[list[Quote]], dict[str, LivePrice]] | None = None,
                 yahoo: Callable[[list[Quote]], dict[str, LivePrice]] | None = None,
                 cache_seconds: float = CACHE_SECONDS) -> None:
        host, port, client_id = ib_settings(sync_config_path)
        self._catalog_path = catalog_path
        self._ib = ib or (lambda qs: fetch_ib(qs, host, port, client_id))
        self._yahoo = yahoo or fetch_yahoo
        self._cache_seconds = cache_seconds
        self._cache: dict[str, tuple[float, LivePrice | None]] = {}
        self._lock = threading.Lock()   # one fetch at a time: concurrent widgets share its result

    def get(self, quotes: Iterable[Quote]) -> dict[str, LivePrice]:
        quotes = list({q.id: q for q in quotes}.values())
        with self._lock:
            now = time.monotonic()
            fresh = {q.id: self._cache[q.id][1] for q in quotes
                     if q.id in self._cache and now - self._cache[q.id][0] < self._cache_seconds}
            todo = [q for q in quotes if q.id not in fresh]
            if todo:
                got: dict[str, LivePrice] = {}
                clear = mark_widget_request(self._catalog_path)
                try:
                    got.update(self._ib(todo))
                except Exception:  # noqa: BLE001 - IB trouble falls through to Yahoo
                    pass
                finally:
                    clear()
                rest = [q for q in todo if q.id not in got]
                if rest:
                    try:
                        got.update(self._yahoo(rest))
                    except Exception:  # noqa: BLE001 - a widget never fails because a price source did
                        pass
                for q in todo:
                    self._cache[q.id] = (now, got.get(q.id))
                    fresh[q.id] = got.get(q.id)
        return {k: v for k, v in fresh.items() if v is not None}


def merge_live(closes: pd.Series, live: LivePrice | None, session: pd.Timestamp) -> tuple[pd.Series, bool]:
    """Add today's live price as a provisional close when the stored bars stop before `session`.

    Returns (closes, whether the live price was used). Prices from an older session than the one
    asked for, or a session already stored, are ignored.
    """
    if live is None or closes.empty or live.session != session or closes.index[-1] >= session:
        return closes, False
    extra = pd.Series([live.price], index=pd.DatetimeIndex([session], tz=closes.index.tz))
    return pd.concat([closes, extra]), True

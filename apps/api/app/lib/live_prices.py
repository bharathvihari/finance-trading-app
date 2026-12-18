"""
Latest traded price (LTP) for the widgets while the stored daily bars are behind.

The price catalog only holds finished trading days: the nightly sync saves today's bar after the
close. During the session (and between the close and the sync) the widgets would otherwise miss
today's move. This module gets the last traded price of the few instruments on screen:

Free sources only, asked in this order; each instrument goes to the next source only if the ones
before did not answer it (ADR-019, ADR-021):

US stocks and indices
1. IBKR: a market data snapshot through IB Gateway, on its own API client id so it does not disturb
   the sync's connection. Without a real-time subscription IB sends its 15-minute delayed price,
   and the price is marked so.
2. Alpaca (free plan, IEX exchange prices, real time; stocks and ETFs, no indices), when
   ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY are set.
3. Finnhub (free plan, 60 requests a minute; stocks and ETFs), when FINNHUB_API_KEY is set.
4. Yahoo.
5. Google Finance through a Google Sheet, the last backup (GOOGLEFINANCE formulas, up to about
   20 minutes late), when LIVE_PRICES_SHEET_ID and GOOGLE_SHEETS_KEY_FILE are set.
Indian stocks and indices (NSE, BSE): Yahoo ("RELIANCE.NS", "^NSEI"), then the Google Sheet.
Spot gold ("XAUUSD.SPOT", ADR-022): IBKR (midpoint of bid and ask), then gold-api.com (free, no key). Never
Yahoo, whose gold is a futures price; Google Finance has no spot gold.
Dollar-rupee ("USDINR.FX", ADR-022): Yahoo ("INR=X"), then the Google Sheet ("CURRENCY:USDINR").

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
# 1 / 2 bid and ask, 66 / 67 delayed bid and ask (spot gold has no trades, only quotes).
_BID, _ASK, _DELAYED_BID, _DELAYED_ASK = 1, 2, 66, 67


INDIAN_VENUES = ("NSE", "BSE")
CALENDAR_TZ = {"XNYS": "America/New_York", "XBOM": "Asia/Kolkata"}
CALENDAR_LABEL = {"XNYS": "ET", "XBOM": "IST"}


@dataclass(frozen=True)
class Quote:
    """What the live-price lookup needs to know about one instrument."""
    id: str                 # catalog id, e.g. "BRK-B.NYSE", "RELIANCE.NSE"
    symbol: str             # config spelling, e.g. "BRK.B", "M&M"
    exchange: str           # "NASDAQ", "NYSE", "ARCA", "CBOE", "NSE", "BSE", ...
    asset_class: str        # "equity" | "index" | "commodity" (spot gold) | "fx" (dollar-rupee)
    local_symbol: str = ""  # IB local symbol for indices (e.g. "DJI")
    yahoo: str = ""         # Yahoo ticker when it is not derived from the symbol (Indian indices)
    google: str = ""        # Google Finance ticker when it is not derived (Indian indices)

    @property
    def indian(self) -> bool:
        return self.exchange.upper() in INDIAN_VENUES

    @property
    def calendar(self) -> str:
        """Trading calendar the price belongs to: Bombay for Indian instruments, NYSE otherwise."""
        return "XBOM" if self.indian else "XNYS"


@dataclass(frozen=True)
class LivePrice:
    price: float
    time_utc: datetime          # last trade time (or when it was fetched, if the source gave no time)
    session: pd.Timestamp       # trading date it belongs to, in its market's calendar (tz-naive midnight)
    source: str                 # "IBKR", "IBKR (15 min delayed)", "Alpaca", "Finnhub", "Google Finance", "Yahoo"


# --------------------------------------------------------------------------- sessions

def current_session(now: datetime | None = None, calendar: str = "XNYS",
                    extra_holidays: set | None = None) -> tuple[pd.Timestamp, bool]:
    """(the session today's prices belong to, whether the market is open right now), for NYSE or Bombay.

    `extra_holidays` (midnight Timestamps): days the exchange announced as holidays that the calendar does not
    know yet (NSE's own list for Bombay); such a day counts as closed.
    """
    import exchange_calendars as xcals

    cal = xcals.get_calendar(calendar)
    extra = extra_holidays or set()
    now_ts = pd.Timestamp(now or datetime.now(timezone.utc))
    now_ts = (now_ts.tz_localize("UTC") if now_ts.tzinfo is None else now_ts.tz_convert("UTC")).floor("min")
    is_open = bool(cal.is_open_on_minute(now_ts))
    today = now_ts.tz_convert(CALENDAR_TZ.get(calendar, "UTC")).normalize().tz_localize(None)
    if cal.is_session(today):
        # Before today's open, prices still belong to the previous session.
        session = today if now_ts >= cal.session_open(today) else cal.previous_session(today)
    else:
        session = cal.date_to_session(today, direction="previous")
    if today in extra:
        is_open = False
    while session in extra:
        session = cal.previous_session(session)
    return session, is_open


def _session_of(stamp: datetime, calendar: str = "XNYS") -> pd.Timestamp:
    ts = pd.Timestamp(stamp)
    ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
    return ts.tz_convert(CALENDAR_TZ.get(calendar, "UTC")).normalize().tz_localize(None)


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
    if q.asset_class == "commodity":   # spot gold: the "XAUUSD" commodity contract
        c.secType, c.symbol, c.exchange = "CMDTY", q.symbol.upper(), "SMART"
    elif q.asset_class == "index":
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
            if not price and q.asset_class == "commodity":   # no trades: the midpoint of bid and ask
                if _BID in ticks and _ASK in ticks:
                    price, delayed = (ticks[_BID] + ticks[_ASK]) / 2, False
                elif _DELAYED_BID in ticks and _DELAYED_ASK in ticks:
                    price, delayed = (ticks[_DELAYED_BID] + ticks[_DELAYED_ASK]) / 2, True
            if not price:
                continue
            stamp = (datetime.fromtimestamp(app.times[n], timezone.utc) if n in app.times else fetched)
            out[q.id] = LivePrice(price, stamp, _session_of(stamp, q.calendar),
                                  "IBKR (15 min delayed)" if delayed else "IBKR")
    finally:
        try:
            app.disconnect()
        except Exception:  # noqa: BLE001
            pass
    return out


# --------------------------------------------------------------------------- Yahoo (backup)

def yahoo_ticker(q: Quote) -> str:
    if q.yahoo:
        return q.yahoo
    if q.indian and q.asset_class == "equity":
        return f"{q.symbol.upper()}.{'BO' if q.exchange.upper() == 'BSE' else 'NS'}"   # "RELIANCE.NS"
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
        out[q.id] = LivePrice(float(closes.iloc[-1]), stamp.to_pydatetime(), _session_of(stamp, q.calendar), "Yahoo")
    return out


# --------------------------------------------------------------------------- Alpaca (free plan)

ALPACA_SNAPSHOTS = "https://data.alpaca.markets/v2/stocks/snapshots"


def us_stock(q: Quote) -> bool:
    return not q.indian and q.asset_class == "equity"


def fetch_alpaca(quotes: list[Quote], key_id: str, secret: str, http=None) -> dict[str, LivePrice]:
    """Latest trade per stock from Alpaca's free IEX feed: one request for all of them."""
    import requests

    http = http or requests
    symbols = {q.symbol.upper(): q for q in quotes}
    response = http.get(ALPACA_SNAPSHOTS, params={"symbols": ",".join(symbols), "feed": "iex"},
                        headers={"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret}, timeout=10)
    response.raise_for_status()
    data = response.json() or {}
    data = data.get("snapshots", data)   # some API versions wrap the symbols
    out: dict[str, LivePrice] = {}
    for symbol, q in symbols.items():
        trade = (data.get(symbol) or {}).get("latestTrade") or {}
        if not trade.get("p"):
            continue
        stamp = pd.Timestamp(trade["t"]).tz_convert("UTC").to_pydatetime() if trade.get("t") else \
            datetime.now(timezone.utc)
        out[q.id] = LivePrice(float(trade["p"]), stamp, _session_of(stamp, q.calendar), "Alpaca")
    return out


# --------------------------------------------------------------------------- Finnhub (free plan)

FINNHUB_QUOTE = "https://finnhub.io/api/v1/quote"
FINNHUB_MAX_PER_CALL = 30      # free plan: 60 requests a minute; one request per stock


def fetch_finnhub(quotes: list[Quote], api_key: str, http=None) -> dict[str, LivePrice]:
    import requests

    http = http or requests
    out: dict[str, LivePrice] = {}
    for q in quotes[:FINNHUB_MAX_PER_CALL]:
        response = http.get(FINNHUB_QUOTE, params={"symbol": q.symbol.upper(), "token": api_key}, timeout=10)
        if response.status_code == 429:   # over the free limit: leave the rest to the next source
            break
        response.raise_for_status()
        data = response.json() or {}
        if not data.get("c"):
            continue
        stamp = datetime.fromtimestamp(int(data["t"]), timezone.utc) if data.get("t") else datetime.now(timezone.utc)
        out[q.id] = LivePrice(float(data["c"]), stamp, _session_of(stamp, q.calendar), "Finnhub")
    return out


# --------------------------------------------------------------------------- Google Finance (via a Google Sheet)

SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
SHEET_TAB = "live_prices"
_GOOGLE_EXCHANGE = {"NASDAQ": "NASDAQ", "NYSE": "NYSE", "ARCA": "NYSEARCA", "AMEX": "NYSEAMERICAN",
                    "NSE": "NSE", "BSE": "BOM"}
_GOOGLE_INDEX = {"NDX": "INDEXNASDAQ:NDX", "SPX": "INDEXSP:.INX", "INDU": "INDEXDJX:.DJI", "DJI": "INDEXDJX:.DJI",
                 "NIFTY50": "INDEXNSE:NIFTY_50", "NIFTYBANK": "INDEXNSE:NIFTY_BANK",
                 "NIFTYNEXT50": "INDEXNSE:NIFTY_NEXT_50", "INDIAVIX": "INDEXNSE:INDIA_VIX",
                 "SENSEX": "INDEXBOM:SENSEX"}


def google_ticker(q: Quote) -> str | None:
    """Ticker as GOOGLEFINANCE knows it: "NASDAQ:AAPL", "NYSE:BRK.B", "NSE:M&M", "INDEXNSE:NIFTY_50"."""
    if q.google:
        return q.google
    if q.asset_class == "commodity":   # GOOGLEFINANCE has no spot gold
        return None
    if q.asset_class == "index":
        return _GOOGLE_INDEX.get((q.local_symbol or q.symbol).upper().replace(" ", ""))
    exchange = _GOOGLE_EXCHANGE.get(q.exchange.upper())
    return f"{exchange}:{q.symbol.upper()}" if exchange else None


def _sheet_serial_to_utc(serial: float, tz_name: str) -> datetime:
    """A sheet date-time number (days since 1899-12-30, in the sheet's time zone) as UTC."""
    local = (pd.Timestamp("1899-12-30") + pd.Timedelta(days=float(serial))).round("s")
    return local.tz_localize(tz_name).tz_convert("UTC").to_pydatetime()


class GoogleSheetPrices:
    """Writes GOOGLEFINANCE formulas for the asked instruments into one tab of a sheet and reads the results.

    The sheet must be shared (Editor) with the service account of GOOGLE_SHEETS_KEY_FILE. Google
    refreshes GOOGLEFINANCE prices with a delay of up to about 20 minutes.
    """

    def __init__(self, sheet_id: str, key_file: str, session=None, wait_seconds: float = 2.0, tries: int = 4) -> None:
        self.sheet_id = sheet_id
        self.key_file = key_file
        self._session = session
        self._tz: str | None = None
        self.wait_seconds, self.tries = wait_seconds, tries

    def session(self):
        if self._session is None:
            from google.auth.transport.requests import AuthorizedSession
            from google.oauth2.service_account import Credentials

            creds = Credentials.from_service_account_file(
                # drive.file: only files this robot created (the price sheet), not the other sheets shared with it
                self.key_file, scopes=["https://www.googleapis.com/auth/drive.file"])
            self._session = AuthorizedSession(creds)
        return self._session

    def _url(self, suffix: str = "") -> str:
        return f"{SHEETS_API}/{self.sheet_id}{suffix}"

    def _time_zone(self) -> str:
        if self._tz is None:
            r = self.session().get(self._url(), params={"fields": "properties.timeZone,sheets.properties.title"})
            r.raise_for_status()
            body = r.json()
            self._tz = body.get("properties", {}).get("timeZone") or "UTC"
            titles = {s["properties"]["title"] for s in body.get("sheets", [])}
            if SHEET_TAB not in titles:
                self.session().post(self._url(":batchUpdate"), json={
                    "requests": [{"addSheet": {"properties": {"title": SHEET_TAB}}}]}).raise_for_status()
        return self._tz

    def __call__(self, quotes: list[Quote]) -> dict[str, LivePrice]:
        rows = [(q, google_ticker(q)) for q in quotes]
        rows = [(q, t) for q, t in rows if t]
        if not rows:
            return {}
        tz_name = self._time_zone()
        s = self.session()
        # Currencies take no attribute and have no trade time ("CURRENCY:USDINR").
        values = [[q.id, f'=GOOGLEFINANCE("{t}")', ""] if t.upper().startswith("CURRENCY:") else
                  [q.id, f'=GOOGLEFINANCE("{t}","price")', f'=GOOGLEFINANCE("{t}","tradetime")'] for q, t in rows]
        s.post(self._url(f"/values/{SHEET_TAB}!A:C:clear"), json={}).raise_for_status()
        s.put(self._url(f"/values/{SHEET_TAB}!A1:C{len(values)}"), params={"valueInputOption": "USER_ENTERED"},
              json={"values": values}).raise_for_status()
        got: list = []
        for attempt in range(self.tries):   # new formulas need a moment to calculate
            if attempt:
                time.sleep(self.wait_seconds)
            r = s.get(self._url(f"/values/{SHEET_TAB}!A1:C{len(values)}"),
                      params={"valueRenderOption": "UNFORMATTED_VALUE", "dateTimeRenderOption": "SERIAL_NUMBER"})
            r.raise_for_status()
            got = r.json().get("values", [])
            if all(len(row) > 1 and isinstance(row[1], (int, float)) or (len(row) > 1 and str(row[1]).startswith("#"))
                   for row in got) and len(got) == len(values):
                break
        fetched = datetime.now(timezone.utc)
        by_id = {q.id: q for q, _ in rows}
        out: dict[str, LivePrice] = {}
        for row in got:
            q = by_id.get(str(row[0])) if row else None
            if q is None or len(row) < 2 or not isinstance(row[1], (int, float)) or row[1] <= 0:
                continue
            stamp = fetched
            if len(row) > 2 and isinstance(row[2], (int, float)):
                try:
                    stamp = _sheet_serial_to_utc(row[2], tz_name)
                except Exception:  # noqa: BLE001 - an odd time zone name: keep the fetch time
                    stamp = fetched
            out[q.id] = LivePrice(float(row[1]), stamp, _session_of(stamp, q.calendar), "Google Finance")
        return out


# --------------------------------------------------------------------------- gold-api.com (spot gold backup)

GOLD_API = "https://api.gold-api.com/price/XAU"


def fetch_gold_api(quotes: list[Quote], http=None) -> dict[str, LivePrice]:
    """Spot gold in US dollars per ounce from gold-api.com (free, no key): one request for any number of quotes."""
    import requests

    gold = [q for q in quotes if q.asset_class == "commodity"]
    if not gold:
        return {}
    http = http or requests
    response = http.get(GOLD_API, timeout=10, headers={"User-Agent": "finance-trading-app/1.0"})
    response.raise_for_status()
    body = response.json() or {}
    if not body.get("price"):
        return {}
    stamp = pd.Timestamp(body.get("updatedAt") or datetime.now(timezone.utc))
    stamp = (stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")).to_pydatetime()
    return {q.id: LivePrice(float(body["price"]), stamp, _session_of(stamp, q.calendar), "gold-api.com")
            for q in gold}


# --------------------------------------------------------------------------- the lookup

@dataclass(frozen=True)
class Source:
    """One price source in the chain: what it is called, how to ask it, which instruments it can answer."""
    name: str
    fetch: Callable[[list[Quote]], dict[str, LivePrice]]
    covers: Callable[[Quote], bool]
    after_yahoo: bool = False   # the last backup: asked only for what Yahoo did not answer


def free_sources(settings) -> list[Source]:
    """The free sources that have their keys set, in order: Alpaca, Finnhub (before Yahoo), Google Sheet (after)."""
    out: list[Source] = []
    if getattr(settings, "alpaca_api_key_id", "") and getattr(settings, "alpaca_api_secret_key", ""):
        key, secret = settings.alpaca_api_key_id, settings.alpaca_api_secret_key
        out.append(Source("Alpaca", lambda qs: fetch_alpaca(qs, key, secret), us_stock))
    if getattr(settings, "finnhub_api_key", ""):
        token = settings.finnhub_api_key
        out.append(Source("Finnhub", lambda qs: fetch_finnhub(qs, token), us_stock))
    if getattr(settings, "live_prices_sheet_id", "") and getattr(settings, "google_sheets_key_file", ""):
        sheet = GoogleSheetPrices(settings.live_prices_sheet_id, settings.google_sheets_key_file)
        out.append(Source("Google Finance", sheet, lambda q: google_ticker(q) is not None, after_yahoo=True))
    # Spot gold backup: free and needs no key, so always on (ADR-022).
    out.append(Source("gold-api.com", fetch_gold_api, lambda q: q.asset_class == "commodity", after_yahoo=True))
    return out


class LivePrices:
    """IBKR first (US), then Alpaca and Finnhub, then Yahoo, then the Google Sheet; 15-minute cache.

    One instance per backend process.
    """

    def __init__(self, catalog_path: str | None, sync_config_path: str | None,
                 ib: Callable[[list[Quote]], dict[str, LivePrice]] | None = None,
                 yahoo: Callable[[list[Quote]], dict[str, LivePrice]] | None = None,
                 cache_seconds: float = CACHE_SECONDS, sources: list[Source] | None = None) -> None:
        host, port, client_id = ib_settings(sync_config_path)
        self._catalog_path = catalog_path
        self._ib = ib or (lambda qs: fetch_ib(qs, host, port, client_id))
        self._yahoo = yahoo or fetch_yahoo
        self._sources = list(sources or [])
        self._cache_seconds = cache_seconds
        self._cache: dict[str, tuple[float, LivePrice | None]] = {}
        self._lock = threading.Lock()   # one fetch at a time: concurrent widgets share its result

    def _ask(self, fetch, quotes: list[Quote], got: dict[str, LivePrice]) -> None:
        if not quotes:
            return
        try:
            got.update(fetch(quotes))
        except Exception:  # noqa: BLE001 - a source's trouble falls through to the next source
            pass

    def get(self, quotes: Iterable[Quote]) -> dict[str, LivePrice]:
        quotes = list({q.id: q for q in quotes}.values())
        with self._lock:
            now = time.monotonic()
            fresh = {q.id: self._cache[q.id][1] for q in quotes
                     if q.id in self._cache and now - self._cache[q.id][0] < self._cache_seconds}
            todo = [q for q in quotes if q.id not in fresh]
            if todo:
                got: dict[str, LivePrice] = {}
                # IB: US instruments and spot gold (no Indian market data, and no rupee at IBKR)
                us = [q for q in todo if not q.indian and q.asset_class != "fx"]
                if us:
                    clear = mark_widget_request(self._catalog_path)
                    try:
                        self._ask(self._ib, us, got)
                    finally:
                        clear()
                for source in [s for s in self._sources if not s.after_yahoo]:
                    self._ask(source.fetch, [q for q in todo if q.id not in got and source.covers(q)], got)
                # Yahoo has gold only as a futures price: never asked for spot gold.
                self._ask(self._yahoo, [q for q in todo if q.id not in got and q.asset_class != "commodity"], got)
                for source in [s for s in self._sources if s.after_yahoo]:
                    self._ask(source.fetch, [q for q in todo if q.id not in got and source.covers(q)], got)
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

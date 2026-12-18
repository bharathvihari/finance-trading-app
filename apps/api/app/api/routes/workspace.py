"""
Data backend for FINOS Workspace (ADR-016; setup: docs/finos-workspace-setup.md).

FINOS Workspace connects to a "backend" URL and calls:
    GET /widgets.json            the widgets this backend offers
    GET /apps.json               a ready-made dashboard ("Trading App": Markets, Portfolio, Data tabs)
    GET /instrument_options      instrument drop-down (every stored daily series)
    GET /portfolio_options       portfolio drop-down (the signed-in user's portfolios)
    GET /price_chart             candles, averages, volume, event markers
    GET /comparison_chart        several instruments indexed to 100, with returns, worst drop, volatility
    GET /market_overview         table of every instrument: changes over 1D..1Y, 52-week high, 200-day average
    GET /traded_options          stock drop-down (the stocks in the signed-in user's trade history)
    GET /portfolio_overview      the signed-in user's holdings with value and profit/loss
    GET /portfolio_history       portfolio value vs money put in, day by day, with buys and sells
    GET /stock_trades            one stock's price with each buy/sell marked, quantity held, and its trades
    GET /trades_table            every buy and sell
    GET /person_options          person drop-down (people in the signed-in user's money ledger)
    GET /money_account_options   bank / broker cash / in-transit account drop-down
    GET /account_returns         a person's real return (XIRR) per broker and in total, from the ledger
    GET /ledger_balances         a person's account balances, against what the statements say
    GET /account_history         one bank or broker cash account's movements and balance
    GET /data_health             is the price sync up to date, and what needs a look
Every widget answers `raw=true` with the rows it shows (for the FINOS AI agent).

Prices are adjusted for splits/dividends when read (app/lib/price_adjust.py), using
corporate events from Postgres when POSTGRES_ENABLED (app/lib/corporate_events.py).

The router has no prefix: app/workspace_backend.py serves it alone (no Redis needed);
app/main.py also mounts it under /workspace.

Access: if WORKSPACE_BACKEND_KEY is set, every request must carry it in X-Workspace-Key
(FINOS: Connect Backend > Add Authentication). The portfolio widgets require the key,
because they trust the X-Workspace-User header that FINOS's server adds.

Portfolio widgets use the trade history (table `trades`, imported from IBKR/eToro, ADR-018)
where a portfolio has one, and the hand-entered `positions` otherwise.
"""
from __future__ import annotations

import secrets
import time
from datetime import date, datetime, timedelta, timezone
from typing import Annotated

import pandas as pd
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.responses import HTMLResponse, JSONResponse

from app.core.config import settings
from app.lib import ledger as lg
from app.lib import ledger_store as ls
from app.lib import live_prices as lp
from app.lib import market_stats as ms
from app.lib import portfolio_view as pv
from app.lib import returns as rt
from app.lib import sync_health as sh
from app.lib import trade_ledger as tl
from app.lib import trade_store as ts
from app.lib.bar_reader import BarReader
from app.lib.corporate_events import EventsSnapshot, EventsSource
from app.lib.fx import CURRENCIES, Fx
from app.lib.indicators import ema, sma
from app.lib.price_adjust import MODES as ADJUST_MODES, adjust
from app.lib.universe import Instrument, catalog_base, instrument_label, load_universe
from app.lib.workspace_pages import (DOWN, LINE_COLORS, UP, chart_table_page, comparison_page, price_chart_page,
                                     snapshot_page,
                                     table_page)

DAILY_SUFFIX = "-1-DAY-LAST-EXTERNAL"
DEFAULT_INSTRUMENT = "AAPL.NASDAQ"
DEFAULT_COMPARE = "AAPL.NASDAQ,MSFT.NASDAQ,^NDX.NASDAQ"
# Market snapshot: the main US ETF (S&P 500) and the five largest stocks in the list.
DEFAULT_SNAPSHOT = "SPY.ARCA,NVDA.NASDAQ,AAPL.NASDAQ,MSFT.NASDAQ,AMZN.NASDAQ,GOOGL.NASDAQ"
SNAPSHOT_MAX = 8
LIVE_REFRESH_MS = 15 * 60 * 1000   # widgets with a live price refresh every 15 minutes
SNAPSHOT_HISTORY_DAYS = 380   # enough for the 52-week high whatever period the chart shows

PERIOD_DAYS = {"1M": 31, "3M": 92, "6M": 183, "1Y": 366, "5Y": 5 * 365 + 2, "ALL": None}
WARMUP_DAYS = 300          # extra history so a 200-day average is valid from the first shown day
OVERVIEW_DAYS = 420        # enough for 1-year change and a 200-day average
OVERVIEW_CACHE_SECONDS = 300

OVERLAYS = {
    "sma50": ("SMA 50", lambda close: sma(close, 50), "#2962ff"),
    "sma200": ("SMA 200", lambda close: sma(close, 200), "#ff6d00"),
    "ema20": ("EMA 20", lambda close: ema(close, 20), "#ab47bc"),
}
MARKERS = {
    "splits": ("S", "#fbc02d", "aboveBar"),
    "dividends": ("D", "#26a69a", "belowBar"),
    "earnings": ("E", "#2962ff", "belowBar"),
}
ADJUST_OPTIONS = [
    {"label": "Splits", "value": "splits"},
    {"label": "Splits + dividends (total return)", "value": "total"},
    {"label": "As stored", "value": "none"},
]
GROUPS = {"all": "All", "priority": "Priority list", "NASDAQ": "Nasdaq", "NYSE": "NYSE",
          "NSE": "India (NSE stocks and indices)", "indices": "Indices",
          "markets": "Gold and USD/INR"}
INDIAN_VENUES = ("NSE", "BSE")

# ----------------------------------------------------------------------------------------------
# widgets.json / apps.json
# ----------------------------------------------------------------------------------------------

def _period_param(default: str) -> dict:
    return {"paramName": "period", "type": "text", "label": "Period", "description": "How much history to show",
            "value": default, "options": [{"label": p if p != "ALL" else "All", "value": p} for p in PERIOD_DAYS]}


def _adjust_param(default: str) -> dict:
    return {"paramName": "adjust", "type": "text", "label": "Adjust",
            "description": "Adjust past prices for splits, or for splits and dividends (total return)",
            "value": default, "options": ADJUST_OPTIONS}


_PORTFOLIO_PARAM = {"paramName": "portfolio", "type": "endpoint", "label": "Portfolio",
                    "description": "One portfolio, or all of them together", "value": "all",
                    "optionsEndpoint": "portfolio_options"}

_PERSON_PARAM = {"paramName": "person", "type": "endpoint", "label": "Person",
                 "description": "Whose money (each person is kept apart)", "value": "",
                 "optionsEndpoint": "person_options"}
_CURRENCY_PARAM = {"paramName": "currency", "type": "text", "label": "Currency",
                   "description": "Show the amounts in", "value": "base",
                   "options": [{"label": "The person's own", "value": "base"}, {"label": "USD", "value": "USD"},
                               {"label": "AED", "value": "AED"}, {"label": "INR", "value": "INR"}]}

WIDGETS = {
    "market_snapshot": {
        "name": "Market snapshot",
        "description": "The main ETF and the largest stocks on one chart (% change), with each one's distance "
                       "from its 52-week, 3-month, 1-month and 1-week high and low beside it",
        "category": "Trading App", "subCategory": "Markets", "type": "html", "endpoint": "market_snapshot",
        "gridData": {"w": 40, "h": 15}, "source": "IBKR via NautilusTrader; events from Yahoo", "raw": True,
        # Today's latest price is cached 15 minutes server-side; refetching more often would only redraw.
        "refetchInterval": LIVE_REFRESH_MS, "staleTime": LIVE_REFRESH_MS,
        "params": [[
            {"paramName": "instruments", "type": "endpoint", "label": "Instruments",
             "description": "ETFs, stocks or indices on the chart and in the table (up to 8)",
             "value": DEFAULT_SNAPSHOT, "multiSelect": True, "optionsEndpoint": "instrument_options"},
            _period_param("1Y"),
            _adjust_param("splits"),
        ]],
    },
    "price_chart": {
        "name": "Price chart",
        "description": "Daily candles for one stock or index, with moving averages, volume and "
                       "split/dividend/earnings markers",
        "category": "Trading App", "subCategory": "Prices", "type": "html", "endpoint": "price_chart",
        "gridData": {"w": 20, "h": 16}, "source": "IBKR via NautilusTrader; events from Yahoo", "raw": True,
        "params": [[
            {"paramName": "instrument", "type": "endpoint", "label": "Instrument",
             "description": "Stock or index stored in the price catalog", "value": DEFAULT_INSTRUMENT,
             "optionsEndpoint": "instrument_options"},
            _period_param("1Y"),
            _adjust_param("splits"),
        ], [
            {"paramName": "overlays", "type": "text", "label": "Averages",
             "description": "Moving averages drawn over the candles", "value": "sma50,sma200", "multiSelect": True,
             "options": [{"label": label, "value": key} for key, (label, _, _) in OVERLAYS.items()]},
            {"paramName": "markers", "type": "text", "label": "Markers",
             "description": "Corporate events marked on the chart", "value": "splits,earnings", "multiSelect": True,
             "options": [{"label": k.capitalize(), "value": k} for k in MARKERS]},
            {"paramName": "volume", "type": "boolean", "label": "Volume",
             "description": "Show daily volume below the chart", "value": True},
        ]],
    },
    "comparison_chart": {
        "name": "Comparison chart",
        "description": "Several stocks or indices on one chart, each starting at 100, with total return, "
                       "yearly growth, worst drop and volatility",
        "category": "Trading App", "subCategory": "Prices", "type": "html", "endpoint": "comparison_chart",
        "gridData": {"w": 20, "h": 16}, "source": "IBKR via NautilusTrader; events from Yahoo", "raw": True,
        "params": [[
            {"paramName": "instruments", "type": "endpoint", "label": "Instruments",
             "description": "Stocks or indices to compare", "value": DEFAULT_COMPARE, "multiSelect": True,
             "optionsEndpoint": "instrument_options"},
            _period_param("5Y"),
        ], [
            _adjust_param("total"),
            {"paramName": "join", "type": "text", "label": "Trading days",
             "description": "How to line up instruments whose trading days differ (holidays, other markets)",
             "value": "carry", "options": [
                 {"label": "All days, carry last close over holidays", "value": "carry"},
                 {"label": "Only days all traded", "value": "common"}]},
        ]],
    },
    "market_overview": {
        "name": "Market overview",
        "description": "Every stock and index in the list: last close, change over 1 day to 1 year, "
                       "distance from the 52-week high and from the 200-day average",
        "category": "Trading App", "subCategory": "Markets", "type": "html", "endpoint": "market_overview",
        "gridData": {"w": 40, "h": 16}, "source": "IBKR via NautilusTrader", "raw": True,
        "params": [[
            {"paramName": "group", "type": "text", "label": "Group", "description": "Which instruments to list",
             "value": "all", "options": [{"label": v, "value": k} for k, v in GROUPS.items()]},
            _adjust_param("splits"),
        ]],
    },
    "portfolio_overview": {
        "name": "Portfolio overview",
        "description": "Your open positions: quantity, average cost, last close, value, profit/loss, "
                       "day change and weight",
        "category": "Trading App", "subCategory": "Portfolio", "type": "html", "endpoint": "portfolio_overview",
        "gridData": {"w": 40, "h": 14}, "source": "Trading App portfolios; prices from IBKR", "raw": True,
        "params": [[_PORTFOLIO_PARAM]],
    },
    "portfolio_history": {
        "name": "Portfolio value over time",
        "description": "Portfolio value against the money put in, day by day, with the amounts bought and sold "
                       "each day and a per-stock summary of buys, sells and realized profit",
        "category": "Trading App", "subCategory": "Portfolio", "type": "html", "endpoint": "portfolio_history",
        "gridData": {"w": 40, "h": 20}, "source": "Trade history (IBKR, eToro); prices from IBKR", "raw": True,
        "params": [[_PORTFOLIO_PARAM, _period_param("ALL")]],
    },
    "stock_trades": {
        "name": "Stock trades",
        "description": "One stock's price with every buy and sell marked, the quantity held and average cost "
                       "over time, and the list of its trades",
        "category": "Trading App", "subCategory": "Portfolio", "type": "html", "endpoint": "stock_trades",
        "gridData": {"w": 40, "h": 22}, "source": "Trade history (IBKR, eToro); prices from IBKR", "raw": True,
        "params": [[
            {"paramName": "stock", "type": "endpoint", "label": "Stock",
             "description": "A stock from your trade history", "value": "", "optionsEndpoint": "traded_options"},
            _PORTFOLIO_PARAM, _period_param("ALL"),
        ]],
    },
    "trades_table": {
        "name": "Trades",
        "description": "Every buy and sell: date, stock, quantity, price, amount, fees, realized profit",
        "category": "Trading App", "subCategory": "Portfolio", "type": "html", "endpoint": "trades_table",
        "gridData": {"w": 40, "h": 14}, "source": "Trade history (IBKR, eToro, typed in)", "raw": True,
        "params": [[_PORTFOLIO_PARAM]],
    },
    "account_returns": {
        "name": "Real return (XIRR)",
        "description": "What a person put into each broker (the bank side of every transfer, charges included), what "
                       "it is worth now, the profit and the yearly rate (XIRR), per broker and in total",
        "category": "Trading App", "subCategory": "Money", "type": "html", "endpoint": "account_returns",
        "gridData": {"w": 40, "h": 12}, "source": "Money ledger and trade history; prices from IBKR", "raw": True,
        "params": [[_PERSON_PARAM, _CURRENCY_PARAM]],
    },
    "ledger_balances": {
        "name": "Account balances",
        "description": "Every bank, broker cash and holdings account of a person, with the latest balance the "
                       "bank or broker reported next to it",
        "category": "Trading App", "subCategory": "Money", "type": "html", "endpoint": "ledger_balances",
        "gridData": {"w": 40, "h": 14}, "source": "Money ledger and trade history", "raw": True,
        "params": [[_PERSON_PARAM, _CURRENCY_PARAM]],
    },
    "account_history": {
        "name": "Account movements",
        "description": "One bank or broker cash account like a statement: opening balance, transfers, buys and "
                       "sells, dividends, tax and fees, with the balance after each",
        "category": "Trading App", "subCategory": "Money", "type": "html", "endpoint": "account_history",
        "gridData": {"w": 40, "h": 22}, "source": "Money ledger and trade history", "raw": True,
        "params": [[
            {"paramName": "account", "type": "endpoint", "label": "Account",
             "description": "A bank, broker cash or in-transit account", "value": "",
             "optionsEndpoint": "money_account_options"},
            _period_param("ALL"),
        ]],
    },
    "data_health": {
        "name": "Data health",
        "description": "Is the price sync up to date? Last runs, stocks behind or failing, "
                       "split mismatches and missing days",
        "category": "Trading App", "subCategory": "Data", "type": "html", "endpoint": "data_health",
        "gridData": {"w": 40, "h": 14}, "source": "Nautilus catalog and sync_state.json", "raw": True,
        "params": [[
            {"paramName": "show", "type": "text", "label": "Show", "description": "Which instruments to list",
             "value": "problems", "options": [{"label": "Needs a look", "value": "problems"},
                                              {"label": "All", "value": "all"}]},
        ]],
    },
}

APPS = [{
    "name": "Trading App",
    "description": "Markets, portfolio and data health from the Trading App.",
    "templateId": "trading-app",
    "allowCustomization": True,
    "prompts": ["Which stocks are furthest below their 52-week high?",
                "How has my portfolio done today?",
                "How much have I put into my portfolio, and what is it worth now?",
                "Is any stock's price data out of date?"],
    "tabs": {
        "markets": {"id": "markets", "name": "Markets", "layout": [
            {"i": "market_snapshot", "x": 0, "y": 0, "w": 40, "h": 15},
            {"i": "market_overview", "x": 0, "y": 15, "w": 40, "h": 15},
            {"i": "price_chart", "x": 0, "y": 30, "w": 20, "h": 17},
            {"i": "comparison_chart", "x": 20, "y": 30, "w": 20, "h": 17},
        ]},
        "portfolio": {"id": "portfolio", "name": "Portfolio", "layout": [
            {"i": "portfolio_overview", "x": 0, "y": 0, "w": 40, "h": 14},
            {"i": "portfolio_history", "x": 0, "y": 14, "w": 40, "h": 20},
            {"i": "stock_trades", "x": 0, "y": 34, "w": 40, "h": 22},
            {"i": "trades_table", "x": 0, "y": 56, "w": 40, "h": 14},
        ]},
        "money": {"id": "money", "name": "Money", "layout": [
            {"i": "account_returns", "x": 0, "y": 0, "w": 40, "h": 12},
            {"i": "ledger_balances", "x": 0, "y": 12, "w": 40, "h": 14},
            {"i": "account_history", "x": 0, "y": 26, "w": 40, "h": 22},
        ]},
        "data": {"id": "data", "name": "Data", "layout": [
            {"i": "data_health", "x": 0, "y": 0, "w": 40, "h": 20},
        ]},
    },
}]

ROUTES = {"/widgets.json", "/apps.json", "/instrument_options", "/portfolio_options", "/traded_options",
          "/person_options", "/money_account_options",
          *(f"/{w}" for w in WIDGETS)}

# ----------------------------------------------------------------------------------------------
# Dependencies
# ----------------------------------------------------------------------------------------------

def require_key(x_workspace_key: Annotated[str | None, Header()] = None) -> None:
    expected = settings.workspace_backend_key
    if expected and not secrets.compare_digest(x_workspace_key or "", expected):
        raise HTTPException(status_code=401, detail="Missing or wrong X-Workspace-Key header.")


def get_reader() -> BarReader:
    return BarReader(catalog_path=settings.nautilus_catalog_path, sync_config_path=settings.nautilus_sync_config)


_events_source = EventsSource(settings)


def get_events() -> EventsSnapshot:
    return _events_source.snapshot()


_live_prices: lp.LivePrices | None = None


def get_live_prices() -> lp.LivePrices:
    """IBKR first (US), Alpaca / Finnhub when set up, Yahoo, then the Google Sheet; cached 15 minutes."""
    global _live_prices
    if _live_prices is None:
        _live_prices = lp.LivePrices(settings.nautilus_catalog_path, settings.nautilus_sync_config,
                                     sources=lp.free_sources(settings))
    return _live_prices


def get_session() -> tuple[pd.Timestamp, bool]:
    """(the NYSE session today's prices belong to, whether the market is open now)."""
    return lp.current_session()


def get_india_session() -> tuple[pd.Timestamp, bool]:
    """(the Indian (Bombay calendar) session today's prices belong to, whether the market is open now)."""
    # NSE's own holiday list (config/calendars/nse_holidays.csv) on top of the free Bombay calendar.
    return lp.current_session(calendar="XBOM", extra_holidays=sh.load_nse_holidays(settings.nautilus_sync_config))


def _quote(item: Instrument) -> lp.Quote:
    local = item.id.lstrip("^").rpartition(".")[0] if item.asset_class == "index" else ""
    return lp.Quote(item.id, item.symbol, item.exchange, item.asset_class,
                    local if local and local != item.symbol and item.exchange not in INDIAN_VENUES else "",
                    yahoo=item.yahoo, google=item.google)


def get_universe() -> list[Instrument]:
    return load_universe(settings.nautilus_sync_config)


def get_pg():
    """Postgres connection for the portfolio widget, or None when Postgres is off or unreachable."""
    if not settings.postgres_enabled:
        yield None
        return
    try:
        import psycopg2
        conn = psycopg2.connect(host=settings.postgres_host, port=settings.postgres_port,
                                dbname=settings.postgres_db, user=settings.postgres_user,
                                password=settings.postgres_password, connect_timeout=3)
    except Exception:
        yield None
        return
    try:
        yield conn
    finally:
        conn.close()


router = APIRouter(tags=["finos-workspace"])
guarded = APIRouter(dependencies=[Depends(require_key)])

# ----------------------------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------------------------

def stored_instruments(reader: BarReader) -> list[str]:
    """Catalog ids with daily bars, e.g. ["AAPL.NASDAQ", "BRK-B.NYSE", "^NDX.NASDAQ"]."""
    return [n[: -len(DAILY_SUFFIX)] for n in reader.stored_bar_types() if n.endswith(DAILY_SUFFIX)]


def _instrument(instrument_id: str, universe: list[Instrument]) -> Instrument:
    for item in universe:
        if item.id == instrument_id:
            return item
    base, _, venue = instrument_id.rpartition(".")
    if venue == "SPOT":   # spot gold (ADR-022)
        return Instrument(instrument_id, base, venue, "commodity", False, "USD")
    if venue == "FX":     # the dollar-rupee rate (ADR-022)
        return Instrument(instrument_id, base, venue, "fx", False, "INR", "INR=X", "CURRENCY:USDINR")
    is_index = base.startswith("^")
    indian = venue in INDIAN_VENUES
    return Instrument(instrument_id,
                      base.lstrip("^").replace("_", "&") if indian else base.lstrip("^").replace("-", "."), venue,
                      "index" if is_index else "equity", False, "INR" if indian else "USD")


def _period_start(period: str, now: datetime | None = None) -> datetime | None:
    days = PERIOD_DAYS[period]
    return (now or datetime.now(timezone.utc)) - timedelta(days=days) if days else None


def _check_choice(value: str, allowed, name: str) -> str:
    if value not in allowed:
        raise HTTPException(status_code=422, detail=f"{name} must be one of {', '.join(allowed)}")
    return value


def adjusted(frame: pd.DataFrame, item: Instrument, events: EventsSnapshot, mode: str):
    ev = events.get(item.symbol, item.exchange)
    return adjust(frame, ev.splits, ev.dividends, mode, events_available=events.available)


def _rows_or_page(raw: bool, rows: list[dict], page: str) -> Response:
    return JSONResponse(rows) if raw else HTMLResponse(page)


def read_recent(reader: BarReader, bar_types: list[str], days: int) -> dict[str, pd.DataFrame]:
    """Bars of the last `days` calendar days, counted back from the newest stored day (not from today),
    so the widgets still show the latest prices when the sync has not run for a while."""
    if not bar_types:
        return {}
    lasts = reader.last_bar_dates()
    known = [lasts[b] for b in bar_types if b in lasts]
    anchor = max(known) if known else pd.Timestamp(datetime.now(timezone.utc))
    return reader.read_bar_types(bar_types, (anchor - pd.Timedelta(days=days)).to_pydatetime())


def _ts(value: datetime | None) -> str | None:
    return value.strftime("%Y-%m-%d %H:%M UTC") if value else None

# ----------------------------------------------------------------------------------------------
# Price chart
# ----------------------------------------------------------------------------------------------

def chart_frame(reader: BarReader, instrument: str, period: str, overlays: list[str],
                now: datetime | None = None, item: Instrument | None = None,
                events: EventsSnapshot | None = None, mode: str = "none"):
    """Bars for the period (adjusted per `mode`) plus one column per overlay, computed with warm-up history."""
    start = _period_start(period, now)
    read_from = start - timedelta(days=WARMUP_DAYS) if start else None
    frame = reader.read_bar_type(instrument + DAILY_SUFFIX, read_from, None)
    info = None
    if item is not None and events is not None:
        frame, info = adjusted(frame, item, events, mode)
    for key in overlays:
        frame[key] = OVERLAYS[key][1](frame["close"]).to_numpy() if not frame.empty else []
    if start is not None:
        frame = frame[frame["timestamp"] >= pd.Timestamp(start)]
    return frame.reset_index(drop=True), info


def frame_rows(frame: pd.DataFrame, overlays: list[str]) -> list[dict]:
    rows = []
    for rec in frame.itertuples(index=False):
        row = {"date": rec.timestamp.strftime("%Y-%m-%d"), "open": rec.open, "high": rec.high,
               "low": rec.low, "close": rec.close, "volume": rec.volume}
        for key in overlays:
            value = getattr(rec, key)
            row[key] = None if pd.isna(value) else round(float(value), 4)
        rows.append(row)
    return rows


def event_markers(dates: list[str], item: Instrument, events: EventsSnapshot, kinds: list[str]) -> list[dict]:
    """Markers on the first trading day on or after each event inside the shown dates."""
    if not dates or not kinds:
        return []
    ev = events.get(item.symbol, item.exchange)
    found: list[tuple[str, str, str]] = []
    if "splits" in kinds:
        found += [(str(d), "splits", f"{r:g}:1 split") for d, r in ev.splits]
    if "dividends" in kinds:
        found += [(str(d), "dividends", f"dividend {a:g}") for d, a in ev.dividends]
    if "earnings" in kinds:
        found += [(str(d), "earnings", "earnings") for d in ev.earnings]
    markers = []
    index = pd.Index(dates)
    for day, kind, text in found:
        pos = index.searchsorted(day)
        if pos >= len(dates) or day < dates[0]:
            continue
        letter, color, where = MARKERS[kind]
        markers.append({"time": dates[pos], "position": where, "color": color, "shape": "circle",
                        "text": letter, "_title": text})
    markers.sort(key=lambda m: m["time"])
    return [{k: v for k, v in m.items() if not k.startswith("_")} for m in markers]

# ----------------------------------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------------------------------

@router.options("/{path:path}", include_in_schema=False)
def preflight(path: str) -> Response:
    return Response(status_code=204 if f"/{path}" in ROUTES else 404)


@guarded.get("/widgets.json")
def widgets() -> dict:
    return WIDGETS


@guarded.get("/apps.json")
def apps() -> list:
    return APPS


@guarded.get("/instrument_options")
def instrument_options(reader: BarReader = Depends(get_reader)) -> list[dict]:
    return [{"label": instrument_label(i), "value": i} for i in stored_instruments(reader)]


@guarded.get("/price_chart", response_model=None)
def price_chart(
    instrument: str = DEFAULT_INSTRUMENT, period: str = "1Y", adjust: str = "splits",
    overlays: str = "sma50,sma200", markers: str = "splits,earnings", volume: bool = True,
    theme: str = "dark", raw: bool = False,
    reader: BarReader = Depends(get_reader), events: EventsSnapshot = Depends(get_events),
    universe: list[Instrument] = Depends(get_universe),
) -> Response:
    period = _check_choice(period.upper(), PERIOD_DAYS, "period")
    mode = _check_choice(adjust.lower(), ADJUST_MODES, "adjust")
    chosen = [k for k in (p.strip().lower() for p in overlays.split(",")) if k in OVERLAYS]
    kinds = [k for k in (p.strip().lower() for p in markers.split(",")) if k in MARKERS]
    item = _instrument(instrument, universe)
    if instrument in stored_instruments(reader):
        frame, info = chart_frame(reader, instrument, period, chosen, item=item, events=events, mode=mode)
    else:
        frame, info = pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume", *chosen]), None
    rows = frame_rows(frame, chosen)
    if raw:
        return JSONResponse(rows)
    bars = [{"time": r["date"], "open": r["open"], "high": r["high"], "low": r["low"], "close": r["close"]}
            for r in rows]
    lines = [{"label": OVERLAYS[k][0], "color": OVERLAYS[k][2],
              "points": [{"time": r["date"], "value": r[k]} for r in rows if r[k] is not None]} for k in chosen]
    vol = [{"time": r["date"], "value": r["volume"], "color": (UP if r["close"] >= r["open"] else DOWN) + "80"}
           for r in rows] if volume else []
    marks = event_markers([r["date"] for r in rows], item, events, kinds)
    return HTMLResponse(price_chart_page(instrument_label(instrument), bars, lines, vol, marks,
                                         info.note if info else "", theme))


@guarded.get("/comparison_chart", response_model=None)
def comparison_chart(
    instruments: str = DEFAULT_COMPARE, period: str = "5Y", adjust: str = "total", join: str = "carry",
    theme: str = "dark", raw: bool = False,
    reader: BarReader = Depends(get_reader), events: EventsSnapshot = Depends(get_events),
    universe: list[Instrument] = Depends(get_universe),
) -> Response:
    period = _check_choice(period.upper(), PERIOD_DAYS, "period")
    mode = _check_choice(adjust.lower(), ADJUST_MODES, "adjust")
    join = _check_choice(join.lower(), ("carry", "common"), "join")
    stored = set(stored_instruments(reader))
    wanted = [i.strip() for i in instruments.split(",") if i.strip() in stored][:8]
    start = _period_start(period)
    frames = reader.read_bar_types([i + DAILY_SUFFIX for i in wanted], start)
    closes = {}
    for ident in wanted:
        frame, _ = adjusted(frames[ident + DAILY_SUFFIX], _instrument(ident, universe), events, mode)
        closes[ident] = ms.close_series(frame)
    table = ms.rebase(ms.align(closes, join))
    rows = [{"date": d.strftime("%Y-%m-%d"), **{k: round(float(v), 4) for k, v in r.items()}}
            for d, r in table.iterrows()]
    if raw:
        return JSONResponse(rows)
    series, stats = [], []
    for n, ident in enumerate(table.columns):
        color = LINE_COLORS[n % len(LINE_COLORS)]
        label = instrument_label(ident)
        series.append({"label": label, "color": color,
                       "points": [{"time": d.strftime("%Y-%m-%d"), "value": round(float(v), 4)}
                                  for d, v in table[ident].items()]})
        stats.append({"label": label, "color": color, **ms.series_stats(table[ident])})
    note_parts = [
        "Each line starts at 100 on the first day all have a price.",
        "Holidays: last close carried forward." if join == "carry" else "Only days on which all traded.",
        {"none": "Prices as stored.", "splits": "Adjusted for splits.",
         "total": "Adjusted for splits and dividends (total return)."}[mode],
    ]
    if mode != "none" and not events.available:
        note_parts.append("No corporate events available (Postgres off or empty): prices as stored.")
    return HTMLResponse(comparison_page("Comparison", series, stats, " ".join(note_parts), theme))


@guarded.get("/market_snapshot", response_model=None)
def market_snapshot(
    instruments: str = DEFAULT_SNAPSHOT, period: str = "1Y", adjust: str = "splits",
    theme: str = "dark", raw: bool = False,
    reader: BarReader = Depends(get_reader), events: EventsSnapshot = Depends(get_events),
    universe: list[Instrument] = Depends(get_universe),
    live_prices: lp.LivePrices = Depends(get_live_prices),
    session_now: tuple[pd.Timestamp, bool] = Depends(get_session),
    india_now: tuple[pd.Timestamp, bool] = Depends(get_india_session),
) -> Response:
    """Chart of the chosen instruments (% change) plus, for each, its distance from recent highs and lows.

    The table always uses the last 52 weeks of closes, whatever period the chart shows. When the
    stored bars stop before the current trading session (market open, or closed but not synced yet),
    the latest traded price (free sources: IBKR, Alpaca, Finnhub, Yahoo, Google Sheet; cached 15 minutes;
    Indian instruments against the Indian session) is added as today's
    provisional close, so it counts towards the highs and lows: a new high shows 0%.
    Changing the instruments (FINOS parameter bar) reloads both; clicking a table row hides its line.
    """
    period = _check_choice(period.upper(), PERIOD_DAYS, "period")
    mode = _check_choice(adjust.lower(), ADJUST_MODES, "adjust")
    stored = set(stored_instruments(reader))
    asked = list(dict.fromkeys(i.strip() for i in instruments.split(",") if i.strip()))
    wanted = [i for i in asked if i in stored][:SNAPSHOT_MAX]
    missing = [i for i in asked if i not in stored]
    bar_types = [i + DAILY_SUFFIX for i in wanted]
    days = PERIOD_DAYS[period]
    # Read enough for both the chart period and the 52-week high ("All" reads the whole history).
    frames = (read_recent(reader, bar_types, max(SNAPSHOT_HISTORY_DAYS, days)) if days
              else reader.read_bar_types(bar_types, None))
    stored_closes = {}
    for ident in wanted:
        frame, _ = adjusted(frames[ident + DAILY_SUFFIX], _instrument(ident, universe), events, mode)
        stored_closes[ident] = ms.close_series(frame)
    # Each instrument is compared with its own market's session: New York, or India (Bombay calendar).
    quotes = {ident: _quote(_instrument(ident, universe)) for ident in wanted}
    session_by = {ident: (india_now if q.indian else session_now) for ident, q in quotes.items()}
    market_open = any(session_by[i][1] for i in wanted)
    behind = [ident for ident, s in stored_closes.items() if not s.empty and s.index[-1] < session_by[ident][0]]
    live = live_prices.get(quotes[i] for i in behind) if behind else {}
    closes, rows = {}, []
    for n, ident in enumerate(wanted):
        series, used = lp.merge_live(stored_closes[ident], live.get(ident), session_by[ident][0])
        closes[ident] = series
        price = live.get(ident) if used else None
        calendar = quotes[ident].calendar
        rows.append({"id": ident, "label": instrument_label(ident), "color": LINE_COLORS[n % len(LINE_COLORS)],
                     **ms.high_low_distances(series), "live": used,
                     "price_source": price.source if price else None,
                     "price_time": (pd.Timestamp(price.time_utc).tz_convert(lp.CALENDAR_TZ[calendar])
                                    .strftime("%H:%M ") + lp.CALENDAR_LABEL[calendar] if price else None)})
    if raw:
        return JSONResponse([{k: v for k, v in r.items() if k != "color"} for r in rows])
    if days:
        newest = max((s.index[-1] for s in closes.values() if not s.empty), default=None)
        cut = newest - pd.Timedelta(days=days) if newest is not None else None
        closes = {k: (s[s.index > cut] if cut is not None else s) for k, s in closes.items()}
    table = ms.rebase(ms.align({k: s for k, s in closes.items() if not s.empty}, "carry"))
    series = [{"id": ident, "label": instrument_label(ident), "color": LINE_COLORS[n % len(LINE_COLORS)],
               "points": [{"time": d.strftime("%Y-%m-%d"), "value": round(float(v), 4)}
                          for d, v in table[ident].items()] if ident in table else []}
              for n, ident in enumerate(wanted)]
    series = [s for s in series if s["points"]]
    live_sources = sorted({r["price_source"] for r in rows if r["live"]})
    live_note = []
    if live_sources:
        live_note.append(("Market open: " if market_open else "Today's bar is not synced yet: ")
                         + "today's price (marked *) is the latest trade from " + " / ".join(live_sources)
                         + ", refreshed every 15 minutes, and counts towards the highs and lows.")
    elif behind:
        live_note.append("No latest price available (no price source answered): last stored close shown.")
    note_parts = ["Lines show the % change since the first day all have a price.", *live_note,
                  "High: % below the highest daily close in the last 52 weeks, 3 months, 1 month, 1 week; "
                  "Low: % above the lowest. Hover a value for that high or low and its date. "
                  "Click a row to hide or show its line.",
                  {"none": "Prices as stored.", "splits": "Adjusted for splits.",
                   "total": "Adjusted for splits and dividends."}[mode]]
    if mode != "none" and not events.available:
        note_parts.append("No corporate events available (Postgres off or empty): prices as stored.")
    if missing:
        note_parts.append("Not in the price catalog yet: " + ", ".join(missing) + ".")
    if len(asked) - len(missing) > SNAPSHOT_MAX:
        note_parts.append(f"Only the first {SNAPSHOT_MAX} are shown.")
    return HTMLResponse(snapshot_page("Market snapshot", series, rows, " ".join(note_parts), theme))


_overview_cache: dict[tuple, tuple[float, list[dict]]] = {}


def overview_rows(group: str, mode: str, reader: BarReader, events: EventsSnapshot,
                  universe: list[Instrument]) -> list[dict]:
    key = (group, mode, reader.stored_bar_types().__len__(), events.available)
    hit = _overview_cache.get(key)
    if hit and time.monotonic() - hit[0] < OVERVIEW_CACHE_SECONDS:
        return hit[1]
    stored = set(stored_instruments(reader))
    items = [i for i in universe if i.id in stored and (
        group == "all" or (group == "priority" and i.priority) or (group == "indices" and i.asset_class == "index")
        or (group in ("NASDAQ", "NYSE") and i.exchange == group and i.asset_class == "equity")
        or (group == "NSE" and i.exchange in INDIAN_VENUES)
        or (group == "markets" and i.asset_class in ("commodity", "fx")))]
    frames = read_recent(reader, [i.id + DAILY_SUFFIX for i in items], OVERVIEW_DAYS)
    rows = []
    for item in items:
        frame, _ = adjusted(frames[item.id + DAILY_SUFFIX], item, events, mode)
        rows.append({"instrument": item.id, "label": item.label, "exchange": item.exchange,
                     "type": item.asset_class, **ms.overview_row(ms.close_series(frame))})
    _overview_cache[key] = (time.monotonic(), rows)
    return rows


@guarded.get("/market_overview", response_model=None)
def market_overview(
    group: str = "all", adjust: str = "splits", theme: str = "dark", raw: bool = False,
    reader: BarReader = Depends(get_reader), events: EventsSnapshot = Depends(get_events),
    universe: list[Instrument] = Depends(get_universe),
) -> Response:
    group = _check_choice(group if group in GROUPS else group.upper(), GROUPS, "group")
    mode = _check_choice(adjust.lower(), ADJUST_MODES, "adjust")
    rows = overview_rows(group, mode, reader, events, universe)
    if raw:
        return JSONResponse(rows)
    priced = [r for r in rows if r["chg_1d"] is not None]
    up = sum(1 for r in priced if r["chg_1d"] > 0)
    above = [r for r in rows if r["vs_sma200"] is not None]
    last_dates = sorted({r["last_date"] for r in rows if r["last_date"]})
    cards = [
        {"label": "Instruments", "value": len(rows), "kind": "num"},
        {"label": "Up today", "value": up, "kind": "num"},
        {"label": "Down today", "value": len(priced) - up, "kind": "num"},
        {"label": "Median change today",
         "value": float(pd.Series([r["chg_1d"] for r in priced]).median()) if priced else None, "kind": "pct"},
        {"label": "% above 200-day average",
         "value": round(sum(1 for r in above if r["vs_sma200"] > 0) / len(above) * 100, 1) if above else None,
         "kind": "num"},
        {"label": "Latest day", "value": last_dates[-1] if last_dates else None, "kind": "text"},
    ]
    columns = [
        {"key": "label", "label": "Instrument", "kind": "text"},
        {"key": "last_date", "label": "Date", "kind": "date"},
        {"key": "last_close", "label": "Close", "kind": "num"},
        {"key": "chg_1d", "label": "1D", "kind": "pct"}, {"key": "chg_1w", "label": "1W", "kind": "pct"},
        {"key": "chg_1m", "label": "1M", "kind": "pct"}, {"key": "chg_3m", "label": "3M", "kind": "pct"},
        {"key": "chg_ytd", "label": "YTD", "kind": "pct"}, {"key": "chg_1y", "label": "1Y", "kind": "pct"},
        {"key": "from_52w_high", "label": "From 52w high", "kind": "pct"},
        {"key": "vs_sma200", "label": "vs 200-day avg", "kind": "pct"},
    ]
    note = ("Click a column to sort. "
            + {"none": "Prices as stored.", "splits": "Adjusted for splits.",
               "total": "Adjusted for splits and dividends."}[mode])
    return HTMLResponse(table_page("Market overview", cards, columns, rows, note, theme,
                                   "No instruments with stored prices in this group yet."))


def _portfolio_block(reason: str, theme: str, raw: bool) -> Response:
    if raw:
        return JSONResponse([])
    return HTMLResponse(table_page("Portfolio", [], [], [], "", theme, reason))


def portfolio_access(portfolio: str, user_email: str | None, conn) -> tuple[str, dict] | str:
    """(user id, the user's portfolios by id), or the reason nothing can be shown."""
    if not settings.workspace_backend_key:
        return ("Set WORKSPACE_BACKEND_KEY (and the same key in the FINOS connection) to show portfolios: "
                "without it, anyone who can reach this backend could ask for them.")
    if not user_email:
        return "FINOS Workspace did not say who is signed in."
    if conn is None:
        return "Postgres is off or not reachable (POSTGRES_ENABLED, POSTGRES_HOST)."
    user_id = pv.find_user_id(conn, user_email)
    if user_id is None:
        return f"No Trading App user with the email {user_email}."
    owned = {p["id"]: p for p in pv.user_portfolios(conn, user_id)}
    if portfolio != "all" and portfolio not in owned:
        return "That portfolio is not yours or does not exist."
    return user_id, owned


def splits_lookup(events: EventsSnapshot):
    return lambda symbol, exchange: events.get(symbol, exchange).splits


def key_instrument(symbol: str, exchange: str) -> str:
    return f"{catalog_base(symbol)}.{exchange}" if exchange else ""


def latest_prices(reader: BarReader, keys: set[tuple[str, str]]) -> dict[tuple[str, str], tuple]:
    """(SYMBOL, EXCHANGE) -> (last close, previous close, last date) from the newest stored days."""
    ids = {k: key_instrument(*k) for k in keys}
    stored = set(stored_instruments(reader))
    frames = read_recent(reader, [i + DAILY_SUFFIX for i in ids.values() if i in stored], 15)
    prices = {}
    for key, ident in ids.items():
        frame = frames.get(ident + DAILY_SUFFIX)
        if frame is None or frame.empty:
            continue
        closes = frame["close"].tolist()
        prices[key] = (closes[-1], closes[-2] if len(closes) > 1 else None,
                       frame["timestamp"].iloc[-1].strftime("%Y-%m-%d"))
    return prices


def split_adjusted_closes(reader: BarReader, events: EventsSnapshot, universe: list[Instrument],
                          keys: set[tuple[str, str, str]], start: datetime | None) -> dict[tuple, pd.Series]:
    """Trade key -> closes on today's share basis (ADR-017 'splits'), indexed by tz-naive dates."""
    ids = {k: key_instrument(k[0], k[1]) for k in keys}
    stored = set(stored_instruments(reader))
    wanted = sorted({i for i in ids.values() if i in stored})
    frames = reader.read_bar_types([i + DAILY_SUFFIX for i in wanted], start) if wanted else {}
    out = {}
    for key, ident in ids.items():
        frame = frames.get(ident + DAILY_SUFFIX)
        if frame is None or frame.empty:
            continue
        frame, _ = adjusted(frame, _instrument(ident, universe), events, "splits")
        series = ms.close_series(frame)
        series.index = pd.DatetimeIndex(series.index).tz_localize(None).normalize()
        out[key] = series
    return out


def _round(value, digits: int = 2):
    return None if value is None else round(float(value), digits)


@guarded.get("/portfolio_options")
def portfolio_options(x_workspace_user: Annotated[str | None, Header()] = None, conn=Depends(get_pg)) -> list[dict]:
    options = [{"label": "All portfolios", "value": "all"}]
    access = portfolio_access("all", x_workspace_user, conn)
    if isinstance(access, tuple):
        options += [{"label": f"{p['name']} ({p['type']})", "value": p["id"]} for p in access[1].values()]
    return options


@guarded.get("/traded_options")
def traded_options(x_workspace_user: Annotated[str | None, Header()] = None, conn=Depends(get_pg)) -> list[dict]:
    """Stocks in the signed-in user's trade history; value "SYMBOL|EXCHANGE"."""
    access = portfolio_access("all", x_workspace_user, conn)
    if not isinstance(access, tuple):
        return []
    seen = sorted({(t["symbol"], t["exchange"]) for t in ts.user_trades(conn, access[0])})
    return [{"label": f"{s} ({e})" if e else s, "value": f"{s}|{e}"} for s, e in seen]


@guarded.get("/portfolio_overview", response_model=None)
def portfolio_overview(
    portfolio: str = "all", theme: str = "dark", raw: bool = False,
    x_workspace_user: Annotated[str | None, Header()] = None,
    conn=Depends(get_pg), reader: BarReader = Depends(get_reader), events: EventsSnapshot = Depends(get_events),
) -> Response:
    access = portfolio_access(portfolio, x_workspace_user, conn)
    if isinstance(access, str):
        return _portfolio_block(access, theme, raw)
    user_id, owned = access
    scope = None if portfolio == "all" else portfolio
    trades = ts.user_trades(conn, user_id, scope)
    with_history = {t["portfolio_id"] for t in trades}
    typed_in = [p for p in pv.open_positions(conn, user_id, scope) if p.get("portfolio_id") not in with_history]
    held, _ = tl.replay(trades, splits_lookup(events))
    lots = typed_in + tl.as_positions(held)
    rows, totals = pv.holdings(lots, latest_prices(reader, {(p["symbol"].upper(), p["exchange"].upper())
                                                            for p in lots}))
    realized = sum(h.realized for h in held.values())
    by_key = {(h.symbol, h.exchange, h.currency): h for h in held.values()}
    broker: dict[tuple, float] = {}
    for b in ts.broker_positions(conn, user_id, scope):
        k = (b["symbol"].upper(), b["exchange"].upper(), b["currency"].upper())
        broker[k] = broker.get(k, 0.0) + b["quantity"]
    for r in rows:
        k = (r["symbol"], r["exchange"], r["currency"])
        h = by_key.get(k)
        r["realized_pnl"] = _round(h.realized) if h else None
        r["broker_qty"] = broker.get(k)
        r["check"] = None if k not in broker else ("ok" if abs(broker[k] - r["quantity"]) < 1e-6 else "check")
    missing = sorted(f"{k[0]} ({broker[k]:g})" for k in broker if not any(
        (r["symbol"], r["exchange"], r["currency"]) == k for r in rows))
    if raw:
        return JSONResponse(rows)
    cards = [
        {"label": "Market value", "value": totals["market_value"], "kind": "money"},
        {"label": "Unrealized P&L", "value": totals["unrealized_pnl"], "kind": "money"},
        {"label": "Unrealized %", "value": totals["unrealized_pct"], "kind": "pct"},
        {"label": "Realized P&L", "value": _round(realized) if trades else None, "kind": "money"},
        {"label": "Today P&L", "value": totals["day_pnl"], "kind": "money"},
        {"label": "Today %", "value": totals["day_pct"], "kind": "pct"},
        {"label": "Positions", "value": totals["positions"], "kind": "num"},
    ]
    columns = [
        {"key": "symbol", "label": "Symbol", "kind": "text"}, {"key": "exchange", "label": "Exchange", "kind": "text"},
        {"key": "quantity", "label": "Quantity", "kind": "qty"}, {"key": "avg_cost", "label": "Avg cost", "kind": "num"},
        {"key": "last_close", "label": "Last close", "kind": "num"},
        {"key": "day_change_pct", "label": "Today", "kind": "pct"},
        {"key": "market_value", "label": "Value", "kind": "money"},
        {"key": "unrealized_pnl", "label": "P&L", "kind": "money"},
        {"key": "unrealized_pct", "label": "P&L %", "kind": "pct"},
        {"key": "realized_pnl", "label": "Realized", "kind": "money"},
        {"key": "weight_pct", "label": "Weight %", "kind": "num"},
        {"key": "portfolios", "label": "Portfolio", "kind": "text"},
    ]
    if broker:
        columns += [{"key": "broker_qty", "label": "Broker qty", "kind": "qty"},
                    {"key": "check", "label": "Matches", "kind": "status"}]
    note_parts = ["Prices are the latest stored daily closes."]
    if trades:
        note_parts.append("Worked out from the trade history (average cost; quantities on today's share basis "
                          "after splits; dividends not counted).")
    if totals["unpriced"]:
        note_parts.append(f"{totals['unpriced']} position(s) have no stored prices and are left out of the totals.")
    if totals["mixed_currencies"]:
        note_parts.append("Positions are in several currencies (" + ", ".join(totals["currencies"]) +
                          "); totals add them without conversion.")
    if missing:
        note_parts.append("The broker also holds: " + ", ".join(missing) + " (not in the trade history).")
    title = "All portfolios" if portfolio == "all" else owned[portfolio]["name"]
    return HTMLResponse(table_page(title, cards, columns, rows, " ".join(note_parts), theme,
                                   "No open positions in this portfolio yet."))


def stock_summary(held: dict, annotated: list[dict]) -> list[dict]:
    """Per stock: bought / sold quantity and money, still held, realized profit, first and last trade."""
    rows = []
    for key, h in held.items():
        mine = [t for t in annotated if (t["symbol"], t["exchange"], t["currency"]) == key]
        rows.append({
            "symbol": h.symbol, "exchange": h.exchange, "currency": h.currency,
            "bought_qty": round(sum(t["quantity"] for t in mine if t["side"] == "BUY"), 6),
            "bought": _round(h.bought),
            "sold_qty": round(sum(t["quantity"] for t in mine if t["side"] == "SELL"), 6),
            "sold": _round(h.sold), "held_qty": round(h.quantity, 6), "realized_pnl": _round(h.realized),
            "fees": _round(h.fees), "trades": h.trades,
            "first_trade": h.first_trade.isoformat() if h.first_trade else None,
            "last_trade": h.last_trade.isoformat() if h.last_trade else None,
        })
    rows.sort(key=lambda r: -(r["bought"] or 0))
    return rows


@guarded.get("/portfolio_history", response_model=None)
def portfolio_history(
    portfolio: str = "all", period: str = "ALL", theme: str = "dark", raw: bool = False,
    x_workspace_user: Annotated[str | None, Header()] = None,
    conn=Depends(get_pg), reader: BarReader = Depends(get_reader), events: EventsSnapshot = Depends(get_events),
    universe: list[Instrument] = Depends(get_universe),
) -> Response:
    period = _check_choice(period.upper(), PERIOD_DAYS, "period")
    access = portfolio_access(portfolio, x_workspace_user, conn)
    if isinstance(access, str):
        return _portfolio_block(access, theme, raw)
    user_id, owned = access
    trades = ts.user_trades(conn, user_id, None if portfolio == "all" else portfolio)
    held, annotated = tl.replay(trades, splits_lookup(events))
    first = min((pd.Timestamp(t["date"]) for t in annotated), default=None)
    closes = split_adjusted_closes(reader, events, universe, set(held),
                                   (first - pd.Timedelta(days=10)).tz_localize("UTC").to_pydatetime()
                                   if first is not None else None)
    history = tl.daily_history(annotated, closes)
    # The period counts back from the last day with prices (like read_recent), not from today.
    days = PERIOD_DAYS[period]
    shown = history[history.index >= history.index.max() - pd.Timedelta(days=days)] \
        if days and not history.empty else history
    rows = [{"date": d.strftime("%Y-%m-%d"), "value": _round(r.value), "invested": _round(r.invested),
             "pnl": _round(r.pnl), "bought": _round(r.buys), "sold": _round(r.sells),
             "realized_to_date": _round(r.realized), "unpriced": int(r.unpriced)} for d, r in shown.iterrows()]
    if raw:
        return JSONResponse(rows)
    last = rows[-1] if rows else {}
    cards = [
        {"label": "Value", "value": last.get("value"), "kind": "money"},
        {"label": "Net put in", "value": last.get("invested"), "kind": "money"},
        {"label": "Profit (all)", "value": last.get("pnl"), "kind": "money"},
        {"label": "Profit %", "value": round(last["pnl"] / last["invested"] * 100, 2)
         if last.get("invested") else None, "kind": "pct"},
        {"label": "Realized", "value": last.get("realized_to_date"), "kind": "money"},
        {"label": "Trades", "value": len(annotated), "kind": "num"},
    ]
    series = [
        {"kind": "line", "label": "Value", "color": LINE_COLORS[0], "money": True,
         "points": [{"time": r["date"], "value": r["value"]} for r in rows]},
        {"kind": "line", "label": "Net put in", "color": LINE_COLORS[1], "step": True, "dashed": True, "money": True,
         "points": [{"time": r["date"], "value": r["invested"]} for r in rows]},
        {"kind": "histogram", "label": "Bought", "color": UP, "pane": 1, "money": True,
         "points": [{"time": r["date"], "value": r["bought"]} for r in rows if r["bought"]]},
        {"kind": "histogram", "label": "Sold", "color": DOWN, "pane": 1, "money": True,
         "points": [{"time": r["date"], "value": -r["sold"]} for r in rows if r["sold"]]},
    ]
    columns = [
        {"key": "symbol", "label": "Stock", "kind": "text"}, {"key": "exchange", "label": "Exchange", "kind": "text"},
        {"key": "bought_qty", "label": "Qty bought", "kind": "qty"},
        {"key": "bought", "label": "Bought for", "kind": "money"},
        {"key": "sold_qty", "label": "Qty sold", "kind": "qty"}, {"key": "sold", "label": "Sold for", "kind": "money"},
        {"key": "held_qty", "label": "Held now", "kind": "qty"},
        {"key": "realized_pnl", "label": "Realized", "kind": "money"}, {"key": "fees", "label": "Fees", "kind": "money"},
        {"key": "trades", "label": "Trades", "kind": "num"},
        {"key": "first_trade", "label": "First", "kind": "date"}, {"key": "last_trade", "label": "Last", "kind": "date"},
    ]
    note = ("Net put in = money paid for buys minus money received from sells. Profit = value - net put in "
            "(realized and unrealized; dividends not counted). Lower panel: money bought (up) and sold (down) per day. "
            "Quantities are as traded; values use split-adjusted prices.")
    if any(r["unpriced"] for r in rows[-1:]):
        note += f" {rows[-1]['unpriced']} holding(s) have no stored prices and count as 0."
    title = "All portfolios" if portfolio == "all" else owned[portfolio]["name"]
    return HTMLResponse(chart_table_page(f"{title}: value over time", cards, series, [], columns,
                                         stock_summary(held, annotated), note, theme,
                                         "No trades yet: import them (docs/portfolio-import.md)."))


def _snap(day: str, dates: list[str]) -> str | None:
    """The first chart date on or after `day` (None if after the last)."""
    if not dates:
        return None
    pos = pd.Index(dates).searchsorted(day)
    return dates[pos] if pos < len(dates) else None


def trade_columns(with_stock: bool) -> list[dict]:
    cols = [{"key": "date", "label": "Date", "kind": "date"}]
    if with_stock:
        cols += [{"key": "symbol", "label": "Stock", "kind": "text"}]
    return cols + [
        {"key": "side", "label": "Side", "kind": "side"},
        {"key": "quantity", "label": "Quantity", "kind": "qty"}, {"key": "price", "label": "Price", "kind": "num"},
        {"key": "amount", "label": "Amount", "kind": "money"}, {"key": "fees", "label": "Fees", "kind": "money"},
        {"key": "realized", "label": "Realized", "kind": "money"},
        {"key": "quantity_after", "label": "Held after (split-adj.)", "kind": "qty"},
        {"key": "currency", "label": "Ccy", "kind": "text"},
        {"key": "portfolio", "label": "Portfolio", "kind": "text"}, {"key": "source", "label": "Source", "kind": "text"},
    ]


def trade_rows(annotated: list[dict]) -> list[dict]:
    keep = ("date", "symbol", "exchange", "side", "quantity", "price", "amount", "fees", "realized",
            "quantity_after", "avg_cost_after", "split_factor", "currency", "portfolio", "source", "external_id")
    rows = []
    for t in reversed(annotated):
        row = {k: t.get(k) for k in keep}
        for k in ("amount", "fees", "realized"):
            row[k] = _round(row[k])
        row["avg_cost_after"] = _round(row["avg_cost_after"], 4)
        rows.append(row)
    return rows


@guarded.get("/stock_trades", response_model=None)
def stock_trades(
    stock: str = "", portfolio: str = "all", period: str = "ALL", theme: str = "dark", raw: bool = False,
    x_workspace_user: Annotated[str | None, Header()] = None,
    conn=Depends(get_pg), reader: BarReader = Depends(get_reader), events: EventsSnapshot = Depends(get_events),
    universe: list[Instrument] = Depends(get_universe),
) -> Response:
    period = _check_choice(period.upper(), PERIOD_DAYS, "period")
    access = portfolio_access(portfolio, x_workspace_user, conn)
    if isinstance(access, str):
        return _portfolio_block(access, theme, raw)
    user_id, _ = access
    every = ts.user_trades(conn, user_id, None if portfolio == "all" else portfolio)
    if not stock and every:
        stock = f"{every[-1]['symbol']}|{every[-1]['exchange']}"
    symbol, _, exchange = stock.upper().partition("|")
    mine = [t for t in every if t["symbol"].upper() == symbol and (t["exchange"] or "").upper() == exchange]
    held, annotated = tl.replay(mine, splits_lookup(events))
    rows = trade_rows(annotated)
    if raw:
        return JSONResponse(rows)

    ident = key_instrument(symbol, exchange)
    item = _instrument(ident, universe) if ident else None
    frame = pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume"])
    note_parts = []
    if ident and ident in stored_instruments(reader):
        frame, info = chart_frame(reader, ident, period, [], item=item, events=events, mode="splits")
        if info is not None:
            note_parts.append(info.note)
    elif symbol:
        note_parts.append(f"No stored prices for {symbol}: add it to config/nautilus_sync.yaml to see its chart.")
    bars = [{"time": r.timestamp.strftime("%Y-%m-%d"), "open": r.open, "high": r.high, "low": r.low,
             "close": r.close} for r in frame.itertuples(index=False)]
    dates = [b["time"] for b in bars]
    day_moves: dict[str, dict] = {}
    for t in annotated:
        day = _snap(t["date"], dates) if dates else t["date"]
        if day is None or (dates and t["date"] < dates[0]):
            continue
        m = day_moves.setdefault(day, {"BUY": 0.0, "SELL": 0.0, "BUY_AMT": 0.0, "SELL_AMT": 0.0,
                                       "held": None, "avg": None})
        m[t["side"]] += t["quantity"]
        m[t["side"] + "_AMT"] += t["amount"]
        m["held"], m["avg"] = t["quantity_after"], t["avg_cost_after"]
    markers = []
    for day in sorted(day_moves):
        m = day_moves[day]
        if m["BUY"]:
            markers.append({"time": day, "position": "belowBar", "color": UP, "shape": "arrowUp",
                            "text": f"B {m['BUY']:g}"})
        if m["SELL"]:
            markers.append({"time": day, "position": "aboveBar", "color": DOWN, "shape": "arrowDown",
                            "text": f"S {m['SELL']:g}"})
    held_points, avg_points = [], []
    if annotated:
        before = [t for t in annotated if dates and t["date"] < dates[0]]
        if before and dates:
            held_points.append({"time": dates[0], "value": round(before[-1]["quantity_after"], 6)})
            if before[-1]["avg_cost_after"] is not None:
                avg_points.append({"time": dates[0], "value": round(before[-1]["avg_cost_after"], 4)})
        for day in sorted(day_moves):
            m = day_moves[day]
            held_points.append({"time": day, "value": round(m["held"], 6)})
            if m["avg"] is not None:
                avg_points.append({"time": day, "value": round(m["avg"], 4)})
        end = dates[-1] if dates else None
        if end and held_points and held_points[-1]["time"] != end:
            held_points.append({"time": end, "value": held_points[-1]["value"]})
            if avg_points and held_points[-1]["value"] > 1e-9:
                avg_points.append({"time": end, "value": avg_points[-1]["value"]})
    series = [
        {"kind": "candles", "label": "Close", "points": bars},
        {"kind": "line", "label": "Average cost", "color": LINE_COLORS[1], "step": True, "dashed": True,
         "points": avg_points},
        {"kind": "line", "label": "Held (shares, today's basis)", "color": LINE_COLORS[0], "step": True, "pane": 1,
         "points": held_points},
        {"kind": "histogram", "label": "Bought", "color": UP, "pane": 2, "money": True,
         "points": [{"time": d, "value": round(m["BUY_AMT"], 2)} for d, m in sorted(day_moves.items()) if m["BUY_AMT"]]},
        {"kind": "histogram", "label": "Sold", "color": DOWN, "pane": 2, "money": True,
         "points": [{"time": d, "value": -round(m["SELL_AMT"], 2)} for d, m in sorted(day_moves.items())
                    if m["SELL_AMT"]]},
    ]
    if not bars:
        series = series[1:]
    h = next(iter(held.values()), None)
    cards = [
        {"label": "Held now", "value": round(h.quantity, 6) if h else None, "kind": "qty"},
        {"label": "Average cost", "value": _round(h.avg_cost, 4) if h else None, "kind": "num"},
        {"label": "Bought for", "value": _round(h.bought) if h else None, "kind": "money"},
        {"label": "Sold for", "value": _round(h.sold) if h else None, "kind": "money"},
        {"label": "Realized", "value": _round(h.realized) if h else None, "kind": "money"},
        {"label": "Trades", "value": len(annotated), "kind": "num"},
    ]
    note_parts.insert(0, "B/S arrows: shares bought/sold that day (as traded). Middle panel: shares held; "
                         "bottom: money bought (up) and sold (down). Prices and average cost on today's "
                         "share basis after splits.")
    if h and h.oversold:
        note_parts.append("More was sold than bought: part of the history is missing (import older statements).")
    title = f"{symbol} ({exchange})" if exchange else (symbol or "Stock trades")
    return HTMLResponse(chart_table_page(title, cards, series, markers, trade_columns(False), rows,
                                         " ".join(p for p in note_parts if p), theme,
                                         "No trades for this stock." if symbol else
                                         "No trades yet: import them (docs/portfolio-import.md).",
                                         table_height=34))


@guarded.get("/trades_table", response_model=None)
def trades_table(
    portfolio: str = "all", theme: str = "dark", raw: bool = False,
    x_workspace_user: Annotated[str | None, Header()] = None,
    conn=Depends(get_pg), events: EventsSnapshot = Depends(get_events),
) -> Response:
    access = portfolio_access(portfolio, x_workspace_user, conn)
    if isinstance(access, str):
        return _portfolio_block(access, theme, raw)
    user_id, owned = access
    held, annotated = tl.replay(ts.user_trades(conn, user_id, None if portfolio == "all" else portfolio),
                                splits_lookup(events))
    rows = trade_rows(annotated)
    if raw:
        return JSONResponse(rows)
    cards = [
        {"label": "Trades", "value": len(rows), "kind": "num"},
        {"label": "Bought for", "value": _round(sum(h.bought for h in held.values())), "kind": "money"},
        {"label": "Sold for", "value": _round(sum(h.sold for h in held.values())), "kind": "money"},
        {"label": "Fees", "value": _round(sum(h.fees for h in held.values())), "kind": "money"},
        {"label": "Realized", "value": _round(sum(h.realized for h in held.values())), "kind": "money"},
    ]
    title = "All portfolios" if portfolio == "all" else owned[portfolio]["name"]
    note = ("Newest first; click a column to sort. Realized = sale money - fees - average cost of the shares sold. "
            "Amounts in each trade's currency, added without conversion.")
    return HTMLResponse(table_page(f"{title}: trades", cards, trade_columns(True), rows, note, theme,
                                   "No trades yet: import them (docs/portfolio-import.md)."))


# ----------------------------------------------------------------------------------------------
# Money ledger (ADR-023): balances, one account's movements, and the real return (XIRR)
# ----------------------------------------------------------------------------------------------

LEDGER_SETUP = ("No people in the money ledger yet. Set them up on the home laptop: "
                "python -m jobs.ledger person add --name Me (docs/ledger.md).")
REPORT_CURRENCIES = ("base", *CURRENCIES)
MONEY_KINDS = ("bank", "cash", "transit")


def usdinr_fx(reader: BarReader) -> Fx:
    """Rupee rates from the stored USDINR.FX series (AED is pegged, USD is 1)."""
    ident = "USDINR.FX"
    if ident not in set(stored_instruments(reader)):
        return Fx()
    frame = reader.read_bar_types([ident + DAILY_SUFFIX], None).get(ident + DAILY_SUFFIX)
    return Fx(ms.close_series(frame) if frame is not None else None)


def _ledger(conn, user_id: str, events: EventsSnapshot):
    """(accounts, stored entries + trade entries, problems, replayed trades by portfolio id)."""
    accounts = ls.accounts(conn, user_id)
    booked, problems, annotated_by = lg.book_trades(accounts, ts.user_trades(conn, user_id), splits_lookup(events))
    return accounts, ls.entries(conn, user_id) + booked, problems, annotated_by


def _held_now(annotated: list[dict]) -> dict[tuple, float]:
    """(SYMBOL, EXCHANGE, CURRENCY) -> shares held after the last trade (today's share basis)."""
    held: dict[tuple, float] = {}
    for t in annotated:
        held[(t["symbol"], t["exchange"], t["currency"])] = t["quantity_after"]
    return {k: q for k, q in held.items() if q > 1e-9}


def _holdings_value(accounts: dict, annotated_by: dict, inside: set[str], reader: BarReader
                    ) -> tuple[list[tuple[float, str]], list[str], list[date]]:
    """Shares of the holdings accounts in `inside` at the latest stored close: (values, unpriced, price dates)."""
    held: dict[tuple, float] = {}
    for aid in inside:
        account = accounts[aid]
        if account.kind == "holdings" and account.portfolio_id:
            for key, qty in _held_now(annotated_by.get(account.portfolio_id, [])).items():
                held[key] = held.get(key, 0.0) + qty
    prices = latest_prices(reader, {(k[0], k[1]) for k in held}) if held else {}
    values, unpriced, days = [], [], []
    for (symbol, exchange, ccy), qty in held.items():
        price = prices.get((symbol, exchange))
        if not price or price[0] is None:
            unpriced.append(symbol)
            continue
        values.append((qty * price[0], ccy))
        days.append(date.fromisoformat(price[2]))
    return values, sorted(unpriced), days


def _person_access(person: str, x_workspace_user: str | None, conn):
    """(user id, people by name, the chosen person's name) or the reason nothing can be shown."""
    access = portfolio_access("all", x_workspace_user, conn)
    if isinstance(access, str):
        return access
    user_id = access[0]
    found = ls.people(conn, user_id)
    if not found:
        return LEDGER_SETUP
    if not person:
        person = next(iter(found))
    if person not in found:
        return f"No person called {person!r} in your ledger."
    return user_id, found, person


def _report_currency(currency: str, found: dict, person: str) -> str:
    currency = _check_choice(currency if currency == "base" else currency.upper(), REPORT_CURRENCIES, "currency")
    return found[person]["base_currency"] if currency == "base" else currency


@guarded.get("/person_options")
def person_options(x_workspace_user: Annotated[str | None, Header()] = None, conn=Depends(get_pg)) -> list[dict]:
    access = portfolio_access("all", x_workspace_user, conn)
    if not isinstance(access, tuple):
        return []
    return [{"label": f"{p['name']} ({p['base_currency']})", "value": p["name"]}
            for p in ls.people(conn, access[0]).values()]


@guarded.get("/money_account_options")
def money_account_options(x_workspace_user: Annotated[str | None, Header()] = None, conn=Depends(get_pg)) -> list[dict]:
    """Bank, broker cash and in-transit accounts of every person."""
    access = portfolio_access("all", x_workspace_user, conn)
    if not isinstance(access, tuple):
        return []
    return [{"label": f"{a.name} ({a.currency})", "value": a.id}
            for a in ls.accounts(conn, access[0]).values() if a.kind in MONEY_KINDS]


@guarded.get("/account_returns", response_model=None)
def account_returns(
    person: str = "", currency: str = "base", theme: str = "dark", raw: bool = False,
    x_workspace_user: Annotated[str | None, Header()] = None,
    conn=Depends(get_pg), reader: BarReader = Depends(get_reader), events: EventsSnapshot = Depends(get_events),
) -> Response:
    access = _person_access(person, x_workspace_user, conn)
    if isinstance(access, str):
        return _portfolio_block(access, theme, raw)
    user_id, found, person = access
    report = _report_currency(currency, found, person)
    accounts, entries, problems, annotated_by = _ledger(conn, user_id, events)
    fx = usdinr_fx(reader)
    groups = sorted({a.group for a in accounts.values() if a.person == person and a.inside and a.group})
    last_entry = max((e.day for e in entries if any(accounts[l.account_id].person == person for l in e.lines)),
                     default=None)
    scopes = [(g, lg.group_accounts(accounts, person=person, group=g)) for g in groups]
    scopes.append((f"All of {person}", lg.group_accounts(accounts, person=person)))
    rows = []
    for label, inside in scopes:
        values, unpriced, days = _holdings_value(accounts, annotated_by, inside, reader)
        end = max(days + ([last_entry] if last_entry else []), default=date.today())
        notes = [f"No stored price for {', '.join(unpriced)}: counted as 0."] if unpriced else []
        rows.append(rt.money_result(label, entries, accounts, inside, values, end, fx, report, notes).row())
    if raw:
        return JSONResponse(rows)
    total = rows[-1] if rows else {}
    cards = [
        {"label": f"Put in ({report})", "value": total.get("put_in"), "kind": "money"},
        {"label": "Taken out", "value": total.get("taken_out"), "kind": "money"},
        {"label": "Worth now", "value": total.get("value"), "kind": "money"},
        {"label": "Profit", "value": total.get("profit"), "kind": "money"},
        {"label": "Profit %", "value": total.get("total_pct"), "kind": "pct"},
        {"label": "XIRR (per year)", "value": total.get("xirr_pct"), "kind": "pct"},
        {"label": "Transfer costs", "value": total.get("transfer_costs"), "kind": "money"},
    ]
    columns = [
        {"key": "label", "label": "Account", "kind": "text"},
        {"key": "put_in", "label": "Put in", "kind": "money"}, {"key": "taken_out", "label": "Taken out", "kind": "money"},
        {"key": "value", "label": "Worth now", "kind": "money"}, {"key": "profit", "label": "Profit", "kind": "money"},
        {"key": "total_pct", "label": "Profit %", "kind": "pct"}, {"key": "xirr_pct", "label": "XIRR / year", "kind": "pct"},
        {"key": "dividends", "label": "Dividends", "kind": "money"},
        {"key": "tax_withheld", "label": "Tax withheld", "kind": "money"}, {"key": "fees", "label": "Fees", "kind": "money"},
        {"key": "transfer_costs", "label": "Transfer costs", "kind": "money"},
        {"key": "first", "label": "Since", "kind": "date"}, {"key": "years", "label": "Years", "kind": "num"},
        {"key": "notes", "label": "Notes", "kind": "text", "wrap": True},
    ]
    note = (f"In {report}. Put in = what left the bank for each transfer to a broker (charges included), on the day "
            "it left; opening balances count as put in on their date. Worth now = broker cash + money on its way + "
            "shares at the latest stored close. XIRR = the yearly rate those dates and amounts imply. "
            "Each person's money is kept apart.")
    if problems:
        note += " " + " ".join(problems)
    return HTMLResponse(table_page(f"{person}: real return", cards, columns, rows, note, theme,
                                   f"{person} has no broker accounts in the ledger yet."))


@guarded.get("/ledger_balances", response_model=None)
def ledger_balances(
    person: str = "", currency: str = "base", theme: str = "dark", raw: bool = False,
    x_workspace_user: Annotated[str | None, Header()] = None,
    conn=Depends(get_pg), reader: BarReader = Depends(get_reader), events: EventsSnapshot = Depends(get_events),
) -> Response:
    access = _person_access(person, x_workspace_user, conn)
    if isinstance(access, str):
        return _portfolio_block(access, theme, raw)
    user_id, found, person = access
    report = _report_currency(currency, found, person)
    accounts, entries, problems, annotated_by = _ledger(conn, user_id, events)
    fx = usdinr_fx(reader)
    today = date.today()
    totals = lg.balances(entries)
    checks = {}
    for c in lg.check_balances(entries, accounts, ls.balance_checks(conn, user_id)):
        checks[c["account"]] = c                     # the newest check per account (checks come oldest first)
    rows, sums = [], {"bank": 0.0, "cash": 0.0, "transit": 0.0, "holdings": 0.0}
    for a in sorted(accounts.values(), key=lambda a: (("bank", "transit", "cash", "holdings").index(a.kind)
                                                      if a.kind in sums else 9, a.name)):
        if a.person != person or a.kind not in sums:
            continue
        if a.kind == "holdings":
            values, unpriced, _ = _holdings_value(accounts, annotated_by, {a.id}, reader)
            parts = [(v, c) for v, c in values]
            native = None
        else:
            parts = [(v, c) for (aid, c), v in totals.items() if aid == a.id]
            native = sum(v for v, _ in parts)
        converted = sum(fx.convert(v, c, report, today) or 0.0 for v, c in parts)
        sums[a.kind] += converted
        check = checks.get(a.name, {})
        rows.append({"account": a.name, "kind": a.kind, "balance": _round(native) if native is not None else None,
                     "currency": a.currency or "", "in_report": _round(converted),
                     "reported": check.get("reported"), "reported_on": check.get("as_of"),
                     "difference": check.get("difference"), "status": check.get("status")})
    if raw:
        return JSONResponse(rows)
    cards = [
        {"label": f"Banks ({report})", "value": _round(sums["bank"]), "kind": "money"},
        {"label": "On its way", "value": _round(sums["transit"]), "kind": "money"},
        {"label": "Broker cash", "value": _round(sums["cash"]), "kind": "money"},
        {"label": "Shares (market)", "value": _round(sums["holdings"]), "kind": "money"},
        {"label": "Total", "value": _round(sum(sums.values())), "kind": "money"},
    ]
    columns = [
        {"key": "account", "label": "Account", "kind": "text"}, {"key": "kind", "label": "Kind", "kind": "text"},
        {"key": "balance", "label": "Balance", "kind": "money"}, {"key": "currency", "label": "Ccy", "kind": "text"},
        {"key": "in_report", "label": f"In {report}", "kind": "money"},
        {"key": "reported", "label": "Statement says", "kind": "money"},
        {"key": "reported_on", "label": "On", "kind": "date"},
        {"key": "difference", "label": "Difference", "kind": "money"}, {"key": "status", "label": "Matches", "kind": "status"},
    ]
    note = (f"Balances today; shares at the latest stored close, converted to {report} at today's rate. "
            "Statement says = the latest balance you entered from the bank or broker, compared with the ledger "
            "on that day.")
    if problems:
        note += " " + " ".join(problems)
    return HTMLResponse(table_page(f"{person}: balances", cards, columns, rows, note, theme,
                                   f"{person} has no accounts yet."))


@guarded.get("/account_history", response_model=None)
def account_history(
    account: str = "", period: str = "ALL", theme: str = "dark", raw: bool = False,
    x_workspace_user: Annotated[str | None, Header()] = None,
    conn=Depends(get_pg), events: EventsSnapshot = Depends(get_events),
) -> Response:
    period = _check_choice(period.upper(), PERIOD_DAYS, "period")
    access = portfolio_access("all", x_workspace_user, conn)
    if isinstance(access, str):
        return _portfolio_block(access, theme, raw)
    user_id = access[0]
    accounts, entries, problems, _ = _ledger(conn, user_id, events)
    money = [a for a in accounts.values() if a.kind in MONEY_KINDS]
    if not money:
        return _portfolio_block(LEDGER_SETUP if not accounts else "No bank or broker cash accounts yet.", theme, raw)
    chosen = accounts.get(account) or next((a for a in money if a.kind == "cash"), money[0])
    if chosen.kind not in MONEY_KINDS:
        return _portfolio_block("Pick a bank, broker cash or in-transit account.", theme, raw)
    history = lg.account_history(entries, chosen.id)
    days = PERIOD_DAYS[period]
    if days and history:
        start = (date.fromisoformat(history[-1]["date"]) - timedelta(days=days)).isoformat()
        history = [r for r in history if r["date"] >= start]
    rows = [{**r, "amount": _round(r["amount"]), "balance": _round(r["balance"])} for r in reversed(history)]
    if raw:
        return JSONResponse(rows)
    by_day: dict[str, dict] = {}
    for r in history:
        d = by_day.setdefault(r["date"], {"in": 0.0, "out": 0.0, "balance": 0.0})
        d["in" if r["amount"] > 0 else "out"] += r["amount"]
        d["balance"] = r["balance"]
    series = [
        {"kind": "line", "label": "Balance", "color": LINE_COLORS[0], "step": True, "money": True,
         "points": [{"time": d, "value": round(v["balance"], 2)} for d, v in sorted(by_day.items())]},
        {"kind": "histogram", "label": "In", "color": UP, "pane": 1, "money": True,
         "points": [{"time": d, "value": round(v["in"], 2)} for d, v in sorted(by_day.items()) if v["in"]]},
        {"kind": "histogram", "label": "Out", "color": DOWN, "pane": 1, "money": True,
         "points": [{"time": d, "value": round(v["out"], 2)} for d, v in sorted(by_day.items()) if v["out"]]},
    ]
    total = lambda kinds, sign=None: _round(sum(r["amount"] for r in history if r["kind"] in kinds
                                                and (sign is None or (r["amount"] > 0) == sign))) or None
    cards = [
        {"label": f"Balance ({chosen.currency})", "value": _round(history[-1]["balance"]) if history else 0,
         "kind": "money"},
        {"label": "Money in", "value": total(("money_in", "transfer", "deposit", "withdrawal", "opening"), True),
         "kind": "money"},
        {"label": "Money out", "value": total(("money_out", "transfer", "deposit", "withdrawal"), False),
         "kind": "money"},
        {"label": "Bought (net of sales)", "value": total(("trade",)), "kind": "money"},
        {"label": "Dividends", "value": total(("dividend",)), "kind": "money"},
        {"label": "Tax withheld", "value": total(("tax",)), "kind": "money"},
        {"label": "Fees and interest", "value": total(("fee", "interest")), "kind": "money"},
    ]
    columns = [
        {"key": "date", "label": "Date", "kind": "date"}, {"key": "kind", "label": "What", "kind": "text"},
        {"key": "description", "label": "Details", "kind": "text"}, {"key": "symbol", "label": "Stock", "kind": "text"},
        {"key": "amount", "label": "Amount", "kind": "money"}, {"key": "balance", "label": "Balance after", "kind": "money"},
        {"key": "source", "label": "From", "kind": "text"},
    ]
    note = ("Every movement of this account, newest first: opening balance, transfers, buys and sells (from the trade "
            "history), dividends, tax and fees. Upper panel: the balance; lower: money in (up) and out (down).")
    if problems:
        note += " " + " ".join(problems)
    return HTMLResponse(chart_table_page(f"{chosen.name}", cards, series, [], columns, rows, note, theme,
                                         "No movements on this account yet."))


@guarded.get("/data_health", response_model=None)
def data_health(
    show: str = "problems", theme: str = "dark", raw: bool = False,
    reader: BarReader = Depends(get_reader), events: EventsSnapshot = Depends(get_events),
    universe: list[Instrument] = Depends(get_universe),
) -> Response:
    show = _check_choice(show.lower(), ("problems", "all"), "show")
    state = sh.load_sync_state(settings.nautilus_catalog_path)
    now = sh.utc_now()
    expected = sh.expected_last_session(now)
    india_expected = sh.expected_last_session_india(now, sh.load_nse_holidays(settings.nautilus_sync_config))
    rows = sh.health_rows(universe, reader.last_bar_dates(), state, expected, DAILY_SUFFIX,
                          expected_by_exchange={v: india_expected for v in INDIAN_VENUES})
    rows = sh.live_source_rows(settings.nautilus_catalog_path, now) + rows   # nightly source check
    shown = rows if show == "all" else [r for r in rows if r["status"] != "ok"]
    if raw:
        return JSONResponse(shown)
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in ("problem", "stale", "check", "ok")}
    runs = sh.run_summary(state)
    last = max(runs, key=lambda r: r["last_run_utc"] or "") if runs else None
    cards = [
        {"label": "Last sync", "value": (last["last_run_utc"] or "").replace("T", " ").replace("Z", " UTC")
         if last else "never", "kind": "text"},
        {"label": "Result", "value": {"success": "ok", "failed": "problem", "running": "check"}.get(
            last["last_status"], "check") if last else "problem", "kind": "status"},
        {"label": "Expected latest day", "value": expected.strftime("%Y-%m-%d"), "kind": "text"},
        {"label": "Up to date", "value": f"{counts['ok'] + counts['check']} / {len(rows)}", "kind": "text"},
        {"label": "Behind", "value": counts["stale"], "kind": "num"},
        {"label": "Problems", "value": counts["problem"], "kind": "num"},
        {"label": "Events last fetched",
         "value": _ts(events.last_fetched) if events.available else "not available", "kind": "text"},
    ]
    columns = [
        {"key": "status", "label": "Status", "kind": "status"},
        {"key": "label", "label": "Instrument", "kind": "text"},
        {"key": "last_bar", "label": "Last day", "kind": "date"},
        {"key": "history_complete", "label": "Full history", "kind": "bool"},
        {"key": "ib_missing_days", "label": "IB-missing days", "kind": "num"},
        {"key": "yahoo_filled_days", "label": "Yahoo-filled", "kind": "num"},
        {"key": "notes", "label": "Notes", "kind": "text", "wrap": True},
    ]
    note = ("Behind = last stored day is older than the latest US trading day the nightly sync (22:00 New York) "
            "should have stored. Overlap mismatch usually means a split after the download: re-download that stock. "
            "Indian stocks (NSE) are compared with the latest Indian trading day instead; their history comes "
            "from NSE's daily files and the newest days from Yahoo, so the IB columns do not apply to them.")
    return HTMLResponse(table_page("Data health", cards, columns, shown, note, theme,
                                   "Everything is up to date." if rows else
                                   "No instruments configured (config/nautilus_sync.yaml)."))


router.include_router(guarded)

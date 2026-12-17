"""
Data backend for FINOS Workspace (the self-hosted dashboard app, see
docs/dashboard-options-research.md section 9 and docs/finos-workspace-setup.md).

FINOS Workspace connects to a "backend" URL and calls:
    GET /widgets.json            the widgets this backend offers
    GET /apps.json               ready-made dashboards (none yet)
    GET /instrument_options      choices for the instrument drop-down
    GET /price_chart             the price chart widget: an HTML page drawn with
                                 TradingView Lightweight Charts (inlined), or the
                                 rows behind it when called with raw=true

The router has no prefix. app/workspace_backend.py serves it on its own (no Redis
or Postgres needed); app/main.py also mounts it under /workspace.

Access: if WORKSPACE_BACKEND_KEY is set, every request must carry it in the
X-Workspace-Key header (FINOS Workspace: Connect Backend > Add Authentication).
"""
from __future__ import annotations

import html
import json
import secrets
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Annotated

import pandas as pd
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from fastapi.responses import HTMLResponse, JSONResponse

from app.core.config import settings
from app.lib.bar_reader import BarReader
from app.lib.indicators import ema, sma

DAILY_SUFFIX = "-1-DAY-LAST-EXTERNAL"
DEFAULT_INSTRUMENT = "AAPL.NASDAQ"

PERIOD_DAYS = {"1M": 31, "6M": 183, "1Y": 366, "5Y": 5 * 365 + 2, "ALL": None}
# Calendar days of extra history read before the period so a 200-day average is valid at its start.
WARMUP_DAYS = 300

OVERLAYS = {
    "sma50": ("SMA 50", lambda close: sma(close, 50), "#2962ff"),
    "sma200": ("SMA 200", lambda close: sma(close, 200), "#ff6d00"),
    "ema20": ("EMA 20", lambda close: ema(close, 20), "#ab47bc"),
}

PALETTES = {
    "dark": {"bg": "#131722", "fg": "#d1d4dc", "grid": "#232733", "muted": "#8a8f9c"},
    "light": {"bg": "#ffffff", "fg": "#131722", "grid": "#eef0f3", "muted": "#6b7280"},
}
UP, DOWN = "#26a69a", "#ef5350"

WIDGETS = {
    "price_chart": {
        "name": "Price chart",
        "description": "Daily candles for one stock or index from the Nautilus catalog, "
                       "with moving averages and volume",
        "category": "Trading App",
        "subCategory": "Prices",
        "type": "html",
        "endpoint": "price_chart",
        "gridData": {"w": 24, "h": 16},
        "source": "IBKR via NautilusTrader (prices not adjusted for splits/dividends)",
        "raw": True,
        "params": [
            [
                {
                    "paramName": "instrument",
                    "type": "endpoint",
                    "label": "Instrument",
                    "description": "Stock or index stored in the price catalog",
                    "value": DEFAULT_INSTRUMENT,
                    "optionsEndpoint": "instrument_options",
                },
                {
                    "paramName": "period",
                    "type": "text",
                    "label": "Period",
                    "description": "How much history to show",
                    "value": "1Y",
                    "options": [{"label": p if p != "ALL" else "All", "value": p} for p in PERIOD_DAYS],
                },
                {
                    "paramName": "overlays",
                    "type": "text",
                    "label": "Averages",
                    "description": "Moving averages drawn over the candles",
                    "value": "sma50,sma200",
                    "multiSelect": True,
                    "options": [{"label": label, "value": key} for key, (label, _, _) in OVERLAYS.items()],
                },
                {
                    "paramName": "volume",
                    "type": "boolean",
                    "label": "Volume",
                    "description": "Show daily volume below the chart",
                    "value": True,
                },
            ]
        ],
    }
}

ROUTES = {"/widgets.json", "/apps.json", "/instrument_options", "/price_chart"}


def require_key(x_workspace_key: Annotated[str | None, Header()] = None) -> None:
    expected = settings.workspace_backend_key
    if expected and not secrets.compare_digest(x_workspace_key or "", expected):
        raise HTTPException(status_code=401, detail="Missing or wrong X-Workspace-Key header.")


router = APIRouter(tags=["finos-workspace"])
guarded = APIRouter(dependencies=[Depends(require_key)])


def get_reader() -> BarReader:
    return BarReader(catalog_path=settings.nautilus_catalog_path,
                     sync_config_path=settings.nautilus_sync_config)


# ----------------------------------------------------------------------
# Instruments
# ----------------------------------------------------------------------

def stored_instruments(reader: BarReader) -> list[str]:
    """Catalog ids with daily bars, e.g. ["AAPL.NASDAQ", "BRK-B.NYSE", "^NDX.NASDAQ"]."""
    return [name[: -len(DAILY_SUFFIX)] for name in reader.stored_bar_types() if name.endswith(DAILY_SUFFIX)]


def instrument_label(instrument: str) -> str:
    symbol, _, venue = instrument.rpartition(".")
    if symbol.startswith("^"):
        return f"{symbol[1:]} index ({venue})"
    return f"{symbol.replace('-', '.')} ({venue})"


# ----------------------------------------------------------------------
# Chart data
# ----------------------------------------------------------------------

def chart_frame(reader: BarReader, instrument: str, period: str, overlays: list[str],
                now: datetime | None = None) -> pd.DataFrame:
    """Daily bars for the period plus one column per overlay, indicators computed with warm-up history."""
    days = PERIOD_DAYS[period]
    now = now or datetime.now(timezone.utc)
    start = now - timedelta(days=days) if days else None
    read_from = start - timedelta(days=WARMUP_DAYS) if start else None
    frame = reader.read_bar_type(instrument + DAILY_SUFFIX, read_from, None)
    for key in overlays:
        frame[key] = OVERLAYS[key][1](frame["close"]).to_numpy() if not frame.empty else []
    if start is not None:
        frame = frame[frame["timestamp"] >= pd.Timestamp(start)]
    return frame.reset_index(drop=True)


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


@lru_cache(maxsize=1)
def _chart_library() -> str:
    path = Path(__file__).resolve().parents[2] / "static" / "vendor" / "lightweight-charts" / \
        "lightweight-charts.standalone.production.js"
    return path.read_text(encoding="utf-8")


def _script_json(value) -> str:
    """JSON that is safe inside a <script> element."""
    return json.dumps(value, separators=(",", ":")).replace("</", "<\\/")


def chart_html(title: str, rows: list[dict], overlays: list[str], volume: bool, theme: str) -> str:
    colors = PALETTES.get(theme, PALETTES["dark"])
    payload = {
        "title": title,
        "bars": [{"time": r["date"], "open": r["open"], "high": r["high"], "low": r["low"], "close": r["close"]}
                 for r in rows],
        "lines": [
            {"label": OVERLAYS[key][0], "color": OVERLAYS[key][2],
             "points": [{"time": r["date"], "value": r[key]} for r in rows if r[key] is not None]}
            for key in overlays
        ],
        "volume": [
            {"time": r["date"], "value": r["volume"], "color": (UP if r["close"] >= r["open"] else DOWN) + "80"}
            for r in rows
        ] if volume else [],
        "colors": colors,
        "up": UP,
        "down": DOWN,
    }
    return (
        _PAGE.replace("__TITLE__", html.escape(title))
        .replace("__BG__", colors["bg"])
        .replace("__FG__", colors["fg"])
        .replace("__MUTED__", colors["muted"])
        .replace("__DATA__", _script_json(payload))
        .replace("__LIBRARY__", _chart_library())   # last, so the library text is never searched
    )


_PAGE = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>__TITLE__</title>
<style>
  html, body { margin: 0; height: 100%; background: __BG__; color: __FG__;
               font: 12px/1.4 system-ui, -apple-system, "Segoe UI", sans-serif; overflow: hidden; }
  #chart { position: absolute; inset: 0; }
  #legend { position: absolute; top: 6px; left: 10px; z-index: 3; pointer-events: none; }
  #legend .name { font-weight: 600; font-size: 13px; }
  #legend .muted { color: __MUTED__; }
  #empty { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center;
           color: __MUTED__; text-align: center; padding: 24px; }
</style>
</head>
<body>
<div id="chart"></div>
<div id="legend"></div>
<script>__LIBRARY__</script>
<script>
(function () {
  var D = __DATA__;
  var legend = document.getElementById("legend");
  if (!D.bars.length) {
    var empty = document.createElement("div");
    empty.id = "empty";
    empty.textContent = "No daily bars for " + D.title + " in the price catalog yet.";
    document.body.appendChild(empty);
    return;
  }
  var LC = window.LightweightCharts;
  var chart = LC.createChart(document.getElementById("chart"), {
    autoSize: true,
    layout: { background: { type: "solid", color: D.colors.bg }, textColor: D.colors.fg,
              panes: { separatorColor: D.colors.grid } },
    grid: { vertLines: { color: D.colors.grid }, horzLines: { color: D.colors.grid } },
    rightPriceScale: { borderVisible: false },
    timeScale: { borderVisible: false },
    crosshair: { mode: LC.CrosshairMode.Normal }
  });
  var candles = chart.addSeries(LC.CandlestickSeries, {
    upColor: D.up, downColor: D.down, wickUpColor: D.up, wickDownColor: D.down, borderVisible: false
  });
  candles.setData(D.bars);
  var lines = D.lines.map(function (l) {
    var s = chart.addSeries(LC.LineSeries, { color: l.color, lineWidth: 1,
      priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
    s.setData(l.points);
    return { label: l.label, color: l.color, series: s };
  });
  if (D.volume.length) {
    var vol = chart.addSeries(LC.HistogramSeries, { priceFormat: { type: "volume" },
      priceLineVisible: false, lastValueVisible: false }, 1);
    vol.setData(D.volume);
    try { chart.panes()[1].setHeight(90); } catch (e) {}
  }
  chart.timeScale().fitContent();

  var first = D.bars[0].close, last = D.bars[D.bars.length - 1];
  function fmt(x) { return x == null ? "-" : Number(x).toLocaleString(undefined, { maximumFractionDigits: 2 }); }
  function show(bar, time) {
    var change = (bar.close / first - 1) * 100;
    var parts = ['<span class="name">' + D.title.replace(/</g, "&lt;") + "</span> <span class=\\"muted\\">" + time + "</span>",
      "O " + fmt(bar.open) + " H " + fmt(bar.high) + " L " + fmt(bar.low) + " C " + fmt(bar.close) +
      ' <span style="color:' + (change >= 0 ? D.up : D.down) + '">' + (change >= 0 ? "+" : "") +
      change.toFixed(2) + "% in period</span>"];
    legend.innerHTML = parts.join("<br>");
  }
  show(last, last.time);
  chart.subscribeCrosshairMove(function (param) {
    var bar = param && param.seriesData ? param.seriesData.get(candles) : null;
    if (bar) { show(bar, param.time); } else { show(last, last.time); }
  });
  lines.forEach(function (l) {
    var tag = document.createElement("div");
    tag.innerHTML = '<span style="color:' + l.color + '">\\u2014 ' + l.label + "</span>";
    legend.appendChild(tag);
  });
})();
</script>
</body>
</html>
"""


# ----------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------

@router.options("/{path:path}", include_in_schema=False)
def preflight(path: str) -> Response:
    return Response(status_code=204 if f"/{path}" in ROUTES else 404)


@guarded.get("/widgets.json")
def widgets() -> dict:
    return WIDGETS


@guarded.get("/apps.json")
def apps() -> list:
    return []


@guarded.get("/instrument_options")
def instrument_options(reader: BarReader = Depends(get_reader)) -> list[dict]:
    return [{"label": instrument_label(i), "value": i} for i in stored_instruments(reader)]


@guarded.get("/price_chart", response_model=None)
def price_chart(
    instrument: str = DEFAULT_INSTRUMENT,
    period: str = "1Y",
    overlays: str = "sma50,sma200",
    volume: bool = True,
    theme: str = "dark",
    raw: bool = False,
    reader: BarReader = Depends(get_reader),
) -> Response:
    period = period.upper()
    if period not in PERIOD_DAYS:
        raise HTTPException(status_code=422, detail=f"period must be one of {', '.join(PERIOD_DAYS)}")
    chosen = [key for key in (part.strip().lower() for part in overlays.split(",")) if key in OVERLAYS]
    if instrument not in stored_instruments(reader):
        frame = pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume", *chosen])
    else:
        frame = chart_frame(reader, instrument, period, chosen)
    rows = frame_rows(frame, chosen)
    if raw:
        return JSONResponse(rows)
    return HTMLResponse(chart_html(instrument_label(instrument), rows, chosen, volume, theme))


router.include_router(guarded)

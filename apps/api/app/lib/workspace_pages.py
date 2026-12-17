"""
HTML pages for the FINOS Workspace widgets (app/api/routes/workspace.py).

Each widget is a full HTML document that FINOS shows in a sandboxed frame
(needs ALLOW_HTML_JS_EXECUTION=true on the FINOS web container). Charts use
TradingView Lightweight Charts, bundled in app/static/vendor/lightweight-charts
and inlined, so pages need no network access. Data is embedded as JSON.

Pages:
  price_chart_page  candles, moving averages, volume pane, event markers
  comparison_page   several lines indexed to 100, with a stats table
  table_page        summary cards + a sortable table (overview, portfolio, health)
  chart_table_page  summary cards + a chart (any mix of candles, lines, bars, in panes, with markers)
                    + a sortable table (portfolio value history, one stock's trades)
"""
from __future__ import annotations

import html
import json
from functools import lru_cache
from pathlib import Path

PALETTES = {
    "dark": {"bg": "#131722", "fg": "#d1d4dc", "grid": "#232733", "muted": "#8a8f9c", "card": "#1c2030"},
    "light": {"bg": "#ffffff", "fg": "#131722", "grid": "#eef0f3", "muted": "#6b7280", "card": "#f4f6f9"},
}
UP, DOWN = "#26a69a", "#ef5350"
LINE_COLORS = ["#2962ff", "#ff6d00", "#26a69a", "#ab47bc", "#ef5350", "#fbc02d", "#00acc1", "#8d6e63"]
STATUS_COLORS = {"ok": UP, "check": "#fbc02d", "stale": "#ff6d00", "problem": DOWN}


def palette(theme: str) -> dict:
    return PALETTES.get(theme, PALETTES["dark"])


@lru_cache(maxsize=1)
def chart_library() -> str:
    path = Path(__file__).resolve().parents[1] / "static" / "vendor" / "lightweight-charts" / \
        "lightweight-charts.standalone.production.js"
    return path.read_text(encoding="utf-8")


def script_json(value) -> str:
    """JSON that is safe inside a <script> element."""
    return json.dumps(value, separators=(",", ":"), default=str).replace("</", "<\\/")


def _fill(template: str, theme: str, title: str, data: dict, library: bool) -> str:
    colors = palette(theme)
    page = (template.replace("__TITLE__", html.escape(title))
            .replace("__BG__", colors["bg"]).replace("__FG__", colors["fg"])
            .replace("__MUTED__", colors["muted"]).replace("__CARD__", colors["card"])
            .replace("__GRID__", colors["grid"])
            .replace("__DATA__", script_json({**data, "colors": colors, "up": UP, "down": DOWN})))
    # The library goes in last, so its text is never searched for placeholders.
    return page.replace("__LIBRARY__", chart_library() if library else "")


_BASE_CSS = """
  html, body { margin: 0; height: 100%; background: __BG__; color: __FG__;
               font: 12px/1.4 system-ui, -apple-system, "Segoe UI", sans-serif; }
  .muted { color: __MUTED__; }
  .note { color: __MUTED__; font-size: 11px; }
  #empty { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center;
           color: __MUTED__; text-align: center; padding: 24px; }
"""

# ----------------------------------------------------------------------------------------------
# Price chart
# ----------------------------------------------------------------------------------------------

def price_chart_page(title: str, bars: list[dict], lines: list[dict], volume: list[dict],
                     markers: list[dict], note: str, theme: str) -> str:
    return _fill(_PRICE_PAGE, theme, title,
                 {"title": title, "bars": bars, "lines": lines, "volume": volume, "markers": markers, "note": note},
                 library=True)


_PRICE_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>__TITLE__</title>
<style>""" + _BASE_CSS + """
  body { overflow: hidden; }
  #chart { position: absolute; inset: 0 0 16px 0; }
  #legend { position: absolute; top: 6px; left: 10px; z-index: 3; pointer-events: none; }
  #legend .name { font-weight: 600; font-size: 13px; }
  #foot { position: absolute; left: 10px; right: 10px; bottom: 1px; white-space: nowrap; overflow: hidden;
          text-overflow: ellipsis; }
</style></head>
<body>
<div id="chart"></div><div id="legend"></div><div id="foot" class="note"></div>
<script>__LIBRARY__</script>
<script>
(function () {
  var D = __DATA__;
  document.getElementById("foot").textContent = D.note || "";
  var legend = document.getElementById("legend");
  if (!D.bars.length) {
    var e = document.createElement("div"); e.id = "empty";
    e.textContent = "No daily bars for " + D.title + " in the price catalog yet.";
    document.body.appendChild(e); return;
  }
  var LC = window.LightweightCharts;
  var chart = LC.createChart(document.getElementById("chart"), {
    autoSize: true,
    layout: { background: { type: "solid", color: D.colors.bg }, textColor: D.colors.fg,
              panes: { separatorColor: D.colors.grid } },
    grid: { vertLines: { color: D.colors.grid }, horzLines: { color: D.colors.grid } },
    rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false },
    crosshair: { mode: LC.CrosshairMode.Normal }
  });
  var candles = chart.addSeries(LC.CandlestickSeries, { upColor: D.up, downColor: D.down,
    wickUpColor: D.up, wickDownColor: D.down, borderVisible: false });
  candles.setData(D.bars);
  if (D.markers.length && LC.createSeriesMarkers) { LC.createSeriesMarkers(candles, D.markers); }
  var lines = D.lines.map(function (l) {
    var s = chart.addSeries(LC.LineSeries, { color: l.color, lineWidth: 1, priceLineVisible: false,
      lastValueVisible: false, crosshairMarkerVisible: false });
    s.setData(l.points); return l;
  });
  if (D.volume.length) {
    var vol = chart.addSeries(LC.HistogramSeries, { priceFormat: { type: "volume" },
      priceLineVisible: false, lastValueVisible: false }, 1);
    vol.setData(D.volume);
    try { chart.panes()[1].setHeight(90); } catch (err) {}
  }
  chart.timeScale().fitContent();
  var first = D.bars[0].close, last = D.bars[D.bars.length - 1];
  function fmt(x) { return x == null ? "-" : Number(x).toLocaleString(undefined, { maximumFractionDigits: 2 }); }
  function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;"); }
  function show(bar, time) {
    var ch = (bar.close / first - 1) * 100;
    legend.innerHTML = '<span class="name">' + esc(D.title) + '</span> <span class="muted">' + time + "</span><br>" +
      "O " + fmt(bar.open) + " H " + fmt(bar.high) + " L " + fmt(bar.low) + " C " + fmt(bar.close) +
      ' <span style="color:' + (ch >= 0 ? D.up : D.down) + '">' + (ch >= 0 ? "+" : "") + ch.toFixed(2) +
      "% in period</span>" + lines.map(function (l) {
        return '<br><span style="color:' + l.color + '">\\u2014 ' + esc(l.label) + "</span>"; }).join("");
  }
  show(last, last.time);
  chart.subscribeCrosshairMove(function (p) {
    var bar = p && p.seriesData ? p.seriesData.get(candles) : null;
    if (bar) { show(bar, p.time); } else { show(last, last.time); }
  });
})();
</script></body></html>
"""

# ----------------------------------------------------------------------------------------------
# Comparison chart
# ----------------------------------------------------------------------------------------------

def comparison_page(title: str, series: list[dict], stats: list[dict], note: str, theme: str) -> str:
    """series: [{label, color, points: [{time, value}]}]; stats: [{label, color, total_return, cagr, ...}]."""
    return _fill(_COMPARE_PAGE, theme, title, {"title": title, "series": series, "stats": stats, "note": note},
                 library=True)


_COMPARE_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>__TITLE__</title>
<style>""" + _BASE_CSS + """
  body { display: flex; flex-direction: column; overflow: hidden; }
  #chart { position: relative; flex: 1 1 auto; min-height: 120px; }
  #stats { flex: 0 0 auto; padding: 4px 10px 2px; overflow-x: auto; }
  table { border-collapse: collapse; width: 100%; }
  th, td { padding: 2px 8px; text-align: right; white-space: nowrap; }
  th { color: __MUTED__; font-weight: 500; }
  th:first-child, td:first-child { text-align: left; }
  #legend { position: absolute; top: 6px; left: 10px; z-index: 3; pointer-events: none; }
</style></head>
<body>
<div id="chart"><div id="legend"></div></div>
<div id="stats"></div>
<script>__LIBRARY__</script>
<script>
(function () {
  var D = __DATA__;
  function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;"); }
  if (!D.series.length || !D.series[0].points.length) {
    var e = document.createElement("div"); e.id = "empty";
    e.textContent = "Choose instruments that have daily bars in the price catalog.";
    document.body.appendChild(e); return;
  }
  var LC = window.LightweightCharts;
  var box = document.getElementById("chart");
  var chart = LC.createChart(box, { autoSize: true,
    layout: { background: { type: "solid", color: D.colors.bg }, textColor: D.colors.fg },
    grid: { vertLines: { color: D.colors.grid }, horzLines: { color: D.colors.grid } },
    rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false } });
  var made = D.series.map(function (s) {
    var line = chart.addSeries(LC.LineSeries, { color: s.color, lineWidth: 2, priceLineVisible: false,
      title: s.label });
    line.setData(s.points); return { s: s, line: line };
  });
  chart.timeScale().fitContent();
  var legend = document.getElementById("legend");
  function show(p) {
    legend.innerHTML = '<span class="muted">' + (p && p.time ? p.time : "Start = 100") + "</span>" +
      made.map(function (m) {
        var d = p && p.seriesData ? p.seriesData.get(m.line) : null;
        var v = d ? d.value : m.s.points[m.s.points.length - 1].value;
        return '<br><span style="color:' + m.s.color + '">' + esc(m.s.label) + " " + v.toFixed(1) + "</span>";
      }).join("");
  }
  show(null);
  chart.subscribeCrosshairMove(show);
  function pct(x) { return x == null ? "-" : '<span style="color:' + (x >= 0 ? D.up : D.down) + '">' +
    (x >= 0 ? "+" : "") + x.toFixed(2) + "%</span>"; }
  var rows = D.stats.map(function (r) {
    return '<tr><td><span style="color:' + r.color + '">\\u25A0</span> ' + esc(r.label) + "</td><td>" +
      pct(r.total_return) + "</td><td>" + pct(r.cagr) + "</td><td>" + pct(r.max_drawdown) + "</td><td>" +
      (r.volatility == null ? "-" : r.volatility.toFixed(1) + "%") + "</td></tr>";
  }).join("");
  document.getElementById("stats").innerHTML = "<table><tr><th>Instrument</th><th>Total return</th>" +
    "<th>Per year</th><th>Worst drop</th><th>Volatility</th></tr>" + rows + "</table>" +
    '<div class="note">' + esc(D.note || "") + "</div>";
})();
</script></body></html>
"""

def snapshot_page(title: str, series: list[dict], rows: list[dict], note: str, theme: str) -> str:
    """Rebased lines on the left; next to them one row per line with its distance from recent highs.

    series: [{id, label, color, points: [{time, value}]}]
    rows:   [{id, label, color, last_close, last_date, from_52w_high, 52w_high, 52w_high_date, ...}]
    """
    return _fill(_SNAPSHOT_PAGE, theme, title,
                 {"title": title, "series": series, "rows": rows, "note": note}, library=True)


_SNAPSHOT_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>__TITLE__</title>
<style>""" + _BASE_CSS + """
  body { display: flex; flex-direction: column; overflow: hidden; }
  #main { flex: 1 1 auto; display: flex; min-height: 0; }
  #chart { position: relative; flex: 1 1 55%; min-width: 260px; }
  #side { flex: 1 1 48%; max-width: 760px; overflow: auto; padding: 4px 8px 0 6px;
          border-left: 1px solid __GRID__; }
  @media (max-width: 760px) { #main { flex-direction: column; } #side { max-width: none; border-left: 0; }
                              #chart { min-height: 220px; } }
  table { border-collapse: collapse; width: 100%; }
  th, td { padding: 4px 5px; text-align: right; white-space: nowrap; border-bottom: 1px solid __GRID__; }
  th { color: __MUTED__; font-weight: 500; position: sticky; top: 0; background: __BG__; z-index: 1; }
  th:first-child, td:first-child { text-align: left; }
  tbody.stk { cursor: pointer; }
  tbody.stk tr.hi td { border-bottom: 0; padding-bottom: 1px; }
  tbody.stk tr.lo td { padding-top: 1px; }
  tbody.stk:hover td { background: __CARD__; }
  tbody.off td { opacity: 0.4; }
  td.side { color: __MUTED__; text-align: left; padding-left: 10px; border-left: 1px solid __GRID__; }
  td.name, td.price { vertical-align: middle; }
  .when { display: block; font-size: 10px; color: __MUTED__; }
  .sw { display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 6px;
        vertical-align: -1px; }
  #legend { position: absolute; top: 6px; left: 10px; z-index: 3; pointer-events: none; }
  #foot { flex: 0 0 auto; padding: 3px 10px 4px; }
</style></head>
<body>
<div id="main"><div id="chart"><div id="legend"></div></div><div id="side"></div></div>
<div id="foot" class="note"></div>
<script>__LIBRARY__</script>
<script>
(function () {
  var D = __DATA__;
  function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;"); }
  document.getElementById("foot").textContent = D.note || "";
  if (!D.series.length || !D.series[0].points.length) {
    var e = document.createElement("div"); e.id = "empty";
    e.textContent = "Choose instruments that have daily bars in the price catalog.";
    document.body.appendChild(e); return;
  }
  var LC = window.LightweightCharts;
  function signed(v, d) { return (v > 0 ? "+" : v < 0 ? "\u2212" : "") + Math.abs(v).toFixed(d) + "%"; }
  var chart = LC.createChart(document.getElementById("chart"), { autoSize: true,
    localization: { priceFormatter: function (v) { return signed(v, 1); } },
    layout: { background: { type: "solid", color: D.colors.bg }, textColor: D.colors.fg },
    grid: { vertLines: { color: D.colors.grid }, horzLines: { color: D.colors.grid } },
    rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false } });
  // The server sends each line rebased to 100; the axis shows the change from the first day in %.
  var lines = {};
  D.series.forEach(function (s, n) {
    s.pts = s.points.map(function (p) { return { time: p.time, value: p.value - 100 }; });
    var line = chart.addSeries(LC.LineSeries, { color: s.color, lineWidth: 2, priceLineVisible: false,
      title: s.label });
    line.setData(s.pts);
    if (n === 0) line.createPriceLine({ price: 0, color: D.colors.muted, lineWidth: 1, lineStyle: 2,
                                        axisLabelVisible: true, title: "" });
    lines[s.id] = { s: s, line: line, on: true };
  });
  chart.timeScale().fitContent();
  var legend = document.getElementById("legend");
  function showLegend(p) {
    legend.innerHTML = '<span class="muted">' + (p && p.time ? p.time : "Change since " + D.series[0].pts[0].time) + "</span>" +
      D.series.filter(function (s) { return lines[s.id].on; }).map(function (s) {
        var m = lines[s.id], d = p && p.seriesData ? p.seriesData.get(m.line) : null;
        var v = d ? d.value : s.pts[s.pts.length - 1].value;
        return '<br><span style="color:' + s.color + '">' + esc(s.label) + " " + signed(v, 1) + "</span>";
      }).join("");
  }
  showLegend(null);
  chart.subscribeCrosshairMove(showLegend);
  var WIN = ["52w", "3m", "1m", "1w"], HEAD = ["52W", "3M", "1M", "1W"];
  // Row 1: % below each window's highest close (red). Row 2: % above its lowest close (green).
  function pct(r, key, side) {
    var v = r["from_" + key + "_" + side];
    if (v == null) return '<td class="muted">-</td>';
    var tip = (side === "high" ? "High " : "Low ") + Number(r[key + "_" + side]).toFixed(2) + " on " +
      r[key + "_" + side + "_date"];
    var at = Math.abs(v) < 0.005;
    return '<td title="' + esc(tip) + '" style="color:' + (side === "high" ? D.down : D.up) + '">' +
      (at ? "0.00" : (v > 0 ? "+" : "\u2212") + Math.abs(v).toFixed(2)) + "%</td>";
  }
  function cells(r, side) { return WIN.map(function (k) { return pct(r, k, side); }).join(""); }
  function price(r) {
    if (r.last_close == null) return "-";
    var p = Number(r.last_close).toFixed(2);
    if (!r.live) return p + '<span class="when">' + esc(r.last_date || "") + "</span>";
    return '<span title="' + esc("Latest trade " + r.price_time + " from " + r.price_source) + '">' + p +
      '*</span><span class="when">' + esc(r.price_time) + "</span>";
  }
  document.getElementById("side").innerHTML = "<table><thead><tr><th>Instrument</th><th>Price</th><th></th>" +
    HEAD.map(function (h) { return "<th>" + h + "</th>"; }).join("") + "</tr></thead>" +
    D.rows.map(function (r) {
      var color = lines[r.id] ? lines[r.id].s.color : D.colors.muted;
      return '<tbody class="stk" data-id="' + esc(r.id) + '" title="Click to hide or show this line">' +
        '<tr class="hi"><td class="name" rowspan="2"><span class="sw" style="background:' + color + '"></span>' +
        esc(r.label) + '</td><td class="price" rowspan="2">' + price(r) + '</td><td class="side">High</td>' +
        cells(r, "high") + '</tr><tr class="lo"><td class="side">Low</td>' + cells(r, "low") + "</tr></tbody>";
    }).join("") + "</table>";
  Array.prototype.forEach.call(document.querySelectorAll("tbody.stk"), function (tb) {
    tb.onclick = function () {
      var m = lines[tb.getAttribute("data-id")]; if (!m) return;
      m.on = !m.on; m.line.applyOptions({ visible: m.on });
      tb.classList.toggle("off", !m.on); showLegend(null);
    };
  });
})();
</script></body></html>
"""

_TABLE_JS = """
  function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;"); }
  function num(x, d) { return Number(x).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }); }
  function cell(v, kind) {
    if (v == null || v === "") return '<span class="muted">-</span>';
    if (kind === "pct") return '<span style="color:' + (v >= 0 ? D.up : D.down) + '">' + (v > 0 ? "+" : "") + num(v, 2) + "%</span>";
    if (kind === "money") return '<span style="color:' + (v >= 0 ? "inherit" : D.down) + '">' + num(v, 2) + "</span>";
    if (kind === "num") return num(v, Number.isInteger(v) || Math.abs(v) >= 1000 ? 0 : 2);
    if (kind === "qty") return Number(v).toLocaleString(undefined, { maximumFractionDigits: 4 });
    if (kind === "bool") return v ? "yes" : "no";
    if (kind === "status") return '<span class="dot" style="background:' + (D.status_colors[v] || "#888") + '"></span>' + esc(v);
    if (kind === "side") return '<span style="color:' + (v === "BUY" ? D.up : D.down) + '">' + esc(v) + "</span>";
    return esc(v);
  }
  function renderCards(box, cards) {
    box.innerHTML = (cards || []).map(function (c) {
      return '<div class="card"><div class="l">' + esc(c.label) + '</div><div class="v">' + cell(c.value, c.kind) + "</div></div>";
    }).join("");
  }
  function renderTable(t, columns, allRows, empty) {
    if (!allRows.length) { t.outerHTML = '<div class="muted" style="padding:16px 10px">' + esc(empty) + "</div>"; return; }
    var sortKey = null, asc = true;
    function render() {
      var rows = allRows.slice();
      if (sortKey) {
        rows.sort(function (a, b) {
          var x = a[sortKey], y = b[sortKey];
          if (x == null) return 1; if (y == null) return -1;
          return (x < y ? -1 : x > y ? 1 : 0) * (asc ? 1 : -1);
        });
      }
      t.innerHTML = "<tr>" + columns.map(function (c) {
        return '<th class="' + c.kind + '" data-k="' + c.key + '">' + esc(c.label) +
          (sortKey === c.key ? (asc ? " \\u25B2" : " \\u25BC") : "") + "</th>";
      }).join("") + "</tr>" + rows.map(function (r) {
        return "<tr>" + columns.map(function (c) {
          return '<td class="' + c.kind + (c.wrap ? " wrap" : "") + '">' + cell(r[c.key], c.kind) + "</td>";
        }).join("") + "</tr>";
      }).join("");
      Array.prototype.forEach.call(t.querySelectorAll("th"), function (th) {
        th.onclick = function () { var k = th.getAttribute("data-k"); asc = sortKey === k ? !asc : true; sortKey = k; render(); };
      });
    }
    render();
  }
"""

_TABLE_CSS = """
  #cards { display: flex; flex-wrap: wrap; gap: 8px; padding: 8px 10px 4px; }
  .card { background: __CARD__; border-radius: 6px; padding: 6px 10px; min-width: 90px; }
  .card .l { color: __MUTED__; font-size: 11px; }
  .card .v { font-size: 15px; font-weight: 600; }
  table { border-collapse: collapse; width: 100%; }
  th, td { padding: 3px 8px; white-space: nowrap; text-align: right; border-bottom: 1px solid __GRID__; }
  th { position: sticky; top: 0; background: __BG__; color: __MUTED__; font-weight: 500; cursor: pointer;
       user-select: none; }
  th.text, td.text, th.date, td.date, th.status, td.status, th.side, td.side { text-align: left; }
  td.wrap { white-space: normal; min-width: 220px; }
  .dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 5px; }
"""


# ----------------------------------------------------------------------------------------------
# Table (market overview, portfolio, data health)
# ----------------------------------------------------------------------------------------------

def table_page(title: str, cards: list[dict], columns: list[dict], rows: list[dict], note: str,
               theme: str, empty_text: str = "Nothing to show.") -> str:
    """
    cards:   [{label, value, kind}]   kind: text | num | qty | pct | money | status
    columns: [{key, label, kind}]     kind: text | num | qty | pct | money | date | status | bool | side
    rows:    [{key: value}]
    """
    return _fill(_TABLE_PAGE, theme, title,
                 {"title": title, "cards": cards, "columns": columns, "rows": rows, "note": note,
                  "empty": empty_text, "status_colors": STATUS_COLORS}, library=False)


_TABLE_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>__TITLE__</title>
<style>""" + _BASE_CSS + """
  body { overflow: auto; }""" + _TABLE_CSS + """
  #note { padding: 4px 10px 8px; }
</style></head>
<body>
<div id="cards"></div>
<table id="t"></table>
<div id="note" class="note"></div>
<script>
(function () {
  var D = __DATA__;
  """ + _TABLE_JS + """
  renderCards(document.getElementById("cards"), D.cards);
  document.getElementById("note").textContent = D.note || "";
  renderTable(document.getElementById("t"), D.columns, D.rows, D.empty);
})();
</script></body></html>
"""

# ----------------------------------------------------------------------------------------------
# Chart + table (portfolio value history, one stock's trades)
# ----------------------------------------------------------------------------------------------

def chart_table_page(title: str, cards: list[dict], series: list[dict], markers: list[dict],
                     columns: list[dict], rows: list[dict], note: str, theme: str,
                     empty_text: str = "Nothing to show.", table_height: int = 38) -> str:
    """
    series:  [{kind: candles | line | histogram, label, color, pane (0 = main), points, step, dashed, money}]
             points: candles {time, open, high, low, close}; others {time, value[, color]}
    markers: Lightweight Charts markers, drawn on the first series
    table_height: share of the page (%) for the table below the chart
    """
    return _fill(_CHART_TABLE_PAGE, theme, title,
                 {"title": title, "cards": cards, "series": series, "markers": markers, "columns": columns,
                  "rows": rows, "note": note, "empty": empty_text, "status_colors": STATUS_COLORS,
                  "table_height": table_height}, library=True)


_CHART_TABLE_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>__TITLE__</title>
<style>""" + _BASE_CSS + _TABLE_CSS + """
  body { display: flex; flex-direction: column; overflow: hidden; }
  #cards { flex: 0 0 auto; }
  #chart { position: relative; flex: 1 1 auto; min-height: 140px; }
  #legend { position: absolute; top: 6px; left: 10px; z-index: 3; pointer-events: none; }
  #legend .name { font-weight: 600; font-size: 13px; }
  #below { flex: 0 0 auto; overflow: auto; border-top: 1px solid __GRID__; }
  #note { padding: 3px 10px 6px; }
</style></head>
<body>
<div id="cards"></div>
<div id="chart"><div id="legend"></div></div>
<div id="below"><table id="t"></table></div>
<div id="note" class="note"></div>
<script>__LIBRARY__</script>
<script>
(function () {
  var D = __DATA__;
  """ + _TABLE_JS + """
  renderCards(document.getElementById("cards"), D.cards);
  document.getElementById("note").textContent = D.note || "";
  var below = document.getElementById("below");
  below.style.maxHeight = D.table_height + "%";
  if (D.columns.length) { renderTable(document.getElementById("t"), D.columns, D.rows, D.empty); }
  else { below.style.display = "none"; }
  var box = document.getElementById("chart");
  var hasData = D.series.some(function (s) { return s.points.length; });
  if (!hasData) {
    var e = document.createElement("div"); e.id = "empty"; e.textContent = D.empty;
    box.appendChild(e); return;
  }
  var LC = window.LightweightCharts;
  var chart = LC.createChart(box, { autoSize: true,
    layout: { background: { type: "solid", color: D.colors.bg }, textColor: D.colors.fg,
              panes: { separatorColor: D.colors.grid } },
    grid: { vertLines: { color: D.colors.grid }, horzLines: { color: D.colors.grid } },
    rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false },
    crosshair: { mode: LC.CrosshairMode.Normal } });
  var made = D.series.map(function (s) {
    var api;
    if (s.kind === "candles") {
      api = chart.addSeries(LC.CandlestickSeries, { upColor: D.up, downColor: D.down, wickUpColor: D.up,
        wickDownColor: D.down, borderVisible: false, priceLineVisible: false }, s.pane || 0);
    } else if (s.kind === "histogram") {
      api = chart.addSeries(LC.HistogramSeries, { color: s.color, priceLineVisible: false,
        lastValueVisible: false }, s.pane || 0);
    } else {
      api = chart.addSeries(LC.LineSeries, { color: s.color, lineWidth: 2, priceLineVisible: false,
        lastValueVisible: !s.dashed, crosshairMarkerVisible: true,
        lineType: s.step ? LC.LineType.WithSteps : LC.LineType.Simple,
        lineStyle: s.dashed ? LC.LineStyle.Dashed : LC.LineStyle.Solid }, s.pane || 0);
    }
    api.setData(s.points);
    return { s: s, api: api };
  });
  if (D.markers.length && LC.createSeriesMarkers) { LC.createSeriesMarkers(made[0].api, D.markers); }
  try {
    var panes = chart.panes();
    for (var i = 1; i < panes.length; i++) { panes[i].setHeight(80); }
  } catch (err) {}
  chart.timeScale().fitContent();
  var legend = document.getElementById("legend");
  function fmt(x, money) { return x == null ? "-" : Number(x).toLocaleString(undefined,
    { maximumFractionDigits: money ? 0 : 2 }); }
  function show(p) {
    var time = p && p.time ? p.time : null;
    legend.innerHTML = '<span class="name">' + esc(D.title) + "</span>" +
      (time ? ' <span class="muted">' + time + "</span>" : "") +
      made.map(function (m) {
        var d = p && p.seriesData ? p.seriesData.get(m.api) : null;
        if (!d && !time && m.s.kind !== "histogram") { d = m.s.points[m.s.points.length - 1]; }
        if (!d) { return ""; }
        var v = m.s.kind === "candles" ? d.close : d.value;
        return '<br><span style="color:' + (m.s.kind === "candles" ? D.colors.fg : m.s.color) + '">' +
          esc(m.s.label) + " " + fmt(v, m.s.money) + "</span>";
      }).join("");
  }
  show(null);
  chart.subscribeCrosshairMove(show);
})();
</script></body></html>
"""

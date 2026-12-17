# ADR-016: FINOS Workspace as the Dashboard Shell (Trial), Fed by Our API as a Data Backend

**Date:** 2026-12-17
**Status:** Accepted for trial. If the trial fails, the plan in ADR-006 (Next.js + React) and ADR-009
(react-grid-layout) applies again. Research: `docs/dashboard-options-research.md`.

## Context
- The dashboard UI (`apps/web/`) was never started; only a README exists. Dashboards are the next need after the data
  sync, and the owner wants to start trading soon.
- We compared popular open-source projects against `docs/dashboard-requirements.md`:
  - Ghostfolio, Wealthfolio, Sure, Portfolio Performance, OpenBB, Fincept Terminal;
  - the building blocks Lightweight Charts, react-grid-layout, Perspective, QuantStats.

  Findings:
  - **No complete app fits.** The portfolio trackers keep their own (Yahoo) price store, have no backtest views and no
    user-built dashboards. They are AGPL, so reusing their code in an online app would oblige us to publish ours.
  - **The OpenBB Workspace source** (Apache-2.0, released and archived in Oct 2026) depends on paid or proprietary
    parts:
    - AG Grid / AG Charts Enterprise, whose embedded licence key belongs to OpenBB and expired in Oct 2025;
    - TradingView Advanced Charts, which is not included;
    - Highcharts;
    - OpenBB's cloud: payments, tracking, sign-in, AI service.
  - **FINOS Workspace** (`finos-labs/finos-workspace`, Apache-2.0) continues OpenBB Workspace under FINOS with every
    paid part removed. It is active (daily commits) but early (FINOS Labs stage, few stars). Self-hosted with Docker.
    React + react-grid-layout.
    - **Built in:** dashboards, linked widget parameters, multi-user, roles, two-factor sign-in, sharing, an AI
      agent, and connections to our own "data backends" (`widgets.json`).
    - **Not built in:** charts and tables. Plugins add them (Plotly, Perspective, AG Grid), or a backend serves an
      HTML widget.

## Decision
- **Trial FINOS Workspace as the dashboard shell.** It runs unchanged, as its own app, from a clone kept **outside**
  this repo (`TradingApp/finos-workspace/` beside `finance-trading-app/`). We do not copy modules out of it: its
  parts depend heavily on each other, and the reusable library inside (react-grid-layout) can be installed directly.
- **Our API is a FINOS "data backend".** `apps/api/app/api/routes/workspace.py` serves:
  - `/widgets.json`;
  - `/apps.json`;
  - parameter options;
  - one endpoint per widget.

  It is mounted in the main API under `/workspace`, and runs alone through `app/workspace_backend.py` (no Redis or
  Postgres needed). An optional `WORKSPACE_BACKEND_KEY` makes callers send an `X-Workspace-Key` header.
- **Chart widgets are HTML widgets drawn with TradingView Lightweight Charts** (ADR-007):
  - The library (5.4.0, Apache-2.0) is bundled unchanged in `apps/api/app/static/vendor/lightweight-charts/` and
    inlined into the page, so it works offline and within the Workspace's script policy. This needs
    `ALLOW_HTML_JS_EXECUTION=true` on the FINOS web container.
  - Each chart widget also answers `raw=true` with its rows, so the AI agent can read it.
  - A dedicated Lightweight Charts plugin may replace the HTML approach later.
- **Indicators and metrics stay in our Python "brain"** (`app/lib/indicators.py`, later QuantStats-style metrics).
  The shell only displays them (ADR-002).
- **First widget:** Price chart (daily candles, SMA 50/200, EMA 20, volume, 1M–All periods).
  - Next: comparison (indexed to 100, holiday rules), market overview table, rolling metrics, then a dashboard
    template in `apps.json`.
- **Docker runs on the home laptop only.** The work laptop prepares code and runs non-Docker tests.
  Setup: `docs/finos-workspace-setup.md`.

### Update 2026-12-17: five widgets and a dashboard template
- **Widgets:** price chart (now with Adjust and event markers), comparison chart, market overview, portfolio
  overview, data health.
- **Template:** `apps.json` offers a "Trading App" dashboard with Markets, Portfolio and Data tabs.
- **Shared code:** pages in `app/lib/workspace_pages.py`; calculations in `app/lib/market_stats.py`,
  `app/lib/sync_health.py`, `app/lib/portfolio_view.py`; price adjustment in ADR-017.
- **Portfolio access:** the portfolio widget requires `WORKSPACE_BACKEND_KEY` and the `X-Workspace-User` header that
  FINOS's server adds.

### Update 2026-12-17 (later): portfolio history widgets
- Three more widgets on the Portfolio tab: **Portfolio value over time**, **Stock trades** (price with buy/sell
  arrows, average cost, shares held) and **Trades**. They are worked out from the trade history of ADR-018.
- New page type `chart_table_page` (summary figures + multi-pane chart + sortable table) in `workspace_pages.py`.
- All portfolio widgets share one access check (key + signed-in email + owned portfolio).

## Consequences
- **Gains:**
  - Dashboards, layouts, users and sharing arrive without building a frontend.
  - Our code stays the brain (data, calculations, widgets as API endpoints), so the work carries over if the shell
    changes.
- **Updating** FINOS Workspace is a `git pull` / new image tag in its own folder; our repo is untouched.
- **Risks:**
  - The project is young and may change its widget contract or stall.
  - It is desktop-browser first, with no phone layout yet.
  - Its admin and AI parts are much larger than we need.
- **Fallback path:**
  - ADR-006/009 stay valid. The same API widgets can be shown by our own Next.js app.
  - The chart page logic can move into a React component.
- **Open:** Angular + gridstack listed in `apps/web/package.json` conflicts with ADR-006/009. Settle it when the trial
  ends.
- **Licences:**
  - Lightweight Charts (Apache-2.0): keep its LICENSE file and the TradingView attribution logo on charts.
  - FINOS Workspace (Apache-2.0): we don't distribute it.

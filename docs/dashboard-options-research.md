# Dashboard options: GitHub projects compared with our requirements

Researched 2026-12-17. Star counts and "last updated" dates were read straight from GitHub that day.
Requirements compared against: `docs/dashboard-requirements.md` and `docs/requirements-current-state.md`.

## 1. Short answer

- **No ready-made project covers our needs.** The popular portfolio apps (Ghostfolio, Wealthfolio, Sure, Portfolio Performance):
  - track holdings well;
  - bring their own price storage (mostly Yahoo prices);
  - can't read our Nautilus catalog, can't show backtests, and can't let us build our own dashboards;
  - use the AGPL licence, so copying their code into our app would oblige us to publish our app's code if it goes online.
- **Use the best building blocks instead**, keeping the plan already in our decision records:
  - TradingView **Lightweight Charts** for charts: 18.3k stars, Apache licence, free to use.
  - **react-grid-layout** for the drag-and-drop dashboard grid: 22.5k stars, MIT licence.
  - Our own Python "brain" for the calculations, borrowing proven formulas from **QuantStats** (8k stars).
- **Borrow ideas, not code**, from the apps: Ghostfolio and Wealthfolio for portfolio screens, OpenBB for the widget catalogue.
- **For an early dashboard**, there are two cheap "stand-in skins" while the real web app is built:
  - a Streamlit page on top of our API (days of work);
  - OpenBB Workspace, connected to our API as a "custom backend" (it shows our own widgets in its grid). Its source is now Apache-2.0, so we could also self-host and change it, at the cost of adopting a large, archived codebase.
- **Tick-by-tick data later:** nothing in this choice blocks it. Nautilus already stores ticks, and Lightweight Charts can update a candle live. For a fast-moving table of ticks, **Perspective** (12k stars) is the specialist tool.

## 2. What we are looking for (from our requirement docs)

| Area | What we want |
|---|---|
| Portfolio dashboards | Several brokers and currencies. Equity, cash, profit/loss (realised and unrealised). Time-weighted and money-weighted returns. Benchmark against SPX, NIFTY, STOXX. Live, demo, paper and custom sub-portfolios. |
| General stock dashboards | Market overview (indices, heatmap). Single-stock analysis: candles, indicators (SMA, EMA, WMA, Bollinger, RSI, MACD, ATR). Dividend, split, earnings and trade markers. User notes and trend lines. |
| Comparison dashboards | Several stocks/indices on one chart, 5-year curves, stock vs index, side-by-side metrics (growth per year, volatility, drawdown). |
| Cross-market comparison | Stocks from different time zones and exchanges, whose trading days differ (holidays, weekends) — see section 6. |
| Strategy / backtest dashboards | Equity curve, drawdown, CAGR, Sharpe, Sortino, max drawdown, hit rate, trade list. Compare strategies. |
| Dashboard builder | Create, save, edit and delete dashboards; drag, resize, full screen; one symbol/time choice updates all widgets; 1D…All time buttons. |
| Platform | Many users with strict separation; web + phone; user's time zone and currency; chart loads under ~0.8 s. |
| Later | Live updates, alerts, news, trading, 1-hour/4-hour bars, then tick-by-tick. |

## 3. The projects compared

### 3a. Complete apps (portfolio trackers / terminals)

| Project | Stars | Updated | Licence | Built with | What it is |
|---|---|---|---|---|---|
| [OpenBB](https://github.com/openbq-org/OpenBB) (now "Open Data Platform") | 76.4k | Nov 2026 | Apache-2.0 (GitHub shows "unknown" because a copyright line sits above the licence text) | Python | Data-connection toolkit (100+ data sources), Python + REST API. |
| [OpenBB Workspace](https://github.com/OpenBB-finance/workspace) (source code) | small (new) | Oct 2026, **archived** | Apache-2.0 | React + FastAPI | The dashboard screen, its server, Excel add-in, "OpenBB Lite" Docker package. Opened up in late 2026; future care going to FINOS (copy at `openbq-org/finos-workspace`). Free to change and keep private; can't use the OpenBB name/logo. Upkeep is uncertain. |
| [Sure](https://github.com/we-promise/sure) (community fork of Maybe, which has 54k stars and was archived in 2025) | 19.6k | Dec 2026 | AGPL | Ruby on Rails | Personal finance: net worth, budgets, accounts. Light on investing. |
| [Fincept Terminal](https://github.com/Fincept-Corporation/FinceptTerminal) | 34.8k | Dec 2026 | AGPL (paid edition too) | C++ / Qt desktop | "Bloomberg-style" desktop terminal: analytics, AI agents, broker trading. Desktop only, so it can't serve our web/phone dashboards. |
| [Wealthfolio](https://github.com/wealthfolio/wealthfolio) | 10.0k | Dec 2026 | AGPL | Rust + React | Private, local-first portfolio tracker. Desktop, phone and self-hosted web. |
| [Ghostfolio](https://github.com/ghostfolio/ghostfolio) | 9.9k | Dec 2026 | AGPL | Angular + NestJS + Postgres + Redis | Web portfolio tracker, multi-user, phone-friendly. |
| [Portfolio Performance](https://github.com/portfolio-performance/portfolio) | 4.2k | Dec 2026 | EPL | Java desktop | Very accurate performance maths (time- and money-weighted), IBKR statement import, trading calendars. Desktop only. |

### 3b. Building blocks (what our own app would be made from)

| Project | Stars | Licence | Role for us |
|---|---|---|---|
| [Lightweight Charts](https://github.com/tradingview/lightweight-charts) | 18.3k | Apache | Our chosen chart (ADR-007). v5 adds several panes per chart, has an "indexed to 100" and a percentage scale for comparisons, and live updates. **No built-in indicators or drawing tools**: we compute indicators ourselves, and drawings need plugins. |
| [KLineChart](https://github.com/klinecharts/KLineChart) | 4.4k | Apache | Alternative chart with **built-in indicators and drawing tools** (trend lines, notes). Worth keeping in mind if drawing tools become a big need; our adapter layer makes switching possible. |
| [react-grid-layout](https://github.com/react-grid-layout/react-grid-layout) | 22.5k | MIT | Drag/resize dashboard grid for React (ADR-009). |
| [gridstack.js](https://github.com/gridstack/gridstack.js) | 9.3k | MIT | Same job, works with Angular or plain JS (it's what `apps/web/package.json` lists). |
| [Perspective](https://github.com/perspective-dev/perspective) | 12.1k | Apache | Streaming tables, pivots and charts that keep up with very fast data. The right tool for a future **tick-by-tick** blotter or a live portfolio table. |
| [QuantStats](https://github.com/ranaroussi/quantstats) | 8.0k | Apache | Python performance maths: Sharpe, Sortino, drawdowns, monthly-returns heatmap, rolling stats, tear-sheets, Monte Carlo. Use it, or copy its formulas, in our "brain". |
| [vectorbt](https://github.com/polakowo/vectorbt) | 10.2k | Custom (Commons Clause) | Fast what-if backtests with charts. Overlaps Nautilus, so this is optional. |
| [Riskfolio-Lib](https://github.com/dcajasn/Riskfolio-Lib) | 4.7k | BSD | Portfolio optimisation and risk reports, for later. |
| [Streamlit](https://github.com/streamlit/streamlit) / [Dash](https://github.com/plotly/dash) | 46.8k / 24.5k | Apache / MIT | Quick Python dashboards. Good for a personal stand-in, weak for multi-user apps and phones. |
| [Grafana](https://github.com/grafana/grafana) / [Superset](https://github.com/apache/superset) | 78.6k / 76.0k | AGPL / Apache | General charting tools. Fine for "health" dashboards (did the nightly sync run?), poor for candles and portfolios. |

## 4. Feature comparison against our requirements

✅ has it · 🟡 partly / with work · ❌ no

| Requirement | Ghostfolio | Wealthfolio | OpenBB (+Workspace) | Portfolio Perf. | Our own build (LWC + grid + Python) |
|---|---|---|---|---|---|
| Reads our Nautilus/IBKR price data | 🟡 manual price entry only | 🟡 not documented | ✅ Workspace shows widgets from any API we write | ❌ | ✅ already done (`bar_reader.py`) |
| Several brokers and accounts | ✅ | ✅ (paid auto-sync of 30+ brokers) | ❌ | ✅ (IBKR import) | 🟡 tables exist, screens to build |
| Several currencies | 🟡 base currency fixed at install | ✅ | 🟡 | ✅ | 🟡 to build |
| Time-weighted return | 🟡 uses its own "return on average investment" | ✅ | ❌ | ✅ | 🟡 to build (QuantStats helps) |
| Money-weighted return (IRR) | ❌ | ✅ | ❌ | ✅ | 🟡 to build |
| Benchmark comparison | ✅ | ✅ | ✅ | ✅ | ✅ index bars already in catalog |
| Paper / demo / sub-portfolios | 🟡 accounts only | 🟡 profiles | ❌ | ✅ | 🟡 planned |
| Candles + indicators | ❌ line charts only | ❌ | ✅ | 🟡 | ✅ |
| Dividend/split/earnings markers | ❌ | ❌ | 🟡 | 🟡 | 🟡 events already in Postgres |
| Multi-stock comparison chart | ❌ | ❌ | ✅ | ✅ | ✅ (indexed-to-100 scale) |
| Cross-market, different trading days | ❌ | ❌ | 🟡 | 🟡 (has trading calendars) | 🟡 to build (section 6) |
| Backtest / strategy dashboards | ❌ | ❌ | ❌ | ❌ | ✅ Nautilus results |
| User-built dashboards (drag/resize) | ❌ fixed screens | 🟡 add-ons | ✅ | ❌ | ✅ (ADR-009) |
| Multi-user, strict separation | ✅ | ❌ single user | ✅ (hosted) | ❌ | ✅ (ADR-010) |
| Phone | ✅ installable web app | ✅ apps | 🟡 | ❌ | 🟡 responsive web |
| Live / tick-ready | ❌ | ❌ | 🟡 | ❌ | ✅ (WebSocket + Redis already designed) |
| Licence lets us reuse code freely | ❌ AGPL | ❌ AGPL | ✅ Apache-2.0 (but repo archived) | 🟡 EPL | ✅ |

## 5. "Modules": what we plan vs what these projects offer

**In our requirements**
1. Market data (done: daily bars; later 1h/4h, ticks).
2. Market overview (indices, heatmap).
3. Single-stock analysis (candles, indicators, events, notes).
4. Comparison (stocks, indices, cross-market).
5. Portfolio and performance (multi-broker, multi-currency, returns, benchmarks).
6. Backtests and strategies (results, compare).
7. Dashboard builder (layouts, widgets, linked symbol/time).
8. Alerts.
9. News and events.
10. Trading execution (IBKR, pending).
11. Users and personal settings.

**Offered by the projects but not in our requirements.** My view on each:

| Module | Where it's offered | Worth adding? |
|---|---|---|
| Portfolio risk check ("X-ray": too much in one stock, sector or currency) | Ghostfolio | **Yes, cheap**: rules over holdings we already have. |
| Allocation targets and rebalancing plan | Wealthfolio | **Yes, later**: useful once trading. |
| Dividend income calendar and forecast | Ghostfolio, Wealthfolio, Sage | **Yes**: dividends are already in Postgres. |
| Cost-basis methods (FIFO, average, etc.) and tax lots | Wealthfolio, Portfolio Performance | **Yes for real P&L**, especially for tax. |
| Monthly-returns heatmap, rolling Sharpe/volatility, tear-sheet report | QuantStats | **Yes**: almost free with QuantStats. |
| Monte Carlo "what could happen" simulation | QuantStats, Wealthfolio (goals) | Later. |
| Watchlists and stock screener | OpenBB, Fincept | **Yes**: a watchlist is basic for trading. |
| Fundamentals (earnings, valuation, DCF) | OpenBB, Fincept | Later. Needs a data source we don't have yet. |
| Economic calendar and macro data | OpenBB, Fincept | Later (fits "News & Events"). |
| Portfolio optimisation | Riskfolio-Lib, Fincept | Later. |
| AI assistant / MCP connection to Claude | Ghostfolio, Wealthfolio, OpenBB | Optional, nice to have. |
| Net worth, budgets, goals/FIRE | Sure, Wealthfolio | No: outside a trading app. |
| Import broker statements (IBKR Flex, CSV) | Portfolio Performance, Ghostfolio | **Yes**: quickest way to load real trades before live wiring is done. |

## 6. Comparing stocks across time zones and different trading days

The problem: the US, India and Europe have different holidays and different hours, so their daily bars don't line up one-to-one.

How the good tools handle it, and how we should:

1. **Use local trading dates.** Each daily bar is labelled with its own exchange's trading date. Our catalog already does this (bar time = trading date 00:00 UTC). Never shift a daily bar by time zone, or Monday's close can appear on Sunday.
2. **Pick a join rule, shown as a switch on the comparison widget:**
   - *Common days only*: keep only dates where all markets traded. Best for correlation and day-by-day return comparison.
   - *All days, carry forward*: on a holiday, repeat the market's last close. Best for growth curves (indexed to 100), so a line doesn't break on a holiday.
3. **Start every line at 100 on the same start date.** If one market was closed that day, use its last close on or before it. Lightweight Charts has an "indexed to 100" scale built in.
4. **Currency switch**: local currency, or converted to your base currency using that day's exchange rate. This needs daily FX rates, which IBKR provides as IDEALPRO forex bars and the Nautilus sync could add.
5. **Time-zone lag option for correlation.** Tokyo and Mumbai close before New York opens, so a US move on day T often shows up in Asia on day T+1. A "compare with next day" option gives a fair correlation.
6. **Show the gap**: mark days when only one market traded (a faint marker or a footnote) so a carried-forward flat line isn't mistaken for "no change".
7. **Calendars**: the `exchange_calendars` package (already installed for the workers) knows NYSE, NSE (India), LSE, XETRA, TSE and others, so we can tell a missing bar from a holiday.

Data note: today the catalog has only US stocks and US indices. Comparing with NIFTY or STOXX needs those instruments added to `config/nautilus_sync.yaml`, and possibly extra IBKR market-data subscriptions.

## 7. Being ready for tick-by-tick later

- **Storage:** Nautilus's catalog already stores ticks (quote and trade ticks) next to bars, and its IB adapter can stream them. No change of storage is needed.
- **Charts:** Lightweight Charts updates the last candle live. Our API should send time as a full timestamp (not just a date) everywhere, which it already does.
- **Fast tables:** add Perspective for a tick blotter or live positions table when needed.
- **Plumbing:** the WebSocket + Redis channels in `docs/architecture.md` (`prices:{SYM}:{EXCH}`) are the right shape. Group ticks into 1-second batches before sending them to browsers.
- **Cost:** IBKR charges more for real-time feeds than for the delayed/daily data used now.

## 8. Suggested path

1. **Now (start trading soon):** a personal stand-in dashboard on top of our existing API:
   - single stock + indicators + event markers;
   - comparison (indexed to 100, with the two join rules from section 6);
   - market overview of our ~213 instruments;
   - a portfolio page fed by an IBKR statement import.

   Streamlit is the fastest way to build this; OpenBB Workspace is the alternative if its free tier allows custom backends.
2. **Next:** the real web app as planned (React + Lightweight Charts + react-grid-layout), reusing the same API, so the stand-in work isn't wasted.
3. **Borrow:** Ghostfolio's risk checks and dividend views; Wealthfolio's return maths and rebalancing; QuantStats' report pages.
4. **Later:** 1h/4h bars, live prices, ticks (Perspective), fundamentals, optimisation.

## 9. OpenBB Workspace code check (2026-12-17)

Both versions are downloaded **outside our repo**, as siblings of `finance-trading-app`:
- `ClaudePersonal\TradingApp\openbb-workspace-snapshot\`: OpenBB's original code. A single snapshot commit, archived Oct 2026, about 420k lines.
- `ClaudePersonal\TradingApp\finos-workspace\`: the FINOS continuation (`finos-labs/finos-workspace`). Active, with commits daily; about 185k lines; 39 stars; FINOS "Labs" (early) stage.

**OpenBB original snapshot: not usable as is.** Apache-2.0 covers its own code, but it depends on paid or proprietary parts:
- AG Grid Enterprise and AG Charts Enterprise draw all its tables and most charts. The licence key in the code is OpenBB's own ("granted to OpenBB-Pro only") and expired on 26 Oct 2025. We would have to buy our own licence.
- TradingView Advanced Charts, its main stock chart, is proprietary and not included (its `NOTICE` file says so).
- Highcharts needs a paid licence for anything beyond personal, non-commercial use.
- It is wired to OpenBB's cloud: payments, PostHog usage tracking, Okta/Azure/Google sign-in, OpenBB's AI service.

**FINOS Workspace: clean and usable.**
- Every paid part has been removed, and all dependencies are open licences (it ships a list of them).
- Runs on your own server with Docker (`finos/workspace-backend`, `finos/workspace-web` images).
- Built with React and react-grid-layout: the same choices as our ADR-006/009.

How it fits our requirements:

| Requirement | FINOS Workspace |
|---|---|
| Create/save/arrange dashboards, drag, resize, folders, export | ✅ built in |
| One symbol/date choice moves several widgets | ✅ "linked parameters" (groups) |
| Our own data | ✅ our FastAPI adds a `widgets.json` + endpoints ("data backend") |
| Multi-user, roles, per-role data access, two-factor, Google/Microsoft/Okta sign-in | ✅ (each user's own portfolios are still filtered by our API, which receives the signed-in user) |
| Candles, indicators, event markers | ❌ not built in. Options: the free Plotly plugin, or **we write a Lightweight Charts plugin** from their template. |
| Tables | ✅ free Perspective plugin (the AG Grid plugin is paid) |
| Live prices / tick-ready | ✅ Perspective streaming and WebSocket plugins |
| AI agent over dashboards, MCP | ✅ bonus (bring your own model key) |
| Phone | 🟡 no sign of a phone-friendly layout; desktop browser first |
| Backtests, portfolio maths, cross-market comparison | Our API supplies them as widgets (the "brain" stays ours) |

**How to use it.** Don't copy modules out of it: its parts depend heavily on each other, and the one reusable library inside (react-grid-layout) we can install directly. Instead:
1. Run FINOS Workspace **unchanged** with Docker, as a separate app.
2. Add `widgets.json` and widget endpoints to our FastAPI (charts, tables, metrics from the catalog and Postgres).
3. Write one plugin: Lightweight Charts for candles, indicators, event markers and indexed-to-100 comparisons.
4. Update it by pulling new FINOS releases. Our code never mixes with theirs.

**Risks:**
- Early-stage project with a small community.
- Its admin and AI parts are much bigger than we need.
- If it stalls, our API widgets and chart code still work in our own web app later. This is the Brain/Skin split from ADR-002.

## Open questions

- Which non-US markets do you want to compare against (India NIFTY/NSE stocks, Europe STOXX, others)?
- React or Angular for the web app? ADR-006/009 say React + react-grid-layout, but `apps/web/package.json` lists Angular + gridstack.
- Portfolios: IBKR only, or also other brokers (e.g. Indian brokers)? This decides how trades get imported.
- Stand-in dashboard: Streamlit, OpenBB Workspace, or go straight to the real web app?

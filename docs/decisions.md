# Initial Technical Decisions

## Why FastAPI for backend
- First-class async support for WebSockets and streaming.
- Python ecosystem alignment with data/trading services.

## Why Angular for frontend *(superseded by ADR-006: Next.js + React)*
- Strong structure for large apps, typed TS architecture.
- Good fit for enterprise-style multi-user dashboard product evolution.

## Why Postgres + Parquet *(price bars superseded by ADR-013: Nautilus catalog)*
- Postgres: relational data, user state, app metadata, controls.
- Parquet: efficient columnar storage for time-series history.

## Why Redis for live updates
- Lightweight pub/sub bridge for event-driven dashboard refresh.
- Supports decoupling between ingestion/trading and UI streaming.

## Why isolate NautilusTrader
- Clean separation between trading runtime and web/API concerns.
- Easier environment controls for backtest/paper/live.

## Decision log

Every decision after the initial ones is recorded as an ADR in `docs/adr/`.

| ADR | Date | Decision |
|---|---|---|
| 001 | — | Tiered price storage: Postgres hot + Parquet cold *(price bars superseded by 013)* |
| 002 | — | Brain vs. skin: keep data/logic independent of the UI framework |
| 003 | — | DuckDB for job metadata and Parquet queries *(price bars superseded by 013)* |
| 004 | — | FastAPI backend |
| 005 | — | JWT authentication |
| 006 | — | Next.js + React frontend (replaces Angular) |
| 007 | — | TradingView Lightweight Charts behind an adapter |
| 008 | — | ARQ async job queue |
| 009 | — | react-grid-layout for dashboards |
| 010 | — | Postgres per-user data isolation |
| 011 | — | Deployment infrastructure |
| 012 | 2026-12-16 | Market data sync through the NautilusTrader IB adapter and IB Gateway (replaces the Client Portal Gateway sync) |
| 013 | 2026-12-16 | NautilusTrader ParquetDataCatalog stores all daily bars |
| 014 | 2026-12-16 | One sync loop, priority stocks first, nightly run on Nautilus's clock |
| 015 | 2026-12-16 | Data quality: 3-day overlap check, trading-calendar gap check, Yahoo fallback only for IB-missing days |
| 016 | 2026-12-17 | Trial FINOS Workspace as the dashboard shell; our API serves its widgets (first: Lightweight Charts price chart) |
| 017 | 2026-12-17 | Split/dividend adjustment at read time (only where stored prices jump); corporate events fetched after every nightly sync |
| 018 | 2026-12-17 | Trade history table fed by broker imports (IBKR Flex + live positions via NautilusTrader, eToro statements); portfolios worked out from it |
| 019 | 2026-12-17 | Latest traded price for widgets: IBKR snapshot first, Yahoo as backup; widget requests go ahead of the sync |
| 020 | 2026-12-18 | Indian stocks: history from NSE's public archive of daily files, newest days from Yahoo each night; same catalog, INR, adjusted at read time |
| 021 | 2026-12-18 | Free live-price chain: IBKR, Alpaca, Finnhub, Yahoo, then a Google Sheet (GOOGLEFINANCE) as last backup |
| 022 | 2026-12-18 | Spot gold (IBKR, backup gold-api.com) and dollar-rupee (Fed, Yahoo, ECB) stored daily in the catalog |
| 023 | 2026-12-18 | Double-entry money ledger (own Postgres tables, Beancount's rules, people kept apart) and the real return as XIRR of the money from the banks |

### Smaller decisions (2026-12-16)
- Daily bars only, unadjusted, regular trading hours; only the instruments listed in `config/nautilus_sync.yaml`.
- IB Gateway over TWS; TWS uninstalled. Gateway logged in to the live account because paper trading is not enabled;
  the sync only reads data.
- History reaches back as far as IB has it (start year 1970), not just 2000.
- KHC is listed on NYSE at IB; the Dow index is `INDU` with IB local symbol `DJI` on CME (`^DJI.CME`).
- EA and WBD were delisted in 2026, PSKY is not found, AGPXX is a money market fund: all unresolved at IB; left in the
  list pending the owner's decision.
- Gap filling uses Yahoo only, never the old Client Portal data.

### Smaller decisions (2026-12-17)
- The old Client Portal sync was removed: `apps/workers/market_data/`, the backfill / daily refresh / retry /
  validate / split-adjust / archive jobs, `config/market_data.*.yaml`, `apps/trading/data_import/`, the Postgres
  `market_data.daily_bars` table and the April 2026 logs. ADR-001 and ADR-003 stay as history.
- The API reads bars from the Nautilus catalog (`app/lib/bar_reader.py`). The worker jobs that stay
  (`precompute_metrics`, `fetch_events`) read the instrument list from `config/nautilus_sync.yaml`.
- No on-demand IBKR fetch from the API: the sync is the only catalog writer (Nautilus allows one writer).
  A new symbol is added to `config/nautilus_sync.yaml` and arrives with the next sync run.
- NautilusTrader 1.220.0 is no longer on PyPI; requirements files add Nautilus's own package index.
- Dashboards (see ADR-016 and `docs/dashboard-options-research.md`):
  - No complete open-source app is adopted. Ghostfolio, Wealthfolio, Sure and Fincept are AGPL and keep their own
    price stores. The OpenBB Workspace snapshot needs paid AG Grid/AG Charts and TradingView Advanced Charts.
  - Ideas are borrowed instead: portfolio risk checks, dividend calendar, cost-basis methods, QuantStats-style reports,
    watchlist, IBKR statement import.
  - Third-party code is cloned **beside** the repo (`TradingApp/finos-workspace/`,
    `TradingApp/openbb-workspace-snapshot/`), never inside it. Modules are not copied out of it.
- Comparing markets with different trading days (design, not built yet):
  - keep each bar on its exchange's local trading date;
  - offer "common days only" or "carry last close forward";
  - index every line to 100 on the same start date;
  - add a currency switch and a next-day option for correlation.
- Tick-by-tick data stays out of scope for now. Readiness: the Nautilus catalog can store ticks, the WebSocket/Redis
  channels are already designed, and Perspective is the candidate for fast live tables.
- Docker runs on the home laptop only (ADR-011 update). The FINOS data backend runs on the host next to the catalog.
- Dashboard widgets for FINOS Workspace (ADR-016):
  - price chart, comparison chart, market overview table, portfolio overview table, data health table;
  - a ready-made "Trading App" dashboard (`apps.json`) with Markets, Portfolio and Data tabs.
- The portfolio widget shows a user's positions only when `WORKSPACE_BACKEND_KEY` is set.
  - Reason: it trusts the `X-Workspace-User` email that FINOS's server adds (and overrides).
  - The email must match `users.email`; only that user's portfolios are read.
- Widgets read "the last N days" counted back from the newest stored day, not from today, so they still show the
  latest prices if the sync stops for a while.
- The stock list stays grouped by listing exchange, which is also how IBKR sells US data:
  - NASDAQ = Network C, NYSE = Network A, about USD 1.50/month each;
  - ETFs would go in an `ARCA` group (Network B);
  - a Yahoo check on 2026-12-17 confirmed all 205 Nasdaq and 6 NYSE symbols; there are no ETFs yet. AGPXX is a money
    market fund, not exchange traded.
- Portfolio dashboards (ADR-018):
  - the Portfolio tab shows the overview table, value over time, one stock's trades on its chart, and all trades;
  - average cost method; quantities on today's share basis after splits; cash dividends not counted yet;
  - IBKR history from Flex statements (the IB API only gives today's executions); IBKR current positions through
    NautilusTrader's IB client, used only as a check;
  - eToro from the account statement file (no API for personal accounts); short, leveraged and CFD positions skipped;
  - the nightly IBKR import is off until the Flex token and the owner's email are in `.env`.
- `CLAUDE.md` was added to the repo (copied from the agentmesh project, paths adapted). It asks for:
  - edit logs in `docs/edits/`;
  - the history log in `docs/evolution/project_evolution_challenges.md`;
  - ADRs here, plus updates to `docs/architecture.md`.

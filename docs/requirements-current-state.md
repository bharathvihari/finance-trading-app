# Finance Trading App Requirements (Current-State Aligned)

## 1. Product Goal
Build a personal-first finance trading platform that can scale to multi-user usage with personalized dashboards, strategy workflows, and live market/trading monitoring.

## 2. Data & Analytics (Already Implemented Baseline)
- Daily bars are synced through the NautilusTrader Interactive Brokers adapter via IB Gateway (ADR-012),
  code in `apps/trading/data_sync/`, config in `config/nautilus_sync.yaml`.
- Bars are stored in the NautilusTrader `ParquetDataCatalog` at `data/nautilus_catalog/` (ADR-013).
- One loop does the full history backfill and the nightly update, priority instruments first (ADR-014).
  A Nautilus-clock scheduler runs it at 22:00 New York on weekdays.
- Data quality: 3-day overlap consistency check, gap check against NYSE/NASDAQ trading calendars, and a Yahoo
  fallback, with provenance, for days IB does not have (ADR-015).
- Scope: daily bars only, for the instrument list in the config (~213 instruments: NASDAQ, NYSE, NDX/SPX/Dow indices).
- Runbook: `docs/data-sync/runbook.md`; loop explainer: `docs/data-sync/how-it-works.md`.
- The API (`apps/api/app/lib/bar_reader.py`) and the worker jobs read bars from the catalog. The earlier Client
  Portal Gateway pipeline and its Postgres/Parquet/DuckDB store were removed on 2026-12-17.
- Pending: split/dividend adjustment at read time (bars are stored unadjusted; splits and dividends are in
  Postgres `market_data.corporate_events`, filled weekly from Yahoo by `apps/workers/jobs/fetch_events.py`).
- Later: other bar sizes (1-hour, 4-hour) by adding bar specs to the sync; the API already maps `1h`/`4h`
  to `1-HOUR-LAST`/`4-HOUR-LAST`. IB limits how far back intraday history goes.

## 3. Dashboard Requirements (Partially Implemented / Pending UI)
- Multi-user personalized dashboards.
- Configurable widgets (ticker, duration, metrics like CAGR and timeline stats).
- Live/event-driven refresh for market and portfolio updates.
- Drag-and-drop widget layout on web dashboards.
- Internet-accessible dashboard app.
- 5-year curves and comparative asset/index views.

## 4. Trading Requirements (Partially Implemented / Pending Execution Layer)
- Historical data from IBKR flows through NautilusTrader (IB Gateway, socket API) into the Nautilus catalog,
  so backtests can read it directly.
- Live IBKR trading execution wiring is still pending.
- Strategy definition, deployment, order execution, and alerting must be completed.

## 5. Platform Requirements
- Postgres is the main application DB target (users, auth, dashboards, portfolios, strategy configs, alerts, backtest metadata).
- The NautilusTrader catalog (Parquet) is the only store for price bars; Postgres holds app data, corporate events
  and pre-computed metrics.
- Redis/event streaming for live UI updates is part of target architecture.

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
- Runbook: `docs/nautilus-data-sync.md`; loop explainer: `docs/nautilus-sync-how-it-works.md`.
- The earlier Client Portal Gateway pipeline (`apps/workers/jobs/backfill.py`, partitioned Parquet + DuckDB metadata)
  is no longer the data path.
- Pending: the API and dashboards still read bars from the old Postgres/Parquet store and need a catalog reader.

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
- The NautilusTrader catalog (Parquet) is the time-series layer for price bars; DuckDB may be used to query it.
- Redis/event streaming for live UI updates is part of target architecture.

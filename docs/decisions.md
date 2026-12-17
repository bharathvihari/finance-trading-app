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

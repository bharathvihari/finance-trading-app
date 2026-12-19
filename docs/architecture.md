# Architecture (Logical → Physical Mapping)

## Tech Stack

| Layer | Technology |
|---|---|
| Dashboard shell (trial) | FINOS Workspace, self-hosted, fed by our API as a data backend (ADR-016) |
| Frontend | Next.js 14 + React + TypeScript (on hold during the FINOS trial, ADR-006) |
| Charts | TradingView Lightweight Charts 5.4 (framework-agnostic adapter; bundled in FINOS HTML widgets) |
| Dashboard layout | react-grid-layout |
| Backend API | FastAPI (Python 3.12) |
| Auth | JWT — python-jose + passlib/bcrypt |
| App database | PostgreSQL 18 (users, portfolios, trade history from IBKR/eToro imports: ADR-018) |
| Market data sync | NautilusTrader 1.220 IB adapter → IB Gateway (socket API); also reads IBKR live positions (ADR-018) |
| Indian stocks (NSE) | History and the nightly update from NSE's public archive of daily files (Yahoo only as a stand-in for a day NSE has not published, and for SENSEX); same catalog, with NautilusTrader instrument definitions (ADR-020) |
| Gold and dollar-rupee | Spot gold: Stooq daily 1970 to 2010-06-08, IBKR from 2010-06-09 (backup gold-api.com); USD/INR from the Fed (stand-ins from Yahoo, then ECB); daily, same catalog (ADR-022, ADR-024) |
| Broker trade history | IBKR Flex Web Service (XML) and eToro account statements (.xlsx), imported to Postgres (ADR-018) |
| Money ledger and real return | Double-entry ledger in Postgres following Beancount's rules (people kept apart; banks, broker cash, holdings, transfers with their real cost, dividends, tax, fees); XIRR with pyxirr (ADR-023) |
| Time-series / analytics | NautilusTrader ParquetDataCatalog (daily bars) |
| Latest traded price (widgets) | IBKR snapshots via IB Gateway, then free backups Alpaca (IEX), Finnhub, Yahoo, and last a Google Sheet (GOOGLEFINANCE); Indian stocks Yahoo then Google Sheet; 15-min cache; widgets go ahead of the sync (ADR-019, ADR-021) |
| Live updates / cache | Redis 7 |
| Async job queue | ARQ (Redis-backed, async Python) |
| Local orchestration | Docker Compose (home laptop only) |

---

## 1) Data Ingestion & Storage

Daily bars are synced by `apps/trading/data_sync/` through the NautilusTrader IB adapter and IB Gateway
(ADR-012 to ADR-015) and stored in the Nautilus catalog at `data/nautilus_catalog/`, the only price store
(no Postgres copy, no separate Parquet/DuckDB store). One loop does history and nightly updates; see
`docs/data-sync/how-it-works.md`. The sync is the only writer of the catalog; the API, worker jobs and
backtests only read it.

Logical responsibilities:
- Historical backfill and nightly updates (one restartable loop)
- Data checks: overlap check, trading-calendar gap check, Yahoo fill for days IB lacks
- Live feed ingestion for trading and dashboards (pending, with the trading engine)

Physical components:
- `apps/trading/data_sync/` (sync loop, catalog store, calendar, Yahoo fallback, scheduler, CLI)
- `config/nautilus_sync.yaml` (connection, pacing, instrument list)
- `data/nautilus_catalog/` (bars, instruments, `sync_state.json`, `supplemental_bars.csv`)
- `data/calendars/` (NYSE/NASDAQ trading days and holidays)
- Indian stocks (ADR-020, `docs/data-sync/india.md`): `apps/trading/data_sync/nse_archive.py` (NSE daily files:
  download once, read old and new formats, symbol changes) and `apps/trading/data_sync/india.py` (`history` from
  NSE's files, `daily` from NSE's file for each new day as an after-sync step, Yahoo stand-ins replaced later, `status`); config section `india:`; NSE's files kept in
  `data/nse_archive/`; progress in `data/nautilus_catalog/india_state.json`. Bars `RELIANCE.NSE`, `^NIFTY50.NSE`
  in INR, as traded; split and bonus adjustment at read time from Yahoo events (ADR-017)
- Gold and dollar-rupee (ADR-022, `docs/data-sync/markets.md`): `apps/trading/data_sync/markets.py` (`history`,
  `daily` as an after-sync step, `status`); config section `markets:`; bars `XAUUSD.SPOT` (USD per ounce) and
  `USDINR.FX` (rupees per dollar); stand-in days from backup sources replaced by the main source; progress in
  `data/nautilus_catalog/markets_state.json`
- Gold before IBKR (ADR-024): Stooq daily XAUUSD for 1970 to 2010-06-08 (`python -m data_sync.markets
  import-stooq`), from a file downloaded by hand into `data/manual/stooq_xauusd_d.csv` (git-ignored); IBKR from
  2010-06-09. Usable in NautilusTrader backtests like any other bars
- `scripts/register-nautilus-sync-task.ps1` (Windows logon task for the nightly scheduler)
- `data/postgres/init/` (app tables; `market_data` schema holds corporate events and rolling metrics, not bars)
- `infra/docker-compose.yml` (`postgres`, `redis`, `minio`; the catalog is mounted read-only into `api` and `workers`)

The earlier design (IBKR Client Portal Gateway, Postgres hot tier + partitioned Parquet cold tier, DuckDB
metadata, archive job) was removed on 2026-12-17; ADR-001 and ADR-003 record it.

---

## 2) Trading Engine (NautilusTrader)

Logical responsibilities:
- Market data ingestion, event engine, strategy execution
- Portfolio / risk management and order routing
- Backtest / paper / live environments

Physical components:
- `apps/trading/nautilus_runner/main.py`
- `apps/trading/strategies/`
- `apps/trading/data_sync/` (price sync, see section 1)

---

## 3) Backend API Layer

Logical responsibilities:
- REST APIs for the frontend and external clients
- WebSocket live streams (PnL, orders, positions, chart ticks)
- Price bar reads from the Nautilus catalog
- Auth: JWT issue and validation
- Control endpoints for strategy lifecycle and parameters

Physical components:
- `apps/api/app/main.py` — FastAPI app, router registration
- `apps/api/app/auth/` — JWT, bcrypt, `get_current_user` dependency
- `apps/api/app/db/connection.py` — psycopg2 connection dependency
- `apps/api/app/lib/bar_reader.py` — OHLCV reads from the Nautilus catalog (symbol/exchange → bar type)
- `apps/api/app/api/routes/` — auth, users, bars, dashboard, strategies
- `apps/api/app/api/schemas/` — Pydantic response models (ChartSeries, etc.)
- `apps/api/app/ws/manager.py` — WebSocket connection manager
- `apps/api/app/lib/price_adjust.py` — split/dividend adjustment on read (ADR-017); events from
  `app/lib/corporate_events.py` (Postgres, cached)
- `apps/api/app/lib/universe.py` — instrument list from `config/nautilus_sync.yaml` with catalog ids
- `apps/api/app/lib/market_stats.py`, `sync_health.py`, `portfolio_view.py`, `workspace_pages.py` — widget
  calculations and HTML pages
- `apps/api/app/lib/trade_ledger.py` — holdings, average cost, realized profit and day-by-day value from the trade
  history (ADR-018); `trade_store.py` reads/writes the `trades` and `broker_positions` tables
- `apps/api/app/lib/ledger.py` — double-entry money ledger (ADR-023): accounts, entries that must balance, transfers
  with their cost against the market rate, trades booked as entries when read, balances and statement checks;
  `ledger_store.py` reads/writes the ledger tables and tags (`data/postgres/init/008_ledger.sql`); `fx.py` converts
  USD/AED (peg)/INR (`USDINR.FX`); `returns.py` works out XIRR for a person or broker (money from the banks) and
  for any set of trades (stocks, tags); `apps/workers/jobs/ledger.py` is the command line (docs/ledger.md)
- `apps/api/app/lib/live_prices.py` — latest traded price for widgets: IBKR snapshot first, then Alpaca, Finnhub, Yahoo, Google Sheet (ADR-021),
  15-minute cache, writes the `.widget_priority` marker the sync waits on (`apps/trading/data_sync/priority.py`, ADR-019)
- `apps/api/app/api/routes/workspace.py` — FINOS Workspace data backend (widgets.json + widget endpoints, ADR-016);
  `apps/api/app/workspace_backend.py` runs it alone; chart library in `apps/api/app/static/vendor/lightweight-charts/`

### API routes (current)

**Auth & Users**

| Method | Path | Auth | Description |
|---|---|---|---|
| POST | `/api/v1/auth/register` | — | Create account, returns JWT |
| POST | `/api/v1/auth/login` | — | Authenticate, returns JWT |
| GET | `/api/v1/users/me` | ✓ | Current user profile |
| PATCH | `/api/v1/users/me` | ✓ | Update preferences (currency, timezone, date format) |

**Market Data**

| Method | Path | Auth | Description |
|---|---|---|---|
| GET | `/api/v1/bars/{symbol}` | ✓ | OHLCV bars from the Nautilus catalog → `ChartSeries` (404 if not synced) |
| GET | `/api/v1/indicators/{symbol}` | ✓ | Computed indicator series (SMA/EMA/WMA/BB/RSI/MACD/ATR) → `list[ChartSeries]` |
| GET | `/api/v1/events/{symbol}` | ✓ | Corporate event markers (dividends, splits, earnings) → `list[EventMarker]` |

**Dashboards & Widgets**

| Method | Path | Auth | Description |
|---|---|---|---|
| POST | `/api/v1/dashboards` | ✓ | Create dashboard |
| GET | `/api/v1/dashboards` | ✓ | List user's dashboards with widget count |
| GET | `/api/v1/dashboards/{id}` | ✓ | Get dashboard with full widget list |
| PATCH | `/api/v1/dashboards/{id}` | ✓ | Rename / update global layout settings |
| DELETE | `/api/v1/dashboards/{id}` | ✓ | Delete dashboard + all widgets (CASCADE) |
| POST | `/api/v1/dashboards/{id}/widgets` | ✓ | Add widget to dashboard |
| GET | `/api/v1/dashboards/{id}/widgets` | ✓ | List widgets |
| PATCH | `/api/v1/dashboards/{id}/widgets/{wid}` | ✓ | Update widget config or position (drag/resize) |
| DELETE | `/api/v1/dashboards/{id}/widgets/{wid}` | ✓ | Remove widget |

**Annotations**

| Method | Path | Auth | Description |
|---|---|---|---|
| POST | `/api/v1/annotations` | ✓ | Save chart annotation (trendline, note, etc.) |
| GET | `/api/v1/annotations?symbol=&exchange=` | ✓ | List user's annotations for a symbol |
| PATCH | `/api/v1/annotations/{id}` | ✓ | Update annotation (move endpoint, change label) |
| DELETE | `/api/v1/annotations/{id}` | ✓ | Delete annotation |

**Broker Accounts & Portfolios**

| Method | Path | Auth | Description |
|---|---|---|---|
| POST | `/api/v1/broker-accounts` | ✓ | Register a broker connection |
| GET | `/api/v1/broker-accounts` | ✓ | List user's broker accounts |
| PATCH | `/api/v1/broker-accounts/{id}` | ✓ | Update broker account |
| DELETE | `/api/v1/broker-accounts/{id}` | ✓ | Delete broker account |
| POST | `/api/v1/portfolios` | ✓ | Create portfolio (live/paper/demo/imported) |
| GET | `/api/v1/portfolios` | ✓ | List portfolios (default first) |
| GET | `/api/v1/portfolios/{id}` | ✓ | Get portfolio |
| PATCH | `/api/v1/portfolios/{id}` | ✓ | Rename / change currency / set default |
| DELETE | `/api/v1/portfolios/{id}` | ✓ | Delete portfolio + positions (CASCADE) |
| POST | `/api/v1/portfolios/{id}/positions` | ✓ | Add position (buy lot) |
| GET | `/api/v1/portfolios/{id}/positions` | ✓ | List positions (`?open_only=true`) |
| PATCH | `/api/v1/portfolios/{id}/positions/{pos_id}` | ✓ | Update / close position |
| DELETE | `/api/v1/portfolios/{id}/positions/{pos_id}` | ✓ | Delete position |
| POST | `/api/v1/portfolios/{id}/trades` | ✓ | Add a buy/sell typed in by hand (trade history, ADR-018) |
| GET | `/api/v1/portfolios/{id}/trades` | ✓ | List trades (imported and typed in) |
| DELETE | `/api/v1/portfolios/{id}/trades/{trade_id}` | ✓ | Delete a trade |
| GET | `/api/v1/portfolios/{id}/overview` | ✓ | Live prices + unrealized P&L + performance metrics |
| GET | `/api/v1/portfolios/{id}/curve` | ✓ | Equity curve as `list[ChartSeries]` with optional benchmark |

**Strategies**

| Method | Path | Auth | Description |
|---|---|---|---|
| POST | `/api/v1/strategies` | ✓ | Create strategy config |
| GET | `/api/v1/strategies` | ✓ | List user's strategy configs |
| GET | `/api/v1/strategies/{id}` | ✓ | Get strategy config |
| PATCH | `/api/v1/strategies/{id}` | ✓ | Update params / toggle active |
| DELETE | `/api/v1/strategies/{id}` | ✓ | Delete strategy config |
| POST | `/api/v1/strategies/start` | ✓ | Start live/paper strategy (NautilusTrader — placeholder) |
| POST | `/api/v1/strategies/stop` | ✓ | Stop live/paper strategy (NautilusTrader — placeholder) |

**Backtests**

| Method | Path | Auth | Description |
|---|---|---|---|
| POST | `/api/v1/backtests` | ✓ | Create run record (status=pending) |
| GET | `/api/v1/backtests` | ✓ | List runs (`?strategy_id=` / `?status=`) |
| GET | `/api/v1/backtests/compare` | ✓ | Overlay equity curves for multiple runs → `list[ChartSeries]` |
| GET | `/api/v1/backtests/{id}` | ✓ | Full run with results_json and extracted summary |
| PATCH | `/api/v1/backtests/{id}/results` | ✓ | Trading engine submits results (status, equity curve, trades) |
| DELETE | `/api/v1/backtests/{id}` | ✓ | Delete run record |
| GET | `/api/v1/backtests/{id}/curve` | ✓ | Equity + drawdown curves → `list[ChartSeries]` |

**Jobs & Market Data**

| Method | Path | Auth | Description |
|---|---|---|---|
| POST | `/api/v1/jobs/precompute-metrics` | ✓ | Enqueue a rolling-metrics recomputation → ARQ job; returns job_id + 202 |
| GET | `/api/v1/jobs/{job_id}` | ✓ | Poll ARQ job status (queued / in_progress / complete / failed) |
| GET | `/api/v1/market-data/metrics/{symbol}` | ✓ | Pre-aggregated rolling metrics (1Y/2Y/3Y/5Y) from nightly worker |

**Alerts**

| Method | Path | Auth | Description |
|---|---|---|---|
| POST | `/api/v1/alerts` | ✓ | Create price/condition alert |
| GET | `/api/v1/alerts` | ✓ | List alerts (`?status=active`, `?symbol=AAPL`) |
| PATCH | `/api/v1/alerts/{id}` | ✓ | Update condition, message, or dismiss |
| DELETE | `/api/v1/alerts/{id}` | ✓ | Delete alert |

**WebSocket (live feeds)**

| Channel | Auth | Description |
|---|---|---|
| `wss://api/ws/prices:{SYM}:{EXCH}?token=<jwt>` | ✓ | Live price tick — chart candlestick update |
| `wss://api/ws/portfolio:{portfolio_id}?token=<jwt>` | ✓ owner | Live portfolio unrealized P&L delta |
| `wss://api/ws/alerts:{user_id}?token=<jwt>` | ✓ self | Alert trigger notifications |

**FINOS Workspace data backend** (ADR-016; mounted under `/workspace` in the main API, or at the root by
`app/workspace_backend.py` on port 5050). Auth: `X-Workspace-Key` header when `WORKSPACE_BACKEND_KEY` is set.

| Method | Path | Description |
|---|---|---|
| GET | `/widgets.json` | Widgets offered to FINOS Workspace (the eight below) |
| GET | `/apps.json` | Ready-made dashboard "Trading App": Markets, Portfolio, Data tabs |
| GET | `/instrument_options` | Instrument drop-down: every stored daily series, e.g. `AAPL.NASDAQ` |
| GET | `/portfolio_options` | Portfolio drop-down: the signed-in user's portfolios (needs the key + `X-Workspace-User`) |
| GET | `/price_chart` | Candles, averages, volume, split/dividend/earnings markers; `instrument`, `period`, `adjust`, `overlays`, `markers`, `volume` |
| GET | `/comparison_chart` | Instruments indexed to 100 with total return, per-year growth, worst drop, volatility; `instruments`, `period`, `adjust`, `join` (carry / common) |
| GET | `/market_overview` | Table of every instrument: close, 1D/1W/1M/3M/YTD/1Y change, from 52-week high, vs 200-day average; `group`, `adjust` |
| GET | `/traded_options` | Stock drop-down: stocks in the signed-in user's trade history (`SYMBOL|EXCHANGE`) |
| GET | `/portfolio_overview` | Signed-in user's holdings: value, P&L (unrealized, realized), today, weight, broker check; `portfolio` (needs the key + `X-Workspace-User`) |
| GET | `/portfolio_history` | Value vs net money put in, day by day; money bought/sold per day; per-stock totals; `portfolio`, `period` |
| GET | `/stock_trades` | One stock: price with B/S arrows, average cost, shares held, its trades; `stock`, `portfolio`, `period` |
| GET | `/trades_table` | Every buy and sell with amount, fees, realized profit; `portfolio` |
| GET | `/data_health` | Sync health per instrument (ok / check / stale / problem), last runs, events last fetched; `show` |

Every widget answers `raw=true` with its rows. Prices are adjusted on read (ADR-017).

---

## 4) Frontend (Next.js)

Logical responsibilities:
- Personalized dashboards (PnL, positions, risk, alerts)
- Strategy configuration, deployment, and monitoring
- Historical analytics and charting
- Multi-panel drag-and-drop layout

Current path (trial, ADR-016): FINOS Workspace runs as its own app from a clone beside this repo
(`TradingApp/finos-workspace/`). Dashboards, layout, users and sharing come from it; every widget comes from our API
(`/widgets.json`). Setup: `docs/finos-workspace-setup.md`. Options compared: `docs/dashboard-options-research.md`.

Fallback / later path:

Physical components:
- `apps/web/` (to be scaffolded)
- Framework: Next.js 14 App Router + React + TypeScript
- Charts: TradingView Lightweight Charts (via the `ChartSeries` adapter contract)
- Layout: react-grid-layout (drag, drop, resize)

---

## 5) Orchestration / Scheduling

Logical responsibilities:
- Price sync scheduling (next to IB Gateway)
- Nightly metrics and weekly corporate-event refresh (ARQ cron)
- Async on-demand job execution (ARQ)
- Environment coordination across backtest / paper / live

Physical components:
- `apps/trading/data_sync/scheduler.py` (nightly market data sync on Nautilus's `LiveClock`, 22:00 New York weekdays)
  then the `after_sync` steps: `fetch_events` loads split/dividend/earnings dates for every stock (ADR-017);
  optionally `import_ibkr` pulls the IBKR trade history and live positions (ADR-018)
- `apps/workers/jobs/import_trades.py` + `jobs/brokers/` — IBKR Flex statement, IBKR live positions through
  NautilusTrader's IB client, eToro statement → `trades` / `broker_positions` (ADR-018, `docs/portfolio-import.md`)
- `apps/workers/jobs/` (`precompute_metrics.py`, `fetch_events.py`; read the instrument list from
  `config/nautilus_sync.yaml` and bars from the catalog)
- `apps/workers/arq_worker.py` (ARQ worker: metrics daily 05:00 UTC, events Saturdays 06:00 UTC)
- `infra/docker-compose.yml` (local orchestration)

---

## Event-Driven Live Refresh Pattern

```
Price event / trade event
        │
        ▼
  Redis pub/sub channel
        │
        ▼
  API subscriber loop  (apps/api/app/ws/)
        │
        ▼
  ConnectionManager.broadcast()
        │
        ▼
  WebSocket → browser widget
```

1. Live market events (from trading engine or ingestion) are published to Redis channels.
2. The API subscribes and fans out messages through the WebSocket `ConnectionManager`.
3. Next.js dashboard widgets subscribe to relevant streams (ticker / timeframe / user context).
4. User layout and widget config are persisted in Postgres (`dashboard_layouts`, `widget_configs`).

---

## Data Flow Overview

Current market data sync:

```
IB Gateway (socket API, port 4002)
        │  NautilusTrader HistoricInteractiveBrokersClient
        ▼
  apps/trading/data_sync  (one loop: top-up → history walk → gap repair)
        │                         │
        │                         └── Yahoo Finance, only for days IB lacks (scaled, logged)
        ▼
  Nautilus ParquetDataCatalog  data/nautilus_catalog/
        │
        ├── backtests (Nautilus engine)
        ├── API: app/lib/bar_reader.py  →  /bars, /indicators, portfolio curves
        └── workers: precompute_metrics  →  Postgres market_data.rolling_metrics
```

API read request for bars:

```
GET /bars/AAPL?exchange=NASDAQ
        │
        ├─ Redis cache hit  ──► return
        ▼
  resolve bar type  AAPL + NASDAQ + daily  →  AAPL.NASDAQ-1-DAY-LAST-EXTERNAL
        │   (BRK.B → BRK-B.NYSE..., indices → ^NDX.NASDAQ..., INDU → ^DJI.CME via config local_symbol)
        ▼
  ParquetDataCatalog.bars(...)  →  DataFrame (timestamp = trading date)  →  ChartSeries
```

---

## 6) Deployment & Infrastructure (Phase 8)

Logical responsibilities:
- TLS termination and HTTPS enforcement
- Request routing and rate limiting
- Service health monitoring and auto-restart
- Environment configuration and secrets management
- Container security (non-root users, minimal images)

Physical components:
- `infra/nginx/nginx.conf` (reverse proxy with TLS, rate limiting, security headers)
- `infra/docker-compose.yml` (Docker services with health checks and dependency ordering)
- `infra/docker/api.Dockerfile` (multi-stage build, non-root user, optimized for production)
- `infra/docker/workers.Dockerfile` (multi-stage build, non-root user)
- `infra/gen-tls-cert.sh` (helper script for TLS certificate generation)
- `.env.template` (documented environment variables)
- `docs/deployment.md` (deployment guide and troubleshooting)

### Nginx reverse proxy

```
Client (HTTPS)
    │
    ▼
Nginx (TLS termination, port 443)
    │
    ├─ /api/*  ──► API service (rate limited 10 req/s)
    ├─ /ws/*   ──► WebSocket (rate limited 20 req/s)
    └─ /health ──► Health check endpoint
```

- HTTP (port 80) redirects to HTTPS
- TLS 1.2+ with modern ciphers
- Security headers: HSTS, X-Frame-Options, X-Content-Type-Options
- Gzip compression enabled
- Request rate limiting per IP address

### Service health checks

All services report health status to Docker:
- `postgres` — `pg_isready` check
- `redis` — `redis-cli ping` check
- `api` — HTTP `/health` endpoint check
- `workers` — None (background job processor)
- `nginx` — HTTP `/health` forwarding check

Docker waits for health checks to pass before starting dependent services.

### Container security

- Multi-stage builds: compile dependencies in builder, copy only runtime packages to final image
- Non-root user: containers run as `appuser` (UID 1000) instead of root
- Minimal base images: `*-alpine` variants where available (postgres, redis, nginx)
- No-cache pip installs to reduce image size and avoid stale packages

See `docs/deployment.md` for setup, scaling, and troubleshooting.

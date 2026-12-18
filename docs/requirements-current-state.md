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
- Split/dividend adjustment at read time (ADR-017, `apps/api/app/lib/price_adjust.py`). IB's TRADES bars are already
  split-adjusted as of their download; a split after the download leaves a jump in the stored data, which is adjusted
  where the prices really jump by the split ratio. Dividends (never in TRADES bars) are applied for total-return views.
  Events come from Postgres `market_data.corporate_events`, fetched from Yahoo after every nightly sync
  (`after_sync.fetch_events`) and weekly by the ARQ worker.
- Stock list grouped by listing exchange = IBKR market-data package: NASDAQ (Network C), NYSE (Network A); ETFs would
  go in an `ARCA` group (Network B).
- Indian stocks and indices (ADR-020, `docs/data-sync/india.md`): Nifty 50 + Nifty Next 50 and five indices, history
  from NSE's public archive of daily files (1994 on), newest days from Yahoo each night; no login, no person in
  the loop. Prices in INR as traded, adjusted for splits and bonus issues at read time. Not yet: USD conversion,
  live prices during the Indian session.
- Later: other bar sizes (1-hour, 4-hour) by adding bar specs to the sync; the API already maps `1h`/`4h`
  to `1-HOUR-LAST`/`4-HOUR-LAST`. IB limits how far back intraday history goes.

## 3. Dashboard Requirements (Partially Implemented / Pending UI)
- Multi-user personalized dashboards.
- Configurable widgets (ticker, duration, metrics like CAGR and timeline stats).
- Live/event-driven refresh for market and portfolio updates.
- Drag-and-drop widget layout on web dashboards.
- Internet-accessible dashboard app.
- 5-year curves and comparative asset/index views.
- Built for FINOS Workspace (ADR-016): price chart, comparison chart, market overview table, portfolio overview
  table, data health table (`apps/api/app/api/routes/workspace.py`, setup `docs/finos-workspace-setup.md`).
- Portfolio from the real trade history (ADR-018, `docs/portfolio-import.md`):
  - IBKR trades from Flex statements and live positions through NautilusTrader; eToro trades from the account
    statement the owner downloads;
  - widgets: portfolio value over time vs money put in, each stock's buys/sells on its chart (quantity and amount per
    date), and a list of all trades;
  - pending: cash dividends and deposits in the profit figures; eToro parser to be checked on the owner's first file.
- Money moved between rupees and dollars (pending; owner's decision 2026-12-18):
  - every transfer from an Indian account to a dollar account is recorded with what really happened: rupees
    sent, dollars received, the bank's actual rate, and every charge (bank transfer fee, remittance charges,
    GST on the conversion, broker deposit fee, tax collected at source if any);
  - the market rate for that day comes from the stored `USDINR.FX` series (ADR-022), so each transfer shows its
    cost against the market rate: the rate margin plus the charges, in rupees and in percent;
  - the true cost of an investment counts the rupees that actually left the Indian account, charges included;
    a "market rate" view (no charges) can be shown next to it for comparison.
  - The investment date and price are always the executed trade's, taken from the broker's trade records
    (IBKR Flex, eToro statement), never the day the money was sent. A fund order placed on a non-trading day
    executes on the next trading day at that day's price; the broker's record already shows that date and
    price, so no weekend/holiday rule is needed. The rate used for that trade is the stored `USDINR.FX`
    rate of the execution date.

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

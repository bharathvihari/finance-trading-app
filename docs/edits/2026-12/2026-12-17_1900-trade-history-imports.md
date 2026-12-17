# Edit Log — 2026-12-17 19:00

**Topic:** Trade history from IBKR (Flex + NautilusTrader positions) and eToro statements, with portfolio charts.

## Goal
Show the owner's portfolio as it really happened:
- value over time against the money put in;
- every buy and sell per stock on its chart, with quantity and amount per date;
- all trades in a list.

The data is imported from their IBKR account and their eToro statements.

## Design (decisions)
- **`trades` table as the portfolio record (ADR-018).**
  - Unique per portfolio, source and broker trade id, so imports can be repeated safely.
  - Typed-in `positions` are still used for portfolios without trades.
- **Average cost; trades put on today's share basis with split events.** Their values then match the split-adjusted
  closes (ADR-017).
- **IBKR history from Flex statements; current positions through NautilusTrader's IB client.** The IB API only returns
  today's executions. The positions are stored in `broker_positions` and used only as a check.
- **eToro from the account statement (.xlsx).**
  - Columns are found by name, with a few spellings each.
  - Shorts, leveraged positions and CFDs are skipped.
  - Opens before the statement period are rebuilt from Closed Positions.
- **Nightly IBKR import is optional** (`after_sync.import_ibkr`, off by default). It needs a token and an email in
  `.env`.
- **One shared access check** for every portfolio widget: the backend key, the signed-in email, and that the portfolio
  is owned by that user.
- **Period windows count back from the last priced day.**

## Changes
Created:
- `data/postgres/init/007_trades.sql`: `trades`, `broker_positions`; eToro allowed as a broker.
- `apps/api/app/lib/trade_ledger.py`: replay, holdings, realized profit, daily history.
- `apps/api/app/lib/trade_store.py`: database reads and writes for trades and broker positions.
- `apps/workers/jobs/brokers/` (`__init__`, `ibkr_flex.py`, `ibkr_positions.py`, `etoro.py`): broker parsers.
- `apps/workers/jobs/import_trades.py`: the import command.
- `docs/adr/018-trade-history-from-broker-imports.md` and `docs/portfolio-import.md` (setup and use).
- Tests: `tests/api/test_trade_ledger.py` and `tests/workers/test_broker_imports.py`.

Modified:
- `apps/api/app/api/routes/workspace.py`:
  - new widgets: `portfolio_history`, `stock_trades`, `trades_table`, and the `traded_options` drop-down;
  - the overview is now built from trades, with realized profit and the broker check;
  - a shared access check; the Portfolio tab layout.
- `apps/api/app/lib/workspace_pages.py`:
  - shared table and summary-figure code;
  - `chart_table_page`;
  - `qty` and `side` cell types.
- `apps/api/app/lib/portfolio_view.py`: open positions now carry their portfolio id.
- `apps/api/app/api/routes/portfolios.py`, `schemas/portfolios.py`: trade endpoints; `etoro` broker.
- `apps/api/app/core/config.py`, `.env.template`: `IBKR_FLEX_TOKEN`, `IBKR_FLEX_QUERY_ID`, `PORTFOLIO_OWNER_EMAIL`.
- `apps/trading/data_sync/config.py`, `scheduler.py`, `config/nautilus_sync.yaml`: the optional `import_ibkr` step.
- `apps/workers/requirements.txt`: `httpx`, `openpyxl` (openpyxl 3.1.5 installed in `.venv`).
- Tests: `tests/api/test_workspace_backend.py`, `tests/trading/test_data_sync_state_errors_schedule.py`.
- Docs:
  - ADR-016 update; `decisions.md`, `architecture.md`, `requirements-current-state.md`;
  - `finos-workspace-setup.md`;
  - the evolution log.

## Verification
- `pytest -q tests`: 87 passed.
- Headless Edge screenshots, from sample data, of the overview, value over time, stock trades and trades pages.
  - The figures match hand calculation: 19 shares, average cost 54.04, realized 106.76.
- The real `config/nautilus_sync.yaml` loads, with `import_ibkr=False`.
- Not covered on this laptop:
  - the real Flex Web Service;
  - a live IB Gateway (no positions read);
  - a real eToro file;
  - Postgres (no Docker here).
  - All are to be checked on the home laptop.

## Notes / follow-ups
- Check the eToro import against the owner's first real statement, especially partial closes.
- Count cash dividends and deposits in the profit figures.
- Convert currencies in totals; non-US eToro stocks are recorded in USD.
- Handle corporate actions other than splits (spin-offs, mergers).

# Edit Log — 2026-12-17 17:30

**Topic:** Four more FINOS Workspace widgets, split/dividend adjustment on read, and a nightly corporate-events step.

## Goal
Make the dashboard useful day to day: a market overview table, a portfolio overview table, a comparison chart, and a data health table. Prices should be adjusted for splits and dividends, including stocks added to the list that day.

## Design (decisions)
- **Adjust at read time, and apply a split only where the stored prices jump (ADR-017)**: IBKR bars are already split-adjusted as of download, so blind adjustment would apply some splits twice.
- **Nightly `after_sync` step runs `jobs.fetch_events`**: new stocks get their events the night they are added. It runs from the repo root so it reads the repo `.env`, and has a 30-minute timeout.
- **Read windows anchored on the newest stored day**: a gap in the sync does not blank the tables.
- **Portfolio widget needs the backend key and the FINOS-set user email**: the key proves the request came through the FINOS proxy, and the email decides whose positions are shown.
- **Exchange groups follow the IBKR data packages**: NASDAQ, NYSE, and ARCA for ETFs. The ARCA template is commented out because there are no ETFs yet.
- **Comparison join choice**: "carry" forward-fills prices on market holidays, "common" keeps only days every instrument traded. Every series is rebased to 100 on the first day all of them have a price.

## Changes
Created:
- `apps/api/app/lib/universe.py`: instrument list from `config/nautilus_sync.yaml`, with labels and catalog ids.
- `apps/api/app/lib/price_adjust.py`: split/dividend adjustment with jump detection.
- `apps/api/app/lib/corporate_events.py`: cached snapshot of `market_data.corporate_events`.
- `apps/api/app/lib/market_stats.py`: alignment, rebasing, return/drawdown/volatility, overview row changes.
- `apps/api/app/lib/sync_health.py`: last stored day per instrument vs the expected NYSE session.
- `apps/api/app/lib/portfolio_view.py`: user lookup, positions, holdings and totals.
- `apps/api/app/lib/workspace_pages.py`: HTML pages for the price chart, comparison chart and sortable tables.
- `docs/adr/017-split-dividend-adjustment-at-read-time.md`.
- `tests/api/test_price_adjust.py`, `test_market_stats.py`, `test_sync_health.py`, `test_portfolio_view.py`.

Modified:
- `apps/api/app/api/routes/workspace.py`: five widgets, the "Trading App" app template, the Postgres/events dependencies, and `raw` output.
- `apps/api/app/lib/bar_reader.py`: `read_bar_types` (one query for many instruments) and `last_bar_dates`.
- `apps/trading/data_sync/config.py`, `scheduler.py`: `after_sync` config and the step runner.
- `config/nautilus_sync.yaml`: `after_sync` block and IBKR package comments.
- `apps/api/requirements.txt`: `exchange_calendars`.
- `tests/api/test_workspace_backend.py` (rewritten), `tests/trading/test_data_sync_state_errors_schedule.py` (after-sync test).
- Docs: ADR-016 update, `decisions.md`, `architecture.md`, `requirements-current-state.md`, `data-sync/how-it-works.md`, `data-sync/runbook.md`, `finos-workspace-setup.md`, evolution log.

## Verification
- `pytest -q tests`: all pass (see final run).
- Headless Edge screenshots of the price, comparison, overview, portfolio and health pages from sample data rendered correctly.
- The sync config loads 214 instruments and `after_sync` with `fetch_events=True` and `timeout_minutes=30`.
- Not covered here (no Docker on this laptop): FINOS Workspace itself, the real catalog, and Postgres. These are to be checked on the home laptop.

## Notes / follow-ups
- `precompute_metrics` still uses stored (unadjusted-for-later-splits) prices.
- Add a re-download command for stocks the overlap check flags.
- Import positions from IBKR Flex statements; until then they are entered through the API.

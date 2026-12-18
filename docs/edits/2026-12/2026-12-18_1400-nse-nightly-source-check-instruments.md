# Edit log: nightly Indian prices from NSE, nightly live-source check, instrument definitions

**Date:** 2026-12-18 14:00
**Request:** nightly Indian update from NSE's files (Yahoo only for live prices); keep Alpaca and Finnhub ready and test all sources regularly; store everything the NautilusTrader way for backtests; delete the old local branch.

## Files added
- `apps/trading/data_sync/instrument_defs.py`: NautilusTrader definitions for Indian stocks (Equity), indices (IndexInstrument), gold (CurrencyPair XAU/USD) and USD/INR.

## Files modified
- `apps/trading/data_sync/india.py`: `daily` reads NSE's file per new day (priority stocks first), compares re-read days, Yahoo stand-ins replaced by NSE later, SENSEX from Yahoo; `expected_sessions`; writes instrument definitions.
- `apps/trading/data_sync/markets.py`: writes gold / rupee instrument definitions.
- `apps/trading/data_sync/config.py`, `scheduler.py`: nightly `check_live_sources` step (last).
- `scripts/check_live_prices.py`: gold, rupee and gold-api.com added; `--save` / `--quiet`.
- `apps/api/app/lib/sync_health.py`, `workspace.py`: "Live prices: <source>" rows in data health; mismatch note names the real source.
- Tests: India nightly (NSE, stand-in, refusal), definitions, source rows; step-list expectations updated.
- Docs: ADR-020/021/022 updates, architecture, India guide, handoff (H-001, H-004 updated; H-005 added).

## Other
- Local branch `remove-old-sync` deleted (already merged into main; a copy remains on GitHub).

## Checks
- Full suite: 152 passed (twice).
- Live source check here: Yahoo 7/7, Google Sheet 7/7, gold-api.com 1/1, IBKR 0/4 (no gateway on this laptop), Alpaca/Finnhub not set up.

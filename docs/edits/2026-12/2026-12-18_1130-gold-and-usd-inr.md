# Edit log: spot gold and the dollar-rupee rate

**Date:** 2026-12-18 11:30
**Request:** historical, nightly and live spot gold (USD per ounce) and USD/INR; IBKR spot first, no futures; Google Sheet as backup where possible.

## Files added
- `apps/trading/data_sync/markets.py`: `history`, `daily`, `status` for `XAUUSD.SPOT` and `USDINR.FX`; IBKR gold client; Fed, Yahoo, ECB, gold-api.com sources; stand-in tracking.
- `tests/trading/test_markets_sync.py`: 10 tests with fake sources.
- `docs/adr/022-spot-gold-and-usd-inr.md`, `docs/data-sync/markets.md`.

## Files modified
- `apps/trading/data_sync/catalog_store.py`: `replace_bars`.
- `apps/trading/data_sync/config.py`: `GoldConfig`, `UsdInrConfig`, `MarketsConfig`, `after_sync.markets_daily`.
- `apps/trading/data_sync/scheduler.py`: nightly `markets_daily` step.
- `config/nautilus_sync.yaml`: `markets:` section.
- `apps/api/app/lib/live_prices.py`: commodity (IBKR midpoint, gold-api.com; never Yahoo or Google) and fx (Yahoo, Google `CURRENCY:USDINR`).
- `apps/api/app/lib/universe.py`: gold and rupee instruments and labels.
- `apps/api/app/api/routes/workspace.py`: group "Gold and USD/INR"; fallback instrument for SPOT/FX ids.
- `apps/api/app/lib/sync_health.py`: reads `markets_state.json`.
- `tests/api/test_live_sources.py`: gold/rupee chain, gold-api parsing, universe.
- Docs: architecture, decisions, evolution log.

## Checks
- Full suite: 142 passed (twice).
- Live (nothing stored): gold-api.com $3,673.16/oz; Google `CURRENCY:USDINR` 92.40; Google has no spot gold (`#N/A`).
- Probes: FRED DEXINUS 1973-01-02 .. 2026-12-11; ECB cross rate 92.43 vs Fed 92.33 on 2026-12-11; Yahoo INR=X from 2003-12-01.
- Not run here: IBKR gold (no IB Gateway on this laptop) - first run on the home laptop.

# Edit log: free live-price chain with Google Sheet backup

**Date:** 2026-12-18 09:38
**Request:** other free sources than Yahoo for live prices, show paid prices, Google Sheets as final backup, check Google allows it.

## Files changed
- `apps/api/app/lib/live_prices.py`: Alpaca, Finnhub and Google Sheet sources; source chain; XBOM/IST session for Indian stocks.
- `apps/api/app/core/config.py`: new settings (Alpaca, Finnhub, sheet id, key file path).
- `apps/api/app/api/routes/workspace.py`: Indian live prices, per-market session and time label.
- `apps/api/requirements.txt`: google-auth, requests.
- `.env.template`: new settings.
- `scripts/check_live_prices.py` (new): asks every source separately.
- `tests/api/test_live_sources.py` (new), `tests/api/test_india_widgets.py` (updated).
- Docs: ADR-021, architecture, decisions.

## Checks
- Full test suite: 129 passed, three runs.
- Google Sheet live: 13/13 instruments within 0.32% of Yahoo; check script: Yahoo 6/6, Google 6/6.

# Edit log: NSE trading-holiday list and Diwali Muhurat days

**Date:** 2026-12-18 12:30
**Request:** keep NSE's holiday list (read once a year, public data), ask on several December dates, and handle Diwali Muhurat trading.

## Files added
- `apps/trading/data_sync/nse_holidays.py`: reads NSE's list when due (1/8/15/22/29 Dec for next year; weekly if the current year is missing), keeps it, finds Diwali Muhurat dates.
- `config/calendars/nse_holidays.csv`: the 2026 list (20 days), from one read of NSE's page.
- `tests/trading/test_nse_holidays.py`: 7 tests.

## Files modified
- `apps/trading/data_sync/nse_archive.py`: `candidate_days` also tries Diwali Muhurat dates (weekends too).
- `apps/trading/data_sync/config.py`, `scheduler.py`: nightly step `nse_holidays` (before `india_daily`).
- `apps/api/app/lib/live_prices.py`: `current_session(..., extra_holidays)`.
- `apps/api/app/lib/sync_health.py`: `load_nse_holidays`; `expected_last_session_india` skips NSE holidays.
- `apps/api/app/api/routes/workspace.py`: Indian session and data health use NSE's list.
- Docs: `docs/data-sync/india.md`, `docs/handoff/HANDOFF.md`.

## Checks
- NSE 2026 list vs free Bombay calendar: identical (no weekday differences, no special sessions listed).
- Full suite: 149 passed.

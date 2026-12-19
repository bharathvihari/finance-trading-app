# Edit Log — 2026-12-18 (home laptop, handoff session)

**Topic:** Merged the work laptop's commits, started the handoff tasks for the home laptop, and made the India and markets jobs survive a locked state file.

## Goal
Bring the work laptop's three commits onto the home laptop (Indian stocks, gold and USD/INR, the money ledger) and do the open handoff tasks marked "home". Make sure the new long-running jobs don't crash on the Windows file lock that stopped the US sync this afternoon.

## Design (decisions)
- **Commit the local work, then merge (no rebase).** Two files had changed on both sides, in different places. The merge resolved them with no conflicts.
- **India and markets state saves reuse `state._replace_with_retry`.** Their `india_state.json` and `markets_state.json` files are also read by the data health widget, so they would hit the same Windows "Access is denied" as `sync_state.json`.
- **H-004 (nightly scheduler) is on hold.** This laptop has no scheduler task registered. Starting one now would launch a nightly IB backfill at 22:00 with the same client id (1101) as the first full backfill, which is still running.

## Changes
Modified:
- `apps/trading/data_sync/india.py`: `IndiaState.save()` uses `_replace_with_retry`.
- `apps/trading/data_sync/markets.py`: `MarketsState.save()` uses `_replace_with_retry`.
- `docs/handoff/HANDOFF.md`: results and statuses for H-001 (blocked, waiting for the key file), H-006 (steps 1-2 done) and H-004 (on hold).

Not code:
- `.env` (git-ignored): `MACHINE_ROLE=home` and `LIVE_PRICES_SHEET_ID`. `GOOGLE_SHEETS_KEY_FILE` is left empty.
- Postgres `fta-postgres`: `008_ledger.sql` applied, creating 7 tables.

## Verification
- ✅ `pytest tests` after the merge: 172 passed. `pytest tests/trading` after the save change: 85 passed.
- ✅ `check_live_prices.py`: Yahoo 7/7, gold-api.com 1/1, IBKR 3/4 (^NDX no price).
- ⏳ H-003 `data_sync.markets history` and H-002 `data_sync.india history` are running (started 13:28 UTC) alongside the US backfill.

## Notes / follow-ups
- On this laptop the Postgres user and database are `postgres`/`trading_db`, not `trading_user`/`trading_app` as the handoff says.
- `graphify update .` was skipped, because graphify isn't installed.

## Addendum: S&P MidCap 400 added to the IBKR sync list
- `config/nautilus_sync.yaml`: 622 → 1,007 US instruments. The 385 S&P MidCap 400 names not already listed come from Wikipedia's list on 2026-12-18; 15 were already in the list.
- Each name's group comes from IB contract details: NYSE 268, NASDAQ 114, and a new **TXSE** group (Texas Stock Exchange: CFR, IBOC, TXCP).
- All are non-priority, so the 109 priority instruments still sync first.
- `pytest tests/trading`: 85 passed. The US backfill was restarted with the new list at 440 instruments complete.

## Addendum: an NSE file that never arrives no longer stops the India history run
- **Why:** `data_sync.india history` stopped twice, at 17:40 and 17:50 UTC, on the same index file (`ind_close_all_24022017.csv`), which NSE never serves. Every stock file had already been downloaded, but nothing was stored, because the run ends there.
- **`apps/trading/data_sync/nse_archive.py`:**
  - New `NseTimeout`, a subclass of `NseRefused` so existing callers still stop on it. `_http_get` raises it after 3 timeouts or connection errors.
  - `Archive.day_text()` catches it, logs `nse_file_skipped`, records the day in `archive.skipped`, and carries on. The day isn't added to `missing.json`, so the next run asks for it again.
  - After `MAX_TIMEOUTS_IN_A_ROW` = 5 timeouts in a row it raises `NseRefused` and stops: NSE itself is down.
  - 403/429 refusals still stop the run at once, as before.
- **Tests:** 2 new tests in `tests/trading/test_india_sync.py`; `pytest tests/trading` gives 87 passed. The India history run was restarted.

## Addendum: reconnect crashed the process; IB Gateway's 23:45 auto-logoff (23:50)
- **What happened:** at 23:45 local (19:45 UTC) IB Gateway shut down. That is its daily auto-logoff time ("Daily auto-restart is not enabled" in `launcher.log`); it did the same at 23:45 the night before. The new reconnect path built a second `HistoricInteractiveBrokersClient`, which calls Nautilus' `init_logging` again, and the Rust core aborted the process with "attempted to set a logger after the logging system was already initialized" (exit 127). The US backfill stopped at 663 of 1,007.
- **Fix in `apps/trading/data_sync/sync.py`:** `connect()` builds the client through `_new_historic_client()`. The first client's logging guard is kept in `_NAUTILUS_LOG_GUARD`; later clients get it back through a temporarily patched `hc.init_logging`, so logging is set up once per process.
- **Test:** `test_reconnect_does_not_set_up_nautilus_logging_twice`; `pytest tests/trading` gives 88 passed. A live check (two clients in one process against a real gateway) is still to do once IB Gateway is back.
- **For the user:** set IB Gateway to *Auto restart* instead of *Auto log off* (Configure → Settings → Lock and Exit). The nightly restart then lasts a minute or two, which the 5-minute reconnect wait covers.

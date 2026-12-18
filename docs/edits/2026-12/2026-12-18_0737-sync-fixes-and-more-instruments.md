# Edit Log — 2026-12-18 07:37

**Topic:** Three sync fixes (FISV, ORLY) and 69 more instruments in the sync list.

## Goal
Stop two stocks failing on every run and wasting about 10 minutes each:
- **FISV.** A gap-repair request covered more than 365 days, and IB rejected it with error 321 ("durations longer than 365 days must be made in years"). The sync then retried the rejection 3 times.
- **ORLY.** IB never answers the history year ending 2012-12-14, so the walk stopped and ORLY's history before 2013 was never downloaded.

Also add the large NYSE stocks and the sector ETFs the user chose.

## Design (decisions)
- **Gap-repair groups are capped at 362 days.** The request adds 3 days of margin, so it never exceeds IB's 365-day limit for durations given in days. A long run of missing days is split into several requests instead of one invalid one.
- **Error 321 is its own kind (`INVALID_REQUEST`) and is never retried.** The request is malformed, so sending it again fails the same way. The sync raises `RequestRejected` at once, and the error watcher also stops waiting on it.
- **A year IB doesn't answer is asked again as 4 pieces of 92 days.**
  - Each piece is tried once, with no retries, so a dead piece costs one timeout rather than about 10 minutes.
  - A piece that still gets no answer is logged as `window_skipped`. The walk then carries on from the start of the oldest piece, so the dead stretch isn't asked again.
  - Its days are left to the gap check and the Yahoo fallback.
  - A new `RequestTimedOut` exception means "no answer at all, no error code", so only real timeouts trigger the split.
- **One failed gap-repair request no longer fails the whole stock.** It's logged as `gap_request_failed`, and its days go to the Yahoo fallback.
- **New instruments go in the non-priority lists.** That way the priority stocks still finish first, as the user asked earlier.

## Changes
Modified:
- `apps/trading/data_sync/ib_errors.py`: new `IbErrorKind.INVALID_REQUEST`; code 321 is classified as it.
- `apps/trading/data_sync/sync.py`:
  - `RequestTimedOut` and `RequestRejected` (both subclasses of `SyncError`), and the constants `MAX_REPAIR_SPAN_DAYS`, `QUARTER_PIECES` and `QUARTER_DAYS`.
  - `_request()` gains a `max_retries` argument, raises `RequestRejected` on 321, and raises `RequestTimedOut` on a silent timeout.
  - `_await_watching_errors()` treats 321 as final.
  - The year walk falls back to the new `_request_in_pieces()`.
  - `_clusters()` caps a group's span.
  - `repair_gaps()` logs a failed window and moves on.
- `config/nautilus_sync.yaml`:
  - NYSE `symbols`: 56 large companies (UNH, XOM, LLY, MA, HD, PG, JNJ, ORCL, BAC, ABBV, CVX, MRK, CRM, WFC, MCD, ABT, IBM, GE, DIS, CAT, GS, MS, NOW, ACN, TMO, VZ, T, NEE, PM, RTX, AXP, SPGI, UBER, BX, C, BLK, SCHW, LOW, UNP, DE, BA, NKE, PFE, DHR, COP, LMT, SYK, ETN, TJX, BSX, ANET, MO, DUK, SO, UPS, PGR).
  - ARCA `symbols`: XLK, XLF, XLE, XLV, XLY, XLP, XLI, XLB, XLU, XLRE, XLC, IWM, DIA.
  - The list grows from 216 to 285 instruments.
- `tests/trading/test_data_sync_engine.py`, 3 new tests:
  - repair requests never exceed 365 days;
  - error 321 is sent only once;
  - an unanswered year is split into pieces and the walk still reaches the first day IB has.

## Verification
- ✅ `pytest tests/trading`: 49 passed (46 before, plus 3 new).
- ✅ All 69 new instruments resolved at IB on the 03:28 UTC run. The only unresolved instruments are the four known ones: EA, WBD, PSKY and AGPXX.
- ✅ The sync was stopped and restarted with the fixes (task `batm76u91`). It resumes from the saved state.
- ⏳ The live check of the ORLY split and the FISV repair comes when the run reaches them.

## Notes / follow-ups
- ^DJI.CME still fails: the account has no Dow index data subscription. DIA (the Dow ETF) is now in the list as a stand-in.
- `graphify update .` was skipped, because graphify isn't installed on this machine.
- Not committed yet.

## Addendum: 337 more instruments and the Dow retry fix (08:05)
- **List:** 285 → 622 instruments. Added:
  - the rest of the S&P 500 (312 names, from Wikipedia's member list on 2026-12-18);
  - 10 growth names not already in it: SNOW, NET, RBLX, U, SOFI, UPST, PINS, SNAP, SPOT, ETSY;
  - 15 ETFs: TLT, IEF, HYG, LQD, GLD, SLV, EFA, EEM, VEA, VOO, VTI, ARKK, SMH, SOXX, AGG.
  - The user's "next 50 NYSE large caps" choice is fully covered by the S&P 500 additions.
- **Exchange groups:**
  - Each symbol's group comes from IB itself, via contract details (client id 1102, a script in the scratchpad), not from guesses. The result: NYSE 290, NASDAQ 35, ARCA 10, and BATS 2 (CBOE and ARKK, in a new BATS group).
  - IB knows ROKU under no security definition at all, so it was left out.
- **Priority:** all new names are non-priority, so the 109 priority instruments still sync first.
- **`ib_errors.classify`:** a 162 error saying "market data packages are not subscribed" is now `NO_PERMISSION`. Before, it fell through to `OTHER` and was retried 3 times, costing about 12 minutes per run on ^DJI.CME. It's now reported as unavailable straight away. A new test covers it; `pytest tests/trading` gives 50 passed.
- The sync was restarted with the new list (task `bxs21foj7`).

## Addendum: state-file save retry on Windows (16:25)
- **What happened:** the 12:18 UTC run crashed after 4 minutes with `PermissionError: [WinError 5] Access is denied` in `os.replace(... sync_state.json)`. On Windows, a file can't be replaced while another process has it open, and the dashboard's data health widget (`apps/api/app/lib/sync_health.py`) reads `sync_state.json`. The crash happened while the sync was saving state every few milliseconds, as it skipped stocks that were already up to date.
- **Fix:** `apps/trading/data_sync/state.py` now replaces the file through `_replace_with_retry`, which makes up to 40 attempts 0.25 s apart (about 10 s) before giving up.
- **Verification:** new test `test_state_save_retries_while_file_is_locked`; `pytest tests/trading` gives 51 passed. The sync was restarted afterwards.
- **Separately:** the 08:03–16:17 run stopped on IB error 1100, a brief loss of IB Gateway's connection to IBKR that it recovered from on its own. A wait-for-reconnect change has been proposed to the user but not built.

## Addendum: wait for IB Gateway to reconnect (16:50)
- **Why:** two runs ended on IB error 1100, when IB Gateway lost its link to IBKR: last night, and 2026-12-18 at 16:17. Both times the gateway recovered by itself within seconds, but the sync quit.
- **`sync.py`:**
  - `backfill()` now goes through `_backfill_with_reconnect()`. On a connection-loss `SyncError` it logs `connection_lost`, saves state, and calls `wait_for_reconnect()`. That function closes the client, waits 15 s, reconnects, and probes IB with one contract-details request. It counts as recovered only when IB answers: while the gateway has lost IBKR, it still accepts API sockets.
  - It keeps trying for up to 300 s (`RECONNECT_WAIT_SECONDS`), then logs `reconnect_gave_up` and stops the run as before.
  - The stock that was interrupted is tried again. At most 2 reconnects are allowed per stock, so a flapping link can't loop forever.
- **`ib_errors.py`:** 1101/1102 ("connectivity restored") are now `INFO`. Before, they counted as connectivity failures.
- **Tests:**
  - a reconnect that succeeds on the 2nd attempt, after which the stock is retried and topped up;
  - a reconnect that never succeeds still stops the run;
  - restored messages aren't failures.
  - `pytest tests/trading` gives 54 passed.
- The sync was restarted with this code at 434 of 622 instruments.

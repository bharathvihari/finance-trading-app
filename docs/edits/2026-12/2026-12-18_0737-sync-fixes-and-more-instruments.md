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

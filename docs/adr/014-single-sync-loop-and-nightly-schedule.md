# ADR-014: One Sync Loop, Priority Order, and a Nautilus-Clock Nightly Schedule

## Status
Accepted (2026-12-16).

## Context
The first design had two jobs: a one-time history backfill and a separate daily incremental job, each with its own
loop and rules. Both end up doing the same first step (fetch recent days for each stock), and keeping two loops in
step is extra code and extra ways to fail. Adding a new stock also needed a decision about which job picks it up.

## Decision
- **One loop**, `python -m data_sync.cli backfill`, used both for the first full backfill and every night.
  (`daily` is kept as an alias of the same command.)
- **Order:** stocks marked priority in `config/nautilus_sync.yaml` first, then the rest, each in config order.
  A stock added to the non-priority list is reached only after every priority stock is done.
- **Per stock, every run:**
  1. *Top-up:* ask IB for (newest stored day − 3 days) up to now; check the 3 overlap days against stored bars;
     save only days not yet stored. Today's bar is never saved before 17:00 New York (session closed).
  2. *History walk* (only until the stock is marked complete): ask for one year at a time, ending at the oldest
     stored day, walking back to the earliest date IB has data for (IB's head timestamp, `reqHeadTimeStamp`,
     asked once per stock and kept in state). If IB gives no earliest date, stop after 2 empty years or at 1970.
     *(Amended 2026-12-16: the first version stopped only on 2 empty years. IB answers requests before a
     stock's first day with silence or an "Invalid end time" error, each costing the full 2-minute timeout,
     so that cost 5–15 minutes per stock.)*
  3. *Gap check and repair* against the trading calendar (ADR-015).
  4. Mark history complete. On later nights only step 1 runs, so a normal night costs one request per stock.
- **Window edges:** each history request ends at 00:00 UTC of the oldest stored day (evening of the previous day in
  New York), so consecutive windows overlap by a day rather than leaving a gap. The duplicate guard drops the overlap.
- **Duplicates:** a bar is skipped only if that exact day is already stored, so re-runs never duplicate and holes can
  still be filled.
- **Schedule:** `python -m data_sync.scheduler` uses Nautilus's `LiveClock` time alerts to run the loop at
  22:00 America/New_York on weekdays, and runs at once on start if the last scheduled run was missed.
  `scripts/register-nautilus-sync-task.ps1` registers it as a Windows logon task (not yet registered).
- **Scope:** daily bars only, for the instrument list in `config/nautilus_sync.yaml` (the same list as the earlier
  `config/market_data.backfill.yaml`, with KHC moved to NYSE and the Dow given its IB name DJI).

## Consequences

### Good
- One code path to test and reason about. Interrupted runs resume where they stopped.
- New stocks get their full history automatically on the next nightly run, after the priority list.

### Bad
- A night with a newly added stock runs longer (one request per year of that stock's history).
- The loop is sequential; with IB pacing, the first full backfill of ~213 instruments takes hours.
- Instruments IB cannot resolve (currently EA and WBD, delisted in 2026; PSKY; the AGPXX money market fund) are
  reported as unresolved on every run until removed from the list.

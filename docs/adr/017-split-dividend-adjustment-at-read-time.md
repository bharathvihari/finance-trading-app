# ADR-017: Split and Dividend Adjustment at Read Time, With Corporate Events Fetched After Every Sync

**Date:** 2026-12-17
**Status:** Accepted

## Context
- The requirement docs said stored bars were "unadjusted" and listed "split/dividend adjustment" as pending.
- IBKR's documentation says otherwise for the bars the sync stores. **TRADES bars (Nautilus `LAST`) are adjusted for
  splits but not for dividends, as of the moment they are downloaded.** So:
  - History downloaded in one go after a split is already split-adjusted. Adjusting it again would double-count.
  - A split **after** the download leaves the older stored days on the old scale and new days on the new scale. The
    sync's overlap check flags this (`overlap_mismatch`) but never overwrites stored bars (ADR-015).
  - Dividends are never in the stored prices, but total-return views (comparison, portfolio performance) need them.
- Split, dividend and earnings dates are already fetched from Yahoo into Postgres `market_data.corporate_events`. Until
  now that happened only once a week, so a stock added to the list waited up to a week for its events.
- The owner asked that a stock added to the list gets its split/dividend handling the same day it is synced.

## Decision
- **Adjust when prices are read, never in storage.** The catalog keeps exactly what IB sent; ADR-013 is unchanged.
  `apps/api/app/lib/price_adjust.py` offers three modes:
  - `none`: as stored;
  - `splits`;
  - `total`: splits + dividends.
- **Splits are adjusted only where the data really jumps.**
  - For each split date, compare the last close before it with the first open on or after it.
  - If that jump is closer to the split ratio than to "no change", divide earlier prices by the ratio (and multiply
    volume).
  - Otherwise the split is already in IB's history and is skipped.
  - Works for reverse splits too.
- **Dividends** (`total` mode): every price before an ex-date is multiplied by `1 - dividend / previous close`, the
  usual total-return method. Yahoo's amounts are per current share, which matches split-adjusted prices.
- **Defaults per widget:**
  - price chart and market overview: `splits`, the usual way charts show prices;
  - comparison chart: `total`.
  - Each widget has an Adjust choice. When no events are available, the note under the widget says so and prices
    are shown as stored.
- **Events after every nightly sync.**
  - The scheduler (`apps/trading/data_sync/scheduler.py`) runs the config's `after_sync` steps after each run, also
    with `--once`, whatever the run's result. Each step runs in its own process from the repo root.
  - The step is `fetch_events` (`python -m jobs.fetch_events`, all stocks).
  - A stock added today is synced and has its events the same night. Nothing else needs recalculating, because
    adjustment happens on read.
  - The weekly ARQ `fetch_events_task` stays as a backup.

## Consequences
- **No stored data is rewritten**, and every view can switch adjustment on or off.
- **Each read costs** one Postgres query for all events (cached 10 minutes) and a small calculation per instrument.
  The market overview caches its table for 5 minutes.
- **The jump test could, in theory, mistake a real price crash on a split date for an unadjusted split.** Accepted:
  a move of 50% or more on exactly that day, without a split, is very unlikely.
- **An `overlap_mismatch` caused by a split is now handled on read**, but the stored history stays mixed. Re-downloading
  that stock's history is still the clean fix; the data health widget says so.
- **Adjustment depends on Postgres and on Yahoo's event data.** Without Postgres, widgets show stored prices and say so.
- **The rolling metrics job** (`precompute_metrics`) still uses stored prices. Moving it to adjusted prices is a
  follow-up.

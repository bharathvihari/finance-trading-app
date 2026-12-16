# ADR-015: Data Quality for Daily Bars: Overlap Check, Trading Calendar Gaps, Yahoo Fallback

## Status
Accepted (2026-12-16).

## Context
Testing on AAPL showed IB's historical socket data is mostly complete but not perfect:
- 7 trading days from 1980–2026 were missing (1981-08-10, 1983-09-23, 1986-12-11, 2004-01-29, 2004-01-30,
  2004-02-09, 2004-02-10), and re-asking IB did not return them.
- IB does not publish historical exchange holidays, so a missing day cannot be told apart from a holiday using IB alone.
- Already stored bars could silently disagree with what IB sends later (revisions, bad prints).

## Decision
- **Overlap check.** Each top-up compares the 3 overlap days with stored bars before saving. Open/high/low/close must
  match within 0.0001 and volume within 1% (IB revises the last day's volume slightly). A mismatch is logged
  (`overlap_mismatch`), recorded on the stock in `sync_state.json` and shown in `status`. Stored bars are never
  overwritten automatically.
- **Trading calendar.** Use the open-source `exchange_calendars` package (XNYS, XNAS, from 1970), which includes
  one-off closures (9/11, Hurricane Sandy, national days of mourning). Exported to `data/calendars/` as a trading-day
  file and a holiday CSV per exchange (`python -m data_sync.cli calendar`).
- **Gap check and repair.** After a stock's history walk, compare stored days with calendar sessions from its first
  stored day. Re-ask IB for missing days in short windows. Days IB still does not send are recorded as IB-missing.
- **Yahoo fallback, only for IB-missing days.** Fetch the day from Yahoo Finance (`yfinance`, unadjusted). Yahoo
  prices use a different split basis, so scale them by the median IB/Yahoo price ratio over nearby common days.
  Fill only if at least 5 nearby days exist and the ratio spread is under 3%. If Yahoo lacks the day or shows zero
  volume, leave it **blank** and record why. Every filled bar is logged in `data/nautilus_catalog/supplemental_bars.csv`
  with Yahoo's raw values and the ratios used. Old Client Portal data is deliberately not used as a source.
- `python -m data_sync.cli gaps [--repair]` lists or repairs gaps on demand.

## Consequences

### Good
- Holes are found and filled with a traceable source; real no-trade days stay blank instead of being invented.
- Silent changes in IB data are caught on every nightly run.
- AAPL result: 6 of 7 days filled from Yahoo (price ratios 8.00 before 1987 and 2.00 in 2004, spreads 0.6–1.3%);
  1981-08-10 left blank (Yahoo shows zero volume).

### Bad
- The catalog mixes sources. Anything that needs IB-only data has to exclude rows listed in `supplemental_bars.csv`.
- Scaled Yahoo bars are approximations, rounded to IB's price precision.
- Two extra dependencies (`exchange_calendars`, `yfinance`); Yahoo has no official API and may change or rate-limit.
- There is no command yet to clear a flagged overlap mismatch; it is removed by editing `sync_state.json`.

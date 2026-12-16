# ADR-013: NautilusTrader ParquetDataCatalog as the Store for Daily Bars

## Status
Accepted (2026-12-16). Supersedes ADR-001 (Postgres hot + Parquet cold) and ADR-003 (DuckDB metadata and
Parquet query engine) **for price bars only**. Postgres remains the application database (ADR-010).

## Context
ADR-001 split bars between Postgres (recent months) and hive-partitioned Parquet (older), with an archive job moving
rows between them. ADR-003 added DuckDB for job metadata and Parquet queries. With the sync moving to Nautilus
(ADR-012), bars arrive as Nautilus `Bar` objects, and the backtest engine reads Nautilus's own catalog format.
Keeping a second format would mean converting both ways.

Daily bars are small: about 250 rows per stock per year, roughly 213 instruments, decades of history. A few hundred
MB at most. There is no performance need for a separate hot tier.

## Decision
- Store all daily bars in a Nautilus `ParquetDataCatalog` at `data/nautilus_catalog/` (git-ignored).
  Layout is Nautilus's own: `data/bar/<BAR_TYPE>/<start_ts>-<end_ts>.parquet` plus instrument definitions.
- Bar type per instrument: `<ID>-1-DAY-LAST-EXTERNAL`, unadjusted trade bars, regular trading hours.
  Timestamps follow Nautilus/IB daily convention: `ts_event` = 00:00 UTC of the session date.
- Sync progress lives in a small JSON file beside the catalog (`sync_state.json`), not in DuckDB.
- Bars filled from a non-IB source are logged in `supplemental_bars.csv` in the catalog (ADR-015).
- After each run the catalog is consolidated into one file per instrument.

## Consequences

### Good
- Backtests read synced data directly; no conversion step.
- One store, no hot/cold boundary, no archive job.
- File-based; backup is a folder copy.

### Bad
- The API's existing bar read path (Postgres `market_data.daily_bars` + DuckDB over `data/parquet/price-data`) does not
  read the catalog yet. The dashboards need a reader for the catalog (Nautilus `catalog.bars()` or DuckDB over its
  Parquet files) before they can use the new data.
- Nautilus requires catalog files to cover disjoint time ranges, so filling a hole inside a file means rewriting that file.
- The catalog format is tied to the Nautilus version (1.220.0). An upgrade may need a catalog migration.
- Prices are unadjusted; split/dividend adjustment has to be applied at read time for charts and returns.

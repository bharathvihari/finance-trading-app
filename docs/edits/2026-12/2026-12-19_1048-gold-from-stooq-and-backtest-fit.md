# Edit Log — 2026-12-19 10:48

**Topic:** Gold from 1970 in the Nautilus catalog (Stooq before IBKR) and gold bars fit for backtests.

## Goal
The user chose Stooq as the official gold source before IBKR (ADR-024) and wants the data in the Nautilus
catalog so strategies can be backtested on it. End state: one daily `XAUUSD.SPOT` series from 1970 that a
NautilusTrader backtest loads without errors.

## Design (decisions)
- **Switch-over at IBKR's first stored bar, not a fixed date** — IBKR's head date is 2010-06-08 but its first bar is 2010-06-09; Stooq fills everything before the first bar so there is no gap.
- **Stooq days are permanent, not stand-ins** — the user made Stooq the official pre-IBKR source; the date range is recorded under `stooq` in `markets_state.json` so every Stooq day can be told apart.
- **The file is downloaded by hand** — Stooq blocks scripts with a proof-of-work check; the code reads the saved file only and never works around it.
- **Fix volume precision at the source** — gold bars stored volume with 0 decimals while the instrument definition has size precision 2, which a backtest refuses. `Series.size_precision` now drives the bar's volume, and older bars are rewritten once (`fix_volume_precision`), because changing the definition instead would have meant whole-ounce trades only.

## Changes
Created:
- `docs/adr/024-gold-history-stooq-before-ibkr.md` — the source decision, comparisons and consequences.

Modified:
- `apps/trading/data_sync/markets.py` — `parse_stooq_csv`, `ibkr_first_day`, `import_gold_stooq`, `import-stooq` command, Stooq range in `status`; `Series.size_precision`, `make_bar` volume precision, `fix_volume_precision` run on every `markets` command.
- `apps/trading/data_sync/config.py` — `GoldConfig.stooq_file`, `GoldConfig.stooq_start`.
- `config/nautilus_sync.yaml` — the two Stooq settings with download instructions.
- `tests/trading/test_markets_sync.py` — Stooq import fills only days before IBKR and is repeatable; refuses without IBKR data or with a non-price file; bars match definitions and old bars are rewritten.
- `docs/architecture.md`, `docs/data-sync/markets.md`, `docs/evolution/project_evolution_challenges.md` — gold sources by date and how to load Stooq.

## Verification
- `pytest tests/trading`: 92 passed.
- Live import: 10,269 Stooq days (1970-01-05 to 2010-06-08) written; IBKR from 2010-06-09; overlap with IBKR on 4,265 days, median difference 0.02%, max 1.06%.
- 14,538 stored gold bars rewritten with volume precision 2.
- NautilusTrader check: `ParquetDataCatalog` loads the `XAUUSD.SPOT` definition and 14,538 bars (sorted, no duplicates); a `BacktestEngine` with venue SPOT ran over all of them without error (before the fix it stopped with "bar.volume.precision=0 did not match instrument.size_precision=2").
- Not covered: `graphify update .` (graphify is not installed on this laptop).

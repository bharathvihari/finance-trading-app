# ADR-024: Gold history before June 2010 comes from Stooq

**Date:** 2026-12-19
**Status:** Accepted (built and loaded 2026-12-19)

## Context
IBKR's spot gold (`XAUUSD.SPOT`, ADR-022) starts on 2010-06-08. The user needs daily gold from at least 1980
to compare investments with gold. Free sources checked:
- Stooq XAUUSD: daily London spot from 1970 (quarterly before 1970). Free download by hand in a browser;
  scripts are blocked by a proof-of-work check and need an API key, so the file is downloaded by the user.
- World Bank Pink Sheet and IMF: monthly averages of the London 3 PM fix (IMF only from 1992).
- World Gold Council monthly averages: needs a login; same London fix as the World Bank.
- FRED's LBMA series: removed. Bundesbank: yearly Frankfurt prices in Deutsche Marks only.
- Yahoo GC=F: COMEX futures from 2000, not spot. IBKR gold futures from 2019, GLD from 2004.

How Stooq compares:

| Period | Compared with | Typical difference |
|---|---|---|
| 2010 onward | IBKR spot, daily (4,265 days) | 0.04% |
| 2000-2010 | Yahoo COMEX futures, daily | 0.24% |
| 1992-2009 | World Bank monthly London fix | 0.06%, no month over 2% |
| 1970-1991 | World Bank monthly London fix | Stooq about 1% higher; 100 of 144 months in 1970-1981 over 0.5%, largest Dec 1980 +12.87% |

## Decision
- The user chose Stooq as the official source for gold before IBKR:
  - **1970 up to the day before IBKR's first stored bar: Stooq daily XAUUSD** (open, high, low, close).
    Loaded: 1970-01-05 (Stooq's first daily row) to 2010-06-08, 10,269 days.
  - **From IBKR's first stored bar (2010-06-09) onward: IBKR spot gold**, as in ADR-022 (backup gold-api.com
    for the newest day). IBKR reports 2010-06-08 as its earliest date but sent no bar for it, so Stooq
    covers that day too.
- Stooq bars go into the same series `XAUUSD.SPOT-1-DAY-LAST-EXTERNAL` and are recorded as coming from Stooq,
  so every day before IBKR's first day can be told apart. IBKR days are never overwritten by Stooq.
- The Stooq file is kept by hand in `data/manual/stooq_xauusd_d.csv` (git-ignored; not ours to publish).
  Refreshing it means downloading it again in a browser; no code works around Stooq's download check.

## Consequences
- Gold has one daily series from 1970, with no visible step at June 2010 (the two sources match within 0.04%).
- Before 1992 Stooq runs about 1% above the official London fix, more in some months (late 1975-76, mid-1978,
  late 1979, Dec 1980, Aug 1981). Long-term charts and returns from that period carry that uncertainty.
  The comparison is in `data/manual/gold_stooq_vs_worldbank_monthly.csv`.
- If the World Gold Council file becomes available, it can be compared again; this decision does not wait on it.
- Loaded with `python -m data_sync.markets import-stooq` (state under `stooq` in `markets_state.json`). Where both
  have the day (4,265 days from 2010) Stooq and IBKR differ by 0.02% (median), 1.06% at most.
- The bars are ordinary Nautilus bars with the `XAUUSD.SPOT` instrument definition, so NautilusTrader backtests
  load them from the catalog like any stock (checked with a BacktestEngine run over all 14,538 days).
  Loading them exposed that gold bars stored volume with 0 decimals while the definition says 2, which a
  backtest refuses; bars are now built to match and older ones are rewritten on the next `markets` run.

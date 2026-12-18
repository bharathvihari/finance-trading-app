# ADR-022: Spot gold and the dollar-rupee rate in the price catalog

**Date:** 2026-12-18
**Status:** Accepted

## Context
The user wants to show what an investment made in rupees was worth in dollars on the day it was made, and to
compare investments with gold. That needs the full daily history of the dollar-rupee rate and of the world
gold price, kept up to date every night, plus live values for the dashboards. The user ruled out futures and
gold funds: only the spot price of physical gold, which moves with what Indian and international gold
websites show.

## Decision
- Two daily series in the Nautilus catalog, under the same bar name as the stocks so all widgets read them:
  `XAUUSD.SPOT-1-DAY-LAST-EXTERNAL` (US dollars per troy ounce) and `USDINR.FX-1-DAY-LAST-EXTERNAL`
  (rupees per dollar). New module `apps/trading/data_sync/markets.py` (`history`, `daily`, `status`),
  config section `markets:`, nightly after-sync step `markets_daily`, state in `markets_state.json`.
- Gold: IBKR's London spot gold (commodity contract XAUUSD on SMART, daily midpoint bars, read with the plain
  IBKR API client on client id 1104, because the Nautilus adapter cannot name a commodity without an
  exchange). History walks back a year at a time to IBKR's first day. Nightly backup when IBKR fails:
  gold-api.com's free spot price (no key) stored as a close-only stand-in for the gold day that ended at
  17:00 New York time, replaced by IBKR's bar the next time IBKR answers.
- Dollar-rupee: history from the US Federal Reserve's daily rate (FRED DEXINUS, from 1973, no key). The Fed
  publishes weekly, a few days late, so the newest days come from Yahoo (INR=X), or the European Central
  Bank's euro rates if Yahoo fails. Those are stand-ins: the Fed's figure replaces them when published.
- Every replacement compares the two figures; a gap over 0.5% is recorded as an overlap mismatch (data
  health widget). Stored days from the main source are never overwritten.
- Live values: gold IBKR (bid/ask midpoint) then gold-api.com, never Yahoo (its gold is a futures price) and
  not Google (GOOGLEFINANCE has no spot gold, tested). Rupee: Yahoo then the Google Sheet
  (`GOOGLEFINANCE("CURRENCY:USDINR")`, tested); IBKR has no rupee pair.
- New widget group "Gold and USD/INR".

## Consequences
- Rejected: Yahoo GC=F (futures), gold ETFs such as GOLDBEES (include Indian duty), LBMA prices (licensed,
  removed from FRED in 2022), Swissquote's public quote feed (not a documented service), India's FBIL / RBI
  reference rate (site terms unclear for automated downloads).
- How far back IBKR's spot gold goes is only known after the first run on the home laptop.
- A gold stand-in is the price at the time the nightly job ran, not the exact 17:00 close; it is marked and
  replaced. Days IBKR misses for several nights cannot be filled by the backup (it has no history).
- Converting old investments needs a rule for weekends and holidays (use the last rate before the day);
  that belongs to the currency-conversion work (requirements items 30-31), not to this storage.
- Both series get NautilusTrader instrument definitions (CurrencyPair XAU/USD and USD/INR,
  `data_sync/instrument_defs.py`) so backtests can use them.

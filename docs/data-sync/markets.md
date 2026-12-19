# Gold and the dollar-rupee rate (ADR-022)

Two daily series in the price catalog:

| Series | Catalog id | Unit | Main source | Backup |
|---|---|---|---|---|
| Spot gold | `XAUUSD.SPOT` | US dollars per troy ounce | IBKR London spot gold (midpoint) | gold-api.com (free, no key) |
| Dollar-rupee | `USDINR.FX` | rupees for one dollar | US Federal Reserve daily rate (FRED DEXINUS, from 1973) | Yahoo `INR=X`, then ECB euro rates |

Spot only: no futures (Yahoo GC=F) and no gold funds.

Gold sources by date (ADR-024): **1970 to 2010-06-08 Stooq** daily XAUUSD, **2010-06-09 onward IBKR**.
Before 1992 Stooq runs about 1% above the official London fix.

Loading the Stooq part (once; re-running adds nothing):
1. In a browser, open https://stooq.com/q/d/?s=xauusd and click "Download data in csv file". Stooq blocks
   scripts, so this step is by hand.
2. Save it as `data/manual/stooq_xauusd_d.csv` (git-ignored).
3. With IBKR gold already stored: `cd apps/trading` then `python -m data_sync.markets import-stooq`
   (`--file PATH` for another location). Only days before IBKR's first bar are added.

## First run (home laptop)

IB Gateway must be running and logged in for gold. From the repo root:

    cd apps/trading
    python -m data_sync.markets history          # both series
    python -m data_sync.markets history --only usdinr   # just the rate (no IB Gateway needed)
    python -m data_sync.markets status

`history` for gold asks IBKR how far back its spot gold goes and walks back a year at a time (about one
request per year). Note the first day in the output (`ib_first_day` in `markets_state.json`).

## Every night

The scheduler runs `python -m data_sync.markets --quiet daily` after the US sync
(`after_sync.markets_daily: true` and `markets.enabled: true` in `config/nautilus_sync.yaml`).

- Gold: the newest days from IBKR. If IBKR does not answer, gold-api.com's price is stored as a close-only
  stand-in for the gold day that ended at 17:00 New York time; IBKR's real bar replaces it next time.
- Dollar-rupee: the Fed's newest published days (it is about a week behind), and Yahoo (or ECB) for the
  days after. Yahoo/ECB days are stand-ins, replaced by the Fed's figure once published.
- A stand-in that differs from the replacing figure by more than 0.5% shows as an overlap mismatch in the
  data health widget. Logs: `data/logs/markets_sync/`.

## Live values on the dashboards

- Gold: IBKR (bid/ask midpoint), then gold-api.com. Google Finance has no spot gold.
- Dollar-rupee: Yahoo, then the Google Sheet (`GOOGLEFINANCE("CURRENCY:USDINR")`).

Widget group: "Gold and USD/INR".

# Handoff between the work laptop and the home laptop

How it works (rules in `CLAUDE.md`, section 8):
1. On arrival, `git pull`, then ask Claude to "check the handoff". Claude reads this file and does the open tasks
   meant for this machine (`MACHINE_ROLE` in `.env`).
2. Each task gets its result written under it and its status changed (`open` -> `done` or `blocked`).
3. Before leaving, Claude adds any tasks the other machine must do, and the file is committed and pushed with
   the code.

Task format:

    ### H-<number> <short title>
    - **For:** home | work      **Status:** open | done | blocked      **Added:** YYYY-MM-DD by <machine>
    - **Why:** one line
    - **Steps:** numbered commands or actions
    - **Done when:** the check that proves it worked
    - **Result:** (filled in by whoever does it: date, outcome, numbers, problems)

Numbers only go up; finished tasks move to "Done" at the bottom (newest first) so the history stays.

---

## Open

### H-006 Create the money ledger tables and set up the accounts
- **For:** home      **Status:** open (steps 1-2 done; step 3 waits for the owner)      **Added:** 2026-12-18 by work
- **Why:** the money ledger and the real return (ADR-023, `docs/ledger.md`) were written on the work laptop, which has no Postgres; the tables and a first real use need the home database.
- **Steps:**
  1. `git pull`, then `pip install -r apps/api/requirements.txt` (new: `pyxirr`) in the API's environment, and rebuild the API container if it runs in Docker.
  2. Create the tables: `docker compose exec -T postgres psql -U trading_user -d trading_app < ../data/postgres/init/008_ledger.sql`.
  3. With the owner: add the people (Me in USD; Father and Wife in INR), the ADCB bank account (AED), and the brokers IBKR, eToro and Sarwa (USD), each with its opening date and balance (`docs/ledger.md` section 2). The owner chooses the dates.
  4. Enter one real transfer from ADCB to IBKR (AED sent, USD received) and run `python -m jobs.ledger show`.
  5. Open FINOS Workspace, "Money" tab: the three widgets show the person's accounts.
- **Done when:** `show` lists the accounts with the right balances; the transfer shows a transfer cost; the "Real return (XIRR)" widget shows put in, worth now and an XIRR for IBKR; the full test suite passes (`python -m pytest tests -q`).
- **Result:** 2026-12-18 home:
  - Step 1: `pyxirr` 0.10.8 and `google-auth` installed (the API runs in local Python on this laptop, not Docker).
  - Step 2: the 7 tables (`ledger_people`, `ledger_accounts`, `ledger_entries`, `ledger_lines`, `balance_checks`, `stock_tags`, `trade_tags`) were created in the `fta-postgres` container. Note: on this laptop the user is `postgres` and the database `trading_db` (from `.env`), not `trading_user`/`trading_app` as written above.
  - Full suite after merging: 172 passed.
  - Steps 3-5 wait for the owner's account dates and opening balances.

### H-001 Install the new packages and the Google Sheet settings
- **For:** home      **Status:** blocked (key file not yet copied to this laptop)      **Added:** 2026-12-18 by work
- **Why:** live prices now use a Google Sheet as the last backup (ADR-021); it needs `google-auth` and the robot account's key file.
- **Steps:**
  1. `git pull`, then `pip install -r apps/api/requirements.txt` in the API's environment (and rebuild the API container if it runs in Docker), and also in the Python the nightly scheduler uses (its new `check_live_sources` step runs `scripts/check_live_prices.py`).
  2. Copy the key file `C:\Vihari\Lanosrep\ClaudePersonal\.secrets\google-sheets-service-account.json` from the work laptop by hand (USB / private drive, never git) to the same kind of private folder on the home laptop.
  3. In the home laptop's `.env` add `MACHINE_ROLE=home`, `LIVE_PRICES_SHEET_ID=1GhAoKMBqXpy3LjFY7-rRpz94EzyYmkr36YDMy3grPNw` and `GOOGLE_SHEETS_KEY_FILE=<path to the copied key file>`.
- **Done when:** `python scripts/check_live_prices.py` shows the Google Sheet answering 7/7, gold-api.com 1/1 and Yahoo 7/7 (and IBKR 4/4 while IB Gateway runs: three US prices and spot gold).
- **Result:** 2026-12-18 home:
  - Step 1: packages installed in the one Python this laptop uses (the API, the sync and the scheduler share it).
  - Step 3: `MACHINE_ROLE=home` and `LIVE_PRICES_SHEET_ID` added to `.env`.
  - Step 2 not done: the key file isn't on this laptop (`C:\Vihari\Lanosrep\...` doesn't exist here), so `GOOGLE_SHEETS_KEY_FILE` is still empty.
  - `check_live_prices.py`: Yahoo 7/7, gold-api.com 1/1, IBKR 3/4 (AAPL, SPY and gold answered; ^NDX gave no price, probably no index market data on this account), Google Sheet "not set up".

### H-002 First fill of the Indian stocks history
- **For:** home      **Status:** done      **Added:** 2026-12-18 by work
- **Why:** Indian stocks and indices (ADR-020, `docs/data-sync/india.md`): history from NSE's public archive. The nightly update now also uses NSE's daily files (Yahoo only stands in until NSE publishes a day), and every Indian stock and index gets a NautilusTrader instrument definition so backtests can use it.
- **Steps:**
  1. `cd apps/trading` then `python -m data_sync.india history` (about 4-5 hours the first time; restartable if stopped).
  2. `python -m data_sync.india status`.
  3. From the repo root: `python -m jobs.fetch_events` (with `PYTHONPATH=apps/workers;apps/trading`), so bonus issues and splits are known for the Indian stocks.
- **Done when:** `status` shows every Nifty 50 / Next 50 stock and the five indices up to the last Indian trading day, with no errors; the "India (NSE stocks and indices)" group shows in the overview widget; `python -c "from nautilus_trader.persistence.catalog import ParquetDataCatalog as C; print(len([i for i in C('data/nautilus_catalog').instruments() if i.id.venue.value in ('NSE','BSE')]))"` (from the repo root) prints about 105.
- **Result:** 2026-12-18 home:
  - **History:** `data_sync.india history` stored 592,012 daily bars for all 105 instruments, with no errors. Most stocks start 1994-11-03 (NSE's first file); ^NIFTYNEXT50 starts 2007-09-17 and ^INDIAVIX 2008-03-03. 104 instruments run to 2026-12-18; ^SENSEX.BSE (Yahoo) runs to 2026-12-17. The 445 MB archive is in `data/nse_archive`.
  - **Two stops on the way:** NSE timed out three times on `ind_close_all_24022017.csv`, which stopped the run. `nse_archive.py` now skips a file that times out and stops only after 5 in a row. The day itself was an NSE holiday (Mahashivratri), so nothing is missing. One damaged 1995-09-06 stock file was downloaded again.
  - **Catalog check:** it prints 105 NSE/BSE instruments.
  - **Events:** `jobs.fetch_events` (all stocks, US and India) upserted 110,744 rows. India got 177 splits/bonus issues, 2,817 dividends and 2,253 earnings dates.
  - **Overview widget:** after restarting the widget backend with the merged code, `market_overview` lists 104 NSE stocks and indices and ^SENSEX (BSE), plus `XAUUSD.SPOT` and `USDINR.FX` (groups `NSE` and `markets`).

### H-003 First fill of spot gold and the dollar-rupee rate
- **For:** home      **Status:** done      **Added:** 2026-12-18 by work
- **Why:** spot gold and USD/INR (ADR-022, `docs/data-sync/markets.md`). The IBKR gold part could not be tried on the work laptop.
- **Steps:**
  1. IB Gateway running and logged in.
  2. `cd apps/trading` then `python -m data_sync.markets history`, then `python -m data_sync.markets status`.
  3. Write down how far back IBKR's spot gold goes (`ib_first_day` in `data/nautilus_catalog/markets_state.json`).
  4. If gold fails with an IBKR error (for example "no security definition" or "no market data permissions"), record the exact error here and set the task to `blocked`.
- **Done when:** `USDINR.FX` runs from 1973 to about a week ago (plus Yahoo stand-ins to yesterday), and `XAUUSD.SPOT` runs from IBKR's first day to the last finished gold day; the "Gold and USD/INR" widget group shows both; the catalog has instrument definitions for `XAUUSD.SPOT` and `USDINR.FX` (written by the same run).
- **Result:** 2026-12-18 home: `python -m data_sync.markets history` ran in about 1 minute alongside the US backfill, with no errors.
  - `XAUUSD.SPOT`: 4,269 days, 2010-06-09 .. 2026-12-17 from IBKR. **IBKR's spot gold starts on 2010-06-08** (`ib_first_day`); nothing older.
  - `USDINR.FX`: 13,520 days, 1973-01-02 .. 2026-12-11 from FRED, with 0 mismatches. The history run added no Yahoo stand-ins after 12-11; the nightly `markets daily` adds those.
  - Both instrument definitions are in the catalog.

### H-004 Restart the nightly scheduler and check the new steps
- **For:** home      **Status:** open (waiting: no scheduler set up on this laptop yet, and the first full US backfill is still running)      **Added:** 2026-12-18 by work
- **Why:** four new nightly steps run after the US sync: `nse_holidays` (asks NSE only in December), `india_daily` (now from NSE's daily files), `markets_daily` and `check_live_sources` (last).
- **Steps:**
  1. Restart the nightly scheduler (the "Nautilus sync" logon task, or `python -m data_sync.scheduler`) so it reads the new settings.
  2. The morning after: look at `data/logs/india_sync/` (lines `india_daily_stored` with `source: NSE`) and `data/logs/markets_sync/` for the newest run, at `data/nautilus_catalog/live_sources_check.json`, and at the data health widget.
- **Done when:** the steps ran without errors and data health shows the Indian stocks, gold and USD/INR as ok, plus one "Live prices: <source>" row per source (IBKR, Yahoo, Google Sheet and gold-api.com ok).
- **Result:**

### H-005 Free Alpaca and Finnhub keys
- **For:** home (and work, for testing)      **Status:** open      **Added:** 2026-12-18 by work
- **Why:** two more free live-price backups for US stocks (ADR-021); the code is ready and switches on when the keys are set. The nightly source check then tests them every night.
- **Steps:**
  1. Alpaca: sign up at alpaca.markets (free "Basic" market data, IEX), create an API key pair (paper account is enough).
  2. Finnhub: sign up at finnhub.io and copy the free API key.
  3. Put them in each laptop's own `.env` (never in git): `ALPACA_API_KEY_ID`, `ALPACA_API_SECRET_KEY`, `FINNHUB_API_KEY`.
- **Done when:** `python scripts/check_live_prices.py` shows Alpaca 2/2 and Finnhub 2/2 answered.
- **Result:**

---

## Next steps (not yet tasks for a machine)

The plan after the open tasks above, in order. When one is started, it becomes an `H-` task (or is built on the
work laptop) and leaves this list.

1. **Owner: download sample statements** and share them (they stay outside git):
   - IBKR: add the "Cash Transactions" and "Cash Report" sections to the Flex query, then one statement;
   - eToro account statement (.xlsx) with deposits, withdrawals and dividends;
   - Sarwa statement (trades and cash);
   - Zerodha (father's and wife's): Console tradebook and funds statement (ledger) as CSV;
   - mutual funds: the CAMS/KFintech consolidated statement (CAS) PDF and its password.
2. **Statement importers for the money side** (work laptop, from the samples): IBKR cash movements and reported
   cash into the ledger (deposits arrive from "In transit"), then eToro, Sarwa, Zerodha (trades + funds), and the
   CAS PDF with `casparser` (mutual fund buys, redemptions, dividends).
3. **Mutual fund prices:** daily NAVs from AMFI (free) into the catalog, so funds are valued like stocks.
4. **Stock and tag returns widget:** XIRR of one stock, several stocks or tagged trades ("any"/"all" tags),
   grouped by stock, tag or portfolio; the maths is ready in `apps/api/app/lib/returns.py`.
5. **Fixed deposits as investment accounts** with their own return (today they count as money taken out).
6. **Father's and wife's accounts:** people "Father" and "Wife" (INR), their Zerodha brokers and Indian banks,
   filled from step 2.
7. Small things: decide whether to delete the old `remove-old-sync` branch on GitHub; sign up for the free
   Alpaca and Finnhub keys (H-005).

## Done

(none yet)

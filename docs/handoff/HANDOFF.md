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

### H-001 Install the new packages and the Google Sheet settings
- **For:** home      **Status:** open      **Added:** 2026-12-18 by work
- **Why:** live prices now use a Google Sheet as the last backup (ADR-021); it needs `google-auth` and the robot account's key file.
- **Steps:**
  1. `git pull`, then `pip install -r apps/api/requirements.txt` in the API's environment (and rebuild the API container if it runs in Docker).
  2. Copy the key file `C:\Vihari\Lanosrep\ClaudePersonal\.secrets\google-sheets-service-account.json` from the work laptop by hand (USB / private drive, never git) to the same kind of private folder on the home laptop.
  3. In the home laptop's `.env` add `MACHINE_ROLE=home`, `LIVE_PRICES_SHEET_ID=1GhAoKMBqXpy3LjFY7-rRpz94EzyYmkr36YDMy3grPNw` and `GOOGLE_SHEETS_KEY_FILE=<path to the copied key file>`.
- **Done when:** `python scripts/check_live_prices.py` shows the Google Sheet answering 6/6 (and IBKR answering while IB Gateway runs).
- **Result:**

### H-002 First fill of the Indian stocks history
- **For:** home      **Status:** open      **Added:** 2026-12-18 by work
- **Why:** Indian stocks and indices (ADR-020, `docs/data-sync/india.md`): history from NSE's public archive.
- **Steps:**
  1. `cd apps/trading` then `python -m data_sync.india history` (about 4-5 hours the first time; restartable if stopped).
  2. `python -m data_sync.india status`.
  3. From the repo root: `python -m jobs.fetch_events` (with `PYTHONPATH=apps/workers;apps/trading`), so bonus issues and splits are known for the Indian stocks.
- **Done when:** `status` shows every Nifty 50 / Next 50 stock and the five indices up to the last Indian trading day, with no errors; the "India (NSE stocks and indices)" group shows in the overview widget.
- **Result:**

### H-003 First fill of spot gold and the dollar-rupee rate
- **For:** home      **Status:** open      **Added:** 2026-12-18 by work
- **Why:** spot gold and USD/INR (ADR-022, `docs/data-sync/markets.md`). The IBKR gold part could not be tried on the work laptop.
- **Steps:**
  1. IB Gateway running and logged in.
  2. `cd apps/trading` then `python -m data_sync.markets history`, then `python -m data_sync.markets status`.
  3. Write down how far back IBKR's spot gold goes (`ib_first_day` in `data/nautilus_catalog/markets_state.json`).
  4. If gold fails with an IBKR error (for example "no security definition" or "no market data permissions"), record the exact error here and set the task to `blocked`.
- **Done when:** `USDINR.FX` runs from 1973 to about a week ago (plus Yahoo stand-ins to yesterday), and `XAUUSD.SPOT` runs from IBKR's first day to the last finished gold day; the "Gold and USD/INR" widget group shows both.
- **Result:**

### H-004 Restart the nightly scheduler and check the new steps
- **For:** home      **Status:** open      **Added:** 2026-12-18 by work
- **Why:** three new nightly steps run after the US sync: `nse_holidays` (asks NSE only in December), `india_daily` and `markets_daily`.
- **Steps:**
  1. Restart the nightly scheduler (the "Nautilus sync" logon task, or `python -m data_sync.scheduler`) so it reads the new settings.
  2. The morning after: look at `data/logs/india_sync/` and `data/logs/markets_sync/` for the newest run, and at the data health widget.
- **Done when:** both steps ran without errors and data health shows the Indian stocks, gold and USD/INR as ok.
- **Result:**

---

## Done

(none yet)

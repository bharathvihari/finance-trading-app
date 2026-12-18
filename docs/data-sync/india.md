# Indian stocks (NSE): how to get and keep the prices

This guide covers getting Indian stock prices onto the home laptop and keeping them up to date. The
design reasons are in ADR-020.

- **History** comes from NSE's public archive of daily price files. There is one file per trading day,
  going back to November 1994.
- **The newest days** come from Yahoo, every night, automatically.

Nobody needs to log in anywhere, and no step needs a person once the history is in.

## What is in the list

The list is in `config/nautilus_sync.yaml`, section `india:`:

| Part | What it covers |
|---|---|
| `equities.priority_symbols` | The Nifty 50 stocks, taken from NSE's list of 2026-12-18 |
| `equities.symbols` | The Nifty Next 50 stocks |
| `indices` | Nifty 50, Nifty Bank, Nifty Next 50, India VIX, and Sensex (BSE, from Yahoo only) |

To add a stock, put its NSE symbol (for example `IRCTC`) in one of the two lists, then run `history`
again. The files already downloaded are reused, so this takes minutes and nothing is downloaded again.
NSE symbols are on nseindia.com, and on Yahoo without the `.NS` ending.

## First time (home laptop)

```powershell
cd C:\...\finance-trading-app
git pull
.\.venv\Scripts\Activate.ps1
cd apps\trading
python -m data_sync.india history
```

- **Running time:** the first run downloads about 7,700 stock files and 3,400 index files, with a pause
  of 1.5 seconds between downloads. That is about 4–5 hours and a few hundred MB, kept in
  `data\nse_archive\`.
- **Stopping and restarting:** you can stop it (Ctrl+C) and start it again. Files already downloaded
  are kept and not downloaded again.
- **To try it first on a short stretch:**
  `python -m data_sync.india history --symbols RELIANCE,TCS,NIFTY50 --from 2024-01-01`
  A run with `--from` does not count as the full history, so the full run afterwards still covers
  everything.
- **To check what is stored:** `python -m data_sync.india status`.

Then, from the repo root, load the split, bonus and dividend dates, so the charts can adjust the prices
(this needs Postgres running, as for the US stocks):

```powershell
cd ..\..
$env:PYTHONPATH="apps\workers"; python -m jobs.fetch_events
```

## Every night

Nothing to do. The scheduler (`python -m data_sync.scheduler`) runs these steps after the US sync,
around 22:00 New York, which is about 08:30 in India:

1. The US price sync (IB).
2. `fetch_events`: split, bonus and dividend dates, now including the Indian stocks.
3. `india_daily`: the newest days of every Indian stock and index, from Yahoo.

To run the last step by hand: `cd apps\trading; python -m data_sync.india daily`.

To turn off the Indian part, set `india.enabled: false`. To keep the history but stop the nightly
update, set `after_sync.india_daily: false`.

## How the data is checked

- **Each night,** the last 5 stored days are compared with Yahoo's. If a close differs by more than 0.5%,
  the data health widget shows an "overlap mismatch" for that stock. This usually means a split or bonus
  issue that Yahoo has already applied to earlier days. Stored days are never overwritten.
- **Renamed stocks** are followed back through NSE's own list of symbol changes. For example, ETERNAL's
  days before 9 April 2025 are read under ZOMATO.
- **A stock with no rows** in NSE's files is shown as a problem in data health ("check the symbol").
- **If NSE refuses a download** (it answers 403 or 429), the run stops and says so; nothing tries to
  get round it. Run it again later.

## Where things are

| What | Where |
|---|---|
| Prices | `data\nautilus_catalog\` as `RELIANCE.NSE`, `^NIFTY50.NSE`, `^SENSEX.BSE`. "&" is stored as "_": M&M is `M_M.NSE`. |
| NSE's files | `data\nse_archive\equities\<year>\`, `data\nse_archive\indices\<year>\`, plus `missing.json` (holidays) and `symbolchange.csv` |
| Progress and checks | `data\nautilus_catalog\india_state.json` |
| Logs | `data\logs\india_sync\<date>.jsonl` |

## Limits for now

- **Currency:** prices are in rupees (INR), and are not yet converted to USD in totals (item 31).
- **Live prices:** the market snapshot shows the last stored close for Indian stocks, not prices from
  during the day.
- **Demergers:** a demerger that NSE handles with a special price adjustment shows as a price drop,
  because Yahoo does not list it as a split. An example is Jio Financial, demerged from Reliance in
  July 2023.

## Trading holidays (NSE's own list)

- Kept in the repo: `config/calendars/nse_holidays.csv` (date, weekday, description), so both laptops have it.
- `python -m data_sync.nse_holidays update` reads NSE's public holiday list (stock segment) and adds new days. The
  nightly scheduler runs it (`after_sync.nse_holidays`), but it only asks NSE on 1, 8, 15, 22 and 29 December
  until next year's list is there (a missed night is caught up), or once a week if the current year is missing.
  It identifies itself honestly and stops if NSE refuses. `show` prints the list.
- The free Bombay calendar stays the base; NSE's list adds short-notice holidays (for example the Maharashtra
  election day, 15 Jan 2026). For 2026 both lists match exactly.
- Diwali Muhurat: NSE marks Laxmi Pujan with "*" (a one-hour evening session, which can be on a weekend:
  Sunday 8 Nov 2026). The history download also tries those dates, so the session's prices are kept.

## Nightly update from NSE (changed 2026-12-18)
- `python -m data_sync.india daily` now takes each new trading day from NSE's own daily files (one stock file and
  one index file per day, kept in `data/nse_archive/`), priority stocks first like the IBKR sync, and re-reads the
  last few stored days from the kept files to compare.
- A trading day whose NSE file is not published yet (or a night NSE refuses) gets Yahoo's bar as a stand-in
  ("provisional" in `india_state.json`); NSE's figure replaces it on a later night and any gap over 0.5% is
  recorded. SENSEX (BSE) still comes from Yahoo.
- Instrument definitions for every Indian stock and index are written to the catalog, so NautilusTrader
  backtests can use them.

# How the Nautilus data sync works

Short version: **one loop, stock by stock (priority list first). Every run tops up each stock's recent days; a stock's history is walked back year by year only until it is finished.**
Every request goes through NautilusTrader's IB historical client, and every bar lands in the Nautilus catalog
(`data/nautilus_catalog`).

## How a run starts

```powershell
cd apps\trading
python -m data_sync.cli backfill     # full history
python -m data_sync.cli daily        # the same loop; the nightly schedule uses this name
```

Each run does the same three steps first:

1. Read `config/nautilus_sync.yaml` and build the stock list. Priority stocks and indices go first, then the rest.
2. Connect to IB Gateway on port 4002.
3. Ask IB to confirm each stock, 25 at a time, and save the stock definitions to the catalog.
   Stocks IB doesn't recognise are marked "unresolved" and skipped.

## The loop

Code: `backfill()` and `_backfill_instrument()` in `apps/trading/data_sync/sync.py`.

### Outer loop: one stock at a time

```
for each stock in the list (priority list first, then the second list, in config order):
    IB didn't recognise it?             -> count as unresolved, go to next stock
    Step 1: top up the recent end                       (every stock, every run)
    Steps 2-4: history walk, gap check, Yahoo fill     (only until "history complete")
    save progress to sync_state.json
after the last stock: merge each stock's small files into one file per stock
```

One stock is finished completely before the next one starts. The order never changes, so priority stocks are always done first.
Once every stock's history is finished, a run is just one small top-up request per stock, which is what the nightly schedule does.

### Per-stock steps

Before starting, the sync looks up two dates in the catalog for this stock: the **oldest** stored bar and the **newest** stored bar.

**Step 1: top up the recent end.** This runs for every stock that already has data, on every run. It is skipped only when the newest stored bar is already the latest finished trading session. A brand-new stock has no data yet, so it goes straight to step 2.

```
ask IB for bars from (newest stored bar - 3 days) up to now
save only the bars not already stored
```

The 3-day overlap catches any day a previous run missed. Overlapping days are recognised and dropped, not saved twice.

**Overlap check.** Before saving, the overlap days IB sent again are compared with the bars already stored for those days:

```
for each re-sent day that is already stored:
    open, high, low and close must match within 0.0001
    volume must match within 1%   (IB sometimes revises the last day's volume slightly)
all match?        log "overlap_ok"
any difference?   log "overlap_mismatch" with each differing day and field,
                  record it against the stock in sync_state.json,
                  count it in the run summary, and show it in `status`
```

A mismatch means something is wrong, for example a corrected trade or a bad earlier download, so it is flagged for you to look at.
Stored bars are never overwritten, and the new days are still saved. The flag stays until you clear it.
Tolerances, and switching the check off, are in the `topup` section of `config/nautilus_sync.yaml`.

**Step 2: walk back year by year, down to IB's earliest date.**

First the sync asks IB for the earliest date it has data for this stock. This is IB's standard
"head timestamp" request (`reqHeadTimeStamp`). It answers in under a second, and the answer is kept in
`sync_state.json`, so it is asked only once per stock.

```
earliest = IB's earliest date for the stock   (asked once, then remembered)
end date = oldest stored bar                   (or today, if the stock has no data yet)
repeat:
    stop if end date <= earliest               (nothing older exists at IB)
    ask IB for 1 year of daily bars ending at the end date
    save only the bars not already stored
    IB returned bars?   end date = oldest bar received, empty-year count = 0
    IB returned none?   end date = end date - 365 days, empty-year count + 1
until empty-year count reaches 2   (only matters if IB gave no earliest date)
   or end date passes 1970          (safety floor)
mark the stock "history complete"
```

The window that reaches the earliest date still includes it: each request ends at 00:00 UTC of the
oldest stored day, which is the evening before in New York, so that earlier day is inside the window.

Progress is saved after every year, not just at the end of the stock.

Why the earliest date matters: without it, the walk only learned it had gone past a stock's first day by
asking for years that turned out empty. IB does not answer such requests with an empty result. It either
stays silent or replies with an error ("Invalid end time", "no data"), and each one cost the full 2-minute
request timeout plus retries. That was 5–15 wasted minutes per stock. Now the walk never asks for those years.

**Step 3: gap check against the trading calendar.** After the year walk, the sync looks for trading days with no bar:

```
expected days = exchange trading days from the stock's first stored bar to the newest finished session
missing days  = expected days with no stored bar
for each group of missing days (days within 10 days of each other form one group):
    ask IB for just that short window, ending the evening after the last missing day
    save whatever IB sends; a day inside an existing file is merged into that file
days still missing -> recorded in sync_state.json as "IB doesn't have this day"
                      and not re-asked on later runs (unless --force)
```

The trading calendar comes from the open-source `exchange_calendars` package. IB doesn't publish past holidays.
It covers NYSE and NASDAQ from 1970, including one-off closures such as 9/11 and Hurricane Sandy.
`python -m data_sync.cli calendar` saves it to `data/calendars/`: `XNYS.parquet` and `XNAS.parquet` hold every weekday,
and the `_holidays.csv` files list each closed day with the holiday's name.

**Step 4: Yahoo fallback for days IB doesn't have.**

```
for each day still missing after asking IB:
    Yahoo has no bar, or shows zero volume  -> leave blank, record the reason
    otherwise:
        take the nearby days (within 30 days) that both IB and Yahoo have
        price factor  = median of IB close / Yahoo close on those days
        volume factor = median of IB volume / Yahoo volume
        price factor varies more than 3%?   -> leave blank (sources disagree)
        save Yahoo's bar multiplied by the factors, rounded like IB's bars
        record it in data/nautilus_catalog/supplemental_bars.csv
```

The factors are needed because IB and Yahoo adjust old prices for stock splits differently. For AAPL, IB's numbers are
about 8 times Yahoo's before 1987 and about 2 times in 2004.
Days filled from Yahoo, and blank days with their reasons, are listed per stock in `sync_state.json`.
Neither is re-checked on later runs unless `--force` is used.

Real result for AAPL: 7 trading days were missing from IB. Six were filled from Yahoo: 1983-09-23, 1986-12-11,
2004-01-29, 2004-01-30, 2004-02-09 and 2004-02-10. 1981-08-10 stays blank, because Yahoo shows no trading that day.

### Worked example: AAPL on a first run

| Request | Asks IB for | Result |
|---|---|---|
| 1 | 1 year ending today | about 250 bars, saved |
| 2 | 1 year ending at the oldest bar from request 1 | about 250 bars, saved |
| … | one year further back each time | … |
| 0 | IB's earliest date for AAPL | 1980-12-12 |
| about 46 | 1 year ending in December 1981 | bars back to 1980-12-12, AAPL's first trading day |
| — | end date is now 1980-12-12, the earliest date | stop, no extra requests |

AAPL is then marked complete, and the loop moves on to the next stock, MSFT.

### When something goes wrong

| Situation | What happens |
|---|---|
| Run stopped halfway, by you or a crash | Next run restarts the year walk from the oldest stored bar. Finished stocks are skipped. |
| IB doesn't know the stock, or you have no permission for it | Marked unresolved. The run continues with the next stock. For example, the Dow (`^DJI.CME`) needs a CME index data subscription this account doesn't have. |
| IB gives no earliest date | The walk falls back to stopping after 2 empty years. |
| IB keeps failing for one stock after retries | That stock is counted as failed. The run continues with the next stock. |
| Connection to IB Gateway lost | Progress is saved and the whole run stops. |

### Options

- `--symbols AAPL,MSFT` runs only those stocks, in list order.
- `--force` re-walks the history of stocks already marked complete, and re-asks days recorded as missing.
- `--dry-run` asks IB but saves nothing.

### Example: adding a new stock

Add it to the second list in `config/nautilus_sync.yaml`. On the next run, every priority stock is topped up first.
Then the loop reaches the second list, tops up the stocks already there, and reaches the new stock.
It has no data, so it walks its whole history that same run (about one request per year), then gets the gap check and Yahoo fill.
Right after the run, the `fetch_events` step loads its split and dividend dates, so its charts are adjusted that same night.
From the next run on, it only gets the top-up.

## Rules that apply to every save

- **No duplicates.** A bar is dropped only if that exact day is already stored.
  A day that falls inside an existing file but is missing from it is merged into that file, so holes can be filled.
- **No half-finished days.** Today's bar is only saved after 17:00 New York time, once the market has closed.
- **Daily bars only.** The bar type is `1-DAY-LAST`, which is IB's TRADES data, unadjusted.

## Speed and IB limits

- One request at a time, with a 1 second pause after each.
- If IB reports a pacing violation, the sync waits 30, then 60, then 120 seconds and retries.
- "IB has no data for this year" and "Invalid end time" are not retried. They count as an empty year.
- The sync stops waiting as soon as IB reports an error for a request, instead of sitting out the 2-minute
  timeout. Nautilus doesn't end a request on an IB error by itself.
- Typical cost: about 1 request per year of history, roughly 2 seconds each, plus 1 for the earliest date.
  A stock with 25 years of history takes about a minute. A normal night is 1 request per stock.
- If the connection to IB Gateway drops, the run stops and saves its progress.

## Daily schedule

`python -m data_sync.scheduler` stays running and uses Nautilus's clock.
At 22:00 New York time on weekdays it runs the loop (`backfill`) in a separate process.
If it starts after a missed run, it runs straight away.
`scripts\register-nautilus-sync-task.ps1` makes Windows start it at logon.

After every run (also `--once`), whatever its result, the scheduler runs the `after_sync` steps from the config, each in
its own process from the repo root:
- `fetch_events` (`python -m jobs.fetch_events`): split, dividend and earnings dates from Yahoo for every stock in the
  list, into Postgres `market_data.corporate_events`. A stock added to the list today is synced and gets its events in
  the same night.
- Charts and tables adjust prices for splits and dividends when they read them (ADR-017), so nothing else has to be
  recalculated.
- Needs `POSTGRES_ENABLED=true` in `.env` and Postgres running; otherwise the step only logs.
- The scheduler log shows `after_sync_start` / `after_sync_end` with the step's return code.

## Where things are

| What | Where |
|---|---|
| Settings and stock list | `config/nautilus_sync.yaml` |
| Prices | `data/nautilus_catalog/data/bar/<STOCK>-1-DAY-LAST-EXTERNAL/` |
| Progress (complete or unresolved, last runs) | `data/nautilus_catalog/sync_state.json` |
| Logs | `data/logs/nautilus_sync/<date>.jsonl` |
| The loop | `apps/trading/data_sync/sync.py` (`backfill`, `_backfill_instrument`) |
| Check progress | `python -m data_sync.cli status` |
| Trading calendar and holidays | `data/calendars/` (`python -m data_sync.cli calendar`) |
| List missing trading days | `python -m data_sync.cli gaps` (`--repair` re-asks IB, `--force` re-asks known-missing days) |

## To do (noted, not built)

- Nothing open.

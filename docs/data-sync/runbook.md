# Market data sync with NautilusTrader (IBKR TWS -> Nautilus catalog)

This is the only price data path. (It replaced a custom IBKR Client Portal client with a Parquet/DuckDB store,
removed on 2026-12-17.)
All requests go through NautilusTrader's Interactive Brokers adapter, and bars are stored in a
Nautilus `ParquetDataCatalog`, the native format Nautilus backtests and live nodes read.

## What gets synced

- **Daily bars only.** The bar type is `1-DAY-LAST`, which is IB `TRADES` data, unadjusted.
- **Only the configured stock list**:
  205 NASDAQ stocks, AGPXX, 4 NYSE stocks, and the NDX, SPX and Dow Jones (IB symbol `INDU`) indices.
- Edit the list in `config/nautilus_sync.yaml` under `universe`.

## Where data lives

```
data/nautilus_catalog/
  data/bar/AAPL.NASDAQ-1-DAY-LAST-EXTERNAL/<start_ns>-<end_ns>.parquet
  data/equity/AAPL.NASDAQ/...            # instrument definitions from IB
  sync_state.json                        # history-complete flags, last run times
```

Instrument ids follow Nautilus's IB simplified symbology: `BRK.B` becomes `BRK-B.NYSE`, and indices get a caret, as in `^SPX.CBOE`.

Read bars in Python:

```python
from nautilus_trader.persistence.catalog import ParquetDataCatalog
catalog = ParquetDataCatalog("data/nautilus_catalog")
bars = catalog.bars(bar_types=["AAPL.NASDAQ-1-DAY-LAST-EXTERNAL"])
```

## IB Gateway setup (one time)

Nautilus is built around IB Gateway: its connection settings default to the gateway's ports, and its
unattended option runs IB Gateway in Docker. Every run connects the same way.

1. Start IB Gateway from C:\Jts\ibgateway and log in. Choose IB API, not FIX, and paper or live.
2. Go to Configure > Settings > API > Settings.
   - Confirm the socket port. Paper defaults to 4002 and live to 4001.
   - Add 127.0.0.1 to Trusted IPs.
   - "Read-Only API" can stay on, because the sync only reads data.
3. If the port differs from 4002, set `tws.port` in the config or the `TWS_PORT` environment variable.
4. Set IB Gateway's daily auto-restart time outside the sync window.

TWS also works on 7497 for paper or 7496 for live.

For fully unattended runs later, Nautilus can start IB Gateway in Docker and log in for you.
That needs Docker Desktop, plus `TWS_USERNAME` and `TWS_PASSWORD` set as environment variables.

## Commands

Run from `apps/trading`:

```powershell
python -m data_sync.cli check-connection          # connect and resolve one instrument
python -m data_sync.cli backfill                  # full history, resumable
python -m data_sync.cli backfill --symbols AAPL,BRK.B
python -m data_sync.cli daily                     # same loop as backfill (used by the schedule)
python -m data_sync.cli status                    # coverage per instrument, no TWS needed
python -m data_sync.cli consolidate               # merge small parquet files
```

Exit codes: 0 means OK, 1 means some instruments failed, 2 means TWS is unreachable or the connection was lost.

## How it behaves

- **One loop.** Every run goes stock by stock, priority list first. Each stock is topped up from its newest stored bar
  (with 3 days of overlap, checked against what is stored). Until a stock's history is finished, the loop also walks back
  one year per request down to IB's earliest date for the stock (its head timestamp, asked once), checks for missing trading days, and fills days IB lacks from Yahoo.
  Details are in `docs/data-sync/how-it-works.md`.
- **Idempotent writes.** Bars that already exist are dropped before writing, so reruns never duplicate data.
- **Pacing.** Requests run one at a time with a delay between them. An IB pacing violation (error 162) triggers a
  backoff of 30, 60 and then 120 seconds before retrying. Nautilus does not throttle historical requests by itself.
- **Unknown symbols.** IB error 200 or missing permissions marks the instrument unresolved in `sync_state.json`.
  The run carries on with the other instruments.
- Logs are written to `data/logs/nautilus_sync/<date>.jsonl`.

## Daily schedule

`python -m data_sync.scheduler` is a long-running process. It uses Nautilus's `LiveClock` to fire the daily sync at
`schedule.time` in `schedule.timezone`, which defaults to 22:00 New York time on weekdays. On start it runs straight
away if the last scheduled slot was missed. Each sync runs in its own subprocess.

To start it automatically at logon:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\register-nautilus-sync-task.ps1
Start-ScheduledTask -TaskName FinanceTradingApp-NautilusDailySync
```

IB Gateway must be running and logged in at the scheduled time.

After every sync the scheduler runs the `after_sync` steps (config `after_sync`): `fetch_events` loads split, dividend
and earnings dates for every stock into Postgres, so a newly added stock gets them the same night. It needs
`POSTGRES_ENABLED=true` in `.env` and Postgres running (`docker compose up -d postgres` in `infra/`). To run it by hand:

```powershell
$env:PYTHONPATH = "apps\workers"; .venv\Scripts\python -m jobs.fetch_events     # from the repo root
```

## Tests

```powershell
python -m pytest tests/trading -q
```

The tests use a fake Nautilus historical client, so they need no TWS.

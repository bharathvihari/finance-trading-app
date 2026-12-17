# Config

- `nautilus_sync.yaml`: the IBKR price sync (apps/trading/data_sync): IB Gateway/TWS connection,
  catalog location, schedule, data checks, and the list of stocks and indices to keep up to date.
  The API and the worker jobs read the same list. See `docs/data-sync/runbook.md`.

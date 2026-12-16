# ADR-012: Market Data Sync Through the NautilusTrader IB Adapter and IB Gateway

## Status
Accepted (2026-12-16). Replaces the custom IBKR Client Portal Gateway sync in `apps/workers/jobs/backfill.py`
and `apps/workers/market_data/ibkr_client.py`.

## Context
The first backfill implementation talked to the **IBKR Client Portal Gateway** (REST API, port 5000) with our own
client code, pacing and retry logic. It was never finished.

NautilusTrader is already the trading engine (see "Why isolate NautilusTrader" in `decisions.md`). Its Interactive
Brokers adapter ships a historical data client, instrument resolution and symbology. Using it means:
- one IB integration for both data sync and later trading, instead of two;
- bars arrive as native Nautilus `Bar` objects, ready for backtests;
- less custom broker code to maintain.

The Nautilus IB adapter speaks only IB's **socket API** (TWS or IB Gateway). It cannot use the Client Portal Gateway.

IBKR offers three ways in:

| | TWS | IB Gateway | Client Portal Gateway |
|---|---|---|---|
| API | Socket | Socket | REST |
| Works with Nautilus | Yes | Yes (Nautilus defaults) | No |
| Footprint | Heavy, full trading UI | Light, login + status only | Light, browser login |
| Default ports | 7497 paper / 7496 live | 4002 paper / 4001 live | 5000 |

## Decision
- Sync daily bars with `HistoricInteractiveBrokersClient` from `nautilus_trader[ib]==1.220.0`.
  All IB requests go through it; our code only decides which date windows to ask for and how fast.
- Connect to **IB Gateway** (installed at `C:\Jts\ibgateway`), Nautilus's default target. TWS was tried and removed.
- Connection settings live in `config/nautilus_sync.yaml` (`tws:` section), overridable with
  `TWS_HOST`, `TWS_PORT`, `TWS_CLIENT_ID`. The gateway currently listens on 4002 and is logged in to the live account
  (paper trading was not enabled on the account). The sync only reads data; "Read-Only API" can be ticked in the gateway.
- Pacing is ours, because Nautilus does not pace historical requests: one request at a time, 1 s apart, and on an
  IB pacing error retry after 30 s, 60 s, 120 s (`pacing:` section).
- New code lives in `apps/trading/data_sync/`. The old Client Portal code stays in the repo untouched but is no
  longer the data path.

## Consequences

### Good
- One broker integration shared with the trading engine.
- Instrument definitions (tick size, precision) come from IB through Nautilus and are stored with the bars.
- IB Gateway is light and suited to an unattended nightly job.

### Bad
- IB Gateway needs a manual login (with two-factor) and IBKR logs it out daily/weekly. The nightly job fails until
  someone logs in again. Nautilus's Dockerized gateway (IBC auto-login) would remove that, but needs Docker Desktop,
  which is not installed.
- IBKR allows one session per username: TWS and IB Gateway cannot both be logged in.
- IB's historical socket data has a few missing days that its REST API does not (see ADR-015).

# ADR-021: Free live-price chain with a Google Sheet as the last backup

**Date:** 2026-12-18
**Status:** Accepted (extends ADR-019)

## Context
ADR-019 used IBKR first and Yahoo as the only backup for the latest traded price. Yahoo has unpublished
rate limits, and Indian stocks (ADR-020) have no IBKR feed here. The user asked for free sources only,
with Google Sheets as the final backup, using the existing robot (service) account.

## Decision
- Order per instrument: IBKR (US only) -> Alpaca free IEX feed (US stocks/ETFs) -> Finnhub free quote
  (US, stops on 429) -> Yahoo -> Google Sheet. Each source is asked only for what is still missing.
- Alpaca, Finnhub and Google are switched on only when their settings are filled in `.env`.
- Google Sheet: the robot account (scope `drive.file`, so it sees only the sheet it made) writes
  `=GOOGLEFINANCE(ticker,"price")` and `"tradetime"` into tab `live_prices` and reads the values back.
  Google allows current GOOGLEFINANCE data through the API; historical data returns #N/A, so the sheet
  is never used for past days.
- Indian instruments use the XBOM calendar (IST) for "is the market open"; US uses XNYS (ET).
- `scripts/check_live_prices.py` asks every source separately and prints a table.
- Paid feeds (Alpaca Algo Trader Plus, Finnhub, Twelve Data, Massive, Kite Connect, TrueData) were priced
  but not adopted.

## Consequences
- Live prices keep working when Yahoo throttles; a run of 13 instruments through the sheet took about 2 s.
- The sheet is a shared single tab: two callers at the same instant could overwrite each other's rows.
- Daily bars for missed days still come only from IBKR then Yahoo (the sheet cannot give history).
- Needs `google-auth` and `requests` in the API requirements and the key file on the home laptop.

## Update 2026-12-18: nightly source check
- `scripts/check_live_prices.py --save` runs as the last nightly step (`after_sync.check_live_sources`) and asks
  every source, set up or not, a few prices (US, Indian, gold, rupee). The data health widget shows one
  "Live prices: <source>" row each (ok / problem / not set up / stale), so a broken connection or an expired
  key is seen before a widget needs that source. Alpaca and Finnhub join the chain once their free keys are
  in `.env` (ALPACA_API_KEY_ID, ALPACA_API_SECRET_KEY, FINNHUB_API_KEY).

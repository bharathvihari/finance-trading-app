# ADR-019: Latest traded price from IBKR first (Yahoo as backup), and widgets ahead of the sync

**Date:** 2026-12-17
**Status:** Accepted

## Context
The price catalog only holds finished trading days; the nightly sync writes today's bar after the close.
During the session the dashboard widgets (first the Market snapshot) would ignore today's move, so a stock
at a new weekly high would not show 0% from its 1-week high. The user asked for the latest traded price
(LTP) to count, with IBKR as the first source and Yahoo only as a backup, refreshed every 15 minutes, and
for widget requests to go ahead of the background sync jobs that share the same IB Gateway.

## Decision
- `apps/api/app/lib/live_prices.py` gets the LTP of the instruments on screen:
  1. **IBKR first:** market data snapshots (`reqMktData` snapshot, non-regulatory, so free) through
     IB Gateway on a client id of its own (default 1103; the sync uses 1101). Market data type 3: live where
     the account is subscribed, otherwise IB's 15-minute delayed price, labelled as such.
  2. **Yahoo** (yfinance 1-minute bars) only for instruments IB did not answer.
- Prices are cached **15 minutes** per instrument; the widget declares `refetchInterval` and `staleTime`
  of 15 minutes in widgets.json, so FINOS does not fetch more often.
- The LTP is only asked for when the stored bars stop before the current NYSE session (exchange_calendars),
  and is added as a provisional close for that session only. It never reaches the catalog.
- **Widgets first:** while the backend asks IB, it writes `<catalog>/.widget_priority` (holding an expiry
  time, 30 s). The sync (`apps/trading/data_sync/priority.py`) checks it before every IB request (contract
  lookups, head timestamps, history chunks) and waits while it is present and unexpired, at most 60 s.

## Consequences
- Today's price counts towards highs and lows during the session; the table marks it with * and its time.
- Snapshots do not use IB's historical pacing budget, so they never queue behind the sync; the marker
  additionally keeps the sync's requests out of the way for the few seconds a widget fetch takes.
- Without a real-time US subscription the IB price is 15 minutes late (the account today); Yahoo is no
  fresher, so it stays the backup.
- A crashed backend cannot block the sync for more than 30 s (expiry) and the sync never waits over 60 s.
- yfinance is now an API dependency (`apps/api/requirements.txt`).

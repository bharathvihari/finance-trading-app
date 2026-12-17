# ADR-018: Trade History From Broker Imports (IBKR Flex + NautilusTrader, eToro Statements)

**Date:** 2026-12-17
**Status:** Accepted

## Context
- The portfolio widget (ADR-016) showed only a table of open positions. They came from the `positions` table (one row
  per lot, typed in by hand through the API).
- The owner wants more:
  - the portfolio's value over time;
  - every buy and sell per stock: date, quantity, money in and out;
  - the real portfolios pulled from Interactive Brokers, using NautilusTrader where it fits;
  - their eToro history, read from the statements they download.
- A `positions` row can't hold this. It has no sell price, no partial sells and no fees, so there is no history to
  draw.
- What each source can give:
  - **IB API** (what NautilusTrader's IB adapter wraps):
    - current positions (`reqPositions`, available as `InteractiveBrokersClient.get_positions`);
    - executions for **today only**.
    - It can't supply the history.
  - **IBKR Flex Web Service** (token + saved Activity Flex Query):
    - every trade and the open positions as XML;
    - up to a year per statement, and older years as saved files.
  - **eToro**: no API for personal accounts. The account statement (.xlsx) has "Account Activity" (each position
    opened/closed, with the ticker) and "Closed Positions" (dates and rates).

## Decision
1. **A `trades` table is the record for portfolios** (`data/postgres/init/007_trades.sql`).
   - Each row is one buy or sell: source (`manual`/`ibkr`/`etoro`), the broker's trade id, symbol, exchange, side,
     quantity and price as executed, fees, and time.
   - It is unique on (portfolio, source, broker id), so importing the same statement again adds nothing.
2. **Everything is worked out from the trades** (`app/lib/trade_ledger.py`):
   - holdings, average cost, realized profit, money put in, and value day by day.
   - **Average cost** method.
   - Trades are put on today's share basis with the split events of ADR-017, and valued with split-adjusted closes.
   - Cash dividends are not counted yet.
3. **Importers** (`apps/workers/jobs/import_trades.py`, parsers in `apps/workers/jobs/brokers/`):
   - IBKR history comes from the **Flex statement**, fetched with the token or read from saved XML files.
   - IBKR's current positions come **through NautilusTrader's IB client**, on the IB Gateway already used by the price
     sync, with its own client id.
   - eToro comes from the **account statement file**:
     - one buy per position, and one sell per closed position;
     - short, leveraged and CFD positions are skipped.
   - The nightly scheduler can run the IBKR import after the price sync (`after_sync.import_ibkr`, off until
     configured).
4. **What the broker says is held** goes to `broker_positions`. It is not used for any sums. The portfolio widget shows
   it next to the worked-out quantity ("Matches" column) and lists stocks the broker holds that the history lacks.
5. Portfolios without trades keep using the typed-in `positions`. Trades can also be typed in
   (`POST /api/v1/portfolios/{id}/trades`).
6. New widgets:
   - **Portfolio value over time**: value vs net money put in; buys and sells per day; per-stock summary.
   - **Stock trades**: price with B/S arrows; average cost and shares held over time; the stock's trades.
   - **Trades**: every buy and sell.
   - These come in addition to the extended portfolio overview (realized profit, broker check).

## Consequences
- The owner sees their real IBKR and eToro history in one place, without typing it in.
- The import is safe to repeat (overlapping statements, nightly runs).
- Setup needs one-time steps outside the app (`docs/portfolio-import.md`):
  - IBKR: a Flex Query and a token.
  - eToro: a statement covering the whole account life.
  - Both: a Trading App user with the same email as the FINOS sign-in.
- The eToro parser follows eToro's published statement layout. It has **not yet been checked on one of the owner's
  real files**. The import prints units held per stock so the first run can be compared with eToro's portfolio page.
  Partial closes are the likeliest gap.
- IBKR Flex times carry no time zone; only the date is used.
- IBKR history older than what the Flex query covers needs saved statements per year.
- Gaps the trade history doesn't cover yet:
  - Corporate actions other than splits (spin-offs, mergers) are not in it.
  - Selling more than was bought is flagged as missing history.
  - Non-US eToro stocks are recorded in USD, while their stored prices are in local currency.
  - Totals add currencies without conversion.
- Cash dividends and deposits are not in the profit figures yet (follow-up).

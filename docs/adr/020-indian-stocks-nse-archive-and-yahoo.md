# ADR-020: Indian stocks: history from NSE's daily files, newest days from Yahoo

**Date:** 2026-12-18
**Status:** Accepted

## Context
The owner wants dashboards for Indian stocks next to the US ones. IBKR, the US price source (ADR-012),
offers Indian market data mostly to IBKR India clients. The Indian brokers' data services need a login
every day (Indian rules), so a person would have to be in the loop each day. Scraping NSE's website
with a browser robot that hides itself was asked for and declined: NSE's terms forbid it, and NSE blocks
the internet address of robots it finds.

Checked on 2026-12-18:
- NSE publishes one file per trading day in a public archive (nsearchives.nseindia.com), downloadable
  without a login or a check from 1994-11-03.
  - Stock files ("bhavcopy") change format on 2024-07-08: the old CSV runs to 2024-07-05; the new
    "UDiFF" CSV is there from at least 2024-01-02.
  - Index files start around 2013. NSE also publishes its list of symbol changes and the Nifty index
    member lists.
- Yahoo has Indian stocks ("RELIANCE.NS") and indices ("^NSEI"). It lists bonus issues as splits:
  RELIANCE 2:1 on 2017-09-07 and 2024-10-28.

## Decision
- **History from NSE's archive** (`apps/trading/data_sync/nse_archive.py`, `python -m data_sync.india history`):
  - One file per trading day is downloaded and kept in `data/nse_archive/`, so adding a stock later needs
    no new download. Trading days follow the Bombay calendar (XBOM, from 1997; weekdays before that).
  - Downloads are 1.5 s apart, with an honest User-Agent. A refusal (403/429) stops the run and nothing
    tries to get round it.
  - Days without a file (holidays) are remembered, except the last 7 days.
  - Renamed stocks are followed back through NSE's symbol change list (ETERNAL was ZOMATO before
    2025-04-09).
  - Indices come from NSE's index files from 2012, and from Yahoo for the years before.
  - Restartable: each instrument remembers the day it is done up to.
- **Newest days from Yahoo** (`python -m data_sync.india daily`):
  - Runs every night as an after-sync step of the US scheduler (`after_sync.india_daily`), about 08:30 in
    India, so the previous Indian day is complete.
  - Today's bar counts only after 16:30 India time.
  - The last 5 stored days are compared with Yahoo's. A difference over 0.5% is recorded in
    `india_state.json` and shown in the data health widget. Stored days are never overwritten.
- **Same store, same shape as the US bars:**
  - Bars go into the Nautilus catalog, as `RELIANCE.NSE-1-DAY-LAST-EXTERNAL`, `^NIFTY50.NSE-...` and
    `^SENSEX.BSE-...` (Sensex is a BSE index: Yahoo only).
  - Prices are in INR, as traded.
  - "&" is stored as "_" (`M&M` → `M_M.NSE`), because the catalog's queries cannot take "&". NSE symbols
    never contain "_", so labels turn it back.
- **Split and bonus adjustment at read time (ADR-017, unchanged):**
  - `jobs.fetch_events` also loads the Indian stocks' events from Yahoo: splits, which include bonus
    issues, and dividends in INR.
  - The charts adjust where the stored prices really jump.
- The configuration lives in a separate `india:` section of `config/nautilus_sync.yaml`, which the IB loop
  never reads.
  - Default list: the Nifty 50 (priority) and the Nifty Next 50, taken from NSE's lists of 2026-12-18.
  - Indices: Nifty 50, Nifty Bank, Nifty Next 50, India VIX and Sensex.
- **Widgets:**
  - The API instrument list includes the Indian section, with currency INR.
  - Market overview has an "India (NSE stocks and indices)" group.
  - Data health compares Indian instruments with the latest Indian trading day.
  - The market snapshot does not ask for live prices for Indian instruments: live lookups are New York
    session based. It shows their last stored close.

## Consequences
- No person in the loop: neither source needs a login.
- First history download on the home laptop: about 7,700 stock files and 3,400 index files, a few hours,
  and a few hundred MB kept on disk.
- Prices are not converted to USD yet. Totals mixing currencies wait for the currency work (item 31).
- Live (during the session) Indian prices are not shown. They need an Indian-session-aware lookup, Yahoo
  ".NS" tickers, later.
- Demergers that NSE handles with a special price adjustment (for example Jio Financial out of Reliance,
  2023) show as a price drop, because Yahoo does not list them as splits.
- If NSE changes its archive addresses or formats, the history command reports days without files. The
  nightly Yahoo update is not affected.

## Update 2026-12-18 (same day)
- The nightly update also uses NSE's daily files (one stock file and one index file per new trading day),
  not Yahoo: the owner decided NSE's published end-of-day files are meant for download. Yahoo only stands
  in for a trading day whose NSE file is not there yet (marked "provisional" in india_state.json and
  replaced by NSE's figure later), and stays the source for SENSEX (a BSE index). Live prices are unchanged
  (Yahoo, then the Google Sheet); nothing is read from nseindia.com during the day.
- NSE's trading-holiday list is kept in `config/calendars/nse_holidays.csv` (`data_sync.nse_holidays`).
- Instrument definitions (Equity / IndexInstrument in INR) are written next to the bars
  (`data_sync/instrument_defs.py`), so NautilusTrader backtests can load Indian stocks like US ones.

# Project Evolution & Challenges

Milestones, pivots, hard problems and how they were solved. Newest entries at the bottom.
Entry format: see section 7 of `CLAUDE.md`.

### [2026-12-17] One price sync instead of two: Nautilus IB adapter + catalog, old Client Portal sync removed
- **Context:** Two sync codebases existed. The April 2026 IBKR Client Portal Gateway pipeline (REST, Postgres hot tier +
  Parquet cold tier + DuckDB) lived on `main`. The new NautilusTrader IB adapter sync was built on the home laptop on
  2026-12-16 (ADR-012 to 015). The sync had been hard to build, and work stalled twice on two machines.
- **Challenge:** Remove the old pipeline without breaking the parts that read prices: the API bar endpoint, rolling
  metrics, the events job. Keep the useful documentation.
- **Critical Analysis:**
  - Option 1, keep both stores: a dual write path and conversion both ways. Rejected.
  - Option 2, let the API fetch missing symbols from IBKR on demand: conflicts with Nautilus's single-writer catalog.
    Rejected.
  - Chosen: the catalog is the only price store, the sync its only writer, and everything else reads.
  - While testing, the API turned out not to start at all: FastAPI rejects a body on 204 DELETE routes. This was older
    than the cleanup.
- **Resolution/Evolution:**
  - Branch `remove-old-sync` (commit 0c93635, 92 files): `bar_reader.py` reads the catalog and resolves share classes
    and index aliases; the worker jobs read `config/nautilus_sync.yaml`; old jobs, configs, tests and docs deleted.
  - The nine 204 routes got `response_model=None`.
  - 48 tests pass.
  - ADR-001/003 kept as history.

### [2026-12-17] Dashboard foundation: no ready-made app fits; OpenBB licence surprise; FINOS Workspace trial
- **Context:** Dashboards are needed before trading. `apps/web/` was empty. The owner asked for the most-used GitHub
  projects compared against our requirements, including portfolio, comparison and cross-time-zone dashboards, and
  future tick-by-tick data.
- **Challenge:** Search results gave conflicting star counts and licences.
  - OpenBB first looked "mixed/custom": GitHub's detector shows NOASSERTION. Its LICENSE file is in fact Apache-2.0.
  - The OpenBB Workspace UI, thought to be closed, had been released as Apache-2.0 in Oct 2026 and then archived.
- **Critical Analysis:**
  - Stars and licences were read directly from the GitHub API, and both Workspace codebases downloaded and inspected.
  - The OpenBB snapshot is unusable without money: AG Grid/AG Charts Enterprise with OpenBB's own expired key, the
    proprietary TradingView Advanced Charts (absent), Highcharts, and OpenBB's cloud services.
  - The FINOS continuation removed all of these but has no built-in charts or tables (plugins/HTML widgets only).
  - Copying modules out of a 185k-line app was judged worse than running it unchanged next to our code.
  - Alternatives kept on the table: building our own Next.js app (ADR-006/009), or a Streamlit stand-in.
- **Resolution/Evolution:**
  - ADR-016: FINOS Workspace trial as the dashboard shell, with our API as its data backend.
  - First widget: a Lightweight Charts price chart, served as HTML with the library bundled. Checked in headless Edge,
    dark and light; 6 new tests.
  - Research: `docs/dashboard-options-research.md`.

### [2026-12-17] No Docker for finance apps on the work laptop
- **Context:** To try FINOS Workspace, Docker Desktop was started on the work laptop.
- **Challenge:** The owner does not allow Docker installs/runs for finance apps on that machine.
- **Critical Analysis:**
  - Docker Desktop was closed at once; nothing had been pulled or run.
  - The trial moves to the home laptop. That is also where the price catalog lives, so the widget backend belongs
    there anyway.
- **Resolution/Evolution:**
  - Work laptop: code + non-Docker tests only.
  - Home laptop: Docker stacks.
  - The widget backend runs on the host (`app/workspace_backend.py`, port 5050), not in a container.
  - Steps: `docs/finos-workspace-setup.md`. Recorded in ADR-011's update.

### [2026-12-17] Stored IBKR prices are already split-adjusted; adjust on read, and only where prices jump
- **Context:** First dashboard batch: market overview, comparison chart, portfolio overview, data health, and split/dividend adjustment that also covers stocks added that same day.
- **Challenge:**
  - The docs said stored bars were "unadjusted". IBKR TRADES bars are in fact split-adjusted as of the download day.
  - A split after the download leaves a price jump in the stored history. Applying every split blindly would adjust the earlier ones twice.
  - Reads anchored on "today minus N days" returned nothing when the newest stored day was older (test data, sync gaps).
  - The portfolio widget must not show one user's positions to another person on the same dashboard.
- **Critical Analysis:**
  - Rewriting the catalog on every split was rejected: re-downloads and new stocks would race with the rewrite, and history would be lost.
  - Adjusting at read time keeps the stored data as downloaded. A split is applied only where the stored prices really jump by about the split ratio. Dividends use the total-return factor `1 - div / prev_close`.
  - The events come from `market_data.corporate_events`. A nightly `after_sync` step (`jobs.fetch_events`) runs after the price sync, so a stock added that day is covered that same night.
  - Portfolio: the FINOS proxy always sets the signed-in email (`X-Workspace-User`), but only the backend key proves the request came through the proxy. The widget therefore requires both, and filters by the user's id.
- **Resolution/Evolution:**
  - ADR-017 (adjust at read time). ADR-016 update: five widgets and the "Trading App" dashboard template.
  - Read windows are anchored on the newest stored day.
  - Exchange groups follow the IBKR data packages: NASDAQ = Network C, NYSE = Network A, ETFs/Arca = Network B. A Yahoo listing check put all 205 Nasdaq and 6 NYSE symbols in the right groups. There are no ETFs yet, and AGPXX is a money market fund.

### [2026-12-17] Portfolios from the real trade history: IBKR + eToro imports
- **Context:** The owner wanted the portfolio tab to show the value over time and every buy and sell per stock
  (quantity and money per date), pulled from their IBKR account (using NautilusTrader where it fits) and from eToro
  statements.
- **Challenge:**
  - The `positions` table (one row per lot) can't hold sells, partial sells or fees, so no history can be drawn.
  - The IB API, which NautilusTrader wraps, gives current positions but executions for today only.
  - eToro has no API for personal accounts.
  - Trades are recorded as executed, while stored prices are on today's share basis after splits.
- **Critical Analysis:**
  - IBKR history comes from the Flex Web Service (statement XML, up to a year each; older years as saved files).
    NautilusTrader's IB client supplies the current positions, kept as a check rather than summed.
  - eToro comes from the account statement: Account Activity gives tickers and opens, Closed Positions gives closes.
    Opens before the statement period are rebuilt from Closed Positions. Shorts, leverage and CFDs are skipped
    (long-only history).
  - Trades are put on today's share basis with the ADR-017 split events, so their values agree with the
    split-adjusted closes.
  - Average cost was chosen over FIFO: simpler, and what portfolio pages usually show. FIFO can be added if needed for
    tax.
  - Period windows count back from the last priced day (same lesson as the earlier read windows).
- **Resolution/Evolution:**
  - ADR-018: a `trades` table (re-imports skip trades already stored) and `broker_positions`.
  - `trade_ledger.py` works out holdings, realized profit and the day-by-day value.
  - Importer `jobs/import_trades.py`, and an optional nightly `after_sync.import_ibkr` step.
  - Widgets: portfolio value over time, stock trades, trades table; the overview gains realized profit and a broker
    check.
  - The eToro parser follows eToro's published layout. It is to be checked against the owner's first real statement.

### [2026-12-17] Running the dashboard stack on Windows for the first time
- **Context:** First real start of FINOS Workspace and the app's Postgres in Docker on the home laptop (WSL2 and Docker
  Desktop installed the same day).
- **Challenge:** Four failures in a row: the FINOS `.env` file list split on `;` under Windows; the FINOS env script
  crashed on Windows' default text encoding; the app's Postgres container restarted forever; the corporate events job
  wrote to the wrong database and then failed on duplicate rows.
- **Critical Analysis:** The Postgres loop came from the 18+ image's new data layout, not from our data. The "wrong
  database" was a separate PostgreSQL Windows service already on port 5432 that silently took the connections. Stopping
  that service would have meant changing a system service; publishing Docker Postgres on another port was reversible
  and local to this laptop.
- **Resolution/Evolution:** `COMPOSE_PATH_SEPARATOR=:`, `python -X utf8`, Postgres volume at `/var/lib/postgresql`,
  `POSTGRES_HOST_PORT` (5433 here), duplicate events dropped before the upsert. The setup guide now covers all four.

### [2026-12-18] Indian stock prices without a broker login or a hidden robot
- **Context:** The owner wanted dashboards for Indian stocks next to the US ones, with history from NSE and the newest
  days from another source such as Yahoo, and asked whether a person would be needed every day.
- **Challenge:** IBKR mostly sells Indian data to IBKR India clients; Indian broker data services need a daily login;
  a browser robot that hides itself from NSE was asked for, but breaks NSE's terms and gets blocked.
- **Critical Analysis:** NSE's own public archive of daily files turned out to answer ordinary, honest downloads
  (no login, no check), back to 1994. Two formats (the stock file changed on 2024-07-08) and renamed symbols (ZOMATO ->
  ETERNAL) had to be handled; NSE publishes the rename list. Yahoo covers the nightly update without a login and lists
  bonus issues as splits, so the existing read-time adjustment (ADR-017) works for raw NSE prices. A real test
  showed the catalog's queries break on "&" (M&M), found only by writing actual bars.
- **Resolution/Evolution:** `data_sync.nse_archive` + `data_sync.india` (history from NSE, daily from Yahoo as an
  after-sync step), stored in the same catalog in INR, "&" stored as "_". Widgets list them (NSE group), data health
  uses the Indian trading day. ADR-020.
### [2026-12-18] Spot gold and the dollar-rupee rate without futures or paid feeds
- **Context:** The user wants to value rupee investments in dollars on the day they were made, and to compare with gold, using daily history, a nightly update and live values.
- **Challenge:** Most free gold prices are futures (Yahoo GC=F) or funds; the official London price is licensed; Google Finance has no spot gold; the Fed's rupee rate is about a week late; IBKR has spot gold but no rupee pair, and the Nautilus adapter cannot name a commodity contract without an exchange.
- **Critical Analysis:** Considered Yahoo futures (rejected by the user: not proportional to physical gold), GOLDBEES (includes Indian duty), Swissquote's public feed (undocumented), FBIL/RBI reference rate (unclear terms). Tested live: Google gives CURRENCY:USDINR but not XAUUSD; gold-api.com and Swissquote agree within $1.
- **Resolution/Evolution:** IBKR spot gold read with the plain IBKR API client, gold-api.com as a stand-in backup; Fed rate for history with Yahoo/ECB stand-ins replaced when the Fed publishes; stand-ins tracked in markets_state.json and compared on replacement (ADR-022). New `CatalogStore.replace_bars` to swap a stand-in day.

### [2026-12-18] Indian nightly prices from NSE, and catching broken price sources early
- **Context:** The owner decided NSE's published end-of-day files are meant for download, so the nightly Indian update should use them (official closes) like the IBKR sync, with Yahoo only for live prices; and wanted the backup live sources tested regularly.
- **Challenge:** NSE publishes each day's file in the evening, so a night can come before the file; a refusal must not leave the day empty; backup sources (Alpaca, Finnhub, Google, gold-api) are only used when others fail, so a broken one would go unnoticed; Indian, gold and rupee bars had no NautilusTrader instrument definitions, so backtests could not load them.
- **Critical Analysis:** Reused the gold design: a backup value is a marked stand-in, replaced by the main source later and compared. For sources, a nightly independent check (not the chain) proves each one works. Definitions use Nautilus types (Equity, IndexInstrument, CurrencyPair with XAU).
- **Resolution/Evolution:** `india daily` from NSE files with Yahoo stand-ins; nightly `check_live_sources` with data health rows; `instrument_defs.py` writes definitions next to the bars.

### [2026-12-18] The money side as a double-entry ledger, and the real return
- **Context:** The owner (in the UAE) wanted his real yearly return: money sent from his AED bank (ADCB) to three USD brokers, taken out again at times (also into fixed deposits), against what is left. His father's and wife's Indian accounts and mutual funds are to be followed too, each person apart.
- **Challenge:** The trade history knows shares, not money: no deposits, no bank side of a transfer, no broker cash, dividends, tax or fees. A transfer's true cost (bank charges and rate) is only visible as AED out against USD in. Several currencies, several people.
- **Critical Analysis:** Looked at ready-made trackers (none keeps several people apart with our own prices) and Python accounting libraries (python-accounting is for business books; finac is small; Beancount has the right rules but lives in text files). Chose our own tables following Beancount's rules. The owner first suggested opening balances for every account; the standard money-weighted return gives the same: an account's value on the start date counts as put in on that date, so an opening balance (0 when the history starts there) is exactly that. Trades are booked as entries when read, so they are never stored twice.
- **Resolution/Evolution:** `008_ledger.sql`, `ledger.py`, `fx.py`, `returns.py` (pyxirr), `ledger_store.py`, the `jobs.ledger` command line, and three "Money" widgets; the database part is left for the home laptop (no Postgres on the work laptop).


### [2026-12-18] Keeping a 17-hour IB backfill alive on a Windows laptop
- **Context:** the first full US backfill grew from 216 to 1,007 instruments and runs for most of a day through IB Gateway on the home laptop, alongside the NSE history download and the dashboard backend.
- **Challenge:** runs kept ending for reasons unrelated to the data:
  - IB Gateway briefly losing IBKR (error 1100);
  - IB Gateway's daily 23:45 auto-logoff;
  - Windows refusing to replace `sync_state.json` while the data health widget read it;
  - a single NSE file that never arrived (on a holiday);
  - one IB history window that never answered (ORLY 2012).
  - Each one stopped hours of work.
- **Critical Analysis:** retrying everything blindly wastes hours, because invalid requests and missing subscriptions fail the same way every time; stopping on everything loses progress. The useful line is between "this will never work" (IB 321, "not subscribed", a refusal from NSE: stop or skip at once) and "this is passing" (timeouts, a dropped link, a locked file: wait, retry a bounded number of times, or skip just that piece). The reconnect also showed that fakes in unit tests can hide library constraints: Nautilus allows its logging to be set up only once per process.
- **Resolution/Evolution:**
  - unanswered IB years are asked again in 3-month pieces;
  - gap repair is capped at 365 days;
  - errors that will never succeed are not retried;
  - the sync waits up to 5 minutes for IB Gateway and proves the link before carrying on, reusing Nautilus' logging guard;
  - state files are replaced with a short retry;
  - NSE files that time out are skipped, unless 5 time out in a row.
  - Remaining operational step: switch IB Gateway from auto-logoff to auto-restart.

### [2026-12-19] Choosing a source for gold before 2010
- **Context:** IBKR's spot gold starts in June 2010; the user needs daily gold from at least 1980.
- **Challenge:** The official daily London gold price is licensed and was removed from free sites (FRED, World Gold Council). Free sources were monthly, futures, or of unknown origin.
- **Critical Analysis:** Stooq's daily spot series was checked against IBKR (0.04% apart since 2010), Yahoo futures (0.24%, 2000-2010) and the World Bank's monthly London fix (0.06% from 1992). Before 1992 Stooq runs about 1% higher, up to 12.87% in Dec 1980, and the World Bank, IMF and World Gold Council all derive from the same London fix, so no independent check of the 1970s-80s exists for free. An early claim that the World Bank copy was wrong in Dec 1980 rested on memory, not data, and was withdrawn after checking the official file.
- **Resolution/Evolution:** The user chose Stooq daily for 1970 to 2010-06-07 and IBKR from 2010-06-08 (ADR-024), with the pre-1992 gap documented.

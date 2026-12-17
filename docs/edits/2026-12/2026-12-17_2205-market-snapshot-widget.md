# Edit Log — 2026-12-17 22:05

**Topic:** New "Market snapshot" widget, first in the Markets tab: main ETF and top stocks on one chart with a
distance-from-highs table beside it. SPY and QQQ added to the synced list.

## Goal
A quick market overview: SPY plus the five largest stocks on one chart, and right next to it, for exactly the
instruments on the chart, how far each is below its 52-week, 3-month, 1-month and 1-week high. Adding or removing an
instrument changes the chart and the table together.

## Design (decisions)
- **One endpoint draws both chart and table** — FINOS reloads the widget when the multi-select "Instruments" parameter
  changes, so the two can never disagree. Clicking a table row also hides/shows its line instantly, without a reload.
- **Lines start at 100** — the ETF (~700) and the stocks (~120–680) are unreadable on one price axis.
- **Highs from daily closes, not intraday highs** — matches the existing Market overview's "From 52w high" (same
  numbers in both widgets, checked: MSFT -24.02% in both). Each window ends on, and includes, the last trading day.
  Hovering a value shows the high and its date.
- **The table always uses 52 weeks of history**, whatever period the chart shows (reads max(380 days, period)).
- **SPY as "main ETF", default top 5 = NVDA, AAPL, MSFT, AMZN, GOOGL** (largest in the list). SPY goes in a new ARCA
  group (IB's primary exchange for it); QQQ added to the NASDAQ priority list. IB was probed first: both return history
  on this account.
- **"3M" added to the period choices** of every chart widget.

## Changes
Modified:
- `apps/api/app/lib/market_stats.py` — `high_distances()` and `HIGH_WINDOWS`.
- `apps/api/app/lib/workspace_pages.py` — `snapshot_page()`: chart left, table right (stacked when narrow), row
  click toggles a line.
- `apps/api/app/api/routes/workspace.py` — `market_snapshot` widget definition and route, `DEFAULT_SNAPSHOT`,
  "3M" period, Markets tab layout with the snapshot at the top.
- `config/nautilus_sync.yaml` — QQQ (NASDAQ priority), new ARCA group with SPY.
- `tests/api/test_market_stats.py`, `tests/api/test_workspace_backend.py` — high distances per window, new highs,
  the widget's rows, missing instruments, removal, layout position.
- `docs/finos-workspace-setup.md` — widget table.

## Verification
- `pytest tests/api tests/trading tests/workers`: 90 passed.
- SPY (back to 1993-01-29) and QQQ (back to 1999-03-10) synced; last three closes equal Yahoo's to the cent.
- Live widget rendered at dashboard size with the default six and with SPY, QQQ, NVDA over 3M; table values equal the
  Market overview's.
- `graphify update .` not run: graphify is not installed on this laptop.

## Notes / follow-ups
- FINOS caches widgets.json: refresh the "Trading App" connection to see the new widget; a dashboard already opened
  from the template does not gain it automatically (add it with Add widgets, or reopen the app).
- The widget backend's `--reload` stalled during the edits; it now runs without it (restart after code changes).

## Addendum — percent axis and distance from lows (2026-12-17 22:30)
- **Y-axis in signed % change since the first shown day** (+30.0% / −20.0%) with a dotted 0% line; the legend and
  line labels use the same format. Done in the page script only (`value - 100`); the raw rows are unchanged.
- **Distance from the 52W/3M/1M/1W low** added next to the highs: `high_low_distances()` (renamed from
  `high_distances`) returns `from_<w>_low` (zero or positive), `<w>_low`, `<w>_low_date`.
- **Shorter headings at the user's request:** a two-row header, "High" and "Low" groups over 52W / 3M / 1M / 1W,
  instead of "From 52W high" etc. A value at a new high or low shows a grey 0.00%.
- Verified: 91 tests pass; live check NVDA low +3.41% = 123.28 / 119.22 (close on 2026-12-15).

## Addendum (22:20): two rows per stock, latest traded price, widgets ahead of the sync
- **Table:** two rows per instrument: "High" (% below the window's highest close, red) and "Low" (% above
  the lowest, green), columns 52W / 3M / 1M / 1W; a value at the high or low shows 0.00% in the row's color.
  Clicking either row hides the line.
- **Latest traded price:** new `apps/api/app/lib/live_prices.py`. IBKR snapshot first (client id 1103,
  delayed price when not subscribed), Yahoo only for what IB did not return, 15-minute cache; only used when
  the stored bars stop before the current NYSE session, added as a provisional close so a new high shows 0%.
  Price column marks it with * and the trade time. Widget `refetchInterval`/`staleTime` = 15 minutes.
- **Priority:** the backend writes `data/nautilus_catalog/.widget_priority` while asking IB; the sync
  (`apps/trading/data_sync/priority.py`, called before every IB request in `sync.py`) waits while it is set.
- `apps/api/requirements.txt`: `yfinance>=0.2.50`. ADR-019 added, architecture.md updated.
- Tests: `tests/api/test_live_prices.py`, `tests/trading/test_widget_priority.py`, two new snapshot tests
  (live price makes a new high → 0%; stale or unneeded prices ignored). 103 pass.
- Live check 2026-12-17 13:00 ET: all 6 prices from IBKR (15 min delayed) in ~4 s; SPY, NVDA, MSFT, AMZN,
  GOOGL at 1W high 0.00%. Sync and widget backend restarted to load the change (sync resumed at 87 of 216).

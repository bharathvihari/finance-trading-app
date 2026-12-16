> **Copied from the `data-sync-nautilus` branch on 2026-12-16, when that branch was deleted.** Section 1 ("Where
> things stand today") was written on the work machine on 2026-12-16 before the home-laptop work was pushed, and is
> out of date: price data is now synced through NautilusTrader and IB Gateway into `data/nautilus_catalog/` by
> `apps/trading/data_sync/` (see ADR-012 to ADR-015 and `docs/nautilus-sync-how-it-works.md`). The
> `apps/market_data_sync/` folder it mentions was not kept; its stock list was merged into
> `config/nautilus_sync.yaml`. The plan's order (data → dashboards → paper trading → live trading) still stands.

# Plan: data first, then dashboards, then trading (2026-12-16)

Goal: start trading as early as possible. Trading needs dashboards and strategy tests, and both need saved price history plus a daily update. So the order is **1. data → 2. dashboards → 3. paper trading → 4. live trading**.

---

## 1. Where things stand today

### This repo (finance-trading-app), last change 22 April 2026
| Part | Real state |
|---|---|
| Price download (history + daily) | Written by hand against IBKR's **web gateway** (Client Portal, port 5000). It only *checks* that NautilusTrader is installed; it does not use it. Last runs (18-19 April) mostly failed: 170 "Chart data unavailable" errors, and the last 6 runs stopped at the start because the latest trading day couldn't be found. **No price data is saved on this laptop.** |
| Back-end services (log-in, dashboards API, jobs, alerts, live updates) | Code exists. Never run against real data. |
| Web dashboard (the screens) | **Not started**: only a placeholder folder. |
| Trading (strategies, orders) | One sample strategy and a starter runner. No connection to the IBKR account yet. |
| Docs | Say "all features complete". That's over-stated: the parts exist on paper, not as a working system. |

Work you did on the home laptop after April: GitHub can't be reached from this office laptop (no access key here), so I can't see whether it was pushed. **Check at home: `git status` and `git log` in the repo, then push.**

### The `market-data` folder (built 18-19 Nov 2026), now in this repo at `apps/market_data_sync/`
This already does what you just asked for:
- Uses **NautilusTrader's own IBKR connection** to **TWS** (the desktop app on your home laptop): no hand-written IBKR code.
- Downloads history stock by stock, one year per request; then a daily update after the US close; knows weekends, holidays and half-days; catches up on missed days; can stop and resume safely.
- Saves into the **Nautilus data catalog** (Parquet files in Nautilus's own layout). Nautilus's strategy tester and live engine read this format directly.
- Status: tested with a stand-in for TWS only. **Never run against your real TWS.**

**So the hard part (syncing) is mostly written already, in the simpler and more reliable way.** What's left is to run it at home, fix what the real TWS reveals, and fold it into this repo.

---

## 2. Storage decision

| What | Where | Why |
|---|---|---|
| Daily price history (stocks, ETFs, indexes) | **Nautilus data catalog (Parquet files)** | What Nautilus recommends. Its tester and trading engine read it directly. Small: about 1 MB per stock for 35 years. Dashboards read it fast. |
| Everything else: stock/ETF list, sync progress and errors, your trades and orders, positions, dashboard settings, strategy settings, alerts | **Postgres** | One database for app data, as the repo already plans. |
| DuckDB | Drop it as a separate store. It can still be used as a reading tool over the Parquet files if a dashboard needs a fast summary. | Fewer moving parts. |

The repo's own Parquet layout (`asset_class=/exchange=/frequency=/year=`) and the copy of recent prices kept in Postgres are replaced by the Nautilus catalog.

---

## 3. Everything the data step depends on

### A. At home (only you can do these)
1. **Push the home laptop's unpushed work** to GitHub, so both laptops have the same code.
2. **TWS settings**: API switched on, Read-Only API ticked, port 7496 (live) or 7497 (paper), automatic restart set to a time away from the sync (e.g. 06:00). Full steps: `market-data\PLAN-ibkr-nautilus-sync.md`, Step 1.
3. **Market data permission**: your account has only the free non-consolidated feed. The first test shows whether that's enough for history. If not, IBKR sells one subscription per exchange group, about **$1.50/month each** for non-professionals (check IBKR's pricing page before subscribing):
   - **Nasdaq (Network C/UTP)**: Nasdaq-listed stocks and funds (AAPL, QQQ, ...).
   - **NYSE (Network A/CTA)**: NYSE-listed stocks (JPM, BRK.B, ...).
   - **AMEX/Arca (Network B)**: most big ETFs (SPY, sector ETFs, ...).
   - All three: about $4.50/month. Each covers that exchange's prices in every bar size: daily, hourly, 4-hour and others. Hourly and 4-hour bars can be added later with a setting change; they take more download requests, and IBKR may limit how far back hourly history goes. Indexes (NDX, SPX) may need a separate index subscription; the test will show this.
4. **Python 3.12** on the home laptop.
5. The laptop is on and TWS is logged in when the daily update runs. TWS asks for a fresh log-in about once a week; missed days are caught up afterwards.

### B. Code changes (I can do these)
1. **Add ETFs and indexes.** The sync now assumes every symbol is a Nasdaq stock. ETFs such as SPY or QQQ and indexes need a "type" column in the list and slightly different IBKR requests.
2. **One list for both**: merge the 100-stock `stocks.csv` with the ~200 symbols in `config/market_data.backfill.yaml`. You choose what's in it.
3. **Move the sync into this repo** (e.g. `apps/workers/market_data_nautilus/`) and remove the hand-written web-gateway code once the new one works.
4. **Postgres tables** for the stock list, per-stock sync status (first day, last day, complete?, days behind, gaps) and the sync log, so dashboards can show "data is up to date as of ...".
5. **Dividends.** Prices are split-adjusted but not dividend-adjusted. Return figures for ETFs (5-year curves, yearly growth) are wrong without dividends. Options: also download IBKR's dividend-adjusted series (`ADJUSTED_LAST`) as a second set, or keep a dividend list from Yahoo. I recommend the second IBKR set.
6. **Checks**: missing trading days, and closing prices compared with Yahoo (the backup source already in `market-data`).
7. **Daily scheduling** with Windows Task Scheduler (already written: `schedule_daily_sync.ps1`). The repo's Docker/Redis job runner isn't needed for this.

---

## 4. Dashboards: fastest route

The repo's plan (React web app, log-in, many users, phone apps) is weeks of work before you see a chart. Faster route:

- **Now: a simple personal dashboard on the home laptop**, built with **Streamlit** (makes web pages from Python) + **TradingView Lightweight Charts** (the chart library the repo already chose). It reads the Nautilus catalog directly. First screens:
  1. one stock/ETF: candles, volume, moving averages, RSI, time range buttons (1M / 6M / 1Y / 5Y / All);
  2. compare several symbols on one chart (5-year growth, yearly growth rate);
  3. data health: last saved day per symbol, gaps.
  A few days of work. All the price calculations are plain Python and can be reused later.
- **Later**: the full multi-user web app from `docs/dashboard-requirements.md`, once trading is running.

---

## 5. Ready-made projects to reuse instead of writing from scratch

| Need | Project | Use it? |
|---|---|---|
| IBKR connection, price storage, strategy testing, paper and live trading | **NautilusTrader** (nautechsystems/nautilus_trader) | **Yes, as the core.** It covers history download, the catalog, backtests and placing orders through TWS. |
| Charts in Python / Streamlit | **lightweight-charts-python** (louisnw01) or **streamlit-lightweight-charts** | Yes, for the quick dashboard. |
| Ready-made web screens for Nautilus (strategies, orders, positions, backtests) | **Nautilus-Web-Interface** (community: Black101081 / ahuserious versions; FastAPI + React) | **Look later**, at the trading step. Small community projects: check that they're maintained before relying on them. Nautilus itself has no dashboard. |
| Free backup prices | **OpenBB / Yahoo** | Already in `market-data`. Use it for checks and for symbols IBKR won't give. |

No single project covers your whole list (data + dashboards + trading + many users). Nautilus + a small dashboard of your own is the shortest path.

---

## 6. After the data: what trading needs
1. **One simple strategy** written as a Nautilus strategy (the repo has a sample momentum one) and tested on the saved history.
2. **Paper trading** in the TWS paper account (port 7497) through Nautilus, for a few weeks.
3. **Safety limits** before live: maximum order size, maximum daily loss, a stop-all switch, and the Read-Only API setting switched off only for the trading connection.
4. **Copy account positions, cash and fills** from IBKR into Postgres, so the dashboard shows the portfolio.
5. **Live trading** with small amounts.

---

## 7. Order of work
| # | Step | Where | Size |
|---|---|---|---|
| 1 | Push home-laptop work; TWS settings; run `ibkr_test.bat` on AAPL | Home | 30 min |
| 2 | Fix whatever the real test shows; add ETFs and indexes; agree the symbol list | Code | 1-2 days |
| 3 | Full history download (1.5-3 hours, can be split); switch on the daily update | Home | 1 evening |
| 4 | Move the sync into the repo; Postgres status tables; remove the old web-gateway code | Code | 1-2 days |
| 5 | Quick Streamlit dashboard (3 screens above) | Code | 2-4 days |
| 6 | First strategy, backtest, paper trading | Code + home | 1-2 weeks |

---

## 8. Decisions for you
1. **Symbol list**: which stocks, ETFs and indexes? (e.g. the ~100 Nasdaq stocks plus SPY, QQQ, a few sector ETFs, NDX and SPX)
2. **Pay ~$1.50/month for the Nasdaq feed** if the free one isn't enough? (Probably yes.)
3. **Quick Streamlit dashboard first**, full web app later? (Recommended.)
4. **Paper or live TWS** for the data sync? Prices are the same either way; paper keeps trading separate.

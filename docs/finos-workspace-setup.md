# FINOS Workspace trial: Trading App dashboards (home laptop)

Goal: run FINOS Workspace (the open-source dashboard app, see `docs/dashboard-options-research.md` section 9) on the
home laptop with this app's widgets:

| Widget | Shows | Needs |
|---|---|---|
| Market snapshot | SPY and the 5 largest stocks as % change; beside each, two rows: % from the 52-week, 3-month, 1-month and 1-week high (red) and low (green), counting today's latest price (IBKR, Yahoo backup, refreshed every 15 min); add or remove instruments, click a stock to hide its line | catalog + live price |
| Price chart | candles, averages, volume, split/dividend/earnings markers | catalog |
| Comparison chart | several instruments from 100, total return, per-year growth, worst drop, volatility | catalog |
| Market overview | every instrument: close, 1D…1Y change, from 52-week high, vs 200-day average | catalog |
| Portfolio overview | your holdings: value, P&L (unrealized and realized), today, weight, IBKR check | catalog + Postgres + key |
| Portfolio value over time | value vs money put in, day by day; money bought/sold per day; per-stock totals | + trade history |
| Stock trades | one stock's price with buy/sell arrows, average cost, shares held, its trades | + trade history |
| Trades | every buy and sell | + trade history |
| Data health | is the sync up to date, what needs a look | catalog + sync_state.json |

Split/dividend adjustment (ADR-017) and event markers need Postgres with corporate events; without it, prices show as
stored and the widget says so. The "Trading App" dashboard template opens all of them in Markets / Portfolio / Data
tabs. The trade history comes from IBKR and eToro imports: `docs/portfolio-import.md`.

Docker is only used on the home laptop, never on the work laptop.

## How the pieces fit

```
Browser ──> FINOS Workspace (Docker, http://localhost:3000)
                 │  calls our "data backend" through host.docker.internal
                 ▼
      Our workspace backend (no Docker, http://localhost:5050)
                 │  reads
                 ▼
      data/nautilus_catalog  (written by apps/trading/data_sync)
```

- Our code: `apps/api/app/api/routes/workspace.py`, the widget list plus the chart page drawn with TradingView
  Lightweight Charts (bundled in `apps/api/app/static/vendor/lightweight-charts/`, Apache-2.0).
- `apps/api/app/workspace_backend.py` serves only those routes, so it needs no Redis or Postgres.
  The main API also serves them under `/workspace`.
- FINOS Workspace is a separate clone, kept **outside** this repo. Our code never goes into it.

## Steps

### 1. Get this code

```powershell
cd <your path>\finance-trading-app
git pull
.venv\Scripts\python -m pip install -r apps\api\requirements.txt   # if not already installed
```

Check that the catalog has data: `data\nautilus_catalog\data\bar\` should list folders such as
`AAPL.NASDAQ-1-DAY-LAST-EXTERNAL`.

### 2. Start our workspace backend

From the repo root, in its own terminal:

```powershell
.venv\Scripts\python -m uvicorn app.workspace_backend:app --app-dir apps/api --host 0.0.0.0 --port 5050
```

Quick checks in a browser:
- <http://localhost:5050/widgets.json> lists `price_chart`.
- <http://localhost:5050/instrument_options> lists your stocks.
- <http://localhost:5050/price_chart?instrument=AAPL.NASDAQ> shows the chart on its own.

Key: set `WORKSPACE_BACKEND_KEY=<long random text>` in `.env` before starting. FINOS Workspace must then send it
(step 5). The portfolio widget shows nothing without it.

Postgres (for split/dividend adjustment, markers and the portfolio): start it from `infra\` with
`docker compose --env-file ..\.env up -d postgres` (the `--env-file` makes it use the same database name, user and
password as the app). If port 5432 is already taken on the laptop (for example by a PostgreSQL installed directly on
Windows), set `POSTGRES_HOST_PORT=5433` in `.env` and add `$env:POSTGRES_PORT = "5433"` to the overrides below. This backend runs outside Docker, so it reaches Postgres at `127.0.0.1`, while the
`.env` written for the containers says `POSTGRES_HOST=postgres`. Start the backend with an override:

```powershell
$env:POSTGRES_ENABLED = "true"; $env:POSTGRES_HOST = "127.0.0.1"
.venv\Scripts\python -m uvicorn app.workspace_backend:app --app-dir apps/api --host 0.0.0.0 --port 5050
```

Load the corporate events once now (afterwards the nightly scheduler does it after every sync):

```powershell
$env:POSTGRES_ENABLED = "true"; $env:POSTGRES_HOST = "127.0.0.1"; $env:PYTHONPATH = "apps\workers"
.venv\Scripts\python -m jobs.fetch_events
```

### 3. Get FINOS Workspace (beside this repo, not inside it)

```powershell
cd <your path>\TradingApp
git clone https://github.com/finos-labs/finos-workspace.git
cd finos-workspace
```

Write a file named `.env` in that folder with these three lines. They use the ready-made images from Docker Hub, so
nothing is built, and they let HTML widgets run their chart script:

```
COMPOSE_FILE=docker-compose.yml:docker-compose.hub.yml
WORKSPACE_VERSION=latest
ALLOW_HTML_JS_EXECUTION=true
COMPOSE_PATH_SEPARATOR=:
```

The last line is needed on Windows, where Docker Compose otherwise splits the file list on `;` and fails with
"compose file ... is invalid".

### 4. Start FINOS Workspace (Docker Desktop running)

```powershell
cd backend-api\backend
python -X utf8 -m scripts.create_local_env --admin-email <your-email> --no-extra-admins
cd ..\..
docker compose up -d
docker compose ps            # wait until the api shows "healthy" (first start pulls ~250 MB)
docker compose run --rm init python -m scripts.init_users --new-password <your-email>
```

Open <http://localhost:3000> and sign in with that email and password.

### 5. Connect our backend and add the widget

1. **Connections** (sidebar) > **Connect Backend**.
2. Name: `Trading App`. Endpoint URL: `http://localhost:5050`. FINOS turns `localhost` into
   `host.docker.internal` for you.
3. Only if you set `WORKSPACE_BACKEND_KEY`: **Add Authentication**, Key `X-Workspace-Key`, Value = your key,
   Location = Header.
4. **Test**: it should find 1 widget. Select **Add**.
5. Open **Apps** and choose **Trading App**: a dashboard with the Markets, Portfolio and Data tabs opens.
   Or **Create Dashboard** > **Add widgets** > category **Trading App** and pick single widgets.

The widget has a parameter bar with:
- **Instrument**: any stored stock or index;
- **Period**: 1M / 6M / 1Y / 5Y / All;
- **Averages**: SMA 50 / SMA 200 / EMA 20;
- **Volume**: on or off.

Switching the app between dark and light redraws the chart in that theme. The AI Agent can read the chart's rows.
The widget asks for them with `raw=true`.

### 6. Your trades (for the portfolio widgets)

The portfolio widgets read the trades and positions of the Trading App user whose email is the one you sign in to
FINOS with. Load your IBKR and eToro history as described in **`docs/portfolio-import.md`**. It covers registering
that email, the IBKR Flex Query and the eToro statement.

## If something fails

| Symptom | Fix |
|---|---|
| Test finds 0 widgets or fails | Is our backend running on port 5050 with `--host 0.0.0.0`? Does Windows Firewall allow Python on private networks? |
| Widget shows a blank frame | `ALLOW_HTML_JS_EXECUTION=true` missing from the FINOS `.env`. Add it, then `docker compose up -d`. |
| "No daily bars for … in the price catalog yet" | That instrument has no daily bars yet. Run the sync (`docs/data-sync/runbook.md`). |
| 401 errors | The key in FINOS (step 5.3) doesn't match `WORKSPACE_BACKEND_KEY`. |
| Note "No corporate events available" | Postgres not reachable from the backend (see the override in step 2), or `jobs.fetch_events` not run yet. |
| Portfolio: "No Trading App user with the email …" | Register that exact email in the main API (step 6). |
| Data health shows everything as "behind" | The nightly sync has not run since the last trading day; check `python -m data_sync.cli status`. |
| Stop everything | `docker compose down` in the FINOS folder; Ctrl+C in the backend terminal. |

## Known limits

- Daily bars only. 1-hour/4-hour bars come when the sync adds them.
- Portfolio totals add currencies without conversion (all US stocks for now).
- Cash dividends are not in the portfolio profit yet.

## Next (ideas)

1. Dividends and deposits in the portfolio figures.
2. Watchlists that filter the market overview.
3. Backtest result widget (equity curve, drawdown, trades) from Nautilus runs.

# FINOS Workspace trial: price chart widget (home laptop)

Goal: run FINOS Workspace (the open-source dashboard app, see `docs/dashboard-options-research.md` section 9) on the
home laptop and show one widget from this app: a **Price chart** of any stock or index in the Nautilus catalog.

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

Optional key: set `WORKSPACE_BACKEND_KEY=<long random text>` in `.env` before starting. FINOS Workspace must then
send it (step 5).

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
```

### 4. Start FINOS Workspace (Docker Desktop running)

```powershell
cd backend-api\backend
python -m scripts.create_local_env --admin-email <your-email>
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
5. **Create Dashboard** > **Add widgets** > category **Trading App** > **Price chart** > **Add widgets**.

The widget has a parameter bar with:
- **Instrument**: any stored stock or index;
- **Period**: 1M / 6M / 1Y / 5Y / All;
- **Averages**: SMA 50 / SMA 200 / EMA 20;
- **Volume**: on or off.

Switching the app between dark and light redraws the chart in that theme. The AI Agent can read the chart's rows.
The widget asks for them with `raw=true`.

## If something fails

| Symptom | Fix |
|---|---|
| Test finds 0 widgets or fails | Is our backend running on port 5050 with `--host 0.0.0.0`? Does Windows Firewall allow Python on private networks? |
| Widget shows a blank frame | `ALLOW_HTML_JS_EXECUTION=true` missing from the FINOS `.env`. Add it, then `docker compose up -d`. |
| "No daily bars for … in the price catalog yet" | That instrument has no daily bars yet. Run the sync (`docs/data-sync/runbook.md`). |
| 401 errors | The key in FINOS (step 5.3) doesn't match `WORKSPACE_BACKEND_KEY`. |
| Stop everything | `docker compose down` in the FINOS folder; Ctrl+C in the backend terminal. |

## Known limits of this first widget

- Prices are as stored: **not adjusted** for splits or dividends (adjustment is pending, see requirements).
- Daily bars only. 1-hour/4-hour bars come when the sync adds them.
- One instrument per chart. Comparison and portfolio widgets come next.

## Next widgets (ideas, in order)

1. Comparison chart: several instruments indexed to 100, with a holiday rule (common days / carry forward).
2. Market overview table of all instruments: last close, 1D/1M/YTD change. This uses the free Perspective plugin
   or an HTML table.
3. Rolling metrics from `market_data.rolling_metrics` (Postgres).
4. A dashboard template (`apps.json`) that opens these widgets with a linked Instrument parameter.

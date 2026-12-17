# Importing your trades from IBKR and eToro

The portfolio dashboards (FINOS Workspace, Portfolio tab) are worked out from your trade history: every buy and sell.
This page shows how to load that history. Background: ADR-018.

Everything runs on the **home laptop**, with Postgres running (`infra\` → `docker compose up -d postgres`).

## 0. Once: your Trading App user and the database table

1. Register the user with **the same email you use to sign in to FINOS Workspace**. This is the email the dashboards
   use to find your portfolios.
   - Start the main API.
   - Open <http://localhost:8000/docs>.
   - Run `POST /api/v1/auth/register`.
2. On a database created before 2026-12-17, add the new tables once:
   ```powershell
   cd infra
   Get-Content ..\data\postgres\init\007_trades.sql | docker compose exec -T postgres psql -U trading_user -d trading_app
   ```
3. In the repo's `.env`:
   ```
   POSTGRES_ENABLED=true
   PORTFOLIO_OWNER_EMAIL=you@example.com
   ```
   When you run the commands below on the laptop itself (not in Docker), also set `POSTGRES_HOST=127.0.0.1`.

All commands below run from the repo root, after:
```powershell
$env:PYTHONPATH = "apps\workers"
```

## 1. IBKR

**Trade history: a Flex Query.** Set this up once in IBKR's website (Client Portal):
1. **Performance & Reports → Flex Queries → Activity Flex Query → +**.
2. Name: `trading-app`.
3. Sections:
   - **Trades**: choose *Execution*, select all fields.
   - **Open Positions**: choose *Summary*, select all fields.
4. Format **XML**. Period: **Last 365 Calendar Days**. Date format `yyyyMMdd`, time format `HHmmss`, separator `;`.
5. Save, and note the **Query ID**.
6. **Flex Web Service Configuration**: turn it on and **generate a token**. Note it; it is valid for the period you
   choose.
7. In `.env`:
   ```
   IBKR_FLEX_TOKEN=<token>
   IBKR_FLEX_QUERY_ID=<query id>
   ```
   Keep the token private: `.env` is never committed.

**Older years.** One statement covers at most a year. For earlier years:
- Run the same query by hand in Client Portal with a custom date range, one year at a time.
- Save each result as XML.
- Import the files:
```powershell
.venv\Scripts\python -m jobs.import_trades ibkr --flex-file C:\path\2022.xml --flex-file C:\path\2023.xml
```

**Import now** (Flex statement + live positions through NautilusTrader):
```powershell
.venv\Scripts\python -m jobs.import_trades ibkr
```
- Live positions need IB Gateway (or TWS) running and logged in, with the same settings as the price sync
  (`config\nautilus_sync.yaml`, `tws:`). The import uses client id = the sync's + 1.
- Without the gateway, the positions from the Flex statement are used. Add `--no-live-positions` to skip it.
- Trades go to a portfolio called **IBKR**, created on first import. With several IBKR accounts, each gets
  "IBKR U1234567".

**Every night:** set `after_sync.import_ibkr: true` in `config\nautilus_sync.yaml`. The scheduler then imports after
each price sync. Only new trades are added.

## 2. eToro

eToro has no API for personal accounts, so you download a statement:
1. eToro → **Settings → Account → Account statement** (or Portfolio → History → statement icon).
2. Dates: **from the day your account was opened** to today. Without the opening dates, the buys of positions you still
   hold are missing.
3. Export as **XLSX**.

Import it:
```powershell
.venv\Scripts\python -m jobs.import_trades etoro --file C:\path\eToro-statement.xlsx
```
- Trades go to a portfolio called **eToro**.
- Importing a newer statement later adds only new trades.
- The command prints the units it thinks you hold per stock. **Compare them with eToro's portfolio page the first
  time.** The importer was built from eToro's published layout, not from one of your files, so tell Claude about any
  difference.

What is skipped:
- Short positions, leveraged positions and CFDs.
- Deposits, withdrawals, fees and dividends (dividends come later).
- Copy-trading positions are imported like your own.

## 3. Typing in a trade

For a broker without an import, use `POST /api/v1/portfolios/{id}/trades` in <http://localhost:8000/docs>. Give it:
- symbol and exchange (`NASDAQ`/`NYSE`);
- side `BUY`/`SELL`;
- quantity and price **as traded**;
- fees and date/time.

## 4. What you see (FINOS Workspace → Trading App → Portfolio tab)

| Widget | Shows |
|---|---|
| Portfolio overview | holdings now: quantity, average cost, value, profit (unrealized and realized), today, weight; "Broker qty / Matches" compares with what IBKR reports |
| Portfolio value over time | value vs net money put in, day by day; money bought/sold per day; per-stock totals |
| Stock trades | one stock's price with **B**/**S** arrows (shares bought/sold), average cost line, shares held over time, money in/out per day, and its trade list |
| Trades | every buy and sell with amount, fees and realized profit |

How the numbers are worked out:
- **Average cost.** A sale's realized profit is the sale money, minus fees, minus the average cost of the shares sold.
- **Splits.** Quantities in the trade list are as traded. Charts and holdings use today's share basis: 10 shares bought
  before a 2:1 split count as 20.
- **Net put in** is the money paid for buys minus the money received from sells. Profit is the value minus net put in.
- **Dividends** are not counted yet.

## If something looks wrong

| What you see | Why / what to do |
|---|---|
| "No Trading App user with the email …" | Register that exact email (step 0). |
| "More was sold than bought" | Older history is missing: import older IBKR years or a longer eToro statement. |
| Matches = check | The trade history and IBKR disagree. Usually older years or a corporate action (spin-off, merger) are missing. |
| A stock has no chart | It is not in the price list: add it to `config\nautilus_sync.yaml`. |
| `IBKR Flex request refused: 1012` | The token has expired: generate a new one. |

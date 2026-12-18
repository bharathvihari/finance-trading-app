# Edit Log — 2026-12-18 09:05

**Topic:** Indian stocks and indices: history from NSE's public archive of daily files, newest days from Yahoo each night, shown in the dashboard widgets.

## Goal
The goal is dashboards for Indian stocks next to the US ones, with no person in the loop each day:
- history from NSE;
- the newest days from Yahoo;
- stored in the same catalog;
- adjusted for splits and bonus issues.

## Design (decisions)
- **NSE's public archive, not the NSE website.** One file per trading day comes from nsearchives.nseindia.com,
  using ordinary downloads 1.5 s apart with an honest User-Agent.
  - A hidden browser robot was asked for and declined: it breaks NSE's terms and gets blocked.
  - A refusal (403/429) stops the run.
- **Each file is downloaded once and kept** in `data/nse_archive/`. Adding a stock later re-reads the kept
  files, with no new downloads. Holidays are remembered in `missing.json`, except the last 7 days.
- **Both file formats are read:** the old CSV up to 2024-07-05, and "UDiFF" from 2024-07-08. Around the
  change, both addresses are tried.
- **Renamed stocks are followed** through NSE's `symbolchange.csv` (ZOMATO → ETERNAL on 2025-04-09).
- **Days tried:** every weekday, plus the Bombay calendar's weekend sessions.
  - The calendar alone missed the Diwali Muhurat session of 2024-11-01, which Yahoo has and NSE has a
    file for.
- **Indices** come from NSE's index files (from about 2013) and from Yahoo before that. Indices have no
  splits. Sensex (a BSE index) is Yahoo only.
- **Nightly from Yahoo** is an after-sync step (`after_sync.india_daily`) of the existing scheduler.
  - Today counts only after 16:30 India time.
  - The last 5 days are compared with Yahoo's. A difference over 0.5% is recorded and never overwritten.
- **Stored like the IB bars:**
  - `RELIANCE.NSE-1-DAY-LAST-EXTERNAL`, in INR, as traded.
  - "&" is stored as "_" (`M_M.NSE`), because Nautilus's catalog queries break on "&". This was found
    by the real test, not by the unit tests' first version.
- **Adjustment stays at read time** (ADR-017): `fetch_events` now also loads the Indian stocks' Yahoo
  events. Yahoo lists bonus issues as splits, and dividends are in INR.
- **Widgets:**
  - The instrument list reads the `india:` section.
  - Market overview has an "India (NSE stocks and indices)" group.
  - Data health uses the latest Indian trading day and `india_state.json`.
  - The snapshot does not ask for live prices for Indian stocks: the live lookup is New York session
    based.

## Changes
Created:
- `apps/trading/data_sync/nse_archive.py` — NSE file addresses, download-once archive, readers for the stock, index
  and symbol-change files, trading days.
- `apps/trading/data_sync/india.py` — the instrument list from config, `history` (NSE), `daily` (Yahoo), `status`
  command line, run state in `india_state.json`.
- `tests/trading/test_india_sync.py` — 12 tests covering:
  - both file formats, index files, renames, file addresses and trading days;
  - the download-once archive and the refusal stop;
  - history with renames and Yahoo before NSE, and the nightly update with overlap differences;
  - the settled-day rule and the nightly step switch.
- `tests/api/test_india_widgets.py` — 4 tests covering the INR list and labels, the NSE group, bonus adjustment,
  the snapshot leaving Indian stocks out of live lookups, and health against the Indian trading day.
- `docs/adr/020-indian-stocks-nse-archive-and-yahoo.md`, `docs/data-sync/india.md` (home-laptop guide).

Modified:
- `apps/trading/data_sync/config.py` — `IndiaConfig`, `IndiaIndexEntry`, `SyncConfig.india`, `AfterSyncConfig.india_daily`.
- `apps/trading/data_sync/scheduler.py` — `india_daily` after-sync step; `apps/trading` added to the steps' PYTHONPATH.
- `apps/workers/jobs/fetch_events.py` — Indian stocks' events (Yahoo `.NS`), dividend currency passed through.
- `apps/api/app/lib/universe.py` — `india:` section in the instrument list, `currency` field, "&" ↔ "_", NSE labels keep "-".
- `apps/api/app/lib/bar_reader.py` — "&" → "_" when looking up a stored series.
- `apps/api/app/lib/sync_health.py` — `india_state.json` merged; `expected_last_session_india`; per-exchange expected
  day; mismatch note names Yahoo for Indian stocks.
- `apps/api/app/api/routes/workspace.py` — NSE group, Indian ids in `_instrument`, no live lookup for Indian stocks,
  health with the Indian expected day, health note.
- `config/nautilus_sync.yaml` — `india:` section (Nifty 50 priority, Nifty Next 50, five indices), `after_sync.india_daily`.
- `.gitignore` — `data/nse_archive/`.
- `docs/architecture.md`, `docs/decisions.md` (rows 019 and 020), `docs/requirements-current-state.md`,
  `docs/evolution/project_evolution_challenges.md`.

## Verification
- **Automatic tests:** 122 passed, and stayed passing over 6 repeated runs.
  - An earlier flaky failure came from the new test rewriting one config file twice within the cache's
    time resolution. It now uses a second file.
- **Real download into a temporary folder** (scratchpad, not `data/`): about 500 NSE files for Jun 2024 – May 2025,
  plus 1–17 Dec 2026, for RELIANCE, TCS, ETERNAL, M&M, BAJAJ-AUTO, Nifty 50 and Sensex. There were no refusals
  from NSE.
  - **RELIANCE:** the 1:1 bonus on 2024-10-28 shows as stored 2,655.70 → 1,334.35. Adjusted, it matches
    Yahoo on all 123 days of Jun–Nov 2024 (0.000% difference).
  - **TCS:** NSE vs Yahoo on 246 days. One day differs, 2025-03-18 at 1.6%; NSE's file is the official
    one, so it is kept.
  - **Muhurat session:** 2024-11-01 was missing at first and is stored after the trading-day fix.
  - **Nifty 50:** NSE vs Yahoo, 0.000% difference on 246 days.
  - **ETERNAL:** its days before 2025-04-09 come from ZOMATO's rows.
  - **Format change:** the days on either side of it (2024-07-05 and 2024-07-08) are present for every stock.
  - **Nightly Yahoo step:** no differences on 12–17 Dec 2026, and no 18 Dec bar (Indian session still
    open).
- **Widget pages rendered from the real test data** (headless Edge screenshots):
  - market overview India group, RELIANCE chart as stored and adjusted, data health 7/7 up to date.
- Not covered here: Postgres (the events step was not run against a database), and the full 1994–2026
  download. Both are on the home laptop.
- `graphify update .` not run: graphify is not installed on this laptop.

## Notes / follow-ups
- **Test data on this laptop:** the downloaded files and test catalog are in the scratchpad (`india_test`,
  `india_pages`, `nse` probe files), plus `data/logs/india_sync/` in the repo (git-ignored). All of it is to
  be deleted after the owner has looked, as agreed on 2026-12-18.
- **Home laptop:** `git pull`, then `python -m data_sync.india history` (about 4–5 h first time), then
  `jobs.fetch_events`.
- **Later:**
  - USD conversion (item 31);
  - live prices during the Indian session (Yahoo `.NS`, India-session aware);
  - demergers that NSE adjusts specially (Jio Financial 2023) are not in Yahoo's splits;
  - the "as stored" chart note still says "IB adjusts splits…", which is US wording.

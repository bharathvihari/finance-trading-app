# Edit Log — 2026-12-17 22:15

**Topic:** Bring up FINOS Workspace and the app's Postgres in Docker on the home laptop, fixing the bugs found on the way.

## Goal
Run the dashboards for real on the home laptop: FINOS Workspace in Docker, the app's Postgres with corporate events
for split/dividend adjustment, and the widget backend connected to both.

## Design (decisions)
- **Mount Postgres data at `/var/lib/postgresql`** — the `postgres:18-alpine` image stores data in
  `/var/lib/postgresql/<major>/` and refuses to start when a volume is mounted at the old `/var/lib/postgresql/data`.
  Every fresh install hit this.
- **Host port from `POSTGRES_HOST_PORT` (default 5432)** — this laptop already runs a PostgreSQL 18 Windows service on
  5432 (holding only 858 old April `market_data.daily_bars` rows). Publishing Docker Postgres on 5433 here avoids
  touching that service; other machines keep 5432.
- **Deduplicate corporate events before the upsert** — Yahoo can list one event twice, and Postgres rejects an
  `ON CONFLICT DO UPDATE` batch that touches a row twice. The last copy of each (symbol, exchange, type, date) wins.
- **FINOS without the three demo admins (`--no-extra-admins`)** — they come with published passwords.

## Changes
Modified:
- `infra/docker-compose.yml` — Postgres volume path for 18+; host port `${POSTGRES_HOST_PORT:-5432}`.
- `apps/workers/jobs/fetch_events.py` — `_upsert_events` drops duplicate keys before `execute_values`.
- `docs/finos-workspace-setup.md` — Windows notes: `COMPOSE_PATH_SEPARATOR=:`, `python -X utf8` and
  `--no-extra-admins` for `create_local_env`, `--env-file ..\.env` and the port-5432 clash.
- `.env` (git-ignored) — `WORKSPACE_BACKEND_KEY` (random), `POSTGRES_HOST_PORT=5433`.

Outside the repo: `finos-workspace/.env` (compose settings), `finos-workspace/backend-api/backend/envs/.env` and
`scripts/cfgs/config.toml` (written by `create_local_env`), `~/.wslconfig` (WSL limited to 4 GB / 4 CPUs).

## Verification
- `fta-postgres` healthy; migrations 001–007 ran with no errors.
- `jobs.fetch_events`: 14,269 rows (8,814 dividends / 114 stocks, 4,993 earnings / 210, 462 splits / 124).
- Widget backend on 0.0.0.0:5050: 401 without the key, 200 with it; reachable from the FINOS api container through
  `host.docker.internal`. NVDA price chart with split adjustment starts at 0.04 in 1999 (correct split-adjusted).
- FINOS containers up (api healthy, web on http://localhost:3000 answers 200).
- `graphify update .` not run: graphify is not installed here.

## Notes / follow-ups
- The FINOS admin password must be set interactively by the user (`init_users --new-password`).
- The Windows PostgreSQL service on 5432 is a leftover from the April pipeline; it can be stopped and disabled.

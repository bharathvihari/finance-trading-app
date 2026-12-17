# Edit Log — 2026-12-17 20:43

**Topic:** Fix the API requirements so they install, then test the FINOS widget backend against the real catalog.

## Goal
`pip install -r apps/api/requirements.txt` failed on every machine (ResolutionImpossible), so the widget backend could
not be set up from the guide. End state: the requirements install cleanly and the widgets are checked with real synced
data on the home laptop.

## Design (decisions)
- **Pin `redis==5.2.1` instead of `6.4.0`** — `arq==0.26.1` requires `redis>=4.2,<6`. 5.2.1 is the newest allowed
  release and works with the Redis 7 server in `infra/docker-compose.yml`. The conflict dates from 2026-04-21, when
  `arq` was added next to the older `redis` pin.

## Changes
Modified:
- `apps/api/requirements.txt` — `redis` pin lowered to 5.2.1, with a comment naming the `arq` constraint.

## Verification
- `pip install -r apps/api/requirements.txt` now succeeds; imports of fastapi 0.116.1, uvicorn 0.35.0, redis 5.2.1,
  arq, nautilus_trader 1.220.0 confirmed.
- `pytest tests/api`: 36 passed (after installing `httpx`, which Starlette's TestClient needs; it is not in the API
  requirements).
- `pytest tests/trading`: 42 passed.
- Live: workspace backend on port 5050 against `data/nautilus_catalog` (57 instruments stored while the full sync
  runs): `widgets.json` lists 8 widgets; price chart, comparison chart, market overview and data health render in
  headless Edge with correct data. NVDA's +31.5% on 2026-11-23 cross-checked against Yahoo (125.53 → 165.05).
- Not covered: FINOS Workspace itself and the portfolio widgets (need Docker, Postgres and `WORKSPACE_BACKEND_KEY`).
- `graphify update .` not run: graphify is not installed on this laptop and there is no `graphify-out/`.

## Notes / follow-ups
- `httpx` should be added to a test requirements file.
- Price chart "All" period shows only about the last 10 years of a long history (Lightweight Charts minimum bar
  spacing); the y-axis can show negative prices because of the volume pane margin.

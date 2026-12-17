# Edit Log — 2026-12-17 14:08

**Topic:** FINOS Workspace data backend with a first widget, a Lightweight Charts price chart, ready for the home laptop.

## Goal
Show this app's stored daily prices as a dashboard widget in FINOS Workspace (ADR-016) without building a frontend.
The code must be complete on the work laptop, which may not run Docker for finance apps, so that the home laptop only
has to pull it and start the Docker side.

## Design (decisions)
- **Our API acts as a FINOS "data backend"** (`widgets.json` + endpoints). FINOS stays unchanged in its own clone
  outside the repo; no modules are copied.
- **HTML widget, not a plugin.** FINOS's built-in HTML widget runs scripts when `ALLOW_HTML_JS_EXECUTION=true`, so
  there is no plugin build step for the first chart.
- **Lightweight Charts bundled and inlined** (5.4.0, unchanged, with its Apache LICENSE). The sandboxed frame can't
  load our server's files, and the inlined copy works offline. TradingView's attribution logo is kept.
- **Instrument values are catalog ids** (`AAPL.NASDAQ`, `BRK-B.NYSE`, `^NDX.NASDAQ`) taken from the stored daily bar
  types. This avoids alias resolution, and anything not in the catalog is refused.
- **Indicators get 300 extra calendar days of history**, so a 200-day average is valid from the first shown day.
- **The backend can run alone** (`app/workspace_backend.py`) without Redis or Postgres, on the host next to the
  catalog. It is also mounted in the main API under `/workspace`.
- **Optional shared key** (`WORKSPACE_BACKEND_KEY` → `X-Workspace-Key` header), because FINOS's connection dialog can
  send a header.
- **`raw=true` returns the rows**, so the FINOS AI agent can read the chart.

## Changes
Created:
- `apps/api/app/api/routes/workspace.py`: the router.
  - Routes: `/widgets.json`, `/apps.json`, `/instrument_options`, `/price_chart`, and OPTIONS preflight.
  - Page template, overlays (SMA 50/200, EMA 20), periods 1M–All, dark/light palettes.
- `apps/api/app/workspace_backend.py`: stand-alone FastAPI app with only that router.
- `apps/api/app/static/vendor/lightweight-charts/`: the library file, its LICENSE and a README noting the source and
  version.
- `tests/api/test_workspace_backend.py`: 6 tests.
  - widgets.json shape;
  - instrument options (share class, index);
  - warm-up for SMA 200;
  - raw rows + HTML + theme;
  - unknown instrument / bad period;
  - preflight + key check.
- `docs/finos-workspace-setup.md`: home-laptop steps.
- `docs/adr/016-finos-workspace-dashboard-shell.md`.
- `docs/evolution/project_evolution_challenges.md` (entries), `docs/templates/edit_log_template.md`, `CLAUDE.md`
  (copied from agentmesh, paths adapted).
- `docs/dashboard-options-research.md`: the GitHub project comparison and the Workspace code check.

Modified:
- `apps/api/app/main.py`: mounts the workspace router under `/workspace`.
- `apps/api/app/core/config.py`: new setting `workspace_backend_key`.
- `.env.template`: `WORKSPACE_BACKEND_KEY`.
- `docs/architecture.md`:
  - tech stack (dashboard shell, Docker on home laptop);
  - API components and the new route table;
  - frontend section (current FINOS path, fallback Next.js).
- `docs/decisions.md`: ADR-016 row; smaller decisions of 2026-12-17 (dashboards, cross-market design, ticks, Docker,
  CLAUDE.md).
- `docs/adr/006`, `007`, `009`: dated update notes pointing to ADR-016. `docs/adr/011`: where Docker runs.

## Verification
- ✅ `pytest tests`: 54 passed (48 before + 6 new).
- ✅ Chart page rendered from a sample catalog and screenshotted with headless Edge in dark and light themes: candles,
  SMA 50/200, volume pane and legend all draw.
- ✅ Checked in the FINOS source:
  - its root compose defaults `ALLOW_HTML_JS_EXECUTION` to true;
  - the backend proxy maps `localhost` to `host.docker.internal`;
  - `widgets.json` param formats match the FINOS reference.
- ❌ Not run: FINOS Workspace itself, and real catalog data. No Docker on this laptop, and no catalog here. To do at
  home with `docs/finos-workspace-setup.md`.

## Notes / follow-ups
- First run at home: confirm the widget loads inside FINOS, the parameter bar works, and theme switching redraws.
- Next widgets: comparison chart (indexed to 100, holiday rules), market overview table, rolling metrics, then an
  `apps.json` dashboard template with a linked Instrument parameter.
- Prices are unadjusted until split/dividend adjustment at read time is built.
- Nothing is committed yet. The current branch is `remove-old-sync`, which is pushed but not merged.

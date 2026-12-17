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

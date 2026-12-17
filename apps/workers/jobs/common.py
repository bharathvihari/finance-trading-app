"""Shared setup for worker jobs.

The jobs reuse three things that live elsewhere in the repo:
  - the instrument list and catalog location: config/nautilus_sync.yaml,
    read with apps/trading/data_sync (the price sync);
  - Postgres settings and the bar reader: apps/api (app.core.config, app.lib.bar_reader);
  - the JSONL logger of the sync (data/logs/<job>/<date>.jsonl).
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
for _path in (REPO_ROOT / "apps" / "api", REPO_ROOT / "apps" / "trading"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import psycopg2  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.lib.bar_reader import BarReader  # noqa: E402
from data_sync.config import SyncConfig, load_sync_config, resolve_path  # noqa: E402
from data_sync.jsonl_logger import JsonlLogger  # noqa: E402
from data_sync.universe import UniverseInstrument, build_universe  # noqa: E402


def load_sync() -> tuple[SyncConfig, list[UniverseInstrument]]:
    cfg = load_sync_config(settings.nautilus_sync_config)
    return cfg, build_universe(cfg.universe)


def filter_symbols(universe: list[UniverseInstrument], symbols: list[str] | None) -> list[UniverseInstrument]:
    if not symbols:
        return universe
    wanted = {s.strip().upper() for s in symbols}
    return [item for item in universe if item.symbol.upper() in wanted]


def bar_reader(cfg: SyncConfig) -> BarReader:
    return BarReader(
        catalog_path=str(resolve_path(REPO_ROOT, cfg.catalog.path)),
        sync_config_path=settings.nautilus_sync_config,
    )


def job_logger(job_name: str, cfg: SyncConfig, echo: bool = False) -> JsonlLogger:
    return JsonlLogger(job_name, resolve_path(REPO_ROOT, cfg.logging.log_dir), echo=echo)


def connect_postgres():
    return psycopg2.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        dbname=settings.postgres_db,
        user=settings.postgres_user,
        password=settings.postgres_password,
    )

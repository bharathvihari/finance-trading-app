"""
ARQ async job worker.

Runs as a long-lived process alongside the API server. The API can enqueue
jobs via an ArqRedis pool; this worker picks them up and executes them.

Tasks:
  precompute_metrics_task — rolling metric pre-aggregation (also a cron)
  fetch_events_task       — dividends / splits / earnings dates from Yahoo (also a cron)

Price bars are NOT downloaded here. The IBKR price sync runs on its own
schedule next to IB Gateway/TWS (apps/trading/data_sync, see
docs/data-sync/runbook.md) and is the only writer of the Nautilus catalog.

Cron schedule (UTC):
  precompute_metrics_task  daily 05:00  (after the 22:00 New York price sync)
  fetch_events_task        Saturdays 06:00

Start worker:
    cd apps/workers
    python arq_worker.py
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from arq import cron
from arq.connections import RedisSettings

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT / "apps" / "workers"))


async def precompute_metrics_task(ctx: dict) -> dict:
    """Pre-aggregate rolling performance metrics for every synced instrument."""
    logger.info("precompute_metrics_task: starting")
    try:
        from jobs.precompute_metrics import run_precompute
        run_precompute()
        return {"status": "complete"}
    except Exception as exc:
        logger.error("precompute_metrics_task failed: %s", exc)
        return {"status": "failed", "error": str(exc)}


async def fetch_events_task(ctx: dict) -> dict:
    """Refresh dividends, splits and earnings dates for every synced stock."""
    logger.info("fetch_events_task: starting")
    try:
        from jobs.fetch_events import run_fetch_events
        run_fetch_events()
        return {"status": "complete"}
    except Exception as exc:
        logger.error("fetch_events_task failed: %s", exc)
        return {"status": "failed", "error": str(exc)}


class WorkerSettings:
    functions = [precompute_metrics_task, fetch_events_task]

    cron_jobs = [
        cron(precompute_metrics_task, hour=5, minute=0),
        cron(fetch_events_task, weekday=5, hour=6, minute=0),
    ]

    redis_settings = RedisSettings(
        host=os.getenv("REDIS_HOST", "127.0.0.1"),
        port=int(os.getenv("REDIS_PORT", "6379")),
    )

    max_jobs = 4
    job_timeout = 3600          # 1 hour max per job
    keep_result = 86400         # keep job results in Redis for 24 hours


if __name__ == "__main__":
    import asyncio
    from arq import run_worker
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_worker(WorkerSettings))

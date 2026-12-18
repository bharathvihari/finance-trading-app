"""Daily sync scheduler driven by NautilusTrader's ``LiveClock``.

Run as a long-lived process (console, Windows service wrapper, or Task
Scheduler "at logon"):

    cd apps/trading
    python -m data_sync.scheduler            # waits for the next scheduled time
    python -m data_sync.scheduler --once     # run the daily sync now and exit

Each sync runs the single backfill loop in a fresh subprocess
(``python -m data_sync.cli backfill``) so a
TWS restart or an adapter hiccup never poisons the scheduler itself.

After every sync the ``after_sync`` steps of the config run, also in their own
subprocess: ``fetch_events`` loads split, dividend and earnings dates for every
stock into Postgres, so a stock added to the list today has them tonight; ``india_daily`` adds the
newest days of the Indian stocks from Yahoo (ADR-020), when ``india.enabled`` is on.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import ScheduleConfig, SyncConfig, default_config_path, load_sync_config, repo_root, resolve_path
from .jsonl_logger import JsonlLogger
from .state import SyncStateStore, parse_utc


def compute_next_run(now_utc: datetime, schedule: ScheduleConfig) -> datetime:
    """Next scheduled fire time strictly after ``now_utc`` (tz-aware UTC)."""
    tz = ZoneInfo(schedule.timezone)
    local_now = now_utc.astimezone(tz)
    candidate = local_now.replace(hour=schedule.hour, minute=schedule.minute, second=0, microsecond=0)
    if candidate <= local_now:
        candidate += timedelta(days=1)
    while schedule.weekdays_only and candidate.weekday() >= 5:
        candidate += timedelta(days=1)
    return candidate.astimezone(timezone.utc)


def most_recent_scheduled(now_utc: datetime, schedule: ScheduleConfig) -> datetime:
    """Most recent scheduled fire time at or before ``now_utc`` (tz-aware UTC)."""
    tz = ZoneInfo(schedule.timezone)
    local_now = now_utc.astimezone(tz)
    candidate = local_now.replace(hour=schedule.hour, minute=schedule.minute, second=0, microsecond=0)
    if candidate > local_now:
        candidate -= timedelta(days=1)
    while schedule.weekdays_only and candidate.weekday() >= 5:
        candidate -= timedelta(days=1)
    return candidate.astimezone(timezone.utc)


def missed_run(last_success_utc: datetime | None, now_utc: datetime, schedule: ScheduleConfig) -> bool:
    """True when the latest scheduled slot has passed without a successful daily run."""
    due = most_recent_scheduled(now_utc, schedule)
    return last_success_utc is None or last_success_utc < due


def after_sync_commands(cfg: SyncConfig) -> list[tuple[str, list[str]]]:
    """(step name, command) for each enabled after-sync step; run from the repo root."""
    steps: list[tuple[str, list[str]]] = []
    if cfg.after_sync.fetch_events:
        steps.append(("fetch_events", [sys.executable, "-m", "jobs.fetch_events"]))
    if cfg.after_sync.import_ibkr:
        steps.append(("import_ibkr", [sys.executable, "-m", "jobs.import_trades", "ibkr"]))
    if cfg.after_sync.nse_holidays and cfg.india.enabled:   # before india_daily; usually does nothing
        steps.append(("nse_holidays", [sys.executable, "-m", "data_sync.nse_holidays", "update"]))
    if cfg.after_sync.india_daily and cfg.india.enabled:
        steps.append(("india_daily", [sys.executable, "-m", "data_sync.india", "--quiet", "daily"]))
    if cfg.after_sync.markets_daily and cfg.markets.enabled:
        steps.append(("markets_daily", [sys.executable, "-m", "data_sync.markets", "--quiet", "daily"]))
    if cfg.after_sync.check_live_sources:   # last: the sync has let go of IB Gateway by then
        save = resolve_path(repo_root(), cfg.catalog.path) / "live_sources_check.json"
        steps.append(("check_live_sources", [sys.executable, str(repo_root() / "scripts" / "check_live_prices.py"),
                                             "--quiet", "--save", str(save)]))
    return steps


def after_sync_env() -> dict[str, str]:
    """Environment for after-sync steps: the worker jobs (apps/workers) and the sync (apps/trading) importable.

    The steps run from the repo root so they read the repo's .env (Postgres settings), as the API does.
    """
    env = os.environ.copy()
    paths = [str(repo_root() / "apps" / "workers"), str(repo_root() / "apps" / "trading")]
    env["PYTHONPATH"] = os.pathsep.join(paths + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    return env


class DailySyncScheduler:
    def __init__(self, cfg: SyncConfig, config_path: Path, logger: JsonlLogger) -> None:
        from nautilus_trader.common.component import LiveClock

        self.cfg = cfg
        self.config_path = config_path
        self.log = logger
        self.clock = LiveClock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[str] | None = None
        root = repo_root()
        self.state_store = SyncStateStore(resolve_path(root, cfg.catalog.path) / "sync_state.json")

    # Called on the LiveClock timer thread: hop back onto the asyncio loop.
    def _on_time_event(self, event) -> None:
        name = getattr(event, "name", "daily_sync")
        if self._loop is not None and self._queue is not None:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, str(name))

    def _schedule_next(self, now_utc: datetime) -> datetime:
        next_run = compute_next_run(now_utc, self.cfg.schedule)
        name = f"daily_sync-{next_run:%Y%m%dT%H%M}Z"
        if name in self.clock.timer_names:
            self.clock.cancel_timer(name)
        self.clock.set_time_alert(name, next_run, callback=self._on_time_event)
        self.log.log("scheduled", next_run_utc=next_run.isoformat(), timer=name)
        return next_run

    async def run_daily_sync(self) -> int:
        cmd = [
            sys.executable,
            "-m",
            "data_sync.cli",
            "--config",
            str(self.config_path),
            "--quiet",
            "backfill",
        ]
        cwd = Path(__file__).resolve().parents[1]  # apps/trading
        env = os.environ.copy()
        self.log.log("sync_subprocess_start", cmd=" ".join(cmd))
        process = await asyncio.create_subprocess_exec(*cmd, cwd=str(cwd), env=env)
        returncode = await process.wait()
        self.log.log("sync_subprocess_end", returncode=returncode)
        await self.run_after_sync()
        return returncode

    async def run_after_sync(self) -> None:
        for name, cmd in after_sync_commands(self.cfg):
            self.log.log("after_sync_start", step=name, cmd=" ".join(cmd))
            process = await asyncio.create_subprocess_exec(*cmd, cwd=str(repo_root()), env=after_sync_env())
            try:
                code = await asyncio.wait_for(process.wait(), timeout=self.cfg.after_sync.timeout_minutes * 60)
            except asyncio.TimeoutError:
                process.kill()
                code = None
            self.log.log("after_sync_end", step=name, returncode=code)

    async def run_forever(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue()
        schedule = self.cfg.schedule

        if schedule.run_on_start_if_missed:
            state = self.state_store.load()
            last_ok = parse_utc(state.run("backfill").last_success_utc)
            now = datetime.now(timezone.utc)
            if missed_run(last_ok, now, schedule):
                self.log.log("missed_run_detected", last_success_utc=last_ok.isoformat() if last_ok else None)
                await self.run_daily_sync()

        while True:
            self._schedule_next(datetime.now(timezone.utc))
            name = await self._queue.get()
            self.log.log("timer_fired", timer=name)
            if name in self.clock.timer_names:
                self.clock.cancel_timer(name)
            await self.run_daily_sync()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="data_sync.scheduler", description="Nautilus LiveClock daily sync scheduler")
    parser.add_argument("--config", default=str(default_config_path()))
    parser.add_argument("--once", action="store_true", help="Run the daily sync immediately and exit")
    args = parser.parse_args(argv)

    config_path = Path(args.config)
    cfg = load_sync_config(config_path)
    root = repo_root()
    logger = JsonlLogger(f"{cfg.job_name}_scheduler", resolve_path(root, cfg.logging.log_dir))

    if args.once:
        cwd = Path(__file__).resolve().parents[1]
        code = subprocess.call(
            [sys.executable, "-m", "data_sync.cli", "--config", str(config_path), "backfill"],
            cwd=str(cwd),
        )
        for name, cmd in after_sync_commands(cfg):
            logger.log("after_sync_start", step=name, cmd=" ".join(cmd))
            try:
                step_code = subprocess.call(cmd, cwd=str(root), env=after_sync_env(),
                                            timeout=cfg.after_sync.timeout_minutes * 60)
            except subprocess.TimeoutExpired:
                step_code = None
            logger.log("after_sync_end", step=name, returncode=step_code)
        logger.close()
        return code

    if not cfg.schedule.enabled:
        print("schedule.enabled is false in config; nothing to do.", file=sys.stderr)
        return 3

    scheduler = DailySyncScheduler(cfg, config_path, logger)
    logger.log(
        "scheduler_started",
        time=cfg.schedule.time,
        timezone=cfg.schedule.timezone,
        weekdays_only=cfg.schedule.weekdays_only,
    )
    try:
        asyncio.run(scheduler.run_forever())
    except KeyboardInterrupt:
        logger.log("scheduler_stopped")
    finally:
        logger.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

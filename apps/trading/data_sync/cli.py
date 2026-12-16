"""Command line entry point.

    cd apps/trading
    python -m data_sync.cli check-connection
    python -m data_sync.cli backfill [--symbols AAPL,MSFT] [--force]   # the single loop: top up + finish history
    python -m data_sync.cli daily    [--symbols AAPL]                   # same loop, used by the nightly schedule
    python -m data_sync.cli status
    python -m data_sync.cli consolidate
    python -m data_sync.cli calendar                  # save trading days + holidays to data/calendars
    python -m data_sync.cli gaps [--symbols AAPL]     # list missing trading days (no IB needed)
    python -m data_sync.cli gaps --repair [--force]   # re-ask IB for missing days and save them

Exit codes: 0 success, 1 partial failure (some instruments failed), 2 fatal
(TWS unreachable / connection lost), 3 bad usage.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

from .catalog_store import CatalogStore
from .config import SyncConfig, default_config_path, load_sync_config, repo_root, resolve_path
from .jsonl_logger import JsonlLogger
from .state import SyncStateStore
from .sync import NautilusIbSync, SyncError
from .universe import build_universe, filter_universe


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="data_sync", description="IBKR TWS -> Nautilus catalog sync")
    parser.add_argument("--config", default=str(default_config_path()), help="Path to nautilus_sync.yaml")
    parser.add_argument("--dry-run", action="store_true", help="Fetch but do not write catalog or state")
    parser.add_argument("--quiet", action="store_true", help="Do not echo JSON log lines to stdout")
    sub = parser.add_subparsers(dest="command", required=True)

    p_backfill = sub.add_parser("backfill", help="Top up every stock and finish unfinished history (resumable)")
    p_backfill.add_argument("--symbols", help="Comma-separated subset, e.g. AAPL,MSFT,BRK.B")
    p_backfill.add_argument("--force", action="store_true", help="Re-walk history even if marked complete")

    p_daily = sub.add_parser("daily", help="Same loop as backfill (name used by the nightly schedule)")
    p_daily.add_argument("--symbols", help="Comma-separated subset")

    sub.add_parser("status", help="Show catalog coverage per instrument (no TWS needed)")
    sub.add_parser("check-connection", help="Connect to TWS and resolve one instrument")
    sub.add_parser("consolidate", help="Merge per-run parquet files for every bar type")
    sub.add_parser("calendar", help="Save exchange trading days and holidays to data/calendars")

    p_gaps = sub.add_parser("gaps", help="Find trading days with no stored bar; --repair re-asks IB")
    p_gaps.add_argument("--symbols", help="Comma-separated subset")
    p_gaps.add_argument("--repair", action="store_true", help="Connect to IB and try to fill the missing days")
    p_gaps.add_argument("--force", action="store_true", help="Also re-ask days IB failed to send before")
    return parser


def _make_components(args, cfg: SyncConfig):
    root = repo_root()
    catalog_path = resolve_path(root, cfg.catalog.path)
    log_dir = resolve_path(root, cfg.logging.log_dir)
    store = CatalogStore(catalog_path)
    state_store = SyncStateStore(catalog_path / "sync_state.json")
    logger = JsonlLogger(cfg.job_name, log_dir, echo=not args.quiet)
    logger.run_id = uuid.uuid4().hex[:12]
    sync = NautilusIbSync(cfg, store, state_store, logger, dry_run=args.dry_run)
    return store, state_store, logger, sync


def _split_symbols(value: str | None) -> list[str] | None:
    if not value:
        return None
    return [s for s in value.split(",") if s.strip()]


async def _run_connected(sync: NautilusIbSync, coro_factory):
    await sync.connect()
    try:
        return await coro_factory()
    finally:
        await sync.close()


def cmd_backfill(args, cfg: SyncConfig) -> int:
    _, _, logger, sync = _make_components(args, cfg)
    universe = filter_universe(build_universe(cfg.universe), _split_symbols(args.symbols))
    if not universe:
        print("No instruments matched.", file=sys.stderr)
        return 3
    logger.log("run_started", mode="backfill", instruments=len(universe), dry_run=args.dry_run, force=args.force)
    try:
        summary = asyncio.run(_run_connected(sync, lambda: sync.backfill(universe, force=args.force)))
    except SyncError as exc:
        logger.log("run_fatal", mode="backfill", error=str(exc))
        print(f"FATAL: {exc}", file=sys.stderr)
        return 2
    finally:
        logger.close()
    return 0 if summary.instruments_failed == 0 else 1


def cmd_daily(args, cfg: SyncConfig) -> int:
    """`daily` is the same single loop as `backfill` (kept as a name for the nightly run)."""
    args.force = False
    return cmd_backfill(args, cfg)


def cmd_status(args, cfg: SyncConfig) -> int:
    store, state_store, logger, sync = _make_components(args, cfg)
    logger.echo = False
    universe = build_universe(cfg.universe)
    rows = sync.status_rows(universe)
    state = state_store.load()
    print(f"Catalog: {store.path}")
    print(f"Bar types stored: {len(store.list_bar_types())} / universe {len(universe)}")
    for mode in ("backfill",):
        run = state.runs.get(mode)
        if run:
            print(f"Last {mode}: status={run.last_status} last_run={run.last_run_utc} last_success={run.last_success_utc}")
    print()
    header = f"{'instrument':<22} {'first':<12} {'last':<12} {'files':>5}  {'hist':<5} {'unres':<5} {'gaps':>4}  note"
    print(header)
    print("-" * len(header))
    for row in rows:
        note = row["last_error"] or ""
        print(
            f"{row['instrument_id']:<22} {row['first_bar'] or '-':<12} {row['last_bar'] or '-':<12} "
            f"{row['files']:>5}  {'yes' if row['history_complete'] else 'no':<5} "
            f"{'yes' if row['unresolved'] else 'no':<5} {row['ib_missing_days']:>4}  {note[:60]}"
        )
    covered = sum(1 for r in rows if r["last_bar"])
    print()
    print(f"Instruments with data: {covered}/{len(rows)}")
    logger.close()
    return 0


def cmd_check_connection(args, cfg: SyncConfig) -> int:
    _, _, logger, sync = _make_components(args, cfg)
    universe = build_universe(cfg.universe)
    probe = universe[:1]

    async def _probe():
        resolved = await sync.resolve_instruments(probe)
        return resolved

    try:
        resolved = asyncio.run(_run_connected(sync, _probe))
    except SyncError as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        logger.close()
        return 2
    logger.close()
    if resolved:
        inst = next(iter(resolved.values()))
        print(f"OK: connected to TWS at {cfg.tws.host}:{cfg.tws.port}; resolved {inst.id} ({type(inst).__name__})")
        return 0
    print("Connected, but IB could not resolve the probe instrument. Check market data permissions.", file=sys.stderr)
    return 1


def cmd_consolidate(args, cfg: SyncConfig) -> int:
    store, _, logger, sync = _make_components(args, cfg)
    universe = build_universe(cfg.universe)
    sync._consolidate(universe)
    print(f"Consolidated {len(store.list_bar_types())} bar types in {store.path}")
    logger.close()
    return 0


def cmd_calendar(args, cfg: SyncConfig) -> int:
    from .trading_calendar import export_calendars

    directory = resolve_path(repo_root(), cfg.gaps.calendar_dir)
    for path in export_calendars(directory):
        print(f"Saved {path} (+ {path.stem}_holidays.csv)")
    return 0


def cmd_gaps(args, cfg: SyncConfig) -> int:
    _, _, logger, sync = _make_components(args, cfg)
    universe = filter_universe(build_universe(cfg.universe), _split_symbols(args.symbols))
    if not universe:
        print("No instruments matched.", file=sys.stderr)
        return 3

    if args.repair:
        logger.log("run_started", mode="gaps", instruments=len(universe), force=args.force)
        try:
            summary = asyncio.run(_run_connected(sync, lambda: sync.gaps(universe, force=args.force)))
        except SyncError as exc:
            print(f"FATAL: {exc}", file=sys.stderr)
            return 2
        finally:
            logger.close()
        print(
            f"Missing trading days found: {summary.gap_days_found}, filled from IB: {summary.gap_days_filled}, "
            f"filled from Yahoo: {summary.yahoo_days_filled}, left blank: {summary.blank_days}"
        )
        return 0 if summary.instruments_failed == 0 else 1

    logger.echo = False
    total = 0
    for item in universe:
        missing = sync.find_missing_days(item)
        if missing:
            total += len(missing)
            shown = ", ".join(d.isoformat() for d in missing[:10])
            more = f" (+{len(missing) - 10} more)" if len(missing) > 10 else ""
            print(f"{item.instrument_id.value:<22} {len(missing):>4} missing: {shown}{more}")
    print(f"Total missing trading days: {total}")
    logger.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config_path = Path(args.config)
    if not config_path.exists():
        print(f"Config not found: {config_path}", file=sys.stderr)
        return 3
    cfg = load_sync_config(config_path)

    handlers = {
        "backfill": cmd_backfill,
        "daily": cmd_daily,
        "status": cmd_status,
        "check-connection": cmd_check_connection,
        "consolidate": cmd_consolidate,
        "calendar": cmd_calendar,
        "gaps": cmd_gaps,
    }
    return handlers[args.command](args, cfg)


if __name__ == "__main__":
    sys.exit(main())

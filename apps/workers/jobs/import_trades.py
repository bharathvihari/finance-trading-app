"""
Import broker trade history and positions into Postgres (ADR-018, docs/portfolio-import.md).

Usage (repo root, PYTHONPATH=apps/workers; Postgres reachable):
    python -m jobs.import_trades ibkr  --email you@example.com
        Flex statement from the web service (IBKR_FLEX_TOKEN + IBKR_FLEX_QUERY_ID in .env), then the live
        positions through NautilusTrader (IB Gateway/TWS as in config/nautilus_sync.yaml).
    python -m jobs.import_trades ibkr  --email you@example.com --flex-file 2023.xml --flex-file 2024.xml
        Saved Flex statements instead of the web service (older years).
    python -m jobs.import_trades ibkr  --email you@example.com --no-live-positions
    python -m jobs.import_trades etoro --email you@example.com --file statement.xlsx

The email must belong to a Trading App user (the same one used to sign in to FINOS Workspace).
Trades go to a portfolio named "IBKR" / "eToro" (or --portfolio), created when missing; with several
IBKR accounts, one portfolio per account ("IBKR U1234567"). Importing again adds only new trades.
Runs nightly after the price sync when `after_sync.import_ibkr` is on (config/nautilus_sync.yaml).
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from jobs.brokers import etoro, exchange_lookup, ibkr_flex, ibkr_positions
from jobs.common import connect_postgres, job_logger, load_sync

from app.core.config import settings
from app.lib import trade_store
from app.lib.portfolio_view import find_user_id


def _portfolio_names(base: str, accounts: list[str], chosen: str | None) -> dict[str, str]:
    if chosen:
        return {a: chosen for a in accounts}
    if len(accounts) <= 1:
        return {a: base for a in accounts}
    return {a: f"{base} {a}" for a in accounts}


def import_ibkr(conn, user_id: str, args, cfg, exchanges, log) -> int:
    trades, positions, warnings = [], [], []
    texts = []
    if args.flex_file:
        for path in args.flex_file:
            with open(path, encoding="utf-8") as handle:
                texts.append(handle.read())
    elif settings.ibkr_flex_token and settings.ibkr_flex_query_id:
        log.log("flex_fetch_start")
        texts.append(ibkr_flex.fetch_statement(settings.ibkr_flex_token, settings.ibkr_flex_query_id))
    else:
        log.log("flex_skipped", reason="no IBKR_FLEX_TOKEN/IBKR_FLEX_QUERY_ID and no --flex-file")
    for text in texts:
        t, p, w = ibkr_flex.parse_statement(text, exchanges)
        trades += t
        positions += p
        warnings += w
    positions_known = bool(positions)  # the statement listed positions
    if not args.no_live_positions:
        try:
            live = asyncio.run(ibkr_positions.fetch_positions(cfg.tws, exchanges))
            positions, positions_known = live, True   # the live answer is newer than the statement's
            log.log("live_positions", count=len(live))
        except Exception as exc:       # IB Gateway closed etc.: keep the statement's positions
            log.log("live_positions_failed", error=str(exc))
            warnings.append(f"Live positions not read through NautilusTrader: {exc}")

    accounts = sorted({t["account_ref"] or "" for t in trades} | {p["account_ref"] or "" for p in positions})
    names = _portfolio_names("IBKR", accounts, args.portfolio)
    new = 0
    if not accounts:
        print("Nothing read from IBKR: no Flex statement and no live positions.")
    for account in accounts:
        pid = trade_store.ensure_portfolio(conn, user_id, names[account], "ibkr", account or None)
        mine = [t for t in trades if (t["account_ref"] or "") == account]
        added = trade_store.insert_trades(conn, pid, user_id, mine)
        held = [p for p in positions if (p["account_ref"] or "") == account]
        if positions_known:
            trade_store.replace_broker_positions(conn, pid, user_id, "ibkr", account, held, etoro.now_utc())
        new += added
        log.log("ibkr_account_imported", portfolio=names[account], trades_read=len(mine), trades_new=added,
                positions=len(held))
        print(f"{names[account]}: {len(mine)} trades read, {added} new; {len(held)} positions from IBKR.")
    for w in warnings:
        print("note:", w)
    return new


def import_etoro(conn, user_id: str, args, exchanges, log) -> int:
    trades, warnings = etoro.parse_statement(etoro.read_workbook(args.file), exchanges, args.account or "")
    name = args.portfolio or "eToro"
    pid = trade_store.ensure_portfolio(conn, user_id, name, "etoro", args.account or None, "live")
    added = trade_store.insert_trades(conn, pid, user_id, trades)
    log.log("etoro_imported", portfolio=name, trades_read=len(trades), trades_new=added)
    print(f"{name}: {len(trades)} trades read, {added} new.")
    held = etoro.units_held(trades)
    if held:
        print("Units held according to this file (compare with eToro's portfolio page):")
        for symbol, units in held.items():
            print(f"  {symbol:<12} {units:g}")
    for w in warnings:
        print("note:", w)
    return added


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="broker", required=True)
    ib = sub.add_parser("ibkr", help="IBKR Flex statement + live positions")
    ib.add_argument("--flex-file", action="append", help="saved Flex XML statement (repeatable)")
    ib.add_argument("--no-live-positions", action="store_true", help="do not connect to IB Gateway/TWS")
    et = sub.add_parser("etoro", help="eToro account statement (.xlsx)")
    et.add_argument("--file", required=True)
    et.add_argument("--account", help="eToro user name, kept with the trades")
    for p in (ib, et):
        p.add_argument("--email", default=settings.portfolio_owner_email,
                       help="Trading App user (default PORTFOLIO_OWNER_EMAIL from .env)")
        p.add_argument("--portfolio", help="portfolio name (default IBKR / eToro)")
    args = parser.parse_args(argv)
    if not args.email:
        parser.error("--email (or PORTFOLIO_OWNER_EMAIL in .env) is required")

    cfg, universe = load_sync()
    exchanges = exchange_lookup(universe)
    log = job_logger("import_trades", cfg)
    conn = connect_postgres()
    try:
        user_id = find_user_id(conn, args.email)
        if user_id is None:
            print(f"No Trading App user with the email {args.email}. Register it first (docs/portfolio-import.md).")
            return 2
        new = import_ibkr(conn, user_id, args, cfg, exchanges, log) if args.broker == "ibkr" \
            else import_etoro(conn, user_id, args, exchanges, log)
        conn.commit()
        log.log("import_done", broker=args.broker, trades_new=new)
        return 0
    except Exception as exc:
        conn.rollback()
        log.log("import_failed", broker=args.broker, error=str(exc))
        print(f"Import failed: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())

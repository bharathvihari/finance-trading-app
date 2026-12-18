"""
Reading and writing the trade history tables (data/postgres/init/007_trades.sql, ADR-018).

Every read filters on user_id on both `trades`/`broker_positions` and `portfolios`,
so one user's rows never reach another (same rule as app/lib/portfolio_view.py).
Writes come from the importers (apps/workers/jobs/import_trades.py) and the main API.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from psycopg2.extras import execute_values

SOURCES = ("manual", "ibkr", "etoro", "sarwa", "zerodha", "cas")   # 007 + 008_ledger.sql


def user_trades(conn, user_id: str, portfolio_id: str | None = None) -> list[dict]:
    sql = ("SELECT t.id, t.portfolio_id, f.name, t.source, t.external_id, t.account_ref, t.symbol, t.exchange, "
           "t.asset_class, t.currency, t.side, t.quantity, t.price, t.fees, t.traded_at, t.notes "
           "FROM trades t JOIN portfolios f ON f.id = t.portfolio_id "
           "WHERE t.user_id = %s AND f.user_id = %s")
    params: list = [user_id, user_id]
    if portfolio_id:
        sql += " AND t.portfolio_id = %s"
        params.append(portfolio_id)
    sql += " ORDER BY t.traded_at, t.external_id"
    with conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
    return [{"id": str(r[0]), "portfolio_id": str(r[1]), "portfolio": r[2], "source": r[3], "external_id": r[4],
             "account_ref": r[5], "symbol": r[6], "exchange": r[7] or "", "asset_class": r[8], "currency": r[9],
             "side": r[10], "quantity": float(r[11]), "price": float(r[12]), "fees": float(r[13] or 0),
             "traded_at": r[14], "notes": r[15]} for r in rows]


def broker_positions(conn, user_id: str, portfolio_id: str | None = None) -> list[dict]:
    sql = ("SELECT b.portfolio_id, b.source, b.account_ref, b.symbol, b.exchange, b.currency, b.quantity, "
           "b.avg_cost, b.as_of FROM broker_positions b JOIN portfolios f ON f.id = b.portfolio_id "
           "WHERE b.user_id = %s AND f.user_id = %s")
    params: list = [user_id, user_id]
    if portfolio_id:
        sql += " AND b.portfolio_id = %s"
        params.append(portfolio_id)
    with conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
    return [{"portfolio_id": str(r[0]), "source": r[1], "account_ref": r[2], "symbol": r[3], "exchange": r[4] or "",
             "currency": r[5], "quantity": float(r[6]), "avg_cost": None if r[7] is None else float(r[7]),
             "as_of": r[8]} for r in rows]


def ensure_portfolio(conn, user_id: str, name: str, broker: str, account_ref: str | None,
                     portfolio_type: str = "live", currency: str = "USD") -> str:
    """The user's portfolio called `name` (created, with its broker account, when missing). Returns its id."""
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM portfolios WHERE user_id = %s AND name = %s", [user_id, name])
        row = cur.fetchone()
        if row:
            return str(row[0])
        account_id = None
        if broker != "manual":
            cur.execute("SELECT id FROM broker_accounts WHERE user_id = %s AND broker = %s "
                        "AND coalesce(account_ref, '') = %s", [user_id, broker, account_ref or ""])
            found = cur.fetchone()
            if found:
                account_id = str(found[0])
            else:
                account_id = str(uuid.uuid4())
                cur.execute("INSERT INTO broker_accounts (id, user_id, broker, display_name, account_ref, currency) "
                            "VALUES (%s, %s, %s, %s, %s, %s)",
                            [account_id, user_id, broker, name, account_ref, currency])
        portfolio_id = str(uuid.uuid4())
        cur.execute("INSERT INTO portfolios (id, user_id, broker_account_id, name, portfolio_type, base_currency) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    [portfolio_id, user_id, account_id, name, portfolio_type, currency])
    return portfolio_id


def insert_trades(conn, portfolio_id: str, user_id: str, trades: list[dict]) -> int:
    """Add trades; ones already stored (same portfolio, source and external_id) are skipped. Returns how many were new."""
    if not trades:
        return 0
    rows = [(str(uuid.uuid4()), portfolio_id, user_id, t["source"], str(t["external_id"]), t.get("account_ref"),
             t["symbol"].upper(), (t.get("exchange") or "").upper(), t.get("asset_class") or "equity",
             (t.get("currency") or "USD").upper(), t["side"].upper(), float(t["quantity"]), float(t["price"]),
             float(t.get("fees") or 0.0), t["traded_at"], t.get("notes")) for t in trades]
    with conn.cursor() as cur:
        inserted = execute_values(
            cur,
            "INSERT INTO trades (id, portfolio_id, user_id, source, external_id, account_ref, symbol, exchange, "
            "asset_class, currency, side, quantity, price, fees, traded_at, notes) VALUES %s "
            "ON CONFLICT (portfolio_id, source, external_id) DO NOTHING RETURNING id",
            rows, fetch=True)
    return len(inserted)


def replace_broker_positions(conn, portfolio_id: str, user_id: str, source: str, account_ref: str,
                             positions: list[dict], as_of: datetime) -> int:
    """Replace what the broker says is held in this portfolio (for this source and account)."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM broker_positions WHERE portfolio_id = %s AND source = %s AND account_ref = %s",
                    [portfolio_id, source, account_ref or ""])
        if positions:
            merged: dict[tuple, dict] = {}
            for p in positions:
                key = (p["symbol"].upper(), (p.get("exchange") or "").upper(), (p.get("currency") or "USD").upper())
                m = merged.setdefault(key, {"quantity": 0.0, "cost": 0.0, "known": True})
                m["quantity"] += float(p["quantity"])
                if p.get("avg_cost") is None:
                    m["known"] = False
                else:
                    m["cost"] += float(p["quantity"]) * float(p["avg_cost"])
            execute_values(
                cur,
                "INSERT INTO broker_positions (portfolio_id, user_id, source, account_ref, symbol, exchange, currency, "
                "quantity, avg_cost, as_of) VALUES %s",
                [(portfolio_id, user_id, source, account_ref or "", k[0], k[1], k[2], m["quantity"],
                  m["cost"] / m["quantity"] if m["known"] and m["quantity"] else None, as_of)
                 for k, m in merged.items()])
    return len(positions)

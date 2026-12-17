"""
Portfolio overview for the FINOS Workspace widget.

Who is asking: FINOS Workspace's server sends the signed-in user's email in the
X-Workspace-User header, overriding anything a browser sends. That is only
trusted when WORKSPACE_BACKEND_KEY is set (so only FINOS can call the backend);
the route enforces this. The email is matched to `users.email`, and only that
user's portfolios and open positions (tables `portfolios`, `positions`, ADR-010)
are read. Portfolios with a trade history (table `trades`, ADR-018) are worked out
from their trades instead (app/lib/trade_ledger.py); the route combines both.

Holdings: open lots of the same symbol/exchange/currency are combined
(quantity summed, cost averaged). Prices are the latest stored daily closes.
"""
from __future__ import annotations

from collections import OrderedDict


def find_user_id(conn, email: str) -> str | None:
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM users WHERE lower(email) = lower(%s)", [email])
        row = cur.fetchone()
    return str(row[0]) if row else None


def user_portfolios(conn, user_id: str) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, name, portfolio_type, base_currency, is_default FROM portfolios "
            "WHERE user_id = %s ORDER BY is_default DESC, name",
            [user_id],
        )
        return [{"id": str(r[0]), "name": r[1], "type": r[2], "base_currency": r[3], "is_default": r[4]}
                for r in cur.fetchall()]


def open_positions(conn, user_id: str, portfolio_id: str | None) -> list[dict]:
    sql = ("SELECT p.symbol, p.exchange, p.asset_class, p.quantity, p.cost_basis, p.currency, f.name, p.portfolio_id "
           "FROM positions p JOIN portfolios f ON f.id = p.portfolio_id "
           "WHERE p.user_id = %s AND f.user_id = %s AND p.closed_at IS NULL")
    params: list = [user_id, user_id]
    if portfolio_id:
        sql += " AND p.portfolio_id = %s"
        params.append(portfolio_id)
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return [{"symbol": r[0], "exchange": r[1], "asset_class": r[2], "quantity": float(r[3]),
                 "cost_basis": float(r[4]), "currency": r[5], "portfolio": r[6], "portfolio_id": str(r[7])}
                for r in cur.fetchall()]


def holdings(positions: list[dict], prices: dict[tuple[str, str], tuple[float | None, float | None, str | None]]
             ) -> tuple[list[dict], dict]:
    """
    positions: open lots. prices: (SYMBOL, EXCHANGE) -> (last close, previous close, last date).
    Returns (rows, totals). Totals cover one currency; `mixed_currencies` says when there are several.
    """
    grouped: "OrderedDict[tuple, dict]" = OrderedDict()
    for p in positions:
        key = (p["symbol"].upper(), p["exchange"].upper(), p["currency"])
        g = grouped.setdefault(key, {"quantity": 0.0, "cost": 0.0, "portfolios": set()})
        g["quantity"] += p["quantity"]
        g["cost"] += p["quantity"] * p["cost_basis"]
        g["portfolios"].add(p["portfolio"])

    rows = []
    for (symbol, exchange, currency), g in grouped.items():
        qty = g["quantity"]
        last, prev, last_date = prices.get((symbol, exchange), (None, None, None))
        value = qty * last if last is not None else None
        pnl = value - g["cost"] if value is not None else None
        rows.append({
            "symbol": symbol, "exchange": exchange, "currency": currency,
            "portfolios": ", ".join(sorted(g["portfolios"])),
            "quantity": qty,
            "avg_cost": g["cost"] / qty if qty else None,
            "last_close": last, "last_date": last_date,
            "day_change_pct": round((last / prev - 1) * 100, 2) if last and prev else None,
            "day_pnl": qty * (last - prev) if last is not None and prev is not None else None,
            "market_value": value, "cost_total": g["cost"],
            "unrealized_pnl": pnl,
            "unrealized_pct": round(pnl / g["cost"] * 100, 2) if pnl is not None and g["cost"] else None,
        })

    currencies = sorted({r["currency"] for r in rows})
    priced = [r for r in rows if r["market_value"] is not None]
    total_value = sum(r["market_value"] for r in priced)
    total_cost = sum(r["cost_total"] for r in priced)
    for r in rows:
        r["weight_pct"] = round(r["market_value"] / total_value * 100, 2) if r["market_value"] and total_value else None
    rows.sort(key=lambda r: -(r["market_value"] or 0))
    day_pnl = sum(r["day_pnl"] for r in priced if r["day_pnl"] is not None)
    totals = {
        "positions": len(rows),
        "unpriced": len(rows) - len(priced),
        "market_value": total_value if priced else None,
        "cost_total": total_cost if priced else None,
        "unrealized_pnl": total_value - total_cost if priced else None,
        "unrealized_pct": round((total_value / total_cost - 1) * 100, 2) if priced and total_cost else None,
        "day_pnl": day_pnl if priced else None,
        "day_pct": round(day_pnl / (total_value - day_pnl) * 100, 2) if priced and total_value - day_pnl else None,
        "currencies": currencies,
        "mixed_currencies": len(currencies) > 1,
    }
    return rows, totals

"""
Reading and writing the ledger tables (data/postgres/init/008_ledger.sql, ADR-023) and the tags.

Every read filters on user_id, so one user's rows never reach another (as in app/lib/trade_store.py).
Entries are checked with app/lib/ledger.validate_entry before they are written (by the callers:
jobs/ledger.py, the broker importers, the /ledger API).
"""
from __future__ import annotations

import re
import uuid
from datetime import date

from psycopg2.extras import execute_values

from app.lib import ledger as lg

_TAG_BAD = re.compile(r"[,|]")


# ------------------------------------------------------------------------------------------------
# People and accounts
# ------------------------------------------------------------------------------------------------

def people(conn, user_id: str) -> dict[str, dict]:
    """Person name -> {id, name, base_currency}."""
    with conn.cursor() as cur:
        cur.execute("SELECT id, name, base_currency FROM ledger_people WHERE user_id = %s ORDER BY created_at, name",
                    [user_id])
        return {r[1]: {"id": str(r[0]), "name": r[1], "base_currency": r[2]} for r in cur.fetchall()}


def accounts(conn, user_id: str) -> dict[str, lg.Account]:
    with conn.cursor() as cur:
        cur.execute("SELECT a.id, p.name, a.name, a.kind, a.currency, a.group_name, a.portfolio_id, a.institution "
                    "FROM ledger_accounts a JOIN ledger_people p ON p.id = a.person_id "
                    "WHERE a.user_id = %s AND p.user_id = %s ORDER BY a.name", [user_id, user_id])
        rows = cur.fetchall()
    return {str(r[0]): lg.Account(str(r[0]), r[1], r[2], r[3], r[4], r[5], None if r[6] is None else str(r[6]), r[7])
            for r in rows}


def add_person(conn, user_id: str, name: str, base_currency: str = "USD") -> str:
    """The person's id; a new person also gets the standard income, expense and opening-balance accounts."""
    name = " ".join(name.split())
    if not name or ":" in name:
        raise lg.LedgerError("A person's name cannot be empty or contain ':'.")
    existing = people(conn, user_id).get(name)
    if existing:
        return existing["id"]
    person_id = str(uuid.uuid4())
    with conn.cursor() as cur:
        cur.execute("INSERT INTO ledger_people (id, user_id, name, base_currency) VALUES (%s, %s, %s, %s)",
                    [person_id, user_id, name, base_currency.upper()])
        execute_values(cur, "INSERT INTO ledger_accounts (id, user_id, person_id, name, kind) VALUES %s",
                       [(str(uuid.uuid4()), user_id, person_id, lg.standard_account_name(name, suffix), kind)
                        for suffix, kind in lg.STANDARD_ACCOUNTS])
    return person_id


def add_account(conn, user_id: str, person: str, name: str, kind: str, currency: str | None = None,
                group: str | None = None, portfolio_id: str | None = None, institution: str | None = None) -> str:
    """Add an account (its full name is "<person>:<name>"); returns its id (the existing one if already there)."""
    if kind not in lg.ACCOUNT_KINDS:
        raise lg.LedgerError(f"Account kind must be one of {', '.join(lg.ACCOUNT_KINDS)}.")
    if kind in ("bank", "cash", "transit") and not currency:
        raise lg.LedgerError(f"A {kind} account holds one currency: give it.")
    found = people(conn, user_id).get(person)
    if found is None:
        raise lg.LedgerError(f"No person called {person!r}: add the person first.")
    full = f"{person}:{name}"
    for account in accounts(conn, user_id).values():
        if account.name == full:
            return account.id
    account_id = str(uuid.uuid4())
    with conn.cursor() as cur:
        cur.execute("INSERT INTO ledger_accounts (id, user_id, person_id, name, kind, currency, group_name, "
                    "portfolio_id, institution) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    [account_id, user_id, found["id"], full, kind, currency.upper() if currency else None, group,
                     portfolio_id, institution])
    return account_id


def add_broker(conn, user_id: str, person: str, group: str, portfolio_id: str | None,
               currencies: list[str], institution: str | None = None) -> dict[str, str]:
    """A broker account as a group: a cash and an in-transit account per currency, and one holdings account
    linked to the portfolio that holds its trades. Returns account name -> id."""
    out = {}
    for ccy in currencies:
        ccy = ccy.upper()
        out[f"{group}:Cash {ccy}"] = add_account(conn, user_id, person, f"{group}:Cash {ccy}", "cash", ccy, group,
                                                 None, institution)
        out[f"{group}:In transit {ccy}"] = add_account(conn, user_id, person, f"{group}:In transit {ccy}",
                                                       "transit", ccy, group, None, institution)
    out[f"{group}:Holdings"] = add_account(conn, user_id, person, f"{group}:Holdings", "holdings", None, group,
                                           portfolio_id, institution)
    return out


# ------------------------------------------------------------------------------------------------
# Entries
# ------------------------------------------------------------------------------------------------

def entries(conn, user_id: str) -> list[lg.Entry]:
    with conn.cursor() as cur:
        cur.execute("SELECT e.id, e.entry_date, e.kind, e.description, e.source, e.external_id, "
                    "l.account_id, l.amount, l.currency, l.symbol, l.exchange "
                    "FROM ledger_entries e JOIN ledger_lines l ON l.entry_id = e.id "
                    "WHERE e.user_id = %s ORDER BY e.entry_date, e.external_id, l.id", [user_id])
        rows = cur.fetchall()
    out: dict[str, lg.Entry] = {}
    for r in rows:
        entry = out.get(str(r[0]))
        if entry is None:
            entry = out.setdefault(str(r[0]), lg.Entry(str(r[0]), r[1], r[2], r[3], [], r[4], r[5]))
        entry.lines.append(lg.Line(str(r[6]), float(r[7]), r[8], r[9], r[10]))
    return list(out.values())


def insert_entry(conn, user_id: str, entry: lg.Entry) -> bool:
    """Write a checked entry. An entry already stored (same source and external id) is skipped: returns False."""
    external = entry.external_id or entry.id
    with conn.cursor() as cur:
        cur.execute("INSERT INTO ledger_entries (id, user_id, entry_date, kind, description, source, external_id) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (user_id, source, external_id) DO NOTHING "
                    "RETURNING id", [entry.id, user_id, entry.day, entry.kind, entry.description, entry.source,
                                     external])
        if cur.fetchone() is None:
            return False
        execute_values(cur, "INSERT INTO ledger_lines (entry_id, account_id, amount, currency, symbol, exchange) "
                            "VALUES %s",
                       [(entry.id, line.account_id, line.amount, line.currency.upper(), line.symbol, line.exchange)
                        for line in entry.lines])
    return True


def delete_entry(conn, user_id: str, entry_id: str) -> int:
    with conn.cursor() as cur:
        cur.execute("DELETE FROM ledger_entries WHERE id = %s AND user_id = %s", [entry_id, user_id])
        return cur.rowcount


def new_id() -> str:
    return str(uuid.uuid4())


# ------------------------------------------------------------------------------------------------
# Reported balances
# ------------------------------------------------------------------------------------------------

def balance_checks(conn, user_id: str) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute("SELECT account_id, as_of, amount, currency, source FROM balance_checks WHERE user_id = %s "
                    "ORDER BY as_of", [user_id])
        return [{"account_id": str(r[0]), "as_of": r[1], "amount": float(r[2]), "currency": r[3], "source": r[4]}
                for r in cur.fetchall()]


def set_balance_check(conn, user_id: str, account_id: str, as_of: date, amount: float, currency: str,
                      source: str = "manual") -> None:
    with conn.cursor() as cur:
        cur.execute("INSERT INTO balance_checks (account_id, user_id, as_of, amount, currency, source) "
                    "SELECT id, %s, %s, %s, %s, %s FROM ledger_accounts WHERE id = %s AND user_id = %s "
                    "ON CONFLICT (account_id, as_of, currency) DO UPDATE SET amount = EXCLUDED.amount, "
                    "source = EXCLUDED.source",
                    [user_id, as_of, float(amount), currency.upper(), source, account_id, user_id])


# ------------------------------------------------------------------------------------------------
# Tags
# ------------------------------------------------------------------------------------------------

def clean_tag(tag: str) -> str:
    """Tags are stored in lower case with single spaces; ',' and '|' are not allowed (they separate lists)."""
    text = " ".join(str(tag or "").split()).lower()
    if not text:
        raise ValueError("A tag cannot be empty.")
    if _TAG_BAD.search(text):
        raise ValueError(f"A tag cannot contain ',' or '|': {tag!r}")
    if len(text) > 40:
        raise ValueError(f"A tag can have at most 40 characters: {tag!r}")
    return text


def user_tags(conn, user_id: str) -> tuple[dict[tuple[str, str], set[str]], dict[str, set[str]]]:
    """(stock (SYMBOL, EXCHANGE) -> tags, trade id -> tags) for this user."""
    stocks: dict[tuple[str, str], set[str]] = {}
    trades: dict[str, set[str]] = {}
    with conn.cursor() as cur:
        cur.execute("SELECT symbol, exchange, tag FROM stock_tags WHERE user_id = %s", [user_id])
        for symbol, exchange, tag in cur.fetchall():
            stocks.setdefault((symbol.upper(), (exchange or "").upper()), set()).add(tag)
        cur.execute("SELECT g.trade_id, g.tag FROM trade_tags g JOIN trades t ON t.id = g.trade_id "
                    "WHERE g.user_id = %s AND t.user_id = %s", [user_id, user_id])
        for trade_id, tag in cur.fetchall():
            trades.setdefault(str(trade_id), set()).add(tag)
    return stocks, trades


def tag_stock(conn, user_id: str, tag: str, symbol: str, exchange: str = "") -> None:
    with conn.cursor() as cur:
        cur.execute("INSERT INTO stock_tags (user_id, tag, symbol, exchange) VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT DO NOTHING", [user_id, clean_tag(tag), symbol.upper(), (exchange or "").upper()])


def untag_stock(conn, user_id: str, tag: str, symbol: str, exchange: str = "") -> int:
    with conn.cursor() as cur:
        cur.execute("DELETE FROM stock_tags WHERE user_id = %s AND tag = %s AND symbol = %s AND exchange = %s",
                    [user_id, clean_tag(tag), symbol.upper(), (exchange or "").upper()])
        return cur.rowcount


def find_trade(conn, user_id: str, ref: str) -> str | None:
    """The id of the user's trade with this id or broker trade id (None when none or several)."""
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM trades WHERE user_id = %s AND (id::text = %s OR external_id = %s) LIMIT 2",
                    [user_id, ref, ref])
        rows = cur.fetchall()
    return str(rows[0][0]) if len(rows) == 1 else None


def tag_trade(conn, user_id: str, tag: str, trade_id: str) -> None:
    with conn.cursor() as cur:
        cur.execute("INSERT INTO trade_tags (trade_id, user_id, tag) SELECT id, %s, %s FROM trades "
                    "WHERE id = %s AND user_id = %s ON CONFLICT DO NOTHING",
                    [user_id, clean_tag(tag), trade_id, user_id])


def untag_trade(conn, user_id: str, tag: str, trade_id: str) -> int:
    with conn.cursor() as cur:
        cur.execute("DELETE FROM trade_tags WHERE trade_id = %s AND user_id = %s AND tag = %s",
                    [trade_id, user_id, clean_tag(tag)])
        return cur.rowcount

"""
The money ledger from the command line (ADR-023, docs/ledger.md): people, accounts, opening balances,
money in, transfers between banks and brokers, broker cash movements, reported balances, tags.

Usage (repo root, PYTHONPATH=apps/workers; Postgres reachable; --email defaults to PORTFOLIO_OWNER_EMAIL):
  python -m jobs.ledger person add --name Me --currency USD
  python -m jobs.ledger bank add --person Me --name ADCB --currency AED --date 2024-01-01 [--opening 0]
  python -m jobs.ledger broker add --person Me --name IBKR --currency USD --portfolio IBKR --date 2024-01-01
  python -m jobs.ledger opening --account "Me:Bank:ADCB" --date 2024-01-01 --amount 0
  python -m jobs.ledger money-in --account "Me:Bank:ADCB" --date 2024-01-02 --amount 40000 --note Salary
  python -m jobs.ledger transfer --from "Me:Bank:ADCB" --sent 36725 --to "Me:IBKR:Cash USD" --received 9990
        --date 2024-01-03 [--arrived 2024-01-05] [--ref TT123]
  python -m jobs.ledger cash --account "Me:IBKR:Cash USD" --kind dividend --amount 10 --date 2024-06-01 --symbol AAPL
  python -m jobs.ledger reported --account "Me:IBKR:Cash USD" --date 2024-06-30 --amount 8996
  python -m jobs.ledger show [--person Me]
  python -m jobs.ledger delete --entry <id>
  python -m jobs.ledger tag --tag growth --stock NVDA:NASDAQ      (or --trade <trade id or broker trade id>)
  python -m jobs.ledger untag --tag growth --stock NVDA:NASDAQ
  python -m jobs.ledger tags

Accounts are named "<person>:<name>"; a unique part of the name is enough ("ADCB", "IBKR:Cash USD").
Transfers: until a broker's statement import books its deposits, send transfers straight to its cash
account. Once it does, send them to "<broker>:In transit <currency>" instead, so a deposit is not counted twice.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date

from jobs.common import connect_postgres

from app.core.config import settings
from app.lib import ledger as lg
from app.lib import ledger_store as ls
from app.lib import trade_store
from app.lib.fx import CURRENCIES, Fx
from app.lib.portfolio_view import find_user_id, user_portfolios

BROKERS = ("ibkr", "etoro", "sarwa", "zerodha", "mutual_funds")


def _day(text: str) -> date:
    return date.fromisoformat(text)


def find_account(all_accounts: dict[str, lg.Account], text: str) -> lg.Account:
    """The account whose full name is `text`, or the only one whose name ends with or contains it."""
    wanted = text.strip().lower()
    exact = [a for a in all_accounts.values() if a.name.lower() == wanted]
    if exact:
        return exact[0]
    for test in (lambda n: n.endswith(":" + wanted), lambda n: wanted in n):
        found = [a for a in all_accounts.values() if test(a.name.lower())]
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            raise lg.LedgerError(f"{text!r} matches several accounts: " + ", ".join(a.name for a in found))
    raise lg.LedgerError(f"No account called {text!r}. See `python -m jobs.ledger show`.")


def load_fx(needed: set[str]) -> Fx:
    """Rupee rates from the stored USDINR.FX series when an entry involves INR (and another currency)."""
    if "INR" not in needed or len(needed) < 2:
        return Fx()
    from jobs.common import bar_reader, load_sync
    cfg, _ = load_sync()
    reader = bar_reader(cfg)
    frames = reader.read_bar_types(["USDINR.FX-1-DAY-LAST-EXTERNAL"], None)
    frame = frames.get("USDINR.FX-1-DAY-LAST-EXTERNAL")
    if frame is None or frame.empty:
        raise lg.LedgerError("No stored USDINR.FX rates: run `python -m data_sync.markets history --only usdinr`.")
    from app.lib.market_stats import close_series
    return Fx(close_series(frame))


def save(conn, user_id: str, entry: lg.Entry, all_accounts: dict[str, lg.Account]) -> None:
    fx = load_fx({line.currency.upper() for line in entry.lines})
    lg.validate_entry(entry, all_accounts, fx)
    if ls.insert_entry(conn, user_id, entry):
        print(f"Saved {entry.kind} on {entry.day} (entry {entry.id}).")
    else:
        print(f"Already saved (same reference): {entry.kind} on {entry.day}.")


def cmd_person(conn, user_id, args) -> None:
    person_id = ls.add_person(conn, user_id, args.name, args.currency)
    print(f"Person {args.name} ({args.currency}) ready, with income, expense and opening-balance accounts "
          f"(id {person_id}).")


def _opening(conn, user_id, account_id: str, day: date, amount: float) -> None:
    all_accounts = ls.accounts(conn, user_id)
    account = all_accounts[account_id]
    equity = lg.person_account(all_accounts, account.person, "Equity:Opening balances")
    entry = lg.opening_entry(ls.new_id(), day, account, amount, equity)
    entry.external_id = f"opening:{account.name}:{day}"
    save(conn, user_id, entry, all_accounts)


def cmd_bank(conn, user_id, args) -> None:
    aid = ls.add_account(conn, user_id, args.person, f"Bank:{args.name}", "bank", args.currency,
                         institution=args.institution or args.name)
    print(f"Bank account {args.person}:Bank:{args.name} ({args.currency}) ready.")
    _opening(conn, user_id, aid, _day(args.date), args.opening)


def cmd_broker(conn, user_id, args) -> None:
    broker = (args.broker or args.name).lower()
    broker = broker if broker in BROKERS else "manual"
    owned = {p["name"]: p["id"] for p in user_portfolios(conn, user_id)}
    portfolio = args.portfolio or f"{args.person} {args.name}"
    pid = owned.get(portfolio) or trade_store.ensure_portfolio(conn, user_id, portfolio, broker, None, "live",
                                                               args.currency[0].upper())
    made = ls.add_broker(conn, user_id, args.person, args.name, pid, [c.upper() for c in args.currency],
                         args.institution)
    print(f"Broker {args.name} for {args.person}: " + ", ".join(made) + f"; trades from portfolio {portfolio!r}.")
    for name, aid in made.items():
        if ":Cash " in name:
            _opening(conn, user_id, aid, _day(args.date), args.opening if name.endswith(args.currency[0].upper())
                     else 0.0)


def cmd_opening(conn, user_id, args) -> None:
    account = find_account(ls.accounts(conn, user_id), args.account)
    _opening(conn, user_id, account.id, _day(args.date), args.amount)


def cmd_money(conn, user_id, args, direction: int) -> None:
    all_accounts = ls.accounts(conn, user_id)
    account = find_account(all_accounts, args.account)
    if account.kind != "bank":
        raise lg.LedgerError("Money from outside goes into a bank account first, then is transferred.")
    outside = lg.person_account(all_accounts, account.person, "Equity:Money from outside")
    amount = direction * args.amount
    kind = "money_in" if direction > 0 else "money_out"
    entry = lg.Entry(ls.new_id(), _day(args.date), kind, args.note or ("Money in" if direction > 0 else "Money out"),
                     [lg.Line(account.id, amount, account.currency), lg.Line(outside.id, -amount, account.currency)],
                     "manual", args.ref)
    save(conn, user_id, entry, all_accounts)


def cmd_transfer(conn, user_id, args) -> None:
    all_accounts = ls.accounts(conn, user_id)
    source, target = find_account(all_accounts, args.source), find_account(all_accounts, args.target)
    if source.person != target.person:
        raise lg.LedgerError("Transfers stay within one person's accounts.")
    cost = lg.person_account(all_accounts, source.person, "Expenses:Transfer costs")
    if args.received is None and source.currency != target.currency:
        raise lg.LedgerError(f"Say what arrived in {target.currency} (--received): the currencies differ.")
    kind = "withdrawal" if source.inside and target.kind == "bank" else "transfer"
    fx = load_fx({source.currency or "", target.currency or ""} - {""})
    entry = lg.move_entry(ls.new_id(), _day(args.date), kind, args.note or f"{source.name} to {target.name}",
                          source, args.sent, target, args.sent if args.received is None else args.received,
                          cost, fx, args.ref)
    if args.arrived and target.kind == "cash":
        print("note: --arrived is only used with an in-transit account; the transfer is booked on --date.")
    lg.validate_entry(entry, all_accounts, fx)
    save(conn, user_id, entry, all_accounts)
    if args.arrived and target.kind == "transit":
        cash = next((a for a in all_accounts.values() if a.kind == "cash" and a.person == target.person
                     and a.group == target.group and a.currency == target.currency), None)
        if cash is None:
            raise lg.LedgerError(f"No {target.currency} cash account in {target.group}.")
        arrive = lg.Entry(ls.new_id(), _day(args.arrived), "deposit", f"Arrived in {cash.name}",
                          [lg.Line(cash.id, entry.lines[1].amount, cash.currency),
                           lg.Line(target.id, -entry.lines[1].amount, target.currency)],
                          "manual", f"{args.ref}:arrived" if args.ref else None)
        save(conn, user_id, arrive, all_accounts)


def cmd_cash(conn, user_id, args) -> None:
    all_accounts = ls.accounts(conn, user_id)
    account = find_account(all_accounts, args.account)
    if account.kind != "cash":
        raise lg.LedgerError("Broker cash movements go on a broker's cash account.")
    symbol, _, exchange = (args.symbol or "").upper().partition(":")
    row = {"day": _day(args.date), "kind": args.kind, "amount": args.amount, "currency": account.currency,
           "description": args.note or args.kind.title(), "symbol": symbol or None, "exchange": exchange or None,
           "external_id": args.ref or ls.new_id(), "source": "manual"}
    entries, problems = lg.broker_cash_entries([row], all_accounts, account.person, account.group)
    for p in problems:
        raise lg.LedgerError(p)
    save(conn, user_id, entries[0], all_accounts)


def cmd_reported(conn, user_id, args) -> None:
    account = find_account(ls.accounts(conn, user_id), args.account)
    ls.set_balance_check(conn, user_id, account.id, _day(args.date), args.amount,
                         args.currency or account.currency or "USD", "manual")
    print(f"Reported balance of {account.name} on {args.date}: {args.amount:,.2f}.")


def full_book(conn, user_id) -> tuple[dict, list, list[str]]:
    all_accounts = ls.accounts(conn, user_id)
    entries = ls.entries(conn, user_id)
    booked, problems, _ = lg.book_trades(all_accounts, trade_store.user_trades(conn, user_id))
    return all_accounts, entries + booked, problems


def cmd_show(conn, user_id, args) -> None:
    all_accounts, entries, problems = full_book(conn, user_id)
    totals = lg.balances(entries)
    for person in sorted({a.person for a in all_accounts.values()}):
        if args.person and person != args.person:
            continue
        print(f"\n{person}")
        for a in sorted(all_accounts.values(), key=lambda a: (a.kind not in ("bank", "cash", "transit", "holdings"),
                                                              a.name)):
            if a.person != person:
                continue
            amounts = [(ccy, v) for (aid, ccy), v in totals.items() if aid == a.id and abs(v) > 0.005]
            text = ", ".join(f"{v:,.2f} {ccy}" for ccy, v in sorted(amounts)) or "0"
            extra = " (at cost)" if a.kind == "holdings" else ""
            print(f"  {a.name:<44} {a.kind:<9} {text}{extra}")
    for row in lg.check_balances(entries, all_accounts, ls.balance_checks(conn, user_id)):
        print(f"check {row['account']} {row['as_of']}: reported {row['reported']:,.2f}, ledger {row['ledger']:,.2f} "
              f"-> {row['status']}")
    for p in problems:
        print("note:", p)


def cmd_tag(conn, user_id, args, add: bool) -> None:
    if args.stock:
        symbol, _, exchange = args.stock.upper().partition(":")
        if add:
            ls.tag_stock(conn, user_id, args.tag, symbol, exchange)
        else:
            ls.untag_stock(conn, user_id, args.tag, symbol, exchange)
        print(f"{'Tagged' if add else 'Untagged'} {symbol} {exchange} '{ls.clean_tag(args.tag)}'.")
        return
    trade_id = ls.find_trade(conn, user_id, args.trade)
    if trade_id is None:
        raise lg.LedgerError(f"No single trade with id {args.trade!r}.")
    if add:
        ls.tag_trade(conn, user_id, args.tag, trade_id)
    else:
        ls.untag_trade(conn, user_id, args.tag, trade_id)
    print(f"{'Tagged' if add else 'Untagged'} trade {trade_id} '{ls.clean_tag(args.tag)}'.")


def cmd_tags(conn, user_id, args) -> None:
    stocks, trades = ls.user_tags(conn, user_id)
    for (symbol, exchange), tags in sorted(stocks.items()):
        print(f"  {symbol} {exchange}: {', '.join(sorted(tags))}")
    for trade_id, tags in sorted(trades.items()):
        print(f"  trade {trade_id}: {', '.join(sorted(tags))}")
    if not stocks and not trades:
        print("No tags yet.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--email", default=settings.portfolio_owner_email,
                        help="Trading App user (default PORTFOLIO_OWNER_EMAIL from .env)")
    sub = parser.add_subparsers(dest="command", required=True)

    person = sub.add_parser("person").add_subparsers(dest="action", required=True).add_parser("add")
    person.add_argument("--name", required=True)
    person.add_argument("--currency", default="USD", choices=CURRENCIES, help="currency to show this person in")

    bank = sub.add_parser("bank").add_subparsers(dest="action", required=True).add_parser("add")
    bank.add_argument("--person", required=True)
    bank.add_argument("--name", required=True, help="e.g. ADCB")
    bank.add_argument("--currency", required=True, choices=CURRENCIES)
    bank.add_argument("--institution")
    bank.add_argument("--date", required=True, help="opening date (YYYY-MM-DD)")
    bank.add_argument("--opening", type=float, default=0.0, help="opening balance (default 0)")

    broker = sub.add_parser("broker").add_subparsers(dest="action", required=True).add_parser("add")
    broker.add_argument("--person", required=True)
    broker.add_argument("--name", required=True, help="IBKR, eToro, Sarwa, Zerodha...")
    broker.add_argument("--currency", required=True, action="append", choices=CURRENCIES,
                        help="cash currency (repeat for several; the first gets the opening balance)")
    broker.add_argument("--portfolio", help="portfolio holding its trades (default '<person> <name>'; made if missing)")
    broker.add_argument("--broker", help=f"broker type: {', '.join(BROKERS)} (default from --name)")
    broker.add_argument("--institution")
    broker.add_argument("--date", required=True, help="opening date (YYYY-MM-DD)")
    broker.add_argument("--opening", type=float, default=0.0, help="opening cash balance (default 0)")

    opening = sub.add_parser("opening")
    opening.add_argument("--account", required=True)
    opening.add_argument("--date", required=True)
    opening.add_argument("--amount", type=float, required=True)

    for name in ("money-in", "money-out"):
        p = sub.add_parser(name)
        p.add_argument("--account", required=True, help="a bank account")
        p.add_argument("--date", required=True)
        p.add_argument("--amount", type=float, required=True)
        p.add_argument("--note")
        p.add_argument("--ref", help="your reference (stops the same entry being saved twice)")

    transfer = sub.add_parser("transfer")
    transfer.add_argument("--from", dest="source", required=True)
    transfer.add_argument("--sent", type=float, required=True, help="what left, in the sending account's currency")
    transfer.add_argument("--to", dest="target", required=True)
    transfer.add_argument("--received", type=float, help="what arrived, in the receiving account's currency")
    transfer.add_argument("--date", required=True, help="the day the money left")
    transfer.add_argument("--arrived", help="the day it reached the broker (with an in-transit account)")
    transfer.add_argument("--note")
    transfer.add_argument("--ref")

    cash = sub.add_parser("cash")
    cash.add_argument("--account", required=True, help="a broker cash account")
    cash.add_argument("--kind", required=True, choices=sorted(lg.CASH_COUNTER))
    cash.add_argument("--amount", type=float, required=True, help="+ into the cash, - out (tax and fees are -)")
    cash.add_argument("--date", required=True)
    cash.add_argument("--symbol", help="SYMBOL or SYMBOL:EXCHANGE (dividends, tax)")
    cash.add_argument("--note")
    cash.add_argument("--ref")

    reported = sub.add_parser("reported")
    reported.add_argument("--account", required=True)
    reported.add_argument("--date", required=True)
    reported.add_argument("--amount", type=float, required=True)
    reported.add_argument("--currency", choices=CURRENCIES)

    show = sub.add_parser("show")
    show.add_argument("--person")

    delete = sub.add_parser("delete")
    delete.add_argument("--entry", required=True)

    for name in ("tag", "untag"):
        p = sub.add_parser(name)
        p.add_argument("--tag", required=True)
        target = p.add_mutually_exclusive_group(required=True)
        target.add_argument("--stock", help="SYMBOL:EXCHANGE, e.g. NVDA:NASDAQ")
        target.add_argument("--trade", help="trade id or the broker's trade id")
    sub.add_parser("tags")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.email:
        parser.error("--email (or PORTFOLIO_OWNER_EMAIL in .env) is required")
    conn = connect_postgres()
    try:
        user_id = find_user_id(conn, args.email)
        if user_id is None:
            print(f"No Trading App user with the email {args.email}.")
            return 2
        commands = {
            "person": cmd_person, "bank": cmd_bank, "broker": cmd_broker, "opening": cmd_opening,
            "money-in": lambda c, u, a: cmd_money(c, u, a, 1), "money-out": lambda c, u, a: cmd_money(c, u, a, -1),
            "transfer": cmd_transfer, "cash": cmd_cash, "reported": cmd_reported, "show": cmd_show,
            "delete": lambda c, u, a: print("Deleted." if ls.delete_entry(c, u, a.entry) else "No such entry."),
            "tag": lambda c, u, a: cmd_tag(c, u, a, True), "untag": lambda c, u, a: cmd_tag(c, u, a, False),
            "tags": cmd_tags,
        }
        commands[args.command](conn, user_id, args)
        conn.commit()
        return 0
    except (lg.LedgerError, ValueError) as exc:
        conn.rollback()
        print(f"Not saved: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())

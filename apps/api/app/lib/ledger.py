"""
Double-entry ledger for the money side of the portfolios (ADR-023).

Every place where money or shares sit is an account, and belongs to a person (the owner, a parent,
a spouse...). Every money movement is an entry whose lines add up to zero, as in Beancount:

  kind       what it is                                      a + amount means
  bank       a bank account outside the brokers (UAE, India)  more money in the bank
  cash       a broker account's cash (IBKR USD cash)         more cash at the broker
  holdings   a broker account's shares, at cost              more shares (at what they cost)
  transit    money sent to a broker that has not arrived     more money on its way
  income     dividends, interest, realized gains             (income is negative: -10 = 10 earned)
  expense    tax withheld, fees, transfer costs              cost paid
  equity     opening balances; money from outside (salary)   (negative: brought in)

Every account starts with an opening balance (0 is fine) on a chosen date. Money from outside (salary,
savings) first lands in a bank account ("money in"), and is then transferred to a broker.
People are kept apart: an entry's lines all belong to one person.

Brokers are "groups": the cash, holdings and transit accounts of one broker account share a group name
(e.g. "IBKR"), and the holdings account is linked to the portfolio that holds its trades.

Trades are not stored twice: each row of `trades` becomes an entry on the fly (trade_entries):
  buy   cash -(amount + fees)          holdings +(amount + fees)
  sell  cash +(amount - fees)          holdings -(cost of the shares sold)    income -realized profit

A transfer from a bank in another currency books the gap against the market rate as a transfer cost:
  3,700 AED leave the bank, 1,000 USD arrive:  bank -3700 AED, IBKR cash +1000 USD,
  transfer costs +27.50 AED (3,700 - 1,000 x 3.6725; the cost line is in the sending currency).
Entries in one currency must add up to zero exactly; entries in several currencies must add up to zero
in US dollars at the day's rates (app/lib/fx.py).
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from app.lib.fx import Fx

ACCOUNT_KINDS = ("bank", "cash", "holdings", "transit", "income", "expense", "equity")
INSIDE_KINDS = ("cash", "holdings", "transit")          # money that is invested (at a broker or on its way)
OUTSIDE_KINDS = ("bank", "equity")                      # where invested money comes from and goes back to
ENTRY_KINDS = ("transfer", "deposit", "withdrawal", "dividend", "tax", "interest", "fee", "opening",
               "money_in", "money_out", "trade", "fx", "other")

# The accounts every person gets (name suffix, kind). Currency None = any currency.
STANDARD_ACCOUNTS = (
    ("Income:Dividends", "income"),
    ("Income:Interest", "income"),
    ("Income:Realized gains", "income"),
    ("Expenses:Tax withheld", "expense"),
    ("Expenses:Fees", "expense"),
    ("Expenses:Transfer costs", "expense"),
    ("Equity:Opening balances", "equity"),
    ("Equity:Money from outside", "equity"),
)
SINGLE_TOLERANCE = 0.005          # one-currency entries: lines add up to zero within half a cent
USD_TOLERANCE = 0.01              # several currencies: within a cent in US dollars


class LedgerError(ValueError):
    pass


@dataclass
class Account:
    id: str
    person: str
    name: str
    kind: str
    currency: str | None = None        # None: lines in any currency (income, expense, equity, holdings)
    group: str | None = None           # broker group of cash/holdings/transit accounts
    portfolio_id: str | None = None    # holdings account: the portfolio whose trades it holds
    institution: str | None = None

    @property
    def inside(self) -> bool:
        return self.kind in INSIDE_KINDS


@dataclass
class Line:
    account_id: str
    amount: float
    currency: str
    symbol: str | None = None
    exchange: str | None = None


@dataclass
class Entry:
    id: str
    day: date
    kind: str
    description: str
    lines: list[Line] = field(default_factory=list)
    source: str = "manual"
    external_id: str | None = None


def entry_uuid(source: str, external_id: str) -> str:
    """The same id every time for the same statement line (so importing again finds it)."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"ledger:{source}:{external_id}"))


def standard_account_name(person: str, suffix: str) -> str:
    return f"{person}:{suffix}"


def person_account(accounts: dict[str, Account], person: str, suffix: str) -> Account:
    name = standard_account_name(person, suffix)
    for a in accounts.values():
        if a.name == name:
            return a
    raise LedgerError(f"{person} has no account {name!r}: set up the person first (jobs.ledger person add).")


def validate_entry(entry: Entry, accounts: dict[str, Account], fx: Fx) -> None:
    """LedgerError with a plain message when the entry is not a proper double entry."""
    if entry.kind not in ENTRY_KINDS:
        raise LedgerError(f"Unknown entry kind {entry.kind!r}.")
    if len(entry.lines) < 2:
        raise LedgerError("An entry needs at least two lines (where the money came from and where it went).")
    people = set()
    for line in entry.lines:
        account = accounts.get(line.account_id)
        if account is None:
            raise LedgerError(f"Unknown account {line.account_id!r}.")
        if account.currency and account.currency != line.currency.upper():
            raise LedgerError(f"{account.name} holds {account.currency}, not {line.currency}.")
        people.add(account.person)
    if len(people) > 1:
        raise LedgerError("An entry cannot mix people: each person's money is kept apart.")
    totals: dict[str, float] = defaultdict(float)
    for line in entry.lines:
        totals[line.currency.upper()] += line.amount
    if len(totals) == 1:
        (currency, total), = totals.items()
        if abs(total) > SINGLE_TOLERANCE:
            raise LedgerError(f"The lines add up to {total:+.2f} {currency}, not zero.")
        return
    usd = 0.0
    for currency, total in totals.items():
        converted = fx.convert(total, currency, "USD", entry.day)
        if converted is None:
            raise LedgerError(f"No {currency} rate for {entry.day} to check the entry.")
        usd += converted
    if abs(usd) > USD_TOLERANCE:
        raise LedgerError(f"The lines add up to {usd:+.2f} USD at the day's rates, not zero.")


def move_entry(entry_id: str, day: date, kind: str, description: str, source: Account, sent: float,
               target: Account, received: float, cost_account: Account, fx: Fx,
               external_id: str | None = None, origin: str = "manual") -> Entry:
    """
    Money from `source` to `target`: `sent` (in the source's currency) left, `received` (in the target's
    currency) arrived. The difference at the day's market rate is booked on `cost_account`, in the
    source's currency (positive = it cost money; negative = the bank gave a better rate than the market).
    """
    if sent <= 0 or received <= 0:
        raise LedgerError("Amounts sent and received must be above zero.")
    if not source.currency or not target.currency:
        raise LedgerError("Money moves between accounts that hold one currency (bank, cash, transit).")
    worth = fx.convert(received, target.currency, source.currency, day)
    if worth is None:
        raise LedgerError(f"No {target.currency}/{source.currency} rate for {day}.")
    lines = [Line(source.id, -float(sent), source.currency), Line(target.id, float(received), target.currency)]
    cost = round(float(sent) - worth, 6)
    if abs(cost) >= 0.005:
        lines.append(Line(cost_account.id, cost, source.currency))
    return Entry(entry_id, day, kind, description, lines, origin, external_id)


def opening_entry(entry_id: str, day: date, account: Account, amount: float, equity: Account,
                  currency: str | None = None, description: str = "Opening balance") -> Entry:
    ccy = (currency or account.currency or "").upper()
    if not ccy:
        raise LedgerError("Say the currency of the opening balance.")
    return Entry(entry_id, day, "opening", description,
                 [Line(account.id, float(amount), ccy), Line(equity.id, -float(amount), ccy)])


def trade_entries(annotated: list[dict], cash_for, holdings_for, gains_for) -> tuple[list[Entry], list[str]]:
    """
    Entries for trades replayed by app/lib/trade_ledger.replay (one portfolio at a time, so realized
    profit is per portfolio). `cash_for(portfolio_id, currency)`, `holdings_for(portfolio_id)` and
    `gains_for(portfolio_id)` return the accounts (or None when the portfolio is not in the ledger).
    Returns (entries, problems).
    """
    entries, problems, missing = [], [], set()
    for t in annotated:
        pid, ccy = t.get("portfolio_id"), t["currency"]
        cash, holdings, gains = cash_for(pid, ccy), holdings_for(pid), gains_for(pid)
        if cash is None or holdings is None or gains is None:
            missing.add((t.get("portfolio") or pid, ccy))
            continue
        day = date.fromisoformat(t["date"])
        amount, fees = t["amount"], t["fees"]
        ident = f"trade:{t.get('id') or t.get('external_id')}"
        text = f"{t['side'].title()} {t['quantity']:g} {t['symbol']} at {t['price']:g}"
        sym, exch = t["symbol"], t["exchange"]
        if t["side"] == "BUY":
            lines = [Line(cash.id, -(amount + fees), ccy, sym, exch), Line(holdings.id, amount + fees, ccy, sym, exch)]
        else:
            realized = t["realized"] or 0.0
            lines = [Line(cash.id, amount - fees, ccy, sym, exch),
                     Line(holdings.id, -(amount - fees - realized), ccy, sym, exch)]
            if abs(realized) > 1e-9:
                lines.append(Line(gains.id, -realized, ccy, sym, exch))
        entries.append(Entry(ident, day, "trade", text, lines, t.get("source") or "trades", ident))
    for name, ccy in sorted(missing, key=str):
        problems.append(f"Trades of {name} in {ccy} are left out: that portfolio has no {ccy} cash account "
                        "in the ledger.")
    return entries, problems


# The other side of a broker's cash movement, by entry kind ("transit" = the group's in-transit account).
CASH_COUNTER = {
    "deposit": "transit", "withdrawal": "transit",
    "dividend": "Income:Dividends", "tax": "Expenses:Tax withheld",
    "interest": "Income:Interest", "fee": "Expenses:Fees",
}


def broker_cash_entries(rows: list[dict], accounts: dict[str, Account], person: str, group: str
                        ) -> tuple[list[Entry], list[str]]:
    """
    Entries for a broker statement's cash movements (deposits, withdrawals, dividends, tax withheld,
    interest, fees). A row: day, kind (a key of CASH_COUNTER), amount (+ into the broker cash, - out),
    currency, description, symbol, exchange, external_id, source.

    Deposits arrive from the group's in-transit account: the bank side (what left ADCB, in AED) is entered
    separately as a transfer to that in-transit account, so each transfer's real cost is known.
    """
    entries, problems = [], []
    for r in rows:
        ccy = r["currency"].upper()
        cash = next((a for a in accounts.values() if a.kind == "cash" and a.person == person and a.group == group
                     and a.currency == ccy), None)
        if cash is None:
            problems.append(f"{group}: no {ccy} cash account for {person}; {r['kind']} of {r['amount']:g} {ccy} "
                            f"on {r['day']} left out.")
            continue
        counter_name = CASH_COUNTER.get(r["kind"])
        if counter_name is None:
            problems.append(f"{group}: unknown cash movement {r['kind']!r} on {r['day']} left out.")
            continue
        if counter_name == "transit":
            counter = next((a for a in accounts.values() if a.kind == "transit" and a.person == person
                            and a.group == group and a.currency == ccy), None)
        else:
            counter = next((a for a in accounts.values()
                            if a.name == standard_account_name(person, counter_name)), None)
        if counter is None:
            problems.append(f"{group}: no account for {r['kind']} ({person}, {ccy}); {r['day']} left out.")
            continue
        amount = float(r["amount"])
        if not amount:
            continue
        sym, exch = r.get("symbol") or None, r.get("exchange") or None
        entries.append(Entry(entry_uuid(r["source"], str(r["external_id"])), r["day"], r["kind"], r.get("description") or "",
                             [Line(cash.id, amount, ccy, sym, exch), Line(counter.id, -amount, ccy, sym, exch)],
                             r["source"], str(r["external_id"])))
    return entries, problems


def book_trades(accounts: dict[str, Account], trades: list[dict], splits_for=None
                ) -> tuple[list[Entry], list[str], dict[str, list[dict]]]:
    """
    The trades of the portfolios linked to a holdings account, as ledger entries: each portfolio is replayed
    on its own (app/lib/trade_ledger.replay) and booked against the cash account of the same person and
    broker group in the trade's currency. Returns (entries, problems, annotated trades by portfolio id).
    Trades of portfolios not linked to the ledger are left out (and not reported: they belong to no one yet).
    """
    from app.lib import trade_ledger as tl

    holdings = {a.portfolio_id: a for a in accounts.values() if a.kind == "holdings" and a.portfolio_id}

    def cash_for(pid, ccy):
        h = holdings.get(pid)
        return next((a for a in accounts.values() if h and a.kind == "cash" and a.person == h.person
                     and a.group == h.group and a.currency == ccy), None)

    def gains_for(pid):
        h = holdings.get(pid)
        return next((a for a in accounts.values()
                     if h and a.name == standard_account_name(h.person, "Income:Realized gains")), None)

    by_portfolio: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        if t.get("portfolio_id") in holdings:
            by_portfolio[t["portfolio_id"]].append(t)
    entries, problems, annotated_by = [], [], {}
    for pid, mine in by_portfolio.items():
        _, annotated = tl.replay(mine, splits_for)
        annotated_by[pid] = annotated
        booked, issues = trade_entries(annotated, cash_for, lambda p: holdings.get(p), gains_for)
        entries += booked
        problems += issues
    return entries, problems, annotated_by


def check_balances(entries: list[Entry], accounts: dict[str, Account], checks: list[dict],
                   tolerance: float = 0.01) -> list[dict]:
    """Each reported balance (bank or broker statement) next to the ledger's balance on that day."""
    rows = []
    for c in checks:
        account = accounts.get(c["account_id"])
        if account is None:
            continue
        mine = balances(entries, c["as_of"]).get((c["account_id"], c["currency"].upper()), 0.0)
        diff = mine - c["amount"]
        rows.append({"account": account.name, "as_of": c["as_of"].isoformat(), "reported": c["amount"],
                     "ledger": round(mine, 2), "difference": round(diff, 2), "currency": c["currency"],
                     "status": "ok" if abs(diff) <= tolerance else "check", "source": c.get("source")})
    return rows


def balances(entries: list[Entry], until: date | None = None) -> dict[tuple[str, str], float]:
    """(account id, currency) -> balance, counting entries up to and including `until`."""
    out: dict[tuple[str, str], float] = defaultdict(float)
    for e in entries:
        if until is not None and e.day > until:
            continue
        for line in e.lines:
            out[(line.account_id, line.currency.upper())] += line.amount
    return dict(out)


def account_history(entries: list[Entry], account_id: str) -> list[dict]:
    """The account's movements oldest first, each with the balance after it (per currency)."""
    rows, running = [], defaultdict(float)
    for e in sorted(entries, key=lambda e: (e.day, e.kind != "opening", e.external_id or e.id)):
        for line in e.lines:
            if line.account_id != account_id:
                continue
            running[line.currency] += line.amount
            rows.append({"date": e.day.isoformat(), "kind": e.kind, "description": e.description,
                         "symbol": line.symbol, "amount": line.amount, "currency": line.currency,
                         "balance": running[line.currency], "source": e.source, "entry_id": e.id})
    return rows


def group_accounts(accounts: dict[str, Account], person: str | None = None, group: str | None = None) -> set[str]:
    """Ids of the inside accounts (cash, holdings, transit) of a person and/or broker group."""
    return {a.id for a in accounts.values() if a.inside
            and (person is None or a.person == person) and (group is None or a.group == group)}


def external_flows(entries: list[Entry], accounts: dict[str, Account], inside: set[str]) -> list[tuple[date, float, str]]:
    """
    Money that crossed into or out of the `inside` accounts, from the owner's side: for every entry that
    touches them, its lines on bank and opening-balance accounts, and on inside accounts of other groups
    or people (money moved from one broker to another). Negative = money put in, positive = taken out.
    Lines on income/expense accounts are not flows: dividends, fees and transfer costs change the value.
    """
    flows = []
    for e in entries:
        if not any(line.account_id in inside for line in e.lines):
            continue
        for line in e.lines:
            if line.account_id in inside:
                continue
            account = accounts[line.account_id]
            if account.kind in OUTSIDE_KINDS or account.inside:
                flows.append((e.day, line.amount, line.currency.upper()))
    return flows

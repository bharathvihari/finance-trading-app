"""
Return figures (ADR-023): XIRR (the yearly rate that the money's dates and amounts imply) and the plain
total return, for

  1. an account, a person or everyone ("my real return"): the money that crossed from the banks into the
     brokers and back, on the dates it left or reached the bank, at what it really cost (the bank side
     of each transfer), against what the accounts are worth at the end (cash + shares at market price);
  2. a set of trades ("how did these picks do"): one stock, several stocks, or the trades carrying some
     tags: buys (money out) and sells (money in) on their execution dates, dividends, and the value of
     the shares of that set still held.

Everything is converted to one reporting currency (USD, AED or INR) at each day's rate (app/lib/fx.py).
XIRR uses pyxirr (actual/365 days, like the spreadsheet XIRR function).
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

import pyxirr

from app.lib import trade_ledger as tl
from app.lib.fx import Fx

DIVIDEND_MODES = ("after_tax", "before_tax", "none")
# Tax a UAE resident usually loses on dividends, by the stock's currency (estimates; the real amounts come
# from the broker statements in the ledger): US stocks 30% (no US-UAE tax treaty); Indian 20% (non-resident
# rate before the India-UAE treaty, which needs a tax residence certificate for 10%).
DIVIDEND_TAX = {"USD": 0.30, "INR": 0.20}
TAG_MATCHES = ("any", "all")


def xirr(flows: list[tuple[date, float]]) -> float | None:
    """Yearly rate as a fraction (0.12 = 12%), or None when it cannot be worked out."""
    by_day: dict[date, float] = defaultdict(float)
    for day, amount in flows:
        if amount:
            by_day[day] += amount
    days = sorted(d for d in by_day if abs(by_day[d]) > 1e-9)
    amounts = [by_day[d] for d in days]
    if len(days) < 2 or not any(a < 0 for a in amounts) or not any(a > 0 for a in amounts):
        return None
    try:
        rate = pyxirr.xirr(days, amounts)
    except Exception:
        return None
    if rate is None or not math.isfinite(rate):
        return None
    return float(rate)


@dataclass
class Result:
    label: str
    put_in: float = 0.0
    taken_out: float = 0.0
    value: float = 0.0
    dividends: float = 0.0
    first: date | None = None
    end: date | None = None
    xirr: float | None = None
    problems: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    @property
    def profit(self) -> float:
        return self.value + self.taken_out - self.put_in

    def row(self, digits: int = 2) -> dict:
        r = lambda v: None if v is None else round(float(v), digits)
        return {
            "label": self.label, "put_in": r(self.put_in), "taken_out": r(self.taken_out), "value": r(self.value),
            "profit": r(self.profit), "dividends": r(self.dividends) if self.dividends else None,
            "total_pct": r(self.profit / self.put_in * 100) if self.put_in > 1e-9 else None,
            "xirr_pct": r(self.xirr * 100) if self.xirr is not None else None,
            "first": self.first.isoformat() if self.first else None,
            "end": self.end.isoformat() if self.end else None,
            "years": r((self.end - self.first).days / 365.0) if self.first and self.end else None,
            "notes": " ".join(self.problems) or None, **self.extra,
        }


def summarize(label: str, flows: list[tuple[date, float, str]], value_parts: list[tuple[float, str]],
              end: date, fx: Fx, currency: str, dividends: list[tuple[date, float, str]] | None = None,
              problems: list[str] | None = None) -> Result:
    """
    flows: (day, amount, currency), negative = put in, positive = taken out (dividends paid out are flows
    too). value_parts: what is held at `end`, (amount, currency). Converted to `currency`.
    """
    result = Result(label, end=end, problems=list(problems or []))
    converted, missing = [], 0
    for day, amount, ccy in flows:
        if abs(amount) < 1e-9:
            continue
        value = fx.convert(amount, ccy, currency, day)
        if value is None:
            missing += 1
            continue
        converted.append((day, value))
        if value < 0:
            result.put_in += -value
        else:
            result.taken_out += value
    for day, amount, ccy in dividends or []:
        value = fx.convert(amount, ccy, currency, day)
        if value is None:
            missing += 1
            continue
        result.dividends += value
    for amount, ccy in value_parts:
        value = fx.convert(amount, ccy, currency, end)
        if value is None:
            missing += 1
            continue
        result.value += value
    if missing:
        result.problems.append(f"{missing} amount(s) left out: no exchange rate for their day.")
    if converted:
        result.first = min(d for d, _ in converted)
    final = converted + ([(end, result.value)] if result.value else [])
    result.xirr = xirr(final)
    return result


# ------------------------------------------------------------------------------------------------
# Trades: stocks, groups of stocks, tags
# ------------------------------------------------------------------------------------------------

def tags_of(trade: dict, stock_tags: dict[tuple[str, str], set[str]], trade_tags: dict[str, set[str]]) -> set[str]:
    """A trade's tags: its own, plus every tag of its stock."""
    key = (trade["symbol"].upper(), (trade.get("exchange") or "").upper())
    return set(trade_tags.get(str(trade.get("id")), set())) | set(stock_tags.get(key, set()))


def select_trades(trades: list[dict], stocks: set[tuple[str, str]], tags: set[str], match: str,
                  stock_tags: dict, trade_tags: dict) -> list[dict]:
    """
    The trades of the chosen stocks, together with the trades carrying the chosen tags ("any": at least one
    of them, "all": every one). Nothing chosen = every trade.
    """
    if not stocks and not tags:
        return list(trades)
    out = []
    for t in trades:
        key = (t["symbol"].upper(), (t.get("exchange") or "").upper())
        if key in stocks:
            out.append(t)
            continue
        if tags:
            mine = tags_of(t, stock_tags, trade_tags)
            if (match == "all" and tags <= mine) or (match != "all" and tags & mine):
                out.append(t)
    return out


def dividend_estimates(annotated: list[dict], dividends_for, mode: str, until: date) -> list[tuple[date, float, str]]:
    """
    Dividends the trades' shares would have received: per-share dividends from the stored events
    (Yahoo, on today's share basis) times the shares held the day before each ex-date, after the usual
    tax (DIVIDEND_TAX) unless mode is "before_tax". mode "none": no dividends.
    """
    if mode == "none" or dividends_for is None:
        return []
    by_key: dict[tuple, list[dict]] = defaultdict(list)
    for t in annotated:
        by_key[(t["symbol"], t["exchange"], t["currency"])].append(t)
    out = []
    for (symbol, exchange, ccy), mine in by_key.items():
        keep = 1.0 if mode == "before_tax" else 1.0 - DIVIDEND_TAX.get(ccy, 0.0)
        first = date.fromisoformat(mine[0]["date"])
        for ex_day, per_share in dividends_for(symbol, exchange):
            if ex_day <= first or ex_day > until or not per_share:
                continue
            before = [t for t in mine if date.fromisoformat(t["date"]) < ex_day]
            held = before[-1]["quantity_after"] if before else 0.0
            if held > 1e-9:
                out.append((ex_day, held * per_share * keep, ccy))
    return out


def trade_set_result(label: str, trades: list[dict], splits_for, prices: dict[tuple[str, str], tuple],
                     fx: Fx, currency: str, dividends_for=None, dividend_mode: str = "after_tax",
                     today: date | None = None) -> Result:
    """
    XIRR of a set of trades. prices: (SYMBOL, EXCHANGE) -> (last close, previous close, last date) as in
    the portfolio widgets; the shares still held are valued at the last close on its date.
    Each portfolio is replayed on its own (average cost per account).
    """
    problems: list[str] = []
    flows: list[tuple[date, float, str]] = []
    values: list[tuple[float, str]] = []
    annotated_all: list[dict] = []
    ends: list[date] = []
    by_portfolio: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        by_portfolio[t.get("portfolio_id") or ""].append(t)
    unpriced = set()
    for mine in by_portfolio.values():
        held, annotated = tl.replay(mine, splits_for)
        annotated_all += annotated
        for t in annotated:
            day = date.fromisoformat(t["date"])
            cash = -(t["amount"] + t["fees"]) if t["side"] == "BUY" else t["amount"] - t["fees"]
            flows.append((day, cash, t["currency"]))
        for h in held.values():
            if h.oversold:
                problems.append(f"{h.symbol}: more sold than bought in this selection (tag the buys too, "
                                "or import older statements).")
            if h.quantity <= 1e-9:
                continue
            price = prices.get((h.symbol, h.exchange))
            if not price or price[0] is None:
                unpriced.add(h.symbol)
                continue
            values.append((h.quantity * price[0], h.currency))
            ends.append(date.fromisoformat(price[2]))
    if unpriced:
        problems.append("No stored price for " + ", ".join(sorted(unpriced)) + ": its shares count as 0.")
    last_trade = max((date.fromisoformat(t["date"]) for t in annotated_all), default=None)
    end = max(ends + ([last_trade] if last_trade else []), default=today or date.today())
    divs = dividend_estimates(annotated_all, dividends_for, dividend_mode, end)
    result = summarize(label, flows + divs, values, end, fx, currency, dividends=divs, problems=problems)
    result.extra["trades"] = len(annotated_all)
    return result


def group_trades(trades: list[dict], by: str, stock_tags: dict, trade_tags: dict) -> dict[str, list[dict]]:
    """Trades split by stock ("SYMBOL (EXCHANGE)"), by tag (a trade with two tags is in both) or by portfolio."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        if by == "tag":
            for tag in sorted(tags_of(t, stock_tags, trade_tags)) or ["(no tag)"]:
                groups[tag].append(t)
        elif by == "portfolio":
            groups[t.get("portfolio") or "-"].append(t)
        else:
            groups[f"{t['symbol']} ({t['exchange']})" if t.get("exchange") else t["symbol"]].append(t)
    return dict(groups)


# ------------------------------------------------------------------------------------------------
# Accounts and people (from the ledger)
# ------------------------------------------------------------------------------------------------

def money_result(label: str, entries: list, accounts: dict, inside: set[str], holdings_value: list[tuple[float, str]],
                 end: date, fx: Fx, currency: str, problems: list[str] | None = None) -> Result:
    """
    XIRR of the money in some inside accounts (one broker group, one person, everyone).
    The value at the end is the cash and transit balances of those accounts plus `holdings_value`
    (their shares at market price; the at-cost holdings balance is not used).
    """
    from app.lib import ledger as lg

    flows = lg.external_flows(entries, accounts, inside)
    totals = lg.balances(entries, end)
    value_parts = [(amount, ccy) for (aid, ccy), amount in totals.items()
                   if aid in inside and accounts[aid].kind in ("cash", "transit") and abs(amount) > 1e-9]
    value_parts += holdings_value
    dividends = []
    for e in entries:
        if e.kind != "dividend" or e.day > end or not any(line.account_id in inside for line in e.lines):
            continue
        for line in e.lines:
            if line.account_id in inside:
                dividends.append((e.day, line.amount, line.currency))
    costs = []
    for e in entries:
        if e.day > end:
            continue
        touches = any(line.account_id in inside for line in e.lines)
        for line in e.lines:
            account = accounts[line.account_id]
            if touches and account.kind == "expense":
                costs.append((e.day, line.amount, line.currency, account.name.rsplit(":", 1)[-1]))
    result = summarize(label, flows, value_parts, end, fx, currency, dividends=dividends, problems=problems)
    for name in ("Tax withheld", "Fees", "Transfer costs"):
        total = 0.0
        for day, amount, ccy, kind in costs:
            if kind == name:
                total += fx.convert(amount, ccy, currency, day) or 0.0
        result.extra[name.lower().replace(" ", "_")] = round(total, 2) if total else None
    return result

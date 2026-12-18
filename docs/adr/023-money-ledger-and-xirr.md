# ADR-023: A double-entry money ledger, and the real return (XIRR) worked out from it

**Date:** 2026-12-18
**Status:** Accepted (tables to be created on the home laptop; see the handoff file)

## Context
The owner lives in the UAE. Money starts in an AED bank account (ADCB) and is sent to three USD brokers (IBKR,
eToro, Sarwa), where it sits as cash until it buys shares; dividends come back into that cash. The owner also
wants to follow his father's and his wife's Indian accounts (Zerodha, INR), and mutual funds bought through
Wealthy and other distributors (INR). Each person's money is separate.

The question he wants answered first is "what is my real return": the yearly rate (XIRR) of the money that left
his bank, on the dates it left and at what it really cost (bank charges and the bank's exchange rate included),
against what the accounts are worth today, including money he took back out (for example into a fixed deposit).
Returns of single stocks, groups of stocks and tagged trades come second.

The trade history (ADR-018) knows the shares but not the money: not the deposits, the bank side of each transfer,
the cash left at the broker, dividends, tax withheld or fees.

Options looked at:
- Ready-made trackers (Portfolio Performance, Sharesight, Capitally, Snowball): each covers part of this; none
  keeps several people apart with our own prices, and the paid ones keep the data on their servers.
- Python accounting libraries: python-accounting (business books: invoices, IFRS reports), finac (small, little
  used), Beancount (the right rules, but plain-text files outside the app's database).
- Our own tables following Beancount's rules (chosen).

## Decision
- **Double entry, Beancount's rules, our own Postgres tables** (`data/postgres/init/008_ledger.sql`):
  people, accounts, entries and their lines, reported balances, tags. Every entry's lines add up to zero (in one
  currency exactly; across currencies in US dollars at the day's rate); an entry never mixes people.
- **Accounts by kind:** bank (outside the brokers), broker cash, broker holdings (at cost, linked to the portfolio
  that holds its trades), money in transit, income (dividends, interest, realized gains), expenses (tax withheld,
  fees, transfer costs) and equity (opening balances, money from outside such as salary). A broker account is a
  group: its cash (one per currency), in-transit and holdings accounts.
- **Every account starts with an opening balance on a chosen date** (0 when the history starts there).
- **Trades are not stored twice:** each `trades` row becomes a ledger entry when read (buy: cash down, holdings up
  at cost; sell: cash up, holdings down at cost, realized profit as income).
- **A transfer in another currency books the gap against the market rate as a transfer cost** (in the sending
  currency): what left ADCB in AED is what the money cost. AED is pegged at 3.6725 per USD; rupee rates come from
  the stored `USDINR.FX` series (ADR-022).
- **The real return is the money-weighted return (XIRR)**, the standard for an investor's own money (GIPS calls
  it the money-weighted rate of return): money put in is negative on the day it left the bank; money taken back
  out (to a bank or a fixed deposit) is positive on the day it reached the bank; an account's opening balance is
  put in on its date; the value at the end (broker cash, money on its way, shares at the latest stored close) is
  positive on the last day. Dividends, interest, tax and fees stay inside and change the value; they are not
  flows. Computed with `pyxirr` (actual/365, like the spreadsheet XIRR). Shown per broker and per person, in the
  person's own currency or USD/AED/INR. People are never added together.
- **Trade-set returns** (one stock, several, or trades by tag, "any" or "all" of the chosen tags) use the trades'
  own dates and amounts plus estimated dividends after the usual tax (US 30%, India 20%) and the shares still held.
  The maths is in `app/lib/returns.py`; the widget for it comes later.
- **Entry for now:** a command line (`python -m jobs.ledger`, docs/ledger.md) and three FINOS widgets on a new
  "Money" tab (real return, balances, account movements). Statement importers (IBKR cash section, eToro, Sarwa,
  Zerodha, the CAMS/KFintech mutual fund statement via `casparser`) come when the owner shares sample files.

## Consequences
- Each transfer's real cost and each broker's cash are visible at any date; a balance taken from a statement can
  be entered and is shown as matching or not.
- Until a broker's statement import books its deposits, transfers go straight to its cash account; after that,
  to its in-transit account (so a deposit is not counted twice). The guide says so.
- Shares bought before the ledger starts need their trades (or an opening buy at that day's price) for the value
  at the end to be right.
- New dependency: `pyxirr`. New tables: run `008_ledger.sql` once on the home laptop's database.
- Fixed deposits are bank-like accounts for now (money moved there counts as taken out); they can become an
  investment account with their own return later.

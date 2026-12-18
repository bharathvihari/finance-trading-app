# Edit Log — 2026-12-18 13:53

**Topic:** Double-entry money ledger (people kept apart) and the real return (XIRR) per broker and person.

## Goal
Let the owner (UAE) see his real yearly return: the money that left his AED bank (ADCB) for IBKR, eToro and Sarwa,
on the dates it left and at what it really cost, against what the accounts are worth now. Keep his father's and
wife's (INR) money apart. The work laptop has no Postgres, so the database part is written and tested with stand-ins
and handed to the home laptop.

## Design (decisions)
- **Own Postgres tables following Beancount's rules** — the owner chose own tables; no Python library fits
  (python-accounting is for business books, finac is small, Beancount is text files).
- **Every entry balances; one person per entry** — the accountant's check; people are never added together.
- **Trades booked as entries when read** — no double storage; the trade history stays the one source of shares.
- **Transfer cost = what left the bank vs. the market value of what arrived** — counts bank charges and rate;
  AED pegged at 3.6725, INR from the stored `USDINR.FX` series.
- **Real return = money-weighted return (XIRR)** — the standard for an investor's own money; an opening balance
  counts as put in on its date (0 when the history starts there); money taken out (bank, fixed deposit) counts
  on the day it reached the bank; dividends, tax and fees stay inside. `pyxirr` does the maths.
- **Accounts perspective only for now** — the owner asked to hold the statement importers until he shares files.

## Changes
Created:
- `data/postgres/init/008_ledger.sql` — people, accounts, entries, lines, reported balances, stock and trade tags;
  more broker/trade sources (sarwa, zerodha, mutual_funds/cas).
- `apps/api/app/lib/fx.py` — USD/AED/INR conversion.
- `apps/api/app/lib/ledger.py` — accounts, entries, checks, transfers with cost, opening balances, broker cash
  movements, trades as entries, balances, statement checks, money crossing into/out of a person's or broker's accounts.
- `apps/api/app/lib/returns.py` — XIRR, account/person returns from the ledger, trade-set returns by stock or tag.
- `apps/api/app/lib/ledger_store.py` — reading/writing the ledger tables and tags.
- `apps/workers/jobs/ledger.py` — command line: people, banks, brokers, opening, money in/out, transfer, cash,
  reported, show, delete, tags.
- `docs/adr/023-money-ledger-and-xirr.md`, `docs/ledger.md` — the decision and the how-to.
- `tests/api/test_ledger_returns.py`, `tests/workers/test_ledger_cli.py` — maths and command-line tests.

Modified:
- `apps/api/app/api/routes/workspace.py` — "Money" tab: `account_returns`, `ledger_balances`, `account_history`
  widgets, `person_options` and `money_account_options`.
- `apps/api/app/lib/trade_store.py` — new trade sources.
- `apps/api/requirements.txt` — `pyxirr`.
- `tests/api/test_workspace_backend.py` — fake ledger database and tests for the three widgets.
- `docs/architecture.md`, `docs/decisions.md`, `docs/requirements-current-state.md`,
  `docs/evolution/project_evolution_challenges.md`, `docs/handoff/HANDOFF.md` (task H-006 and a "Next steps" list).

## Verification
- Full suite in the project's `.venv`: 167 passed (was 152).
- Worked example checked by hand: 36,725 AED -> 9,990 USD books a 10 USD transfer cost; put in 10,000 USD;
  XIRR equals (value / put in)^(365/days) - 1 for a single deposit; the same XIRR in AED.
- Not covered here: the SQL itself (no Postgres on this laptop) — handoff H-006.
- `graphify update .` could not run: the `graphify` command is not installed on this laptop.

## Notes / follow-ups
- Statement importers (IBKR cash section, eToro, Sarwa, Zerodha, CAS PDF), mutual fund NAVs, the stock/tag
  returns widget and fixed deposits as investment accounts are in the handoff's "Next steps".

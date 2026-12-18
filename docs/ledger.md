# The money ledger: how to set it up and use it

Why and how it works: ADR-023. Code: `apps/api/app/lib/ledger.py`, `fx.py`, `returns.py`, `ledger_store.py`;
command line `apps/workers/jobs/ledger.py`; tables `data/postgres/init/008_ledger.sql`.

Run the commands on the home laptop (Postgres), from the repo root, with `PYTHONPATH=apps/workers` and the
Trading App user's email in `.env` as `PORTFOLIO_OWNER_EMAIL` (or `--email` on each command).

## 1. Once: create the tables

```
docker compose exec -T postgres psql -U trading_user -d trading_app < ../data/postgres/init/008_ledger.sql
```

## 2. People and accounts

Each person's money is kept apart. Every account starts with an opening balance on a date you choose
(0 when its history starts there).

```
python -m jobs.ledger person add --name Me --currency USD
python -m jobs.ledger person add --name Father --currency INR
python -m jobs.ledger person add --name Wife --currency INR

python -m jobs.ledger bank add --person Me --name ADCB --currency AED --date 2024-01-01 --opening 0
python -m jobs.ledger broker add --person Me --name IBKR  --currency USD --portfolio IBKR  --date 2024-01-01
python -m jobs.ledger broker add --person Me --name eToro --currency USD --portfolio eToro --date 2024-01-01
python -m jobs.ledger broker add --person Me --name Sarwa --currency USD --date 2024-01-01
python -m jobs.ledger broker add --person Father --name Zerodha --currency INR --date 2024-01-01
```

`--portfolio` is the portfolio that holds the broker's trades (the importer names them "IBKR" and "eToro");
it is made when missing. A broker gets a cash account and an in-transit account per currency, and a
holdings account linked to that portfolio.

## 3. Money movements

Money from outside (salary, savings) lands in the bank first:
```
python -m jobs.ledger money-in --account ADCB --date 2024-01-02 --amount 40000 --note Salary
```

A transfer: what left the bank (AED) and what arrived at the broker (USD). The gap against the market rate is
booked as a transfer cost, so the bank's charges and rate are counted.
```
python -m jobs.ledger transfer --from ADCB --sent 36725 --to "IBKR:Cash USD" --received 9990 --date 2024-01-03 --ref TT001
```
Taking money back out (to the bank, or to a fixed-deposit account added with `bank add`):
```
python -m jobs.ledger transfer --from "IBKR:Cash USD" --sent 2000 --to ADCB --received 7330 --date 2024-09-01
```
Dividends, tax withheld, interest and fees at a broker (+ into the cash, - out):
```
python -m jobs.ledger cash --account "IBKR:Cash USD" --kind dividend --amount 10 --date 2024-06-01 --symbol AAPL:NASDAQ
python -m jobs.ledger cash --account "IBKR:Cash USD" --kind tax --amount -3 --date 2024-06-01 --symbol AAPL:NASDAQ
```
Buys and sells are not entered here: they come from the trade history (imports, ADR-018).

A balance from a statement, to check the ledger against it:
```
python -m jobs.ledger reported --account "IBKR:Cash USD" --date 2024-06-30 --amount 8996
```

See everything: `python -m jobs.ledger show` (balances per person, statement checks).
Undo an entry: `python -m jobs.ledger delete --entry <id>` (the id is printed when it is saved).

When a broker's statement import starts booking its deposits (later), send transfers to
`"<broker>:In transit USD"` instead of its cash account, so a deposit is not counted twice.

## 4. Tags

```
python -m jobs.ledger tag --tag growth --stock NVDA:NASDAQ      # every trade of the stock
python -m jobs.ledger tag --tag long-term --trade 123456789     # one trade (our id or the broker's trade id)
python -m jobs.ledger tags
```

## 5. What the widgets show (FINOS Workspace, "Money" tab)

- **Real return (XIRR):** per broker and for the person in total: put in, taken out, worth now, profit, profit %,
  XIRR per year, dividends, tax, fees, transfer costs.
- **Account balances:** every bank, broker cash, in-transit and holdings account, with the latest statement
  balance and whether it matches.
- **Account movements:** one account like a bank statement, with its balance over time.

How the real return is worked out (the standard money-weighted return):
- money put in counts on the day it left the bank, at what left the bank;
- money taken out counts on the day it reached the bank (or the fixed deposit);
- an opening balance counts as put in on its date;
- at the end, the broker cash, money on its way and the shares at the latest stored close count as taken out
  on the last day;
- dividends, tax, fees and interest stay inside: they change the value, they are not flows.

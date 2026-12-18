-- =============================================================================
-- 008_ledger.sql
-- The money side of the portfolios as a double-entry ledger (ADR-023), plus tags.
--   ledger_people    whose money it is (the owner, father, wife...): kept apart, never added together
--   ledger_accounts  banks, broker cash, broker holdings, money on its way, income, expenses, opening
--   ledger_entries   one money movement (transfer, dividend, tax, fee, interest, opening balance...)
--   ledger_lines     its lines; the lines of an entry add up to zero (checked in app/lib/ledger.py)
--   balance_checks   a balance the bank or broker reported on a date, to compare with the ledger
--   stock_tags       a tag on a stock: every trade of that stock carries it
--   trade_tags       a tag on one trade
-- Trades stay in `trades` (007) and are turned into ledger entries when read.
--
-- Fresh databases run this file automatically (docker-entrypoint-initdb.d).
-- On an existing database run it once:
--   docker compose exec -T postgres psql -U trading_user -d trading_app < ../data/postgres/init/008_ledger.sql
-- =============================================================================

-- More brokers and statement sources.
ALTER TABLE broker_accounts DROP CONSTRAINT IF EXISTS broker_accounts_broker_check;
ALTER TABLE broker_accounts ADD CONSTRAINT broker_accounts_broker_check
    CHECK (broker IN ('ibkr', 'etoro', 'sarwa', 'zerodha', 'mutual_funds', 'paper', 'demo', 'manual'));
ALTER TABLE trades DROP CONSTRAINT IF EXISTS trades_source_check;
ALTER TABLE trades ADD CONSTRAINT trades_source_check
    CHECK (source IN ('manual', 'ibkr', 'etoro', 'sarwa', 'zerodha', 'cas'));


CREATE TABLE IF NOT EXISTS ledger_people (
    id              UUID             PRIMARY KEY,
    user_id         UUID             NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    name            TEXT             NOT NULL,          -- "Me", "Father", "Wife"
    base_currency   TEXT             NOT NULL DEFAULT 'USD' CHECK (base_currency IN ('USD', 'AED', 'INR')),
    created_at      TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
    CONSTRAINT ledger_people_unique UNIQUE (user_id, name)
);


CREATE TABLE IF NOT EXISTS ledger_accounts (
    id              UUID             PRIMARY KEY,
    user_id         UUID             NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    person_id       UUID             NOT NULL REFERENCES ledger_people (id) ON DELETE CASCADE,
    name            TEXT             NOT NULL,          -- "Me:Bank:ADCB", "Me:IBKR:Cash USD"
    kind            TEXT             NOT NULL
                    CHECK (kind IN ('bank', 'cash', 'holdings', 'transit', 'income', 'expense', 'equity')),
    currency        TEXT             CHECK (currency IS NULL OR currency IN ('USD', 'AED', 'INR')),
                                     -- NULL: lines in any currency (income, expense, equity, holdings)
    group_name      TEXT,            -- broker group: "IBKR", "eToro", "Sarwa", "Zerodha"
    portfolio_id    UUID             REFERENCES portfolios (id) ON DELETE SET NULL,
                                     -- holdings account: the portfolio whose trades it holds
    institution     TEXT,            -- "ADCB", "Interactive Brokers"
    created_at      TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
    CONSTRAINT ledger_accounts_unique UNIQUE (user_id, name)
);

CREATE INDEX IF NOT EXISTS idx_ledger_accounts_person ON ledger_accounts (person_id);


CREATE TABLE IF NOT EXISTS ledger_entries (
    id              UUID             PRIMARY KEY,
    user_id         UUID             NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    entry_date      DATE             NOT NULL,
    kind            TEXT             NOT NULL
                    CHECK (kind IN ('transfer', 'deposit', 'withdrawal', 'dividend', 'tax', 'interest', 'fee',
                                    'opening', 'money_in', 'money_out', 'trade', 'fx', 'other')),
    description     TEXT             NOT NULL DEFAULT '',
    source          TEXT             NOT NULL DEFAULT 'manual',   -- manual / ibkr / etoro / sarwa / zerodha
    external_id     TEXT             NOT NULL,          -- the statement's id; a random id when typed in
    created_at      TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
    CONSTRAINT ledger_entries_unique UNIQUE (user_id, source, external_id)
);

CREATE INDEX IF NOT EXISTS idx_ledger_entries_user ON ledger_entries (user_id, entry_date);


CREATE TABLE IF NOT EXISTS ledger_lines (
    id              BIGSERIAL        PRIMARY KEY,
    entry_id        UUID             NOT NULL REFERENCES ledger_entries (id) ON DELETE CASCADE,
    account_id      UUID             NOT NULL REFERENCES ledger_accounts (id) ON DELETE RESTRICT,
    amount          DOUBLE PRECISION NOT NULL,          -- + into the account, - out of it
    currency        TEXT             NOT NULL CHECK (currency IN ('USD', 'AED', 'INR')),
    symbol          TEXT,                               -- dividends, tax withheld: which stock
    exchange        TEXT
);

CREATE INDEX IF NOT EXISTS idx_ledger_lines_entry   ON ledger_lines (entry_id);
CREATE INDEX IF NOT EXISTS idx_ledger_lines_account ON ledger_lines (account_id);


CREATE TABLE IF NOT EXISTS balance_checks (
    account_id      UUID             NOT NULL REFERENCES ledger_accounts (id) ON DELETE CASCADE,
    user_id         UUID             NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    as_of           DATE             NOT NULL,
    amount          DOUBLE PRECISION NOT NULL,
    currency        TEXT             NOT NULL CHECK (currency IN ('USD', 'AED', 'INR')),
    source          TEXT             NOT NULL DEFAULT 'manual',
    PRIMARY KEY (account_id, as_of, currency)
);


CREATE TABLE IF NOT EXISTS stock_tags (
    user_id         UUID             NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    tag             TEXT             NOT NULL,          -- lower case, no commas
    symbol          TEXT             NOT NULL,
    exchange        TEXT             NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, tag, symbol, exchange)
);


CREATE TABLE IF NOT EXISTS trade_tags (
    trade_id        UUID             NOT NULL REFERENCES trades (id) ON DELETE CASCADE,
    user_id         UUID             NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    tag             TEXT             NOT NULL,
    created_at      TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
    PRIMARY KEY (trade_id, tag)
);

CREATE INDEX IF NOT EXISTS idx_trade_tags_user ON trade_tags (user_id);

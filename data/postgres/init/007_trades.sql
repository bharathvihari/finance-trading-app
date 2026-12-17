-- =============================================================================
-- 007_trades.sql
-- Trade history (ADR-018): every buy and sell, from IBKR, eToro or typed in.
--   trades            one row per fill (or per eToro position open/close)
--   broker_positions  what the broker says is held now (IBKR via NautilusTrader
--                     or the Flex statement); used to check the trade history
-- Holdings, average cost, realized profit and the value-over-time chart are
-- worked out from `trades` (app/lib/trade_ledger.py). Portfolios without trades
-- keep using `positions` (004).
--
-- Fresh databases run this file automatically (docker-entrypoint-initdb.d).
-- On an existing database run it once:
--   docker compose exec -T postgres psql -U trading_user -d trading_app < ../data/postgres/init/007_trades.sql
-- =============================================================================

-- eToro accounts join the allowed brokers.
ALTER TABLE broker_accounts DROP CONSTRAINT IF EXISTS broker_accounts_broker_check;
ALTER TABLE broker_accounts ADD CONSTRAINT broker_accounts_broker_check
    CHECK (broker IN ('ibkr', 'etoro', 'paper', 'demo', 'manual'));


CREATE TABLE IF NOT EXISTS trades (
    id              UUID             PRIMARY KEY,
    portfolio_id    UUID             NOT NULL REFERENCES portfolios (id) ON DELETE CASCADE,
    user_id         UUID             NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    source          TEXT             NOT NULL CHECK (source IN ('manual', 'ibkr', 'etoro')),
    external_id     TEXT             NOT NULL,          -- broker trade id; a random id for typed-in trades
    account_ref     TEXT,                               -- broker account (IBKR U1234567, eToro user name)
    symbol          TEXT             NOT NULL,          -- as in config/nautilus_sync.yaml, e.g. BRK.B
    exchange        TEXT             NOT NULL DEFAULT '',  -- NASDAQ / NYSE / ... ('' = not known)
    asset_class     TEXT             NOT NULL DEFAULT 'equity',
    currency        TEXT             NOT NULL DEFAULT 'USD',
    side            TEXT             NOT NULL CHECK (side IN ('BUY', 'SELL')),
    quantity        DOUBLE PRECISION NOT NULL CHECK (quantity > 0),   -- shares as traded (before later splits)
    price           DOUBLE PRECISION NOT NULL CHECK (price >= 0),     -- per share, in `currency`
    fees            DOUBLE PRECISION NOT NULL DEFAULT 0,              -- commission etc., positive = paid
    traded_at       TIMESTAMPTZ      NOT NULL,
    notes           TEXT,
    created_at      TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
    CONSTRAINT trades_unique_external UNIQUE (portfolio_id, source, external_id)
);

CREATE INDEX IF NOT EXISTS idx_trades_portfolio ON trades (portfolio_id, traded_at);
CREATE INDEX IF NOT EXISTS idx_trades_user      ON trades (user_id, symbol, exchange);


CREATE TABLE IF NOT EXISTS broker_positions (
    portfolio_id    UUID             NOT NULL REFERENCES portfolios (id) ON DELETE CASCADE,
    user_id         UUID             NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    source          TEXT             NOT NULL,
    account_ref     TEXT             NOT NULL DEFAULT '',
    symbol          TEXT             NOT NULL,
    exchange        TEXT             NOT NULL DEFAULT '',
    currency        TEXT             NOT NULL DEFAULT 'USD',
    quantity        DOUBLE PRECISION NOT NULL,
    avg_cost        DOUBLE PRECISION,
    as_of           TIMESTAMPTZ      NOT NULL,
    PRIMARY KEY (portfolio_id, source, account_ref, symbol, exchange, currency)
);

CREATE INDEX IF NOT EXISTS idx_broker_positions_user ON broker_positions (user_id);

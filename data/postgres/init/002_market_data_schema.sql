-- Schema for market reference tables kept in Postgres (corporate events, rolling metrics).
-- Price bars themselves are NOT stored in Postgres: they live in the NautilusTrader
-- data catalog (data/nautilus_catalog), written by apps/trading/data_sync. See ADR-013.
CREATE SCHEMA IF NOT EXISTS market_data;

"""Configuration model for the Nautilus IBKR sync (config/nautilus_sync.yaml)."""
from __future__ import annotations

import os
import re
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator


class TwsConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 7497
    client_id: int = 1101
    market_data_type: Literal["REALTIME", "FROZEN", "DELAYED", "DELAYED_FROZEN"] = "REALTIME"
    connect_timeout_seconds: float = 30.0
    nautilus_log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "WARNING"


class CatalogConfig(BaseModel):
    path: str = "data/nautilus_catalog"
    consolidate_after_run: bool = True


class BarsConfig(BaseModel):
    bar_spec: str = "1-DAY-LAST"
    use_rth: bool = True
    request_timeout_seconds: int = 120

    @field_validator("bar_spec")
    @classmethod
    def _validate_bar_spec(cls, value: str) -> str:
        if not re.fullmatch(r"\d+-[A-Z_]+-[A-Z_]+", value):
            raise ValueError(f"bar_spec must look like '1-DAY-LAST', got {value!r}")
        return value


class PacingConfig(BaseModel):
    request_delay_seconds: float = Field(default=1.0, ge=0.0)
    max_retries: int = Field(default=3, ge=0)
    pacing_backoff_seconds: list[float] = Field(default_factory=lambda: [30.0, 60.0, 120.0])


class BackfillConfig(BaseModel):
    start_year: int = Field(default=2000, ge=1970)
    empty_years_to_stop: int = Field(default=2, ge=1)


class TopUpConfig(BaseModel):
    # Step 1 of every run: re-request this many days before the newest stored bar.
    overlap_days: int = Field(default=3, ge=0)
    # Overlap check: re-fetched days must match what is stored.
    overlap_check: bool = True
    price_tolerance: float = Field(default=0.0001, ge=0.0)
    volume_tolerance_pct: float = Field(default=1.0, ge=0.0)


class GapsConfig(BaseModel):
    # After a stock's history walk, compare stored days with the exchange calendar
    # and re-ask IB for missing trading days.
    check_after_backfill: bool = True
    # Missing days closer together than this are fetched in one request.
    cluster_days: int = Field(default=10, ge=1)
    calendar_dir: str = "data/calendars"
    # Days IB doesn't have are looked up on Yahoo and scaled to IB's numbers.
    yahoo_fallback: bool = True
    factor_window_days: int = Field(default=30, ge=5)
    max_factor_spread_pct: float = Field(default=3.0, ge=0.0)


class ScheduleConfig(BaseModel):
    enabled: bool = True
    time: str = "22:00"
    timezone: str = "America/New_York"
    weekdays_only: bool = True
    run_on_start_if_missed: bool = True

    @field_validator("time")
    @classmethod
    def _validate_time(cls, value: str) -> str:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError(f"schedule.time must be HH:MM (24h), got {value!r}")
        return value

    @property
    def hour(self) -> int:
        return int(self.time.split(":")[0])

    @property
    def minute(self) -> int:
        return int(self.time.split(":")[1])


class AfterSyncConfig(BaseModel):
    # Steps the scheduler runs after every sync, in their own subprocess, whatever the sync's result
    # (a partly failed sync still stores most stocks, including any newly added ones).
    # fetch_events: split, dividend and earnings dates from Yahoo for every stock in the list, into
    # Postgres market_data.corporate_events (apps/workers/jobs/fetch_events.py). Charts adjust prices
    # for splits/dividends when they read them, so a stock added today is adjusted as soon as its
    # events are in. Needs POSTGRES_ENABLED=true and Postgres running; otherwise the step only logs.
    fetch_events: bool = True
    # import_ibkr: the IBKR trade history (Flex statement) and live positions (through NautilusTrader)
    # into Postgres for the portfolio widgets (apps/workers/jobs/import_trades.py, ADR-018). Needs
    # IBKR_FLEX_TOKEN, IBKR_FLEX_QUERY_ID and PORTFOLIO_OWNER_EMAIL in .env. Off until those are set.
    import_ibkr: bool = False
    # india_daily: the newest days of the Indian stocks and indices from Yahoo into the catalog
    # (python -m data_sync.india daily, ADR-020). Runs only when `india.enabled` is also true.
    india_daily: bool = True
    # nse_holidays: NSE's trading-holiday list into config/calendars/nse_holidays.csv
    # (python -m data_sync.nse_holidays update). Asks NSE only on five December dates (next year's list) or
    # when the current year is missing; does nothing on other nights. Runs only when `india.enabled`.
    nse_holidays: bool = True
    # markets_daily: gold (IBKR, backup gold-api.com) and the dollar-rupee rate (Fed, Yahoo, ECB)
    # (python -m data_sync.markets daily, ADR-022). Runs only when `markets.enabled` is also true.
    markets_daily: bool = True
    # check_live_sources: ask every live-price source (IBKR, Alpaca, Finnhub, Yahoo, Google Sheet,
    # gold-api.com) a few prices and save the result in <catalog>/live_sources_check.json, shown in the
    # data health widget, so a broken connection or expired key is noticed early (scripts/check_live_prices.py).
    # Needs the API's packages (apps/api/requirements.txt) in the scheduler's Python.
    check_live_sources: bool = True
    timeout_minutes: int = Field(default=30, ge=1)


class LoggingConfig(BaseModel):
    log_dir: str = "data/logs"


class ExchangeEquities(BaseModel):
    priority_symbols: list[str] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)


class IndexEntry(BaseModel):
    symbol: str
    exchange: str
    # IB's own name for the index when it differs from `symbol` (e.g. INDU is "DJI" at IB)
    local_symbol: str = ""
    currency: str = "USD"
    priority: bool = False


class UniverseConfig(BaseModel):
    equities: dict[str, ExchangeEquities] = Field(default_factory=dict)
    indices: list[IndexEntry] = Field(default_factory=list)


class IndiaIndexEntry(BaseModel):
    # Name in the catalog: "NIFTY50" is stored as "^NIFTY50.NSE"
    symbol: str
    # Name in NSE's daily index file (ind_close_all_DDMMYYYY.csv), e.g. "Nifty 50". Empty: Yahoo only.
    nse_name: str = ""
    # Yahoo ticker, e.g. "^NSEI": the nightly update, and history before NSE's index files start
    yahoo: str
    # Google Finance ticker for live prices from the Google Sheet (e.g. "INDEXNSE:NIFTY_50"); empty = the
    # built-in name for the known indices (apps/api/app/lib/live_prices.py)
    google: str = ""
    exchange: str = "NSE"
    priority: bool = False


class IndiaConfig(BaseModel):
    """Indian stocks and indices (ADR-020). Not synced through IB: the IB loop never reads this section.

    History comes from NSE's public archive of daily price files (one file per trading day, kept in
    `archive_dir` so a stock added later needs no new download); the nightly update comes from Yahoo.
    Prices are stored as traded (not adjusted); charts adjust for splits and bonus issues when they
    read them, from the events `jobs.fetch_events` loads from Yahoo.
    """
    enabled: bool = False
    archive_dir: str = "data/nse_archive"
    # First day to download. NSE's stock files start 1994-11-03; its index files around 2012-2013.
    history_start: date = date(1994, 11, 3)
    index_history_start: date = date(2012, 1, 1)
    # Pause between two downloads from NSE, so the archive is read at a gentle pace.
    request_delay_seconds: float = Field(default=1.5, ge=0.5)
    # Sent with every download, so NSE can see what is asking (not disguised as a browser).
    user_agent: str = "finance-trading-app/1.0 (personal end-of-day price archive)"
    # Nightly update: re-read this many days before the newest stored day and compare them.
    daily_overlap_days: int = Field(default=5, ge=0)
    # A stock with nothing stored yet gets only this many recent days from Yahoo; run `history` for the rest.
    daily_new_stock_days: int = Field(default=10, ge=1)
    # Stored close and Yahoo close further apart than this (in %) is recorded as an overlap mismatch.
    mismatch_tolerance_pct: float = Field(default=0.5, ge=0.0)
    equities: ExchangeEquities = Field(default_factory=ExchangeEquities)
    indices: list[IndiaIndexEntry] = Field(default_factory=list)


class GoldConfig(BaseModel):
    """Spot gold in US dollars per troy ounce (ADR-022). Spot only: never futures or gold funds."""
    enabled: bool = True
    # IBKR's London spot gold: a commodity contract (secType CMDTY) on SMART, priced as the midpoint
    # of bid and ask (IBKR keeps no trade prices for it).
    ib_symbol: str = "XAUUSD"
    # API client id for this job (sync 1101, probes 1102, widgets 1103).
    ib_client_id: int = 1104
    history_start_year: int = Field(default=1990, ge=1970)
    # Backup when IBKR does not answer at night: a free spot price (no key), stored as a close-only
    # stand-in for the day that just ended and replaced once IBKR has that day.
    backup_url: str = "https://api.gold-api.com/price/XAU"
    # Gold before IBKR's first day (ADR-024): Stooq's daily XAUUSD, downloaded by hand in a browser
    # (Stooq blocks scripts) into this git-ignored file, loaded with `python -m data_sync.markets import-stooq`.
    stooq_file: str = "data/manual/stooq_xauusd_d.csv"
    stooq_start: date = date(1970, 1, 1)   # Stooq is quarterly before 1970


class UsdInrConfig(BaseModel):
    """US dollar to Indian rupee: rupees for one dollar (ADR-022)."""
    enabled: bool = True
    # History and confirmation: the US Federal Reserve's daily rate (noon in New York), published weekly
    # with a few days' delay, through FRED (no key).
    fred_series: str = "DEXINUS"
    fred_url: str = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}"
    # Newest days until the Fed publishes them: Yahoo, then the European Central Bank's euro rates
    # (rupees per euro / dollars per euro). These days are stand-ins, replaced by the Fed's figure.
    yahoo: str = "INR=X"
    ecb_url: str = ("https://data-api.ecb.europa.eu/service/data/EXR/D.INR+USD.EUR.SP00.A"
                    "?startPeriod={start}&format=csvdata")


class MarketsConfig(BaseModel):
    """Gold and the dollar-rupee rate in the price catalog (python -m data_sync.markets, ADR-022)."""
    enabled: bool = False
    gold: GoldConfig = Field(default_factory=GoldConfig)
    usdinr: UsdInrConfig = Field(default_factory=UsdInrConfig)
    # Nightly: re-read this many days before the newest stored day and compare them.
    daily_overlap_days: int = Field(default=7, ge=0)
    # A stand-in and the main source's figure further apart than this (in %) is recorded as a mismatch.
    mismatch_tolerance_pct: float = Field(default=0.5, ge=0.0)
    user_agent: str = "finance-trading-app/1.0 (personal end-of-day price history)"


class SyncConfig(BaseModel):
    job_name: str = "nautilus_sync"
    tws: TwsConfig = Field(default_factory=TwsConfig)
    catalog: CatalogConfig = Field(default_factory=CatalogConfig)
    bars: BarsConfig = Field(default_factory=BarsConfig)
    pacing: PacingConfig = Field(default_factory=PacingConfig)
    backfill: BackfillConfig = Field(default_factory=BackfillConfig)
    topup: TopUpConfig = Field(default_factory=TopUpConfig)
    gaps: GapsConfig = Field(default_factory=GapsConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    after_sync: AfterSyncConfig = Field(default_factory=AfterSyncConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    universe: UniverseConfig = Field(default_factory=UniverseConfig)
    india: IndiaConfig = Field(default_factory=IndiaConfig)
    markets: MarketsConfig = Field(default_factory=MarketsConfig)


def _apply_env_overrides(raw: dict) -> dict:
    tws = raw.setdefault("tws", {}) or {}
    if os.getenv("TWS_HOST"):
        tws["host"] = os.environ["TWS_HOST"]
    if os.getenv("TWS_PORT"):
        tws["port"] = int(os.environ["TWS_PORT"])
    if os.getenv("TWS_CLIENT_ID"):
        tws["client_id"] = int(os.environ["TWS_CLIENT_ID"])
    raw["tws"] = tws
    return raw


def load_sync_config(path: str | Path) -> SyncConfig:
    with Path(path).open("r", encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}
    return SyncConfig.model_validate(_apply_env_overrides(raw))


def repo_root() -> Path:
    """Repository root: this file lives at apps/trading/data_sync/config.py."""
    return Path(__file__).resolve().parents[3]


def default_config_path() -> Path:
    return repo_root() / "config" / "nautilus_sync.yaml"


def resolve_path(root: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else root / path

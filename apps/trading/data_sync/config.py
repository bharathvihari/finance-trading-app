"""Configuration model for the Nautilus IBKR sync (config/nautilus_sync.yaml)."""
from __future__ import annotations

import os
import re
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

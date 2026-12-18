from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# This file is apps/api/app/core/config.py
REPO_ROOT = Path(__file__).resolve().parents[4]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "finance-trading-app-api"
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    redis_host: str = "localhost"
    redis_port: int = 6379

    # --- Price bars: NautilusTrader data catalog, written by apps/trading/data_sync ---
    # Relative paths are resolved against the repository root.
    nautilus_catalog_path: str = "data/nautilus_catalog"
    nautilus_sync_config: str = "config/nautilus_sync.yaml"

    # --- Postgres (app data: users, dashboards, portfolios, events, metrics) ---
    postgres_enabled: bool = False
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432
    postgres_db: str = "trading_app"
    postgres_user: str = "trading_user"
    postgres_password: str = "trading_pass"
    postgres_schema: str = "market_data"

    # --- Auth / JWT ---
    jwt_secret_key: str = "change-me-in-production"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 43_200   # 30 days — long-lived for a personal app

    # --- Cache (Redis) ---
    cache_enabled: bool = True

    # --- FINOS Workspace data backend (app/api/routes/workspace.py) ---
    # When set, requests must send it in the X-Workspace-Key header.
    workspace_backend_key: str = ""

    # --- Trade history import (ADR-018, docs/portfolio-import.md). Tokens are never logged. ---
    ibkr_flex_token: str = ""
    ibkr_flex_query_id: str = ""
    # Trading App user the nightly IBKR import files trades under (same email as the FINOS sign-in).
    portfolio_owner_email: str = ""
    # Free live-price sources between IBKR and Yahoo (ADR-021). Each is used only when its keys are set.
    alpaca_api_key_id: str = ""          # Alpaca free plan (US stocks, IEX feed)
    alpaca_api_secret_key: str = ""
    finnhub_api_key: str = ""            # Finnhub free plan (US stocks)
    live_prices_sheet_id: str = ""       # Google Sheet for GOOGLEFINANCE prices (US and Indian)
    google_sheets_key_file: str = ""     # service account key file; the sheet is shared with it as Editor

    @field_validator("nautilus_catalog_path", "nautilus_sync_config")
    @classmethod
    def _from_repo_root(cls, value: str) -> str:
        path = Path(value)
        return str(path if path.is_absolute() else REPO_ROOT / path)


settings = Settings()

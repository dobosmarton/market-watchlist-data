"""Runtime settings, read from environment variables (prefix ``WL_``) and ``.env``."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WL_", env_file=".env", extra="ignore")

    data_dir: Path = Path("data")
    export_dir: Path = Path("exports")
    watchlist_path: Path = Path("watchlist.yaml")
    manual_dir: Path = Path("financials")
    research_dir: Path = Path("research")  # our notes per company (research/<slug>.yaml)
    trades_path: Path = Path("trades.yaml")  # our own share trades (see trades.example.yaml)
    industries_dir: Path = Path("industries")  # industry files (industries/<key>.yaml)
    storage: Literal["duckdb", "ducklake"] = "duckdb"

    sec_user_agent: str = Field(
        default="watchlist-data contact@example.com",
        description="SEC fair-access policy: identify the client with a name and email.",
    )
    twelvedata_api_key: SecretStr | None = None

    http_timeout_s: float = 30.0
    price_history_days: int = 400
    valuation_history_years: int = 10  # monthly closes and FX rates behind the multiples' history
    benchmark_refresh_days: int = 30  # the aggregated industry averages change once a year
    # averages older than this after a fetch: the new year's file did not come, so say so
    benchmark_max_age_days: int = 400
    # what the track record measures a verdict against, beside its peers: a world equity
    # index fund in EUR that reinvests its dividends (iShares Core MSCI World, Amsterdam)
    benchmark_index: str = "IWDA.AS"
    filings_history_days: int = 365  # SEC filings and insider trades

    @property
    def db_path(self) -> Path:
        return self.data_dir / "watchlist.duckdb"

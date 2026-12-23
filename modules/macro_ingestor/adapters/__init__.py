"""Adapter registry for pluggable zero-fee macro/market data sources."""

from __future__ import annotations

from modules.core_store import AppConfig
from modules.market_ingestor.client import YahooChartClient

from ..http_client import HttpFetcher, load_macro_env
from .base import SeriesAdapter, compute_estimated_vintage
from .eia_v2 import EiaV2Adapter
from .fred_api import FredApiAdapter
from .fred_csv import FredCsvAdapter
from .treasury_fiscal import TreasuryFiscalAdapter
from .yahoo_chart import YahooChartAdapter


def build_default_adapters(
    config: AppConfig,
    *,
    http_fetcher: HttpFetcher | None = None,
    yahoo_client: YahooChartClient | None = None,
) -> dict[str, SeriesAdapter]:
    """Instantiate default adapter map using .env + process environment credentials."""
    env = load_macro_env(config)
    fred_key = env.get("FRED_API_KEY")
    eia_key = env.get("EIA_API_KEY")
    known_secrets = tuple(s for s in (fred_key, eia_key) if s)
    fetcher = http_fetcher or HttpFetcher(min_interval_sec=0.6, secrets=known_secrets)
    adapters: list[SeriesAdapter] = [
        FredApiAdapter(fred_key, http_fetcher=fetcher),
        FredCsvAdapter(http_fetcher=fetcher),
        EiaV2Adapter(eia_key, http_fetcher=fetcher),
        TreasuryFiscalAdapter(http_fetcher=fetcher),
        YahooChartAdapter(client=yahoo_client),
    ]
    return {a.provider_id: a for a in adapters}


__all__ = [
    "EiaV2Adapter",
    "FredApiAdapter",
    "FredCsvAdapter",
    "SeriesAdapter",
    "TreasuryFiscalAdapter",
    "YahooChartAdapter",
    "build_default_adapters",
    "compute_estimated_vintage",
]

"""L2 read-only 3-pane Cycle Cockpit projection layer (RFC-012)."""

from .ohlcv import (
    CockpitError,
    CockpitNotFoundError,
    aggregate_ohlcv_bars,
    load_equity_daily_bars,
    load_macro_series_points,
)
from .projection import build_cockpit_catalog, build_cockpit_series

__all__ = [
    "CockpitError",
    "CockpitNotFoundError",
    "aggregate_ohlcv_bars",
    "build_cockpit_catalog",
    "build_cockpit_series",
    "load_equity_daily_bars",
    "load_macro_series_points",
]

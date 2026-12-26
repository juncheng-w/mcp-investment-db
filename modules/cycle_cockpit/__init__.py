"""L2 read-only 3-pane Cycle Cockpit projection layer (RFC-012 / RFC-013)."""

from .ohlcv import (
    CockpitError,
    CockpitNotFoundError,
    aggregate_ohlcv_bars,
    load_equity_daily_bars,
    load_macro_series_points,
)
from .overlays import (
    CockpitOverlayProvider,
    CockpitOverlayRegistry,
    LocalJsonOverlayProvider,
    default_overlay_registry,
    empty_overlays_payload,
    validate_and_filter_overlays,
)
from .projection import build_cockpit_catalog, build_cockpit_series

__all__ = [
    "CockpitError",
    "CockpitNotFoundError",
    "CockpitOverlayProvider",
    "CockpitOverlayRegistry",
    "LocalJsonOverlayProvider",
    "aggregate_ohlcv_bars",
    "build_cockpit_catalog",
    "build_cockpit_series",
    "default_overlay_registry",
    "empty_overlays_payload",
    "load_equity_daily_bars",
    "load_macro_series_points",
    "validate_and_filter_overlays",
]

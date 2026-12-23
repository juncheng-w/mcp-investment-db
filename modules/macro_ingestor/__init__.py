"""L0 pluggable zero-fee macro/energy/credit/index series ingestor."""

from .models import (
    AdapterFetchError,
    FetchResult,
    MacroIngestError,
    ProviderSpec,
    ProviderUnavailableError,
    RawObservation,
    SeriesDefinition,
    validate_series_key,
)
from .registry import compute_derived_observations, list_canonical_ids, load_catalog
from .schema import (
    MACRO_DB_FILENAME,
    init_macro_db,
    query_latest_series_observation,
    query_series_history,
    resolve_macro_db_path,
)
from .sync import diagnose_sources, import_raw_payload, sync_series

__all__ = [
    "MACRO_DB_FILENAME",
    "AdapterFetchError",
    "FetchResult",
    "MacroIngestError",
    "ProviderSpec",
    "ProviderUnavailableError",
    "RawObservation",
    "SeriesDefinition",
    "compute_derived_observations",
    "diagnose_sources",
    "import_raw_payload",
    "init_macro_db",
    "list_canonical_ids",
    "load_catalog",
    "query_latest_series_observation",
    "query_series_history",
    "resolve_macro_db_path",
    "sync_series",
    "validate_series_key",
]

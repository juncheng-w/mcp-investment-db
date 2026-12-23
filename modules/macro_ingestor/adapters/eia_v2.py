"""Official U.S. EIA API v2 adapter (free API key)."""

from __future__ import annotations

import json
import urllib.parse
from typing import Any

from ..http_client import HttpFetcher
from ..models import AdapterFetchError, FetchResult, ProviderUnavailableError, RawObservation, parse_finite_float
from .base import compute_estimated_vintage

EIA_V2_BASE_URL = "https://api.eia.gov/v2"


def parse_eia_v2_payload(
    raw: bytes,
    *,
    series_code: str,
    as_of_date: str,
    release_lag_days: int,
    scrub_fn: Any | None = None,
) -> list[RawObservation]:
    """Parse official EIA API v2 JSON bytes into RawObservation rows (zero network)."""
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AdapterFetchError(f"EIA API returned invalid JSON for {series_code}: {exc}") from None

    rows = (payload.get("response") or {}).get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        err = payload.get("error") if isinstance(payload, dict) else "missing response.data"
        safe_err = scrub_fn(str(err)) if callable(scrub_fn) else str(err)
        raise AdapterFetchError(f"EIA API error for {series_code}: {safe_err}")

    observations: list[RawObservation] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        period = str(row.get("period") or "").strip()[:10]
        if len(period) == 7:  # monthly YYYY-MM
            period = f"{period}-01"
        val = parse_finite_float(row.get("value"))
        if not period or val is None or period > as_of_date[:10]:
            continue
        v_date = compute_estimated_vintage(period, release_lag_days, as_of_date)
        observations.append(
            RawObservation(
                obs_date=period,
                value=val,
                vintage_date=v_date,
                vintage_precision="estimated",
            )
        )

    if not observations:
        raise AdapterFetchError(f"EIA API returned zero valid observations for {series_code}")
    return observations


class EiaV2Adapter:
    """EIA Open Data API v2 adapter (e.g. weekly SPR stocks WCSSTUS1)."""

    provider_id = "eia_v2"
    requires_api_key = True

    def __init__(self, api_key: str | None, http_fetcher: HttpFetcher | None = None) -> None:
        cleaned = (api_key or "").strip()
        self._api_key = cleaned or None
        self._http = http_fetcher or HttpFetcher(min_interval_sec=0.6)

    def is_available(self) -> bool:
        return self._api_key is not None

    def fetch(
        self,
        vendor_ref: dict[str, Any],
        *,
        start_date: str | None,
        as_of_date: str,
        is_revised: bool,
        release_lag_days: int,
    ) -> FetchResult:
        if not self.is_available():
            raise ProviderUnavailableError("EIA_API_KEY is not configured")
        route = str(vendor_ref.get("route") or "").strip().strip("/")
        series_code = str(vendor_ref.get("series") or "").strip()
        frequency = str(vendor_ref.get("frequency") or "weekly").strip()
        if not route or not series_code:
            raise AdapterFetchError("eia_v2 requires ref.route and ref.series")

        assert self._api_key is not None
        params: list[tuple[str, str]] = [
            ("api_key", self._api_key),
            ("frequency", frequency),
            ("data[0]", "value"),
            ("facets[series][]", series_code),
            ("sort[0][column]", "period"),
            ("sort[0][direction]", "asc"),
            ("length", "5000"),
        ]
        if start_date:
            params.append(("start", start_date[:10]))
        params.append(("end", as_of_date[:10]))

        url = f"{EIA_V2_BASE_URL}/{route}/data/?{urllib.parse.urlencode(params)}"
        raw = self._http.get_bytes(url, accept="application/json")
        observations = parse_eia_v2_payload(
            raw,
            series_code=series_code,
            as_of_date=as_of_date,
            release_lag_days=release_lag_days,
            scrub_fn=getattr(self._http, "scrub", None),
        )

        return FetchResult(
            provider_id=self.provider_id,
            source_ref=f"eia_v2:{route}:{series_code}",
            observations=observations,
            raw_bytes=raw,
            raw_ext="json",
            raw_meta={"route": route, "series": series_code, "frequency": frequency},
        )

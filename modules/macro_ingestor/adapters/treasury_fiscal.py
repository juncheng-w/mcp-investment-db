"""Keyless U.S. Treasury Fiscal Data API adapter (official JSON, no API key)."""

from __future__ import annotations

import json
import urllib.parse
from typing import Any

from ..http_client import HttpFetcher
from ..models import AdapterFetchError, FetchResult, RawObservation, parse_finite_float
from .base import compute_estimated_vintage

TREASURY_BASE_URL = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service"


class TreasuryFiscalAdapter:
    """Official U.S. Treasury Fiscal Data API adapter (zero key required)."""

    provider_id = "treasury_fiscal"
    requires_api_key = False

    def __init__(self, http_fetcher: HttpFetcher | None = None, *, max_pages: int = 5) -> None:
        self._http = http_fetcher or HttpFetcher(min_interval_sec=0.6)
        self._max_pages = max(1, int(max_pages))

    def is_available(self) -> bool:
        return True

    def fetch(
        self,
        vendor_ref: dict[str, Any],
        *,
        start_date: str | None,
        as_of_date: str,
        is_revised: bool,
        release_lag_days: int,
    ) -> FetchResult:
        endpoint = str(vendor_ref.get("endpoint") or "").strip().strip("/")
        date_field = str(vendor_ref.get("date_field") or "record_date").strip()
        value_field = str(vendor_ref.get("value_field") or "").strip()
        if not endpoint or not value_field:
            raise AdapterFetchError("treasury_fiscal requires ref.endpoint and ref.value_field")

        filters = [f"{date_field}:lte:{as_of_date[:10]}"]
        if start_date:
            filters.append(f"{date_field}:gte:{start_date[:10]}")
        filter_expr = ",".join(filters)

        observations: list[RawObservation] = []
        first_raw: bytes | None = None
        page_size = 1000

        for page_num in range(1, self._max_pages + 1):
            params = urllib.parse.urlencode(
                {
                    "filter": filter_expr,
                    "sort": f"-{date_field}",
                    "page[number]": str(page_num),
                    "page[size]": str(page_size),
                }
            )
            url = f"{TREASURY_BASE_URL}/{endpoint}?{params}"
            raw = self._http.get_bytes(url, accept="application/json")
            if first_raw is None:
                first_raw = raw
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise AdapterFetchError(f"Treasury API returned invalid JSON: {exc}") from None
            rows = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(rows, list):
                raise AdapterFetchError(f"Treasury API missing 'data' list for {endpoint}")
            for row in rows:
                if not isinstance(row, dict):
                    continue
                obs_date = str(row.get(date_field) or "").strip()[:10]
                val = parse_finite_float(row.get(value_field))
                if not obs_date or val is None:
                    continue
                v_date = (
                    obs_date
                    if release_lag_days == 0
                    else compute_estimated_vintage(obs_date, release_lag_days, as_of_date)
                )
                observations.append(
                    RawObservation(
                        obs_date=obs_date,
                        value=val,
                        vintage_date=v_date,
                        vintage_precision="exact" if release_lag_days == 0 else "estimated",
                    )
                )
            total_pages = int(((payload.get("meta") or {}).get("total-pages")) or 1)
            if page_num >= total_pages or len(rows) < page_size:
                break

        if not observations:
            raise AdapterFetchError(
                f"Treasury API returned zero valid observations for {endpoint}:{value_field}"
            )

        observations.sort(key=lambda o: o.obs_date)
        return FetchResult(
            provider_id=self.provider_id,
            source_ref=f"treasury_fiscal:{endpoint}:{value_field}",
            observations=observations,
            raw_bytes=first_raw,
            raw_ext="json",
            raw_meta={"endpoint": endpoint, "value_field": value_field},
        )

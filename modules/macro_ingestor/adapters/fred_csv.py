"""Keyless FRED graph CSV fallback adapter (no API key required, throttled)."""

from __future__ import annotations

import csv
import io
import urllib.parse
from typing import Any

from ..http_client import HttpFetcher
from ..models import AdapterFetchError, FetchResult, RawObservation, parse_finite_float
from .base import compute_estimated_vintage

FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"


class FredCsvAdapter:
    """Zero-key fallback using FRED web graph CSV export (throttled >= 1.5s)."""

    provider_id = "fred_csv"
    requires_api_key = False

    def __init__(self, http_fetcher: HttpFetcher | None = None) -> None:
        self._http = http_fetcher or HttpFetcher(min_interval_sec=1.5)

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
        series_id = str(vendor_ref.get("series_id") or "").strip().upper()
        if not series_id:
            raise AdapterFetchError("fred_csv requires ref.series_id")
        params: dict[str, str] = {"id": series_id}
        if start_date:
            params["cosd"] = start_date[:10]
        params["coed"] = as_of_date[:10]
        url = f"{FRED_CSV_URL}?{urllib.parse.urlencode(params)}"
        raw = self._http.get_bytes(url, accept="text/csv,text/plain,*/*", min_interval_sec=1.5)

        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise AdapterFetchError(f"FRED CSV decode failed for {series_id}: {exc}") from None

        reader = csv.reader(io.StringIO(text))
        header = next(reader, None)
        if not header or len(header) < 2:
            raise AdapterFetchError(f"FRED CSV missing header for {series_id}")
        first_col = header[0].strip().lower()
        if first_col not in ("observation_date", "date"):
            raise AdapterFetchError(f"FRED CSV unexpected header {header!r} for {series_id}")

        observations: list[RawObservation] = []
        for row in reader:
            if len(row) < 2:
                continue
            obs_date = row[0].strip()[:10]
            if not obs_date or obs_date > as_of_date[:10]:
                continue
            val = parse_finite_float(row[1])
            if val is None:
                continue
            v_date = (
                obs_date
                if (not is_revised and release_lag_days == 0)
                else compute_estimated_vintage(obs_date, release_lag_days, as_of_date)
            )
            observations.append(
                RawObservation(
                    obs_date=obs_date,
                    value=val,
                    vintage_date=v_date,
                    vintage_precision="estimated",
                )
            )

        if not observations:
            raise AdapterFetchError(f"FRED CSV returned zero valid observations for {series_id}")

        return FetchResult(
            provider_id=self.provider_id,
            source_ref=f"fred_csv:{series_id}",
            observations=observations,
            raw_bytes=raw,
            raw_ext="csv",
            raw_meta={"series_id": series_id},
        )

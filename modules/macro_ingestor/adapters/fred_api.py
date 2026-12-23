"""Official FRED REST API adapter with ALFRED bitemporal vintage support (free key)."""

from __future__ import annotations

import json
import urllib.parse
from datetime import date, timedelta
from typing import Any

from ..http_client import HttpFetcher
from ..models import AdapterFetchError, FetchResult, ProviderUnavailableError, RawObservation, parse_finite_float
from .base import compute_estimated_vintage

FRED_OBS_URL = "https://api.stlouisfed.org/fred/series/observations"


def _clamp_five_years_back(as_of_date: str, start_date: str | None) -> str:
    try:
        cap = date.fromisoformat(as_of_date[:10]) - timedelta(days=365 * 5)
        if start_date:
            req = date.fromisoformat(start_date[:10])
            return max(req, cap).isoformat()
        return cap.isoformat()
    except ValueError:
        return start_date or as_of_date[:10]


class FredApiAdapter:
    """FRED JSON API adapter (120 req/min free key + ALFRED realtime_start vintages)."""

    provider_id = "fred_api"
    requires_api_key = True

    def __init__(self, api_key: str | None, http_fetcher: HttpFetcher | None = None) -> None:
        cleaned = (api_key or "").strip()
        self._api_key = cleaned or None
        self._http = http_fetcher or HttpFetcher(min_interval_sec=0.6)

    def is_available(self) -> bool:
        return self._api_key is not None

    def _request_json(self, params: dict[str, str]) -> tuple[bytes, dict[str, Any]]:
        assert self._api_key is not None
        query = urllib.parse.urlencode({**params, "api_key": self._api_key})
        raw = self._http.get_bytes(f"{FRED_OBS_URL}?{query}", accept="application/json")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AdapterFetchError(f"FRED API returned invalid JSON: {exc}") from None
        if not isinstance(payload, dict) or "observations" not in payload:
            err_msg = payload.get("error_message") if isinstance(payload, dict) else "missing observations"
            safe_err = self._http.scrub(str(err_msg)) if hasattr(self._http, "scrub") else str(err_msg)
            raise AdapterFetchError(f"FRED API error payload: {safe_err}")
        return raw, payload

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
            raise ProviderUnavailableError("FRED_API_KEY is not configured")
        series_id = str(vendor_ref.get("series_id") or "").strip().upper()
        if not series_id:
            raise AdapterFetchError("fred_api requires ref.series_id")

        base_params: dict[str, str] = {
            "series_id": series_id,
            "file_type": "json",
            "observation_start": (start_date or "2016-01-01")[:10],
            "observation_end": as_of_date[:10],
        }

        precision = "exact"
        raw_bytes: bytes
        payload: dict[str, Any]
        used_realtime = False

        if is_revised:
            rt_params = {
                **base_params,
                "output_type": "1",
                "realtime_start": (start_date or "2016-01-01")[:10],
                "realtime_end": as_of_date[:10],
            }
            try:
                raw_bytes, payload = self._request_json(rt_params)
                used_realtime = True
            except AdapterFetchError as exc:
                if "HTTP 400" not in str(exc):
                    raise
                clamped = _clamp_five_years_back(as_of_date, start_date)
                try:
                    raw_bytes, payload = self._request_json({**rt_params, "realtime_start": clamped})
                    used_realtime = True
                except AdapterFetchError as exc2:
                    if "HTTP 400" not in str(exc2):
                        raise
                    raw_bytes, payload = self._request_json(base_params)
                    precision = "estimated"
        else:
            raw_bytes, payload = self._request_json(base_params)

        observations: list[RawObservation] = []
        for row in payload.get("observations") or []:
            if not isinstance(row, dict):
                continue
            obs_date = str(row.get("date") or "").strip()[:10]
            val = parse_finite_float(row.get("value"))
            if not obs_date or val is None:
                continue
            if used_realtime:
                raw_rt = str(row.get("realtime_start") or "").strip()[:10]
                if raw_rt:
                    v_date = raw_rt
                    v_prec = "exact"
                else:
                    v_date = compute_estimated_vintage(obs_date, release_lag_days, as_of_date)
                    v_prec = "estimated"
            elif not is_revised and release_lag_days == 0:
                v_date = obs_date
                v_prec = "exact"
            else:
                v_date = compute_estimated_vintage(obs_date, release_lag_days, as_of_date)
                v_prec = "estimated" if (is_revised or release_lag_days > 0) else precision
            if v_date > as_of_date[:10]:
                v_date = as_of_date[:10]
            observations.append(
                RawObservation(obs_date=obs_date, value=val, vintage_date=v_date, vintage_precision=v_prec)
            )

        if not observations:
            raise AdapterFetchError(f"FRED API returned zero valid observations for {series_id}")

        return FetchResult(
            provider_id=self.provider_id,
            source_ref=f"fred_api:{series_id}",
            observations=observations,
            raw_bytes=raw_bytes,
            raw_ext="json",
            raw_meta={"series_id": series_id, "used_realtime": used_realtime},
        )

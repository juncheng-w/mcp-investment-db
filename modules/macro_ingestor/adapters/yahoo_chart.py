"""Yahoo Finance v8 index/commodity adapter reusing locked market_ingestor.YahooChartClient."""

from __future__ import annotations

import json
from typing import Any

from modules.market_ingestor.client import MarketIngestError, YahooChartClient
from modules.virtual_clock.clock import ResearchClock, format_utc_iso

from ..models import AdapterFetchError, FetchResult, RawObservation, parse_finite_float


class YahooChartAdapter:
    """Reuses market_ingestor.YahooChartClient (preserves curl --http2 429 fallback)."""

    provider_id = "yahoo_v8"
    requires_api_key = False

    def __init__(self, client: YahooChartClient | None = None) -> None:
        self._client = client or YahooChartClient()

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
        symbol = str(vendor_ref.get("symbol") or "").strip()
        range_str = str(vendor_ref.get("range") or "10y").strip()
        if not symbol:
            raise AdapterFetchError("yahoo_v8 requires ref.symbol")

        try:
            source_url, raw_result = self._client.fetch_chart_raw(
                symbol, range_str=range_str, interval="1d"
            )
            fetched_at = format_utc_iso(ResearchClock.live().wall_now_utc())
            history_doc, _ = self._client.normalize_chart(
                symbol, source_url, raw_result, fetched_at
            )
        except MarketIngestError as exc:
            raise AdapterFetchError(f"Yahoo v8 fetch failed for {symbol}: {exc}") from None

        observations: list[RawObservation] = []
        for bar in history_doc.get("daily_bars") or []:
            obs_date = str(bar.get("date") or "").strip()[:10]
            if not obs_date or obs_date > as_of_date[:10]:
                continue
            if start_date and obs_date < start_date[:10]:
                continue
            val = parse_finite_float(bar.get("close"))
            if val is None:
                continue
            observations.append(
                RawObservation(
                    obs_date=obs_date,
                    value=val,
                    vintage_date=obs_date,
                    vintage_precision="exact",
                )
            )

        if not observations:
            raise AdapterFetchError(f"Yahoo v8 returned zero valid daily bars for {symbol}")

        raw_bytes = json.dumps(history_doc, ensure_ascii=False).encode("utf-8")
        return FetchResult(
            provider_id=self.provider_id,
            source_ref=f"yahoo_v8:{symbol}",
            observations=observations,
            raw_bytes=raw_bytes,
            raw_ext="json",
            raw_meta={"symbol": symbol, "range": range_str},
        )

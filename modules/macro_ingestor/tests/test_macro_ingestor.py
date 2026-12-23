"""Offline unit tests for modules.macro_ingestor (zero live network)."""

from __future__ import annotations

import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from modules.core_store import init_workspace, load_config
from modules.macro_ingestor import (
    AdapterFetchError,
    FetchResult,
    RawObservation,
    compute_derived_observations,
    diagnose_sources,
    init_macro_db,
    load_catalog,
    query_latest_series_observation,
    query_series_history,
    sync_series,
)
from modules.macro_ingestor.adapters import (
    EiaV2Adapter,
    FredApiAdapter,
    FredCsvAdapter,
    TreasuryFiscalAdapter,
    YahooChartAdapter,
)
from modules.macro_ingestor.http_client import HttpFetcher, scrub_url_secrets
from modules.macro_ingestor.models import SeriesDefinition
from modules.macro_ingestor.schema import _open_rw, insert_observations
from modules.virtual_clock import VirtualClockNetworkBlockedError
from modules.virtual_clock.clock import ResearchClock


class _TestClock(ResearchClock):
    """Test helper allowing write to temp workspace while fixing business as_of_date."""

    def __init__(self, as_of: str) -> None:
        super().__init__()
        self._fixed_as_of = as_of

    def as_of_date(self) -> str:
        return self._fixed_as_of


class _StubAdapter:
    def __init__(
        self,
        provider_id: str,
        *,
        available: bool = True,
        requires_api_key: bool = False,
        result: FetchResult | None = None,
        error: Exception | None = None,
    ) -> None:
        self.provider_id = provider_id
        self.requires_api_key = requires_api_key
        self._available = available
        self._result = result
        self._error = error
        self.calls = 0

    def is_available(self) -> bool:
        return self._available

    def fetch(self, vendor_ref, *, start_date, as_of_date, is_revised, release_lag_days):
        self.calls += 1
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


class TestMacroIngestor(unittest.TestCase):
    def _make_workspace(self, tmp: str):
        base = Path(tmp)
        repo_root = Path(__file__).resolve().parents[3]
        cfg = load_config(project_root=repo_root)
        scoped = cfg.__class__(
            **{
                **cfg.__dict__,
                "data_dir": base / "data",
                "raw_vault_dir": base / "data/01_raw_vault",
                "metrics_db_dir": base / "data/02_metrics_db",
                "metrics_db_path": base / "data/02_metrics_db/metrics.sqlite",
                "metrics_exports_dir": base / "data/02_metrics_db/exports",
                "curated_kb_dir": base / "data/03_curated_kb",
                "owner_notes_dir": base / "data/04_owner_notes",
                "mandates_dir": base / "data/04_owner_notes/mandates",
                "runs_dir": base / "runs",
            }
        )
        init_workspace(scoped)
        return scoped

    def test_secret_scrubbing(self) -> None:
        raw_url = "https://api.stlouisfed.org/fred/series/observations?series_id=DGS10&api_key=SUPER_SECRET_123&file_type=json"
        scrubbed = scrub_url_secrets(raw_url)
        self.assertNotIn("SUPER_SECRET_123", scrubbed)
        self.assertIn("api_key=***", scrubbed)

        raw_eia = "https://api.eia.gov/v2/petroleum/sum/sndw/data/?api_key=EIA_TOP_SECRET&length=10"
        self.assertNotIn("EIA_TOP_SECRET", scrub_url_secrets(raw_eia))

    def test_http_fetcher_scrubs_secrets_on_http_error(self) -> None:
        import gzip
        import io

        fetcher = HttpFetcher(max_retries=0, min_interval_sec=0.0, secrets=("MY_SECRET_KEY",))
        secret_url = "https://api.stlouisfed.org/fred/series/observations?api_key=MY_SECRET_KEY&series_id=DGS10"
        err = urllib.error.HTTPError(
            secret_url,
            403,
            "Forbidden",
            hdrs={},
            fp=io.BytesIO(b"bad key MY_SECRET_KEY at ?api_key=MY_SECRET_KEY"),
        )
        with mock.patch("modules.macro_ingestor.http_client._urlopen_with_proxy_fallback", side_effect=err):
            with self.assertRaises(AdapterFetchError) as ctx:
                fetcher.get_bytes(secret_url)
        self.assertNotIn("MY_SECRET_KEY", str(ctx.exception))
        self.assertIn("api_key=***", str(ctx.exception))

        # Gzip bomb / decompressed size cap
        small_fetcher = HttpFetcher(max_retries=0, min_interval_sec=0.0, max_bytes=1024)
        bomb = gzip.compress(b"A" * 5000)
        with self.assertRaises(AdapterFetchError) as ctx_bomb:
            small_fetcher._decompress(bomb, "gzip")
        self.assertIn("exceeded", str(ctx_bomb.exception).lower())

        # Regex stops before trailing delimiter ']'
        scrubbed_bracket = scrub_url_secrets("[https://api.example.com/?api_key=ABC123DEF]")
        self.assertEqual(scrubbed_bracket, "[https://api.example.com/?api_key=***]")

    def test_fallback_chain_unavailable_and_http_error_and_all_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_workspace(tmp)
            clk = _TestClock("2026-12-23")
            # 1) Primary unavailable (no key) -> auto-skips to secondary
            prim_unavail = _StubAdapter("fred_api", available=False, requires_api_key=True)
            sec_ok = _StubAdapter(
                "fred_csv",
                result=FetchResult(
                    provider_id="fred_csv",
                    source_ref="fred_csv:FYGFGDQ188S",
                    observations=[RawObservation("2026-07-01", 101.5, "2026-09-14", "estimated")],
                    raw_bytes=b"observation_date,FYGFGDQ188S\n2026-07-01,101.5\n",
                    raw_ext="csv",
                ),
            )
            rep = sync_series(
                cfg,
                series_ids=["macro.us_public_debt_to_gdp"],
                adapters={"fred_api": prim_unavail, "fred_csv": sec_ok},
                clock=clk,
            )
            self.assertEqual(rep["success"], 1)
            self.assertEqual(rep["fallbacks"], 1)
            self.assertEqual(prim_unavail.calls, 0)
            self.assertEqual(sec_ok.calls, 1)
            obs = query_latest_series_observation(cfg, "macro.us_public_debt_to_gdp", as_of_date="2026-12-23")
            self.assertIsNotNone(obs)
            self.assertAlmostEqual(obs["value"], 1.015, places=6)  # scale=0.01 applied
            self.assertEqual(obs["source_provider"], "fred_csv")

            # 2) Primary errors (HTTP 500) -> falls back to secondary
            prim_err = _StubAdapter(
                "yahoo_v8",
                available=True,
                requires_api_key=False,
                error=AdapterFetchError("HTTP 500 [https://query2.finance.yahoo.com/?api_key=TOPSECRET]"),
            )
            fred_api_ok = _StubAdapter(
                "fred_api",
                available=True,
                requires_api_key=True,
                result=FetchResult(
                    provider_id="fred_api",
                    source_ref="fred_api:VIXCLS",
                    observations=[RawObservation("2026-12-21", 17.5, "2026-12-22", "exact")],
                    raw_bytes=b"{}",
                    raw_ext="json",
                ),
            )
            rep2 = sync_series(
                cfg,
                series_ids=["index.vix"],
                adapters={"yahoo_v8": prim_err, "fred_api": fred_api_ok},
                clock=clk,
            )
            self.assertEqual(rep2["success"], 1)
            self.assertEqual(rep2["fallbacks"], 1)
            vix = query_latest_series_observation(cfg, "index.vix", as_of_date="2026-12-23")
            self.assertAlmostEqual(vix["value"], 17.5, places=4)
            self.assertEqual(vix["source_provider"], "fred_api")

            # 3) All fail -> explicit error status, never silent
            all_fail = sync_series(
                cfg,
                series_ids=["index.ndx"],
                adapters={"yahoo_v8": _StubAdapter("yahoo_v8", error=AdapterFetchError("HTTP 429"))},
                clock=clk,
            )
            self.assertEqual(all_fail["errors"], 1)
            self.assertEqual(all_fail["results"][0]["status"], "error")
            doc = diagnose_sources(
                cfg,
                adapters={"yahoo_v8": _StubAdapter("yahoo_v8", available=True)},
                clock=clk,
            )
            ndx_doc = [s for s in doc["series"] if s["canonical_id"] == "index.ndx"][0]
            self.assertEqual(ndx_doc["last_run_status"], "error")
            self.assertIn("429", ndx_doc["last_error"])

    def test_bitemporal_pot_strictness(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_workspace(tmp)
            db = init_macro_db(cfg, clock=_TestClock("2026-12-23"))
            conn = _open_rw(db)
            try:
                insert_observations(
                    conn,
                    "macro.us_core_pce_index",
                    "fred_api",
                    "fred_api:PCEPILFE",
                    [
                        RawObservation("2026-01-01", 120.0, "2026-02-27", "exact"),
                        RawObservation("2026-01-01", 121.2, "2026-05-01", "exact"),
                    ],
                    "2026-05-02T00:00:00Z",
                )
                conn.commit()
            finally:
                conn.close()

            # Before first release -> invisible
            self.assertIsNone(
                query_latest_series_observation(cfg, "macro.us_core_pce_index", as_of_date="2026-02-01")
            )
            # After initial release, before revision -> initial value
            early = query_latest_series_observation(cfg, "macro.us_core_pce_index", as_of_date="2026-03-15")
            self.assertEqual(early["value"], 120.0)
            self.assertEqual(early["vintage_date"], "2026-02-27")
            # After revision -> revised value
            late = query_latest_series_observation(cfg, "macro.us_core_pce_index", as_of_date="2026-06-01")
            self.assertEqual(late["value"], 121.2)
            self.assertEqual(late["vintage_date"], "2026-05-01")
            hist = query_series_history(cfg, "macro.us_core_pce_index", as_of_date="2026-06-01", limit=5)
            self.assertEqual(len(hist), 1)
            self.assertEqual(hist[0]["value"], 121.2)

    def test_derived_yoy_and_ratio_math_and_missing_zero_guards(self) -> None:
        yoy_def = SeriesDefinition(
            canonical_id="macro.us_core_pce_yoy",
            title="t",
            category="macro",
            unit="ratio",
            frequency="monthly",
            freshness_days=60,
            derived={"kind": "yoy_pct", "source": "macro.us_core_pce_index", "lag_months": 12},
        )
        yoy_obs = compute_derived_observations(
            yoy_def,
            {
                "macro.us_core_pce_index": [
                    RawObservation("2025-10-01", 100.0, "2025-11-28", "exact"),
                    RawObservation("2025-10-01", 101.0, "2027-01-15", "exact"),  # prior-year revision!
                    RawObservation("2026-10-01", 103.3, "2026-11-27", "exact"),
                    RawObservation("2026-11-01", 104.0, "2026-12-20", "exact"),  # no 2025-11 -> skipped
                ]
            },
        )
        self.assertEqual(len(yoy_obs), 2)
        self.assertEqual(yoy_obs[0].obs_date, "2026-10-01")
        self.assertEqual(yoy_obs[0].vintage_date, "2026-11-27")
        self.assertAlmostEqual(yoy_obs[0].value, 0.033, places=6)
        self.assertEqual(yoy_obs[0].vintage_precision, "derived")
        # Prior-year denominator revision produces new derived vintage
        self.assertEqual(yoy_obs[1].vintage_date, "2027-01-15")
        self.assertAlmostEqual(yoy_obs[1].value, (103.3 / 101.0) - 1.0, places=6)

        ratio_def = SeriesDefinition(
            canonical_id="macro.us_long_term_unemp_share",
            title="t",
            category="macro",
            unit="ratio",
            frequency="monthly",
            freshness_days=45,
            derived={
                "kind": "ratio",
                "numerator": "macro.us_unemp_27w_plus",
                "denominator": "macro.us_unemp_total",
            },
        )
        r_obs = compute_derived_observations(
            ratio_def,
            {
                "macro.us_unemp_27w_plus": [
                    RawObservation("2026-10-01", 1400.0, "2026-11-06", "exact"),
                    RawObservation("2026-11-01", 1500.0, "2026-12-04", "exact"),
                ],
                "macro.us_unemp_total": [
                    RawObservation("2026-10-01", 5000.0, "2026-11-06", "exact"),
                    RawObservation("2026-11-01", 0.0, "2026-12-04", "exact"),  # div-by-zero skipped
                ],
            },
        )
        self.assertEqual(len(r_obs), 1)
        self.assertAlmostEqual(r_obs[0].value, 0.28, places=6)

    def test_virtual_clock_blocks_live_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_workspace(tmp)
            vclock = ResearchClock(virtual_now_utc="2026-06-01", sandbox_id="test_sb")
            with self.assertRaises(VirtualClockNetworkBlockedError):
                sync_series(cfg, series_ids=["index.ndx"], clock=vclock)

    def test_all_five_adapters_parse_and_skip_missing_markers(self) -> None:
        # 1) FredApiAdapter
        fake_fred_json = json.dumps(
            {
                "observations": [
                    {"date": "2026-10-01", "value": ".", "realtime_start": "2026-11-01"},
                    {"date": "2026-11-01", "value": "4.25", "realtime_start": "2026-11-02"},
                ]
            }
        ).encode("utf-8")
        http_fred = mock.Mock()
        http_fred.get_bytes.return_value = fake_fred_json
        res_fa = FredApiAdapter("SECRET_FRED", http_fetcher=http_fred).fetch(
            {"series_id": "DGS10"},
            start_date="2026-10-01",
            as_of_date="2026-12-23",
            is_revised=False,
            release_lag_days=1,
        )
        self.assertEqual(len(res_fa.observations), 1)
        self.assertEqual(res_fa.observations[0].value, 4.25)
        self.assertNotIn("SECRET_FRED", res_fa.source_ref)

        # 2) FredCsvAdapter
        http_csv = mock.Mock()
        http_csv.get_bytes.return_value = b"observation_date,DGS10\n2026-12-01,.\n2026-12-02,4.10\n"
        res_fc = FredCsvAdapter(http_fetcher=http_csv).fetch(
            {"series_id": "DGS10"},
            start_date="2026-12-01",
            as_of_date="2026-12-23",
            is_revised=False,
            release_lag_days=1,
        )
        self.assertEqual(len(res_fc.observations), 1)
        self.assertEqual(res_fc.observations[0].value, 4.10)

        # 3) EiaV2Adapter
        http_eia = mock.Mock()
        http_eia.get_bytes.return_value = json.dumps(
            {
                "response": {
                    "data": [
                        {"period": "2026-12-04", "value": None},
                        {"period": "2026-12-11", "value": "263100"},
                    ]
                }
            }
        ).encode("utf-8")
        res_eia = EiaV2Adapter("SECRET_EIA", http_fetcher=http_eia).fetch(
            {"route": "petroleum/sum/sndw", "series": "WCSSTUS1", "frequency": "weekly"},
            start_date="2026-12-01",
            as_of_date="2026-12-23",
            is_revised=False,
            release_lag_days=5,
        )
        self.assertEqual(len(res_eia.observations), 1)
        self.assertEqual(res_eia.observations[0].value, 263100.0)
        self.assertNotIn("SECRET_EIA", res_eia.source_ref)

        # 4) TreasuryFiscalAdapter
        http_tr = mock.Mock()
        http_tr.get_bytes.return_value = json.dumps(
            {
                "data": [
                    {"record_date": "2026-12-22", "tot_pub_debt_out_amt": "38123456789012.34"},
                    {"record_date": "2026-12-21", "tot_pub_debt_out_amt": "null"},
                ],
                "meta": {"total-pages": 1},
            }
        ).encode("utf-8")
        res_tr = TreasuryFiscalAdapter(http_fetcher=http_tr).fetch(
            {"endpoint": "v2/accounting/od/debt_to_penny", "value_field": "tot_pub_debt_out_amt"},
            start_date="2026-12-01",
            as_of_date="2026-12-23",
            is_revised=False,
            release_lag_days=1,
        )
        self.assertEqual(len(res_tr.observations), 1)
        self.assertAlmostEqual(res_tr.observations[0].value, 38123456789012.34, places=2)

        # 5) YahooChartAdapter (mocking locked YahooChartClient)
        fake_yahoo = mock.Mock()
        fake_yahoo.fetch_chart_raw.return_value = ("https://yahoo.example", {"chart": {}})
        fake_yahoo.normalize_chart.return_value = (
            {
                "daily_bars": [
                    {"date": "2026-12-21", "close": None},
                    {"date": "2026-12-22", "close": 21500.5},
                ]
            },
            {},
        )
        res_yh = YahooChartAdapter(client=fake_yahoo).fetch(
            {"symbol": "^NDX", "range": "10y"},
            start_date="2026-12-01",
            as_of_date="2026-12-23",
            is_revised=False,
            release_lag_days=0,
        )
        self.assertEqual(len(res_yh.observations), 1)
        self.assertEqual(res_yh.observations[0].value, 21500.5)

    def test_insert_idempotency_and_provider_preference_no_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_workspace(tmp)
            db = init_macro_db(cfg, clock=_TestClock("2026-12-23"))
            conn = _open_rw(db)
            try:
                rows = [RawObservation("2026-12-11", 263.1, "2026-12-16", "estimated")]
                c1 = insert_observations(conn, "energy.us_spr_stocks", "eia_v2", "eia_v2:x", rows, "2026-12-17T00:00:00Z")
                c2 = insert_observations(conn, "energy.us_spr_stocks", "eia_v2", "eia_v2:x", rows, "2026-12-18T00:00:00Z")
                self.assertEqual(c1, 1)
                self.assertEqual(c2, 0)
                # Insert >24 newer vintages from fallback provider; preferred provider must NOT be truncated out
                fb_rows = [
                    RawObservation("2026-12-11", 260.0 + i * 0.1, f"2026-12-{17 + (i % 10):02d}", "estimated")
                    for i in range(30)
                ]
                insert_observations(conn, "energy.us_spr_stocks", "fred_csv", "fred_csv:x", fb_rows, "2026-12-20T00:00:00Z")
                conn.commit()
            finally:
                conn.close()
            picked = query_latest_series_observation(
                cfg,
                "energy.us_spr_stocks",
                as_of_date="2026-12-30",
                preferred_providers=["eia_v2", "fred_csv"],
            )
            self.assertIsNotNone(picked)
            self.assertEqual(picked["source_provider"], "eia_v2")
            self.assertAlmostEqual(picked["value"], 263.1, places=4)

    def test_import_raw_payload_eia_and_manual_json(self) -> None:
        from modules.macro_ingestor import MacroIngestError
        from modules.macro_ingestor.sync import import_raw_payload

        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_workspace(tmp)
            clk = _TestClock("2026-12-23")
            raw_eia = json.dumps(
                {
                    "response": {
                        "data": [
                            {"period": "2026-12-04", "value": "264500"},
                            {"period": "2026-12-11", "value": "263100"},
                        ]
                    }
                }
            ).encode("utf-8")
            rep1 = import_raw_payload(
                cfg,
                canonical_id="energy.us_spr_stocks",
                provider_id="eia_v2",
                raw_bytes=raw_eia,
                clock=clk,
            )
            self.assertEqual(rep1["rows_inserted"], 2)
            self.assertAlmostEqual(rep1["latest_value"], 263.1, places=4)
            # Re-importing identical payload inserts 0 rows (idempotent)
            rep2 = import_raw_payload(
                cfg,
                canonical_id="energy.us_spr_stocks",
                provider_id="eia_v2",
                raw_bytes=raw_eia,
                clock=clk,
            )
            self.assertEqual(rep2["rows_inserted"], 0)
            obs = query_latest_series_observation(cfg, "energy.us_spr_stocks", as_of_date="2026-12-23")
            self.assertIsNotNone(obs)
            self.assertAlmostEqual(obs["value"], 263.1, places=4)
            self.assertEqual(obs["source_provider"], "eia_v2")
            # Raw archive persisted
            archives = list((cfg.raw_vault_dir / "_macro" / "eia_v2").glob("*.json"))
            self.assertEqual(len(archives), 1)
            # Rejects derived target & bad provider
            with self.assertRaises(MacroIngestError):
                import_raw_payload(
                    cfg,
                    canonical_id="macro.us_core_pce_yoy",
                    provider_id="manual_json",
                    raw_bytes=b"[]",
                    clock=clk,
                )
            with self.assertRaises(MacroIngestError):
                import_raw_payload(
                    cfg,
                    canonical_id="energy.us_spr_stocks",
                    provider_id="unknown_src",
                    raw_bytes=b"{}",
                    clock=clk,
                )

    def test_catalog_loads_validly(self) -> None:
        cat = load_catalog()
        self.assertIn("energy.us_spr_stocks", cat)
        self.assertIn("macro.us_core_pce_yoy", cat)
        self.assertTrue(cat["macro.us_core_pce_yoy"].is_derived)
        self.assertEqual(cat["energy.us_spr_stocks"].providers[0].provider, "eia_v2")


if __name__ == "__main__":
    unittest.main()

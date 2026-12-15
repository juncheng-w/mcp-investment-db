"""market_ingestor 单元测试：覆盖行情归一化、缺失值保留、手工电话会入库与异常边界。"""

from __future__ import annotations

import gzip
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from modules.core_store import (
    get_db_connection,
    init_workspace,
    load_config,
    load_manifest,
)
from modules.market_ingestor import (
    MarketIngestError,
    YahooChartClient,
    ingest_market_ticker,
    register_manual_transcript,
)
from modules.market_ingestor.client import to_yahoo_symbol

REPO_ROOT = Path(__file__).resolve().parents[3]


class _FakeYahooClient(YahooChartClient):
    def __init__(self, *, payload: dict | None = None, error: Exception | None = None) -> None:
        super().__init__(min_interval_sec=0.0, max_retries=0)
        self._payload = payload
        self._error = error

    def fetch_chart_raw(self, ticker: str, *, range_str: str = "10y", interval: str = "1d"):
        if self._error is not None:
            raise self._error
        assert self._payload is not None
        return f"https://query1.finance.yahoo.com/v8/finance/chart/{to_yahoo_symbol(ticker)}", self._payload


class MarketIngestorTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="harness_market_ingestor_test_"))
        shutil.copytree(REPO_ROOT / "contracts", self.tmp_dir / "contracts")
        self._env_patch = mock.patch.dict(os.environ, {}, clear=True)
        self._env_patch.start()
        self.config = load_config(project_root=self.tmp_dir)
        init_workspace(self.config)

    def tearDown(self) -> None:
        self._env_patch.stop()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # --- 正常路径测试 ---

    def test_ingest_market_ticker_normalizes_bars_and_preserves_nulls(self) -> None:
        sample_result = {
            "meta": {
                "currency": "USD",
                "exchangeName": "NYSE",
                "regularMarketPrice": 430.51,
                "regularMarketTime": 1796936400,  # 2026-12-10 UTC
                "chartPreviousClose": 428.0,
                "fiftyTwoWeekHigh": 450.0,
                "fiftyTwoWeekLow": 320.0,
            },
            "timestamp": [1796763600, 1796850000, 1796936400],
            "indicators": {
                "quote": [
                    {
                        "open": [425.0, None, 429.0],
                        "high": [430.0, None, 432.0],
                        "low": [424.0, None, 428.0],
                        "close": [428.0, None, 430.51],  # 中间一天收盘价缺失应跳过，不填 0
                        "volume": [1000000, None, None],  # 成交量缺失应保留 None，不填 0
                    }
                ],
                "adjclose": [{"adjclose": [428.0, None, 430.51]}],
            },
            "events": {
                "dividends": {"1": {"date": 1796763600, "amount": 0.59}},
                "splits": {},
            },
        }

        res = ingest_market_ticker(self.config, "V", client=_FakeYahooClient(payload=sample_result))
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["price"], 430.51)
        self.assertEqual(res["trading_days"], 2)
        self.assertEqual(res["dividends_count"], 1)

        hist = json.loads(Path(res["history_path"]).read_text(encoding="utf-8"))
        self.assertIsNone(hist["daily_bars"][1]["volume"])  # 严格保留 None，不静默填 0

        manifest = load_manifest(self.config, "V")
        doc_types = {a["doc_type"] for a in manifest["artifacts"]}
        self.assertIn("market_quote_history", doc_types)
        self.assertIn("market_snapshot", doc_types)

    def test_register_manual_transcript_and_symbol_mapping(self) -> None:
        self.assertEqual(to_yahoo_symbol("BRK.B"), "BRK-B")

        src = self.tmp_dir / "mu_q4_call.txt"
        src.write_text(
            "CEO: HBM demand remains strong and wafer starts remain disciplined across FY2027.",
            encoding="utf-8",
        )
        res = register_manual_transcript(
            self.config,
            "MU",
            src,
            fiscal_period="FY2026Q4",
            period_end_date="2026-09-03",
            call_date="2026-09-25",
            source_note="IR webcast transcript",
        )
        self.assertEqual(res["status"], "ok")
        saved = Path(res["target_path"]).read_text(encoding="utf-8")
        self.assertIn("=== MANUAL TRANSCRIPT METADATA ===", saved)
        self.assertIn("HBM demand remains strong", saved)

        manifest = load_manifest(self.config, "MU")
        self.assertEqual(manifest["artifacts"][0]["doc_type"], "manual_transcript")
        self.assertEqual(manifest["artifacts"][0]["source"], "manual")

    # --- 边界与异常场景测试 ---

    def test_failed_fetch_logs_failed_pipeline_run(self) -> None:
        fake = _FakeYahooClient(error=MarketIngestError("Symbol not found"))
        with self.assertRaises(MarketIngestError):
            ingest_market_ticker(self.config, "BADTICK", client=fake)

        conn = get_db_connection(self.config)
        try:
            row = conn.execute(
                "SELECT status, message FROM pipeline_runs WHERE ticker = 'BADTICK'"
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(row["status"], "failed")
        self.assertIn("Symbol not found", row["message"])

    def test_invalid_manual_transcript_fails_loudly(self) -> None:
        short_file = self.tmp_dir / "short.txt"
        short_file.write_text("too short", encoding="utf-8")

        # 过短内容拒绝入库
        with self.assertRaises(MarketIngestError):
            register_manual_transcript(self.config, "MU", short_file, fiscal_period="FY2026Q4")

        # 非法财季格式拒绝入库
        with self.assertRaises(MarketIngestError):
            register_manual_transcript(self.config, "MU", short_file, fiscal_period="2026-Q4")

    def test_yahoo_client_retries_429_and_decompresses_gzip(self) -> None:
        client = YahooChartClient(min_interval_sec=0.0, max_retries=2, backoff_base_sec=0.01)
        payload = gzip.compress(
            json.dumps({"chart": {"result": [{"meta": {"regularMarketPrice": 100.0}}], "error": None}}).encode(
                "utf-8"
            )
        )

        class _FakeResp:
            headers = {"Content-Encoding": "gzip"}

            def read(self) -> bytes:
                return payload

            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *args: object) -> None:
                return None

        err_429 = urllib.error.HTTPError(
            "https://query1.finance.yahoo.com/v8/finance/chart/V",
            429,
            "Too Many Requests",
            {},
            io.BytesIO(b"rate limit"),
        )
        with mock.patch("urllib.request.urlopen", side_effect=[err_429, _FakeResp()]) as mocked:
            final_url, res = client.fetch_chart_raw("V")
            self.assertEqual(res["meta"]["regularMarketPrice"], 100.0)
            self.assertEqual(mocked.call_count, 2)
            # 首次走 query2，429 重试自动轮换至 query1，并带完整 Chrome UA
            first_req = mocked.call_args_list[0].args[0]
            second_req = mocked.call_args_list[1].args[0]
            self.assertIn("query2.finance.yahoo.com", first_req.full_url)
            self.assertIn("query1.finance.yahoo.com", second_req.full_url)
            self.assertIn("Chrome/", first_req.headers["User-agent"])
            self.assertIn("query1.finance.yahoo.com", final_url)

    def test_yahoo_client_falls_back_to_curl_http2_on_persistent_429(self) -> None:
        client = YahooChartClient(min_interval_sec=0.0, max_retries=0, backoff_base_sec=0.01)
        err_429 = urllib.error.HTTPError(
            "https://query2.finance.yahoo.com/v8/finance/chart/FFIV",
            429,
            "Too Many Requests",
            {},
            io.BytesIO(b"Edge: Too Many Requests"),
        )
        fake_body = json.dumps(
            {"chart": {"result": [{"meta": {"regularMarketPrice": 387.27}}], "error": None}}
        ).encode("utf-8")

        class _FakeProc:
            returncode = 0
            stdout = fake_body + b"\n200"

        with (
            mock.patch("urllib.request.urlopen", side_effect=err_429),
            mock.patch("shutil.which", return_value="/usr/bin/curl"),
            mock.patch("subprocess.run", return_value=_FakeProc()) as mocked_curl,
        ):
            url, res = client.fetch_chart_raw("FFIV")
            self.assertEqual(res["meta"]["regularMarketPrice"], 387.27)
            self.assertIn("query2.finance.yahoo.com", url)
            self.assertEqual(mocked_curl.call_count, 1)
            self.assertIn("--http2", mocked_curl.call_args.args[0])

    def test_range_str_validation_null_quote_nan_and_curl_business_error(self) -> None:
        # 1. Invalid range_str rejected before any write
        with self.assertRaises(MarketIngestError):
            ingest_market_ticker(self.config, "V", range_str="../evil", client=_FakeYahooClient(payload={}))

        # 2. NaN values become None (valid JSON), and quote: [None] raises MarketIngestError cleanly (not AttributeError)
        res = ingest_market_ticker(
            self.config,
            "V",
            client=_FakeYahooClient(
                payload={
                    "meta": {"currency": "USD", "regularMarketPrice": float("nan"), "fiftyTwoWeekHigh": float("inf")},
                    "timestamp": [1796936400],
                    "indicators": {
                        "quote": [{"open": [float("nan")], "close": [100.0]}],
                        "adjclose": [{"adjclose": [100.0]}],
                    },
                }
            ),
        )
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["price"], 100.0)
        snap_txt = Path(res["snapshot_path"]).read_text(encoding="utf-8")
        self.assertNotIn("NaN", snap_txt)
        self.assertNotIn("Infinity", snap_txt)

        with self.assertRaises(MarketIngestError):
            YahooChartClient.normalize_chart(
                "V",
                "https://example.com",
                {
                    "meta": {"currency": "USD", "regularMarketPrice": float("nan")},
                    "timestamp": [1796936400],
                    "indicators": {"quote": [None], "adjclose": [None]},
                },
                "2026-12-15T00:00:00Z",
            )

        # 3. curl --http2 returning HTTP 200 Yahoo business error propagates MarketIngestError instead of masking as 429
        client = YahooChartClient(min_interval_sec=0.0, max_retries=0, backoff_base_sec=0.01)
        err_429 = urllib.error.HTTPError(
            "https://query2.finance.yahoo.com/v8/finance/chart/DELIST",
            429,
            "Too Many Requests",
            {},
            io.BytesIO(b"429"),
        )
        delisted_body = json.dumps(
            {"chart": {"result": None, "error": {"code": "Not Found", "description": "No data found"}}}
        ).encode("utf-8")

        class _ProcErr:
            returncode = 0
            stdout = delisted_body + b"\n200"

        with (
            mock.patch("urllib.request.urlopen", side_effect=err_429),
            mock.patch("shutil.which", return_value="/usr/bin/curl"),
            mock.patch("subprocess.run", return_value=_ProcErr()),
        ):
            with self.assertRaises(MarketIngestError) as ctx:
                client.fetch_chart_raw("DELIST")
            self.assertIn("Yahoo 返回业务错误", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()

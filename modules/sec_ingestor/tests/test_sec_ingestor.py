"""sec_ingestor 单元测试：覆盖正常流程、幂等跳过、Inline-XBRL 清洗、Form 4 前缀剥离与异常边界。"""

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
    ConfigError,
    get_db_connection,
    init_workspace,
    load_config,
    load_manifest,
    seed_golden_samples,
)
from modules.sec_ingestor import (
    SecClient,
    SecHttpError,
    SecIngestError,
    extract_clean_text,
    ingest_ticker,
)
from modules.sec_ingestor.client import strip_xslt_prefix

REPO_ROOT = Path(__file__).resolve().parents[3]


class _FakeSecClient(SecClient):
    """隔离网络的确定性 SEC 客户端替身，用于单元测试。"""

    def __init__(self, *, fail_urls: set[str] | None = None) -> None:
        super().__init__("UnitTest unit@example.com", min_interval_sec=0.0, max_retries=0)
        self.fail_urls = fail_urls or set()
        self.requested_urls: list[str] = []

    def fetch_bytes(self, url: str) -> bytes:
        self.requested_urls.append(url)
        if url in self.fail_urls:
            raise SecHttpError(url, 404, "Not Found")

        if url.endswith("company_tickers.json"):
            return json.dumps(
                {
                    "0": {"cik_str": 723125, "ticker": "MU", "title": "MICRON TECHNOLOGY INC"},
                    "1": {"cik_str": 1015922, "ticker": "CHKP", "title": "CHECK POINT SOFTWARE"},
                    "2": {"cik_str": 1456346, "ticker": "FNV", "title": "FRANCO NEVADA CORP"},
                }
            ).encode("utf-8")

        if "submissions/CIK0001456346.json" in url:
            return json.dumps(
                {
                    "name": "FRANCO NEVADA Corp",
                    "sicDescription": "MINERAL ROYALTY TRADERS",
                    "exchanges": ["NYSE"],
                    "filings": {
                        "recent": {
                            "form": ["40-F", "6-K"],
                            "accessionNumber": [
                                "0001104659-26-032133",
                                "0001104659-26-135643",
                            ],
                            "filingDate": ["2026-03-19", "2026-12-08"],
                            "reportDate": ["2025-12-31", "2026-12-08"],
                            "primaryDocument": ["fnv-20251231x40f.htm", "fnv-20261208x6k.htm"],
                        }
                    },
                }
            ).encode("utf-8")

        if "companyfacts/CIK0001456346.json" in url:
            return json.dumps(
                {"cik": 1456346, "entityName": "FRANCO NEVADA Corp", "facts": {"ifrs-full": {}}}
            ).encode("utf-8")

        if "000110465926032133/index.json" in url:
            return json.dumps(
                {
                    "directory": {
                        "item": [
                            {"name": "fnv-20251231x40f.htm", "size": "510415"},
                            {"name": "fnv-20251231xex99d1.htm", "size": "4756250"},
                            {"name": "fnv-20251231xex99d2.htm", "size": "2868390"},
                            {"name": "fnv-20251231xex99d4.htm", "size": "12704"},
                        ]
                    }
                }
            ).encode("utf-8")

        if url.endswith("fnv-20251231x40f.htm"):
            return b"<html><body><p>Form 40-F Cover Page</p></body></html>"

        if url.endswith("fnv-20251231xex99d1.htm"):
            return b"<html><body><h1>Mineral Projects</h1><p>Annual Information Form royalty portfolio.</p></body></html>"

        if url.endswith("fnv-20251231xex99d2.htm"):
            return b"<html><body><h1>Consolidated Financial Statements</h1><p>Zero debt royalty cash flow.</p></body></html>"

        if url.endswith("fnv-20261208x6k.htm"):
            return b"<html><body><p>Kennecott silver stream acquisition.</p></body></html>"

        if "000110465926135643/index.json" in url:
            return json.dumps(
                {"directory": {"item": [{"name": "fnv-20261208x6k.htm"}]}}
            ).encode("utf-8")

        if "submissions/CIK0001015922.json" in url:
            return json.dumps(
                {
                    "name": "CHECK POINT SOFTWARE TECHNOLOGIES LTD",
                    "sicDescription": "SERVICES-PREPACKAGED SOFTWARE",
                    "exchanges": ["Nasdaq"],
                    "filings": {
                        "recent": {
                            "form": ["20-F", "6-K"],
                            "accessionNumber": [
                                "0001015922-26-000010",
                                "0001015922-26-000020",
                            ],
                            "filingDate": ["2026-03-17", "2026-10-28"],
                            "reportDate": ["2025-12-31", "2026-09-30"],
                            "primaryDocument": ["chkp-20f.htm", "chkp-6k.htm"],
                        }
                    },
                }
            ).encode("utf-8")

        if "companyfacts/CIK0001015922.json" in url:
            return json.dumps(
                {"cik": 1015922, "entityName": "CHECK POINT", "facts": {"us-gaap": {}}}
            ).encode("utf-8")

        if url.endswith("chkp-20f.htm"):
            return b"<html><body><h1>Item 4. Information on the Company</h1><p>Infinity platform.</p></body></html>"

        if url.endswith("chkp-6k.htm"):
            return b"<html><body><p>Form 6-K Cover</p></body></html>"

        if "000101592226000020/index.json" in url:
            return json.dumps(
                {"directory": {"item": [{"name": "chkp-6k.htm"}, {"name": "ex99_1.htm"}]}}
            ).encode("utf-8")

        if url.endswith("ex99_1.htm"):
            return b"<html><body><p>Q3 financial results press release</p></body></html>"

        if "submissions/CIK0000723125.json" in url:
            return json.dumps(
                {
                    "name": "MICRON TECHNOLOGY INC",
                    "sicDescription": "SEMICONDUCTORS & RELATED DEVICES",
                    "exchanges": ["Nasdaq"],
                    "filings": {
                        "recent": {
                            "form": ["10-K", "4", "8-K"],
                            "accessionNumber": [
                                "0000723125-25-000100",
                                "0000723125-26-000010",
                                "0000723125-26-000020",
                            ],
                            "filingDate": ["2025-10-04", "2026-01-15", "2026-01-20"],
                            "reportDate": ["2025-08-28", "2026-01-13", "2026-01-20"],
                            "primaryDocument": [
                                "mu-20250828.htm",
                                "xslF345X05/form4_raw.xml",
                                "mu-8k.htm",
                            ],
                        }
                    },
                }
            ).encode("utf-8")

        if "companyfacts/CIK0000723125.json" in url:
            return json.dumps(
                {"cik": 723125, "entityName": "MICRON TECHNOLOGY INC", "facts": {"us-gaap": {}}}
            ).encode("utf-8")

        if url.endswith("mu-20250828.htm"):
            html_doc = (
                "<html><head><style>.x{color:red}</style></head><body>"
                "<ix:hidden>HIDDEN_XBRL_GARBAGE</ix:hidden>"
                "<h1>Item 7. MD&amp;A</h1>"
                "<p>DRAM inventory normalized and CapEx disciplined.</p>"
                "<table><tr><td>Revenue</td><td>$25,111</td></tr></table>"
                "</body></html>"
            )
            return html_doc.encode("utf-8")

        if url.endswith("/form4_raw.xml"):
            return b"<ownershipDocument><issuer><issuerTradingSymbol>MU</issuerTradingSymbol></issuer></ownershipDocument>"

        if url.endswith("mu-8k.htm"):
            return b"<html><body><p>Item 2.02 Results of Operations.</p></body></html>"

        if url.endswith("/index.json"):
            return json.dumps(
                {
                    "directory": {
                        "item": [
                            {"name": "mu-8k.htm"},
                            {"name": "ex99-1_press.htm"},
                        ]
                    }
                }
            ).encode("utf-8")

        if url.endswith("ex99-1_press.htm"):
            return b"<html><body><p>Exhibit 99.1 Press Release: $35B repurchase authorized.</p></body></html>"

        raise SecHttpError(url, 404, "Unexpected URL in fake client")


class SecIngestorTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="harness_sec_ingestor_test_"))
        shutil.copytree(REPO_ROOT / "contracts", self.tmp_dir / "contracts")
        self.env_file = self.tmp_dir / ".env"
        self.env_file.write_text(
            "SEC_USER_AGENT=TestHarness test@example.com\nDATA_DIR=data\nRUNS_DIR=runs\n",
            encoding="utf-8",
        )
        self._env_patch = mock.patch.dict(os.environ, {}, clear=True)
        self._env_patch.start()
        self.config = load_config(project_root=self.tmp_dir, env_file=self.env_file)
        init_workspace(self.config)
        seed_golden_samples(self.config)

    def tearDown(self) -> None:
        self._env_patch.stop()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # --- 正常路径与幂等性测试 ---

    def test_ingest_ticker_full_flow_and_idempotent_skip(self) -> None:
        fake = _FakeSecClient()
        res1 = ingest_ticker(
            self.config,
            "MU",
            form_limits={"10-K": 1, "10-Q": 0, "DEF 14A": 0, "8-K": 1, "4": 1},
            client=fake,
        )
        self.assertEqual(res1["status"], "success")
        self.assertEqual(res1["cik"], "0000723125")
        # submissions + companyfacts + 10-K + Form4 + 8-K + 8-K EX-99.1 = 6
        self.assertEqual(res1["downloaded"], 6)
        self.assertEqual(res1["skipped"], 0)

        ex_txt = (
            self.config.raw_vault_dir / "MU" / "sec" / "8-K" / "2026-01-20_0000723125-26-000020_ex99_1.txt"
        ).read_text(encoding="utf-8")
        self.assertIn("$35B repurchase authorized", ex_txt)

        # 验证 Form 4 自动剥离了 xslF345X05/ 前缀并保存原始 XML
        self.assertTrue(any(u.endswith("/form4_raw.xml") for u in fake.requested_urls))
        self.assertFalse(any("xslF345X05" in u for u in fake.requested_urls))

        # 验证 10-K 正文已清洗掉 ix:hidden 与 style
        k_txt = (
            self.config.raw_vault_dir / "MU" / "sec" / "10-K" / "2025-10-04_0000723125-25-000100.txt"
        ).read_text(encoding="utf-8")
        self.assertIn("DRAM inventory normalized", k_txt)
        self.assertNotIn("HIDDEN_XBRL_GARBAGE", k_txt)
        self.assertNotIn("color:red", k_txt)
        self.assertIn("=== SEC FILING METADATA ===", k_txt)

        # 验证 companies 表更新了 CIK/交易所/行业，但绝未覆盖 Owner 确认的 archetype
        conn = get_db_connection(self.config)
        try:
            row = conn.execute("SELECT * FROM companies WHERE ticker = 'MU'").fetchone()
        finally:
            conn.close()
        self.assertEqual(row["cik"], "0000723125")
        self.assertEqual(row["exchange"], "Nasdaq")
        self.assertEqual(row["archetype"], "cyclical")
        self.assertEqual(row["archetype_confirmed_by_owner"], 1)

        # 验证二次运行幂等跳过已下载的 4 份公告（仅刷新 submissions + companyfacts）
        res2 = ingest_ticker(
            self.config,
            "MU",
            form_limits={"10-K": 1, "10-Q": 0, "DEF 14A": 0, "8-K": 1, "4": 1},
            client=fake,
        )
        self.assertEqual(res2["status"], "success")
        self.assertEqual(res2["downloaded"], 2)
        self.assertEqual(res2["skipped"], 4)

    def test_strip_xslt_prefix_and_clean_text(self) -> None:
        self.assertEqual(strip_xslt_prefix("xslF345X05/wk-form4.xml"), "wk-form4.xml")
        self.assertEqual(strip_xslt_prefix("plain_doc.xml"), "plain_doc.xml")
        cleaned = extract_clean_text(
            b"<html><script>alert(1)</script><p>Hello&nbsp;World</p></html>",
            ticker="V",
            form="10-K",
            filing_date="2025-11-01",
            report_date="2025-09-30",
            accession_number="0001-25-0001",
            source_url="https://sec.gov/test",
        )
        self.assertIn("Hello World", cleaned)
        self.assertNotIn("alert(1)", cleaned)

    # --- 边界与异常场景测试 ---

    def test_unknown_ticker_fails_loudly_and_records_failed_run(self) -> None:
        fake = _FakeSecClient()
        with self.assertRaises(SecIngestError):
            ingest_ticker(self.config, "ZZZZZZ", client=fake)

        conn = get_db_connection(self.config)
        try:
            row = conn.execute(
                "SELECT status, message FROM pipeline_runs WHERE ticker = 'ZZZZZZ'"
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(row["status"], "failed")
        self.assertIn("ZZZZZZ", row["message"])

    def test_single_document_404_records_partial_and_manifest_error(self) -> None:
        bad_url = "https://www.sec.gov/Archives/edgar/data/723125/000072312526000020/mu-8k.htm"
        fake = _FakeSecClient(fail_urls={bad_url})
        res = ingest_ticker(
            self.config,
            "MU",
            form_limits={"10-K": 1, "10-Q": 0, "DEF 14A": 0, "8-K": 1, "4": 0},
            client=fake,
        )
        self.assertEqual(res["status"], "partial")
        self.assertEqual(res["error_count"], 1)

        manifest = load_manifest(self.config, "MU")
        err_items = [a for a in manifest["artifacts"] if a["status"] == "error"]
        self.assertEqual(len(err_items), 1)
        self.assertIn("404", err_items[0]["error_message"])

    def test_missing_sec_user_agent_fails_loudly(self) -> None:
        bad_env = self.tmp_dir / ".env.no_ua"
        bad_env.write_text("SEC_USER_AGENT=USValueResearchDB your_email@example.com\n", encoding="utf-8")
        bad_cfg = load_config(project_root=self.tmp_dir, env_file=bad_env)
        with self.assertRaises(ConfigError):
            ingest_ticker(bad_cfg, "MU")

    def test_client_retries_429_and_decompresses_gzip(self) -> None:
        client = SecClient("RetryTest retry@example.com", min_interval_sec=0.0, max_retries=2, backoff_base_sec=0.01)
        gzipped = gzip.compress(b'{"ok": true}')

        class _FakeResp:
            headers = {"Content-Encoding": "gzip"}

            def read(self) -> bytes:
                return gzipped

            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *args: object) -> None:
                return None

        err_429 = urllib.error.HTTPError(
            "https://data.sec.gov/test", 429, "Too Many Requests", {}, io.BytesIO(b"rate limit")
        )
        with mock.patch("urllib.request.urlopen", side_effect=[err_429, _FakeResp()]) as mocked:
            data = client.fetch_json("https://data.sec.gov/test")
            self.assertEqual(data, {"ok": True})
            self.assertEqual(mocked.call_count, 2)

    def test_foreign_private_issuer_20f_and_6k_with_ex99_1(self) -> None:
        fake = _FakeSecClient()
        res = ingest_ticker(self.config, "CHKP", client=fake)
        self.assertEqual(res["status"], "success")
        # submissions + companyfacts + 20-F + 6-K + 6-K EX-99.1 = 5
        self.assertEqual(res["downloaded"], 5)
        f20_path = self.config.raw_vault_dir / "CHKP" / "sec" / "20-F" / "2026-03-17_0001015922-26-000010.txt"
        self.assertTrue(f20_path.is_file())
        self.assertIn("Infinity platform", f20_path.read_text(encoding="utf-8"))
        manifest = load_manifest(self.config, "CHKP")
        doc_types = {a["doc_type"] for a in manifest["artifacts"]}
        self.assertIn("sec_10k", doc_types)
        self.assertIn("sec_8k", doc_types)

    def test_canadian_40f_and_exhibits_and_6k(self) -> None:
        fake = _FakeSecClient()
        res = ingest_ticker(self.config, "FNV", client=fake)
        self.assertEqual(res["status"], "success")
        # submissions + companyfacts + 40-F + ex99_1 + ex99_2 + 6-K = 6 (tiny ex99d4 skipped)
        self.assertEqual(res["downloaded"], 6)
        f40_ex1 = (
            self.config.raw_vault_dir
            / "FNV"
            / "sec"
            / "40-F"
            / "2026-03-19_0001104659-26-032133_ex99_1.txt"
        )
        self.assertTrue(f40_ex1.is_file())
        self.assertIn("Annual Information Form", f40_ex1.read_text(encoding="utf-8"))
        manifest = load_manifest(self.config, "FNV")
        self.assertTrue(
            any(a["artifact_id"] == "sec_40f_ex99_2_2026-03-19_0001104659-26-032133" for a in manifest["artifacts"])
        )
        self.assertFalse(
            any("ex99d4" in a.get("source_url", "") for a in manifest["artifacts"])
        )

        # 幂等重跑跳过已下载的 40-F 及其附件（仅 submissions + companyfacts 刷新 = 2）
        res2 = ingest_ticker(self.config, "FNV", client=fake)
        self.assertEqual(res2["downloaded"], 2)
        self.assertEqual(res2["skipped"], 4)

    def test_6k_supplements_ex99_2_ex99_3_and_xbrl_xml(self) -> None:
        from modules.sec_ingestor.ingestor import DEFAULT_FORM_LIMITS

        self.assertGreaterEqual(DEFAULT_FORM_LIMITS["6-K"], 16)

        class _Fake6KSuppsClient(_FakeSecClient):
            def fetch_bytes(self, url: str) -> bytes:
                if "000110465926135643/index.json" in url:
                    return json.dumps(
                        {
                            "directory": {
                                "item": [
                                    {"name": "fnv-20261208x6k.htm", "size": "21000"},
                                    {"name": "fnv-ex99d1.htm", "size": "18000"},
                                    {"name": "fnv-ex99d2.htm", "size": "2500000"},
                                    {"name": "fnv-ex99d3.htm", "size": "2200000"},
                                    {"name": "fnv-ex99d4.htm", "size": "15000"},
                                    {"name": "FilingSummary.xml", "size": "60000"},
                                    {"name": "fnv-20260630_cal.xml", "size": "80000"},
                                    {"name": "fnv-20260630x6k_htm.xml", "size": "4400000"},
                                ]
                            }
                        }
                    ).encode("utf-8")
                if url.endswith("fnv-ex99d1.htm"):
                    return b"<html><body><p>Quarterly earnings news release.</p></body></html>"
                if url.endswith("fnv-ex99d2.htm"):
                    return b"<html><body><h1>MD&A</h1><p>Full Q2 MD&A discussion.</p></body></html>"
                if url.endswith("fnv-ex99d3.htm"):
                    return b"<html><body><h1>Interim Financial Statements</h1><p>Condensed statements.</p></body></html>"
                if url.endswith("fnv-20260630x6k_htm.xml"):
                    return b"<xbrl><unit id='u1'><measure>iso4217:USD</measure></unit></xbrl>"
                return super().fetch_bytes(url)

        res = ingest_ticker(self.config, "FNV", client=_Fake6KSuppsClient())
        self.assertEqual(res["status"], "success")
        # submissions + companyfacts + 40-F(main+ex1+ex2) + 6-K(main+ex1+ex2+ex3+xbrl) = 10
        self.assertEqual(res["downloaded"], 10)
        sec_6k_dir = self.config.raw_vault_dir / "FNV" / "sec" / "6-K"
        self.assertTrue((sec_6k_dir / "2026-12-08_0001104659-26-135643_ex99_1.txt").is_file())
        self.assertTrue((sec_6k_dir / "2026-12-08_0001104659-26-135643_ex99_2.txt").is_file())
        self.assertTrue((sec_6k_dir / "2026-12-08_0001104659-26-135643_ex99_3.txt").is_file())
        self.assertTrue((sec_6k_dir / "2026-12-08_0001104659-26-135643_xbrl.xml").is_file())
        manifest = load_manifest(self.config, "FNV")
        xbrl_arts = [a for a in manifest["artifacts"] if a["relative_path"].endswith("_xbrl.xml")]
        self.assertEqual(len(xbrl_arts), 1)
        self.assertEqual(xbrl_arts[0]["doc_type"], "sec_company_facts")

        # Idempotent re-run skips all 8 filing/exhibit/xml artifacts
        res2 = ingest_ticker(self.config, "FNV", client=_Fake6KSuppsClient())
        self.assertEqual(res2["downloaded"], 2)
        self.assertEqual(res2["skipped"], 8)

    def test_exhibit_matcher_rejects_sgml_bundle_and_6k_no_duplicate(self) -> None:
        items = [
            {"name": "0000849399-26-000081.txt", "size": "5000000"},
            {"name": "gen-8k.htm", "size": "15000"},
        ]
        self.assertIsNone(SecClient._match_exhibit_99_1(items, "gen-8k.htm"))

        items_6k = [
            {"name": "abc-20260115xex99d2.htm", "size": "30000"},
            {"name": "abc-6k.htm", "size": "5000"},
        ]
        self.assertIsNone(SecClient._match_exhibit_99_1(items_6k, "abc-6k.htm"))
        items_fnv = [
            {"name": "fnv-20261208xex99d1.htm", "size": "50000"},
            {"name": "fnv-20261208x6k.htm", "size": "5000"},
        ]
        self.assertEqual(
            SecClient._match_exhibit_99_1(items_fnv, "fnv-20261208x6k.htm"),
            "fnv-20261208xex99d1.htm",
        )

    def test_dot_ticker_fallback_corrupt_cache_and_unclosed_head_parser(self) -> None:
        # 1. Corrupt company_tickers.json auto-recovers + BRK.B resolves to BRK-B
        cache_path = self.config.raw_vault_dir / "_sec_cache" / "company_tickers.json"
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text("{corrupt", encoding="utf-8")

        class _BrkClient(_FakeSecClient):
            def fetch_bytes(self, url: str) -> bytes:
                if url.endswith("company_tickers.json"):
                    return json.dumps(
                        {"0": {"cik_str": 1067983, "ticker": "BRK-B", "title": "BERKSHIRE HATHAWAY INC"}}
                    ).encode("utf-8")
                if "submissions/CIK0001067983.json" in url:
                    return json.dumps(
                        {
                            "name": "BERKSHIRE HATHAWAY INC",
                            "sicDescription": "FIRE, MARINE & CASUALTY INSURANCE",
                            "exchanges": ["", "NYSE"],
                            "filings": {"recent": {"form": [], "accessionNumber": [], "filingDate": [], "reportDate": [], "primaryDocument": []}},
                        }
                    ).encode("utf-8")
                if "companyfacts/CIK0001067983.json" in url:
                    return json.dumps({"cik": 1067983, "facts": {}}).encode("utf-8")
                return super().fetch_bytes(url)

        res = ingest_ticker(self.config, "BRK.B", client=_BrkClient())
        self.assertEqual(res["cik"], "0001067983")
        conn = get_db_connection(self.config)
        try:
            row = conn.execute("SELECT exchange FROM companies WHERE ticker='BRK.B'").fetchone()
            self.assertEqual(row["exchange"], "NYSE")
        finally:
            conn.close()

        # 2. index.json 500 error triggers partial status instead of silent drop
        class _FailIdxClient(_FakeSecClient):
            def fetch_bytes(self, url: str) -> bytes:
                if "index.json" in url:
                    raise SecHttpError(url, 500, "Server Error")
                return super().fetch_bytes(url)

        res_p = ingest_ticker(
            self.config,
            "MU",
            form_limits={"10-K": 0, "10-Q": 0, "DEF 14A": 0, "8-K": 1, "4": 0},
            client=_FailIdxClient(),
        )
        self.assertEqual(res_p["status"], "partial")
        self.assertEqual(res_p["error_count"], 1)

        # 3. Unclosed <head> and no double-unescape
        cleaned = extract_clean_text(
            b"<html><head><title>Ignored</title><body><p>Body &amp;lt;tag&amp;gt;</p></body></html>",
            ticker="V",
            form="10-K",
            filing_date="2026-01-01",
            report_date="2025-12-31",
            accession_number="0001-26-0001",
            source_url="https://sec.gov/test",
        )
        self.assertIn("Body &lt;tag&gt;", cleaned)
        self.assertNotIn("Ignored", cleaned)


if __name__ == "__main__":
    unittest.main()

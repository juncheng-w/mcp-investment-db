"""metrics_engine 单元测试：覆盖确定性公式、YTD 单季现金流还原、Form 4 解析、历史分位与异常边界。"""

from __future__ import annotations

import csv
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from modules.core_store import (
    get_db_connection,
    init_workspace,
    load_config,
    record_artifact,
    seed_golden_samples,
    upsert_company,
)
from modules.metrics_engine import MetricsEngineError, compute_ticker_metrics
from modules.metrics_engine.calculator import compute_valuation_snapshot, enrich_financial_period
from modules.metrics_engine.form4_parser import parse_form4_xml
from modules.metrics_engine.xbrl_parser import parse_company_facts

REPO_ROOT = Path(__file__).resolve().parents[3]


class MetricsEngineTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="harness_metrics_engine_test_"))
        shutil.copytree(REPO_ROOT / "contracts", self.tmp_dir / "contracts")
        self._env_patch = mock.patch.dict(os.environ, {}, clear=True)
        self._env_patch.start()
        self.config = load_config(project_root=self.tmp_dir)
        init_workspace(self.config)
        seed_golden_samples(self.config)

    def tearDown(self) -> None:
        self._env_patch.stop()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # --- 1. 确定性比率公式与缺失值红线测试 ---

    def test_enrich_financial_period_math_and_null_safety(self) -> None:
        row = {
            "period_type": "annual",
            "revenue": 1000.0,
            "cost_of_revenue": 400.0,
            "gross_profit": 600.0,
            "operating_income": 300.0,
            "tax_expense": 60.0,
            "pretax_income": 300.0,  # 有效税率 20% -> NOPAT = 240
            "depreciation_amortization": 50.0,
            "ocf": 400.0,
            "capex": 100.0,
            "sbc": 40.0,
            "cash_and_st_inv": 200.0,
            "total_debt": 500.0,
            "shareholders_equity": 900.0,  # Invested Capital = 500 + 900 - 200 = 1200 -> ROIC = 20%
            "inventory": 100.0,  # DIO = 100 / 400 * 365 = 91.25
            "accounts_receivable": 100.0,  # DSO = 100 / 1000 * 365 = 36.5
            "interest_expense": 30.0,
        }
        enriched = enrich_financial_period(row)
        self.assertEqual(enriched["ebitda"], 350.0)
        self.assertEqual(enriched["fcf_standard"], 300.0)
        self.assertEqual(enriched["fcf_ex_sbc"], 260.0)
        self.assertEqual(enriched["net_debt"], 300.0)
        self.assertAlmostEqual(enriched["gross_margin"], 0.6)
        self.assertAlmostEqual(enriched["operating_margin"], 0.3)
        self.assertAlmostEqual(enriched["roic"], 0.2)
        self.assertAlmostEqual(enriched["capex_to_dep"], 2.0)
        self.assertAlmostEqual(enriched["ocf_to_capex"], 4.0)
        self.assertAlmostEqual(enriched["interest_coverage"], 10.0)
        self.assertAlmostEqual(enriched["dio"], 91.25)
        self.assertAlmostEqual(enriched["dso"], 36.5)

        # 缺失值与 0 分母必须返回 None，绝不报错或填 0
        sparse = enrich_financial_period(
            {
                "period_type": "annual",
                "revenue": 0.0,
                "operating_income": -100.0,
                "depreciation_amortization": 0.0,
                "ocf": 50.0,
                "capex": 0.0,
                "sbc": None,
                "cash_and_st_inv": None,
                "total_debt": None,
                "shareholders_equity": -50.0,
                "inventory": None,
                "accounts_receivable": None,
                "interest_expense": 0.0,
            }
        )
        self.assertIsNone(sparse["fcf_ex_sbc"])
        self.assertIsNone(sparse["gross_margin"])
        self.assertIsNone(sparse["capex_to_dep"])
        self.assertIsNone(sparse["ocf_to_capex"])
        self.assertIsNone(sparse["roic"])
        self.assertIsNone(sparse["net_debt_to_ebitda"])
        self.assertIsNone(sparse["interest_coverage"])

    # --- 2. SEC XBRL 累计现金流还原单季流量测试 ---

    def test_xbrl_derives_standalone_quarterly_cash_flows_from_ytd(self) -> None:
        facts = {
            "facts": {
                "us-gaap": {
                    "Revenues": {
                        "units": {
                            "USD": [
                                {"start": "2025-01-01", "end": "2025-03-31", "val": 100, "form": "10-Q", "filed": "2025-05-01"},
                                {"start": "2025-04-01", "end": "2025-06-30", "val": 110, "form": "10-Q", "filed": "2025-08-01"},
                                {"start": "2025-07-01", "end": "2025-09-30", "val": 120, "form": "10-Q", "filed": "2025-11-01"},
                                {"start": "2025-01-01", "end": "2025-12-31", "val": 470, "form": "10-K", "filed": "2026-02-15"},
                            ]
                        }
                    },
                    "NetCashProvidedByUsedInOperatingActivities": {
                        "units": {
                            "USD": [
                                # 典型美股 10-Q 现金流只报 3M / 6M / 9M / 12M 累计值
                                {"start": "2025-01-01", "end": "2025-03-31", "val": 30, "form": "10-Q", "filed": "2025-05-01"},
                                {"start": "2025-01-01", "end": "2025-06-30", "val": 70, "form": "10-Q", "filed": "2025-08-01"},
                                {"start": "2025-01-01", "end": "2025-09-30", "val": 120, "form": "10-Q", "filed": "2025-11-01"},
                                {"start": "2025-01-01", "end": "2025-12-31", "val": 180, "form": "10-K", "filed": "2026-02-15"},
                            ]
                        }
                    },
                }
            }
        }
        fp = self.tmp_dir / "facts.json"
        fp.write_text(json.dumps(facts), encoding="utf-8")
        ann, qtrs = parse_company_facts(fp)

        self.assertEqual(len(ann), 1)
        self.assertEqual(ann[0]["ocf"], 180.0)
        by_end = {q["period_end_date"]: q for q in qtrs}
        # Q1=30, Q2=70-30=40, Q3=120-70=50, Q4=180-120=60; Q4 Rev = 470 - (100+110+120) = 140
        self.assertEqual(by_end["2025-03-31"]["ocf"], 30.0)
        self.assertEqual(by_end["2025-06-30"]["ocf"], 40.0)
        self.assertEqual(by_end["2025-09-30"]["ocf"], 50.0)
        self.assertEqual(by_end["2025-12-31"]["ocf"], 60.0)
        self.assertEqual(by_end["2025-12-31"]["revenue"], 140.0)

    def test_diluted_shares_never_subtracted_and_52week_q4_labeled_correctly(self) -> None:
        """回归测试：diluted_shares 严禁做 YTD 差值，且 52/53 周跨月年报截止日必须标为 Q4。"""
        facts = {
            "facts": {
                "us-gaap": {
                    "Revenues": {
                        "units": {
                            "USD": [
                                {"start": "2024-08-30", "end": "2025-05-29", "val": 26000, "form": "10-Q", "filed": "2025-06-25"},
                                {"start": "2025-02-28", "end": "2025-05-29", "val": 9000, "form": "10-Q", "filed": "2025-06-25"},
                                {"start": "2024-08-30", "end": "2025-08-28", "val": 37000, "form": "10-K", "filed": "2025-10-03"},
                                {"start": "2025-08-29", "end": "2025-11-27", "val": 13000, "form": "10-Q", "filed": "2025-12-18"},
                                {"start": "2025-11-28", "end": "2026-02-26", "val": 23000, "form": "10-Q", "filed": "2026-03-19"},
                                {"start": "2026-02-27", "end": "2026-05-28", "val": 41000, "form": "10-Q", "filed": "2026-06-25"},
                                {"start": "2025-08-29", "end": "2026-09-03", "val": 133000, "form": "10-K", "filed": "2026-10-09"},
                            ]
                        }
                    },
                    "WeightedAverageNumberOfDilutedSharesOutstanding": {
                        "units": {
                            "shares": [
                                {"start": "2024-08-30", "end": "2025-08-28", "val": 1125_000_000, "form": "10-K", "filed": "2025-10-03"},
                                {"start": "2025-08-29", "end": "2026-05-28", "val": 1142_000_000, "form": "10-Q", "filed": "2026-06-25"},
                                {"start": "2026-02-27", "end": "2026-05-28", "val": 1145_000_000, "form": "10-Q", "filed": "2026-06-25"},
                                {"start": "2025-08-29", "end": "2026-09-03", "val": 1143_000_000, "form": "10-K", "filed": "2026-10-09"},
                            ]
                        }
                    },
                }
            }
        }
        fp = self.tmp_dir / "facts_52w.json"
        fp.write_text(json.dumps(facts), encoding="utf-8")
        _, qtrs = parse_company_facts(fp)
        by_end = {q["period_end_date"]: q for q in qtrs}
        # 2025-08-28 虽在 8 月（2026 在 9 月），仍必须正确标为 FY2025 Q4
        self.assertEqual(by_end["2025-08-28"]["fiscal_period"], "Q4")
        self.assertEqual(by_end["2025-08-28"]["fiscal_year"], 2025)
        # Q4 股数必须沿用 FY2026 1143M，绝不能被算成 1143M - 1142M = 1M
        self.assertEqual(by_end["2026-09-03"]["diluted_shares"], 1143_000_000.0)
        self.assertEqual(by_end["2026-05-28"]["diluted_shares"], 1145_000_000.0)

    # --- 3. Form 4 XML 解析测试 ---

    def test_parse_form4_xml_extracts_trades_and_10b5_1(self) -> None:
        xml_content = """<?xml version="1.0"?>
        <ownershipDocument>
            <aff10b5One>1</aff10b5One>
            <reportingOwner>
                <reportingOwnerId><rptOwnerName>JANE DOE</rptOwnerName></reportingOwnerId>
                <reportingOwnerRelationship><officerTitle>CFO</officerTitle></reportingOwnerRelationship>
            </reportingOwner>
            <nonDerivativeTable>
                <nonDerivativeTransaction>
                    <transactionDate><value>2026-10-15</value></transactionDate>
                    <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
                    <transactionAmounts>
                        <transactionShares><value>1000</value></transactionShares>
                        <transactionPricePerShare><value>50.25</value></transactionPricePerShare>
                    </transactionAmounts>
                </nonDerivativeTransaction>
            </nonDerivativeTable>
        </ownershipDocument>"""
        p = self.tmp_dir / "f4.xml"
        p.write_text(xml_content, encoding="utf-8")
        trades = parse_form4_xml(p, ticker="MU", filing_date="2026-10-16", source_doc="sec/Form4/f4.xml")
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["insider_name"], "JANE DOE")
        self.assertEqual(trades[0]["insider_title"], "CFO")
        self.assertEqual(trades[0]["transaction_type"], "P-Purchase")
        self.assertEqual(trades[0]["is_10b5_1"], 1)
        self.assertEqual(trades[0]["total_value"], 50250.0)

    # --- 4. 估值历史分位：样本不足返回 None ---

    def test_valuation_percentiles_none_when_insufficient_history(self) -> None:
        annual = [
            enrich_financial_period(
                {
                    "period_type": "annual",
                    "fiscal_year": 2025,
                    "fiscal_period": "FY",
                    "period_end_date": "2025-12-31",
                    "revenue": 1000.0,
                    "operating_income": 200.0,
                    "depreciation_amortization": 50.0,
                    "net_income": 150.0,
                    "ocf": 250.0,
                    "capex": 50.0,
                    "sbc": 20.0,
                    "cash_and_st_inv": 100.0,
                    "total_debt": 200.0,
                    "shareholders_equity": 500.0,
                    "diluted_shares": 100.0,
                }
            )
        ]
        snap = compute_valuation_snapshot(
            ticker="MU",
            annual_rows=annual,
            quarterly_rows=[],
            market_history={"daily_bars": [{"date": "2025-12-31", "close": 20.0}], "dividends": []},
            market_snapshot={"snapshot_date": "2026-12-10", "price": 25.0},
        )
        self.assertEqual(snap["market_cap"], 2500.0)
        self.assertEqual(snap["pb"], 5.0)
        # 仅 1 年历史，不足 4 期样本，分位数必须为 None
        self.assertIsNone(snap["pb_hist_percentile"])

    # --- 5. 异常边界：Raw Vault 缺失时显式报错并记录 failed ---

    def test_missing_raw_vault_fails_loudly_and_logs_pipeline_error(self) -> None:
        with self.assertRaises(MetricsEngineError):
            compute_ticker_metrics(self.config, "ORCL")

        conn = get_db_connection(self.config)
        try:
            row = conn.execute(
                "SELECT status, message FROM pipeline_runs WHERE module_name='metrics_engine' AND ticker='ORCL'"
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(row["status"], "failed")

    # --- 6. 端到端写入 SQLite 与导出 CSV 幂等测试 ---

    def test_end_to_end_compute_and_csv_export(self) -> None:
        mu_vault = self.config.raw_vault_dir / "MU"
        facts_path = mu_vault / "sec" / "companyfacts.json"
        facts_path.parent.mkdir(parents=True, exist_ok=True)
        facts_path.write_text(
            json.dumps(
                {
                    "facts": {
                        "us-gaap": {
                            "Revenues": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 5_000_000_000, "form": "10-K", "filed": "2026-02-01"}
                                    ]
                                }
                            },
                            "OperatingIncomeLoss": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 1_000_000_000, "form": "10-K", "filed": "2026-02-01"}
                                    ]
                                }
                            },
                            "NetCashProvidedByUsedInOperatingActivities": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 1_500_000_000, "form": "10-K", "filed": "2026-02-01"}
                                    ]
                                }
                            },
                            "PaymentsToAcquirePropertyPlantAndEquipment": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 500_000_000, "form": "10-K", "filed": "2026-02-01"}
                                    ]
                                }
                            },
                            "ShareBasedCompensation": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 100_000_000, "form": "10-K", "filed": "2026-02-01"}
                                    ]
                                }
                            },
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        record_artifact(
            self.config,
            "MU",
            {
                "artifact_id": "sec_company_facts_latest",
                "source": "sec_edgar",
                "doc_type": "sec_company_facts",
                "relative_path": "sec/companyfacts.json",
                "status": "ok",
            },
        )
        res = compute_ticker_metrics(self.config, "MU")
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["annual_periods"], 1)

        csv_path = Path(res["exports"]["annual_csv"])
        self.assertTrue(csv_path.is_file())
        with csv_path.open("r", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["revenue_usd_m"], "5000.00")
        self.assertEqual(rows[0]["fcf_standard_usd_m"], "1000.00")
        self.assertEqual(rows[0]["fcf_ex_sbc_usd_m"], "900.00")

    def test_multiline_multiclass_shares_and_segmented_cogs_fallback(self) -> None:
        # 1. 验证 2019 竖排 10-K 多类别股本解析能避开文末季度附注陷阱并校验 NetIncome/Shares ≈ EPS
        v_vault = self.config.raw_vault_dir / "V"
        (v_vault / "sec" / "10-K").mkdir(parents=True, exist_ok=True)
        (v_vault / "sec" / "10-K" / "2019-11-14_v10k.txt").write_text(
            "\n".join(
                [
                    "=== SEC FILING METADATA ===",
                    "ReportDate: 2019-09-30",
                    "===========================",
                    "Table of Contents",
                    "CONSOLIDATED STATEMENTS OF OPERATIONS",
                    "Diluted Earnings Per Share (Note 15)",
                    "Class A common stock",
                    "$",
                    "5.32",
                    "$",
                    "4.42",
                    "Diluted Weighted-average Shares Outstanding (Note 15)",
                    "Class A common stock",
                    "2,272",
                    "2,329",
                    "Class B common stock",
                    "245",
                    "Notes to Consolidated Financial Statements",
                    "Diluted earnings per share",
                    "Class A common stock",
                    "$",
                    "1.34",
                    "$",
                    "1.37",
                ]
            ),
            encoding="utf-8",
        )
        v_cf = v_vault / "sec" / "companyfacts.json"
        v_cf.write_text(
            json.dumps(
                {
                    "facts": {
                        "us-gaap": {
                            "Revenues": {
                                "units": {
                                    "USD": [
                                        {"start": "2018-10-01", "end": "2019-09-30", "val": 22_977_000_000, "form": "10-K", "filed": "2019-11-14"},
                                        {"start": "2017-10-01", "end": "2018-09-30", "val": 20_609_000_000, "form": "10-K", "filed": "2019-11-14"},
                                    ]
                                }
                            },
                            "NetIncomeLoss": {
                                "units": {
                                    "USD": [
                                        {"start": "2018-10-01", "end": "2019-09-30", "val": 12_080_000_000, "form": "10-K", "filed": "2019-11-14"},
                                        {"start": "2017-10-01", "end": "2018-09-30", "val": 10_301_000_000, "form": "10-K", "filed": "2019-11-14"},
                                    ]
                                }
                            },
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        ann_v, _ = parse_company_facts(v_cf, v_vault)
        by_fy = {r["fiscal_year"]: r for r in ann_v}
        self.assertEqual(by_fy[2019]["diluted_shares"], 2_272_000_000.0)
        self.assertEqual(by_fy[2018]["diluted_shares"], 2_329_000_000.0)

        # 2. 验证 Oracle 分部成本利润表（Cloud and software + Hardware + Services）三重算术核验回填
        o_vault = self.config.raw_vault_dir / "ORCL"
        (o_vault / "sec" / "10-K").mkdir(parents=True, exist_ok=True)
        (o_vault / "sec" / "10-Q").mkdir(parents=True, exist_ok=True)
        (o_vault / "sec" / "10-K" / "2026-06-22_orcl10k.txt").write_text(
            "\n".join(
                [
                    "FilingDate: 2026-06-22",
                    "Total revenues",
                    "67,357",
                    "Operating expenses:",
                    "Cloud and software(1)",
                    "17,597",
                    "Hardware(1)",
                    "868",
                    "Services(1)",
                    "4,556",
                    "Sales and marketing",
                    "8,331",
                    "Research and development",
                    "10,272",
                    "General and administrative",
                    "1,618",
                    "Amortization of intangible assets",
                    "1,671",
                    "Restructuring and other",
                    "1,838",
                    "Total operating expenses",
                    "46,751",
                    "Operating income",
                    "20,606",
                ]
            ),
            encoding="utf-8",
        )
        o_cf = o_vault / "sec" / "companyfacts.json"
        o_cf.write_text(
            json.dumps(
                {
                    "facts": {
                        "us-gaap": {
                            "Revenues": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-06-01", "end": "2026-05-31", "val": 67_357_000_000, "form": "10-K", "filed": "2026-06-22"},
                                    ]
                                }
                            },
                            "OperatingIncomeLoss": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-06-01", "end": "2026-05-31", "val": 20_606_000_000, "form": "10-K", "filed": "2026-06-22"},
                                    ]
                                }
                            },
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        ann_o, _ = parse_company_facts(o_cf, o_vault)
        self.assertEqual(ann_o[0]["cost_of_revenue"], 23_021_000_000.0)
        self.assertEqual(ann_o[0]["gross_profit"], 44_336_000_000.0)

    def test_fpi_20f_convertible_debt_split_cash_and_zero_debt(self) -> None:
        """ADR-013: 验证 20-F 解析、可转债标签（PANW/RBRK/CHKP）、拆分现金（GEN）与安全零负债判定（FFIV）。"""
        # 1. CHKP 20-F + ConvertibleLongTermNotesPayable
        chkp_cf = self.tmp_dir / "chkp_cf.json"
        chkp_cf.write_text(
            json.dumps(
                {
                    "facts": {
                        "us-gaap": {
                            "Revenues": {"units": {"USD": [{"start": "2025-01-01", "end": "2025-12-31", "val": 2_725_400_000, "form": "20-F", "filed": "2026-03-17"}]}},
                            "OperatingIncomeLoss": {"units": {"USD": [{"start": "2025-01-01", "end": "2025-12-31", "val": 831_100_000, "form": "20-F", "filed": "2026-03-17"}]}},
                            "CashCashEquivalentsAndShortTermInvestments": {"units": {"USD": [{"end": "2025-12-31", "val": 4_341_700_000, "form": "20-F", "filed": "2026-03-17"}]}},
                            "ConvertibleLongTermNotesPayable": {"units": {"USD": [{"end": "2025-12-31", "val": 1_972_100_000, "form": "20-F", "filed": "2026-03-17"}]}},
                            "StockholdersEquity": {"units": {"USD": [{"end": "2025-12-31", "val": 2_882_100_000, "form": "20-F", "filed": "2026-03-17"}]}},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        ann_c, _ = parse_company_facts(chkp_cf)
        self.assertEqual(len(ann_c), 1)
        enr_c = enrich_financial_period(ann_c[0])
        self.assertEqual(enr_c["total_debt"], 1_972_100_000.0)
        self.assertEqual(enr_c["net_debt"], 1_972_100_000.0 - 4_341_700_000.0)

        # 2. FFIV 完整资产负债表但零金融负债（应安全判定 total_debt=0.0）；若缺 Assets/Liabilities 则保持 None
        ffiv_cf = self.tmp_dir / "ffiv_cf.json"
        ffiv_cf.write_text(
            json.dumps(
                {
                    "facts": {
                        "us-gaap": {
                            "Revenues": {
                                "units": {
                                    "USD": [
                                        {"start": "2024-10-01", "end": "2025-09-30", "val": 2_800_000_000, "form": "10-K", "filed": "2025-11-10"},
                                        {"start": "2025-10-01", "end": "2026-09-30", "val": 3_000_000_000, "form": "10-K", "filed": "2026-11-10"},
                                    ]
                                }
                            },
                            # 2026-09-30 资产/权益/现金齐全，零金融负债 -> 0.0
                            "Assets": {"units": {"USD": [{"end": "2026-09-30", "val": 5_000_000_000, "form": "10-K", "filed": "2026-11-10"}]}},
                            "StockholdersEquity": {
                                "units": {
                                    "USD": [
                                        {"end": "2025-09-30", "val": 2_900_000_000, "form": "10-K", "filed": "2025-11-10"},
                                        {"end": "2026-09-30", "val": 3_200_000_000, "form": "10-K", "filed": "2026-11-10"},
                                    ]
                                }
                            },
                            "CashAndCashEquivalentsAtCarryingValue": {
                                "units": {
                                    "USD": [
                                        {"end": "2025-09-30", "val": 1_200_000_000, "form": "10-K", "filed": "2025-11-10"},
                                        {"end": "2026-09-30", "val": 1_590_000_000, "form": "10-K", "filed": "2026-11-10"},
                                    ]
                                }
                            },
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        ann_f, _ = parse_company_facts(ffiv_cf)
        by_f = {r["period_end_date"]: enrich_financial_period(r) for r in ann_f}
        self.assertIsNone(by_f["2025-09-30"]["total_debt"])  # 缺 Assets/Liabilities 锚点，绝不瞎填 0
        self.assertEqual(by_f["2026-09-30"]["total_debt"], 0.0)
        self.assertEqual(by_f["2026-09-30"]["net_debt"], -1_590_000_000.0)

        # 3. GEN 拆分现金 (Cash + CashEquivalentsAtCarryingValue) 与 PANW 可转债 (ConvertibleDebtCurrent)
        gen_panw_cf = self.tmp_dir / "gen_panw_cf.json"
        gen_panw_cf.write_text(
            json.dumps(
                {
                    "facts": {
                        "us-gaap": {
                            "Revenues": {
                                "units": {
                                    "USD": [
                                        {"start": "2026-04-04", "end": "2026-07-03", "val": 1_000_000_000, "form": "10-Q", "filed": "2026-08-06"},
                                        {"start": "2026-08-01", "end": "2026-10-31", "val": 2_200_000_000, "form": "10-Q", "filed": "2026-11-20"},
                                    ]
                                }
                            },
                            "StockholdersEquity": {
                                "units": {
                                    "USD": [
                                        {"end": "2026-07-03", "val": 2_000_000_000, "form": "10-Q", "filed": "2026-08-06"},
                                        {"end": "2026-10-31", "val": 5_500_000_000, "form": "10-Q", "filed": "2026-11-20"},
                                    ]
                                }
                            },
                            "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [{"end": "2026-10-31", "val": 2_594_000_000, "form": "10-Q", "filed": "2026-11-20"}]}},
                            "ShortTermInvestments": {"units": {"USD": [{"end": "2026-10-31", "val": 461_000_000, "form": "10-Q", "filed": "2026-11-20"}]}},
                            "ConvertibleDebtCurrent": {"units": {"USD": [{"end": "2026-10-31", "val": 1_930_000_000, "form": "10-Q", "filed": "2026-11-20"}]}},
                            "Cash": {"units": {"USD": [{"end": "2026-07-03", "val": 420_000_000, "form": "10-Q", "filed": "2026-08-06"}]}},
                            "CashEquivalentsAtCarryingValue": {"units": {"USD": [{"end": "2026-07-03", "val": 163_000_000, "form": "10-Q", "filed": "2026-08-06"}]}},
                            "LongTermDebtNoncurrent": {"units": {"USD": [{"end": "2026-07-03", "val": 7_036_000_000, "form": "10-Q", "filed": "2026-08-06"}]}},
                            "LongTermDebtCurrent": {"units": {"USD": [{"end": "2026-07-03", "val": 1_080_000_000, "form": "10-Q", "filed": "2026-08-06"}]}},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        _, q_gp = parse_company_facts(gen_panw_cf)
        by_gp = {r["period_end_date"]: enrich_financial_period(r) for r in q_gp}
        self.assertEqual(by_gp["2026-07-03"]["cash_and_st_inv"], 583_000_000.0)
        self.assertEqual(by_gp["2026-07-03"]["net_debt"], 8_116_000_000.0 - 583_000_000.0)
        self.assertEqual(by_gp["2026-10-31"]["total_debt"], 1_930_000_000.0)
        self.assertEqual(by_gp["2026-10-31"]["net_debt"], 1_930_000_000.0 - 3_055_000_000.0)

    def test_split_adjusted_hist_percentiles_and_no_split_jump_guard(self) -> None:
        """ADR-019: 拆股前未复权历史股本向后对齐（含混合重述年份与多轮拆股），且无拆股的增发跳变绝不被误乘。"""
        # 1. 单次 10:1 拆股（KLAC 模式）：2022-2023 未复权(~150M)，2024-2026 已重述(~1500M)，2026-06-12 拆股
        annual_rows_1 = [
            {"fiscal_year": 2022, "period_end_date": "2022-06-30", "filing_date": "2022-08-05", "revenue": 1000.0, "ebitda": 400.0, "shareholders_equity": 500.0, "net_debt": 0.0, "fcf_ex_sbc": 300.0, "diluted_shares": 150.0},
            {"fiscal_year": 2023, "period_end_date": "2023-06-30", "filing_date": "2023-08-05", "revenue": 1000.0, "ebitda": 400.0, "shareholders_equity": 500.0, "net_debt": 0.0, "fcf_ex_sbc": 300.0, "diluted_shares": 148.0},
            {"fiscal_year": 2024, "period_end_date": "2024-06-30", "filing_date": "2026-08-06", "revenue": 1000.0, "ebitda": 400.0, "shareholders_equity": 500.0, "net_debt": 0.0, "fcf_ex_sbc": 300.0, "diluted_shares": 1450.0},
            {"fiscal_year": 2025, "period_end_date": "2025-06-30", "filing_date": "2026-08-06", "revenue": 1000.0, "ebitda": 400.0, "shareholders_equity": 500.0, "net_debt": 0.0, "fcf_ex_sbc": 300.0, "diluted_shares": 1420.0},
            {"fiscal_year": 2026, "period_end_date": "2026-06-30", "filing_date": "2026-08-06", "revenue": 1000.0, "ebitda": 400.0, "shareholders_equity": 500.0, "net_debt": 0.0, "fcf_ex_sbc": 300.0, "diluted_shares": 1400.0},
        ]
        # 复权后历史股价：2022-2025 均为 20.0（历史 P/B = 20*1400+/500 ≈ 56-60x），2026 跌至 10.0（当前 P/B = 28x，应处于 20% 历史低位而非 80% 假高位）
        mh_1 = {
            "splits": [{"date": "2026-06-12", "numerator": 10.0, "denominator": 1.0}],
            "daily_bars": [
                {"date": "2022-06-30", "close": 20.0},
                {"date": "2023-06-30", "close": 20.0},
                {"date": "2024-06-28", "close": 20.0},
                {"date": "2025-06-30", "close": 20.0},
                {"date": "2026-06-30", "close": 10.0},
            ],
        }
        snap_1 = compute_valuation_snapshot(
            ticker="KLAC",
            annual_rows=annual_rows_1,
            quarterly_rows=[],
            market_history=mh_1,
            market_snapshot={"snapshot_date": "2026-12-11", "price": 10.0},
        )
        self.assertEqual(snap_1["pb_hist_percentile"], 0.2)
        self.assertEqual(snap_1["ev_ebitda_hist_percentile"], 0.2)

        # 2. 两轮 3:1 拆股（TPL 模式）：2021(10M) -> 2022(30M, 3x) -> 2023-2025(90M, 9x)
        annual_rows_2 = [
            {"fiscal_year": 2021, "period_end_date": "2021-12-31", "revenue": 500.0, "ebitda": 300.0, "shareholders_equity": 400.0, "net_debt": 0.0, "fcf_ex_sbc": 200.0, "diluted_shares": 10.0},
            {"fiscal_year": 2022, "period_end_date": "2022-12-31", "revenue": 500.0, "ebitda": 300.0, "shareholders_equity": 400.0, "net_debt": 0.0, "fcf_ex_sbc": 200.0, "diluted_shares": 30.0},
            {"fiscal_year": 2024, "period_end_date": "2024-12-31", "revenue": 500.0, "ebitda": 300.0, "shareholders_equity": 400.0, "net_debt": 0.0, "fcf_ex_sbc": 200.0, "diluted_shares": 90.0},
            {"fiscal_year": 2025, "period_end_date": "2025-12-31", "revenue": 500.0, "ebitda": 300.0, "shareholders_equity": 400.0, "net_debt": 0.0, "fcf_ex_sbc": 200.0, "diluted_shares": 90.0},
        ]
        mh_2 = {
            "splits": [
                {"date": "2024-03-27", "numerator": 3.0, "denominator": 1.0},
                {"date": "2025-12-23", "numerator": 3.0, "denominator": 1.0},
            ],
            "daily_bars": [
                {"date": "2021-12-31", "close": 10.0},
                {"date": "2022-12-30", "close": 10.0},
                {"date": "2024-12-31", "close": 10.0},
                {"date": "2025-12-31", "close": 5.0},
            ],
        }
        snap_2 = compute_valuation_snapshot(
            ticker="TPL",
            annual_rows=annual_rows_2,
            quarterly_rows=[],
            market_history=mh_2,
            market_snapshot={"snapshot_date": "2026-12-11", "price": 5.0},
        )
        self.assertEqual(snap_2["pb_hist_percentile"], 0.25)
        self.assertEqual(snap_2["ev_sales_hist_percentile"], 0.25)

        # 3. 无拆股但因 IPO/并购股本翻倍（COIN/LIN 模式）绝不被误改
        annual_rows_3 = [
            {"fiscal_year": 2022, "period_end_date": "2022-12-31", "revenue": 500.0, "ebitda": 200.0, "shareholders_equity": 300.0, "net_debt": 0.0, "fcf_ex_sbc": 100.0, "diluted_shares": 100.0},
            {"fiscal_year": 2023, "period_end_date": "2023-12-31", "revenue": 500.0, "ebitda": 200.0, "shareholders_equity": 300.0, "net_debt": 0.0, "fcf_ex_sbc": 100.0, "diluted_shares": 220.0},
            {"fiscal_year": 2024, "period_end_date": "2024-12-31", "revenue": 500.0, "ebitda": 200.0, "shareholders_equity": 300.0, "net_debt": 0.0, "fcf_ex_sbc": 100.0, "diluted_shares": 230.0},
            {"fiscal_year": 2025, "period_end_date": "2025-12-31", "revenue": 500.0, "ebitda": 200.0, "shareholders_equity": 300.0, "net_debt": 0.0, "fcf_ex_sbc": 100.0, "diluted_shares": 240.0},
        ]
        snap_3 = compute_valuation_snapshot(
            ticker="COIN",
            annual_rows=annual_rows_3,
            quarterly_rows=[],
            market_history={
                "splits": [],
                "daily_bars": [
                    {"date": "2022-12-30", "close": 10.0},
                    {"date": "2023-12-29", "close": 10.0},
                    {"date": "2024-12-31", "close": 10.0},
                    {"date": "2025-12-31", "close": 10.0},
                ],
            },
            market_snapshot={"snapshot_date": "2026-12-11", "price": 10.0},
        )
        # 2022 市值维持 1000（P/B=3.33），2023-2025 均为 2200-2400（P/B=7.33-8.0），当前 8.0 应为 100%
        self.assertEqual(snap_3["pb_hist_percentile"], 1.0)

    def test_ttm_quarterly_net_buyback_yield_split_safe_and_annual_fallback(self) -> None:
        """ADR-019: net_buyback_yield 优先取最新季报 YoY（兼容跨拆股对齐），无季报时回退年报。"""
        annual_rows = [
            {"fiscal_year": 2024, "period_end_date": "2024-12-31", "revenue": 100.0, "ebitda": 40.0, "shareholders_equity": 50.0, "net_debt": 0.0, "fcf_ex_sbc": 20.0, "diluted_shares": 1000.0},
            {"fiscal_year": 2025, "period_end_date": "2025-12-31", "revenue": 110.0, "ebitda": 44.0, "shareholders_equity": 55.0, "net_debt": 0.0, "fcf_ex_sbc": 22.0, "diluted_shares": 980.0},
        ]
        # 年报显示 +2.0% 回购，但最新 Q3 同比已反转为稀释 -1.5%（1000 -> 1015），且去年 Q3 前后跨过 10:1 拆股（100 -> 1000）
        quarterly_rows = [
            {"fiscal_year": 2025, "fiscal_period": "Q3", "period_end_date": "2025-09-30", "revenue": 25.0, "ebitda": 10.0, "net_debt": 0.0, "fcf_ex_sbc": 5.0, "diluted_shares": 100.0},
            {"fiscal_year": 2025, "fiscal_period": "Q4", "period_end_date": "2025-12-31", "revenue": 25.0, "ebitda": 10.0, "net_debt": 0.0, "fcf_ex_sbc": 5.0, "diluted_shares": 980.0},
            {"fiscal_year": 2026, "fiscal_period": "Q1", "period_end_date": "2026-03-31", "revenue": 26.0, "ebitda": 11.0, "net_debt": 0.0, "fcf_ex_sbc": 5.0, "diluted_shares": 990.0},
            {"fiscal_year": 2026, "fiscal_period": "Q2", "period_end_date": "2026-06-30", "revenue": 27.0, "ebitda": 11.0, "net_debt": 0.0, "fcf_ex_sbc": 5.0, "diluted_shares": 1005.0},
            {"fiscal_year": 2026, "fiscal_period": "Q3", "period_end_date": "2026-09-30", "revenue": 28.0, "ebitda": 12.0, "net_debt": 0.0, "fcf_ex_sbc": 5.0, "diluted_shares": 1015.0},
        ]
        mh = {
            "splits": [{"date": "2025-11-01", "numerator": 10.0, "denominator": 1.0}],
            "daily_bars": [{"date": "2026-12-11", "close": 10.0}],
        }
        snap_q = compute_valuation_snapshot(
            ticker="GOOGL",
            annual_rows=annual_rows,
            quarterly_rows=quarterly_rows,
            market_history=mh,
            market_snapshot={"snapshot_date": "2026-12-11", "price": 10.0},
        )
        self.assertEqual(snap_q["net_buyback_yield"], -0.015)

        # 无季报时（如外企 20-F）回退年报 YoY (+2.0%)
        snap_a = compute_valuation_snapshot(
            ticker="CHKP",
            annual_rows=annual_rows,
            quarterly_rows=[],
            market_history={"splits": [], "daily_bars": [{"date": "2026-12-11", "close": 10.0}]},
            market_snapshot={"snapshot_date": "2026-12-11", "price": 10.0},
        )
        self.assertEqual(snap_a["net_buyback_yield"], 0.02)

    def test_operating_income_xbrl_fallback_with_cross_check(self) -> None:
        """ADR-019: 缺失 OperatingIncomeLoss 时用利润表双向验算推导；偏差超 10% 拒绝；已有标准标签绝不覆盖。"""
        cf_path = self.tmp_dir / "oi_fallback_cf.json"
        cf_path.write_text(
            json.dumps(
                {
                    "facts": {
                        "us-gaap": {
                            "Revenues": {
                                "units": {
                                    "USD": [
                                        # FY2025: 双向完全一致 -> 采纳 oi_bot = 5210
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 27_448_000_000, "form": "10-K", "filed": "2026-02-26"},
                                        # FY2024: 模拟大额非经营偏差（>10%） -> 必须拒绝返回 None
                                        {"start": "2024-01-01", "end": "2024-12-31", "val": 25_000_000_000, "form": "10-K", "filed": "2025-02-26"},
                                        # Q1 2026: 双向一致 -> 采纳
                                        {"start": "2026-01-01", "end": "2026-03-31", "val": 7_451_000_000, "form": "10-Q", "filed": "2026-05-05"},
                                    ]
                                }
                            },
                            "GrossProfit": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 10_317_000_000, "form": "10-K", "filed": "2026-02-26"},
                                        {"start": "2024-01-01", "end": "2024-12-31", "val": 9_000_000_000, "form": "10-K", "filed": "2025-02-26"},
                                        {"start": "2026-01-01", "end": "2026-03-31", "val": 2_652_000_000, "form": "10-Q", "filed": "2026-05-05"},
                                    ]
                                }
                            },
                            "SellingGeneralAndAdministrativeExpense": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 4_311_000_000, "form": "10-K", "filed": "2026-02-26"},
                                        {"start": "2024-01-01", "end": "2024-12-31", "val": 4_000_000_000, "form": "10-K", "filed": "2025-02-26"},
                                        {"start": "2026-01-01", "end": "2026-03-31", "val": 1_270_000_000, "form": "10-Q", "filed": "2026-05-05"},
                                    ]
                                }
                            },
                            "ResearchAndDevelopmentExpense": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 797_000_000, "form": "10-K", "filed": "2026-02-26"},
                                        {"start": "2024-01-01", "end": "2024-12-31", "val": 800_000_000, "form": "10-K", "filed": "2025-02-26"},
                                        {"start": "2026-01-01", "end": "2026-03-31", "val": 210_000_000, "form": "10-Q", "filed": "2026-05-05"},
                                    ]
                                }
                            },
                            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 4_932_000_000, "form": "10-K", "filed": "2026-02-26"},
                                        {"start": "2024-01-01", "end": "2024-12-31", "val": 6_000_000_000, "form": "10-K", "filed": "2025-02-26"},
                                        {"start": "2026-01-01", "end": "2026-03-31", "val": 1_106_000_000, "form": "10-Q", "filed": "2026-05-05"},
                                    ]
                                }
                            },
                            "InterestExpenseNonoperating": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 241_000_000, "form": "10-K", "filed": "2026-02-26"},
                                        {"start": "2024-01-01", "end": "2024-12-31", "val": 200_000_000, "form": "10-K", "filed": "2025-02-26"},
                                        {"start": "2026-01-01", "end": "2026-03-31", "val": 106_000_000, "form": "10-Q", "filed": "2026-05-05"},
                                    ]
                                }
                            },
                            "OtherNonoperatingIncomeExpense": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": -37_000_000, "form": "10-K", "filed": "2026-02-26"},
                                        {"start": "2024-01-01", "end": "2024-12-31", "val": 0, "form": "10-K", "filed": "2025-02-26"},
                                    ]
                                }
                            },
                            "OtherNonoperatingIncome": {
                                "units": {
                                    "USD": [
                                        {"start": "2026-01-01", "end": "2026-03-31", "val": 41_000_000, "form": "10-Q", "filed": "2026-05-05"},
                                    ]
                                }
                            },
                            "DepreciationDepletionAndAmortization": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 1_006_000_000, "form": "10-K", "filed": "2026-02-26"},
                                        {"start": "2026-01-01", "end": "2026-03-31", "val": 272_000_000, "form": "10-Q", "filed": "2026-05-05"},
                                    ]
                                }
                            },
                            "StockholdersEquity": {
                                "units": {
                                    "USD": [
                                        {"end": "2025-12-31", "val": 19_425_000_000, "form": "10-K", "filed": "2026-02-26"},
                                        {"end": "2026-03-31", "val": 19_721_000_000, "form": "10-Q", "filed": "2026-05-05"},
                                    ]
                                }
                            },
                            "CashAndCashEquivalentsAtCarryingValue": {
                                "units": {
                                    "USD": [
                                        {"end": "2025-12-31", "val": 2_000_000_000, "form": "10-K", "filed": "2026-02-26"},
                                    ]
                                }
                            },
                            "LongTermDebtNoncurrent": {
                                "units": {
                                    "USD": [
                                        {"end": "2025-12-31", "val": 8_000_000_000, "form": "10-K", "filed": "2026-02-26"},
                                    ]
                                }
                            },
                            # FY2024 若已有标准标签（模拟只存在某一年）绝不覆盖：这里故意不提供 OperatingIncomeLoss 测试拒绝
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        ann, qtr = parse_company_facts(cf_path)
        by_fy = {r["fiscal_year"]: enrich_financial_period(r) for r in ann}
        self.assertEqual(by_fy[2025]["operating_income"], 5_210_000_000.0)
        self.assertEqual(by_fy[2025]["ebitda"], 6_216_000_000.0)
        self.assertIsNotNone(by_fy[2025]["roic"])
        self.assertIsNone(by_fy[2024]["operating_income"])  # 偏差 > 10%，拒绝采纳

        q1 = enrich_financial_period(qtr[0])
        self.assertEqual(q1["operating_income"], 1_171_000_000.0)
        self.assertEqual(q1["ebitda"], 1_443_000_000.0)

        # 验证已有 OperatingIncomeLoss 绝不被覆盖
        cf_path2 = self.tmp_dir / "oi_existing_cf.json"
        cf_path2.write_text(
            json.dumps(
                {
                    "facts": {
                        "us-gaap": {
                            "Revenues": {"units": {"USD": [{"start": "2025-01-01", "end": "2025-12-31", "val": 1000.0, "form": "10-K", "filed": "2026-02-01"}]}},
                            "GrossProfit": {"units": {"USD": [{"start": "2025-01-01", "end": "2025-12-31", "val": 600.0, "form": "10-K", "filed": "2026-02-01"}]}},
                            "OperatingIncomeLoss": {"units": {"USD": [{"start": "2025-01-01", "end": "2025-12-31", "val": 250.0, "form": "10-K", "filed": "2026-02-01"}]}},
                            "SellingGeneralAndAdministrativeExpense": {"units": {"USD": [{"start": "2025-01-01", "end": "2025-12-31", "val": 300.0, "form": "10-K", "filed": "2026-02-01"}]}},
                            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": {"units": {"USD": [{"start": "2025-01-01", "end": "2025-12-31", "val": 280.0, "form": "10-K", "filed": "2026-02-01"}]}},
                            "InterestExpenseNonoperating": {"units": {"USD": [{"start": "2025-01-01", "end": "2025-12-31", "val": 20.0, "form": "10-K", "filed": "2026-02-01"}]}},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        ann2, _ = parse_company_facts(cf_path2)
        self.assertEqual(ann2[0]["operating_income"], 250.0)

    def test_canadian_40f_ifrs_tags_and_zero_debt(self) -> None:
        """验证加拿大 MJDS 40-F 与 IFRS 标签解析（如 FNV）及安全零负债判定。"""
        cf_path = self.tmp_dir / "fnv_ifrs_cf.json"
        cf_path.write_text(
            json.dumps(
                {
                    "facts": {
                        "ifrs-full": {
                            "RevenueFromContractsWithCustomers": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 1_822_800_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "GrossProfit": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 1_347_300_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "ProfitLossFromOperatingActivities": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 1_354_200_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "ProfitLoss": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 1_112_100_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "FinanceCosts": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 3_100_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "CashFlowsFromUsedInOperatingActivities": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 1_493_700_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 2_400_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "AdjustmentsForSharebasedPayments": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 6_300_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "DepreciationAndAmortisationExpense": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 306_700_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "Assets": {
                                "units": {
                                    "USD": [
                                        {"end": "2025-12-31", "val": 8_241_400_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "Liabilities": {
                                "units": {
                                    "USD": [
                                        {"end": "2025-12-31", "val": 606_100_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "Equity": {
                                "units": {
                                    "USD": [
                                        {"end": "2025-12-31", "val": 7_635_300_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "CashAndCashEquivalents": {
                                "units": {
                                    "USD": [
                                        {"end": "2025-12-31", "val": 670_900_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "NumberOfSharesOutstanding": {
                                "units": {
                                    "shares": [
                                        {"end": "2025-12-31", "val": 192_798_692, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "AdjustedWeightedAverageShares": {
                                "units": {
                                    "shares": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 193_000_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        ann, qtr = parse_company_facts(cf_path)
        self.assertEqual(len(ann), 1)
        self.assertEqual(qtr, [])
        row = enrich_financial_period(ann[0])
        self.assertEqual(row["fiscal_year"], 2025)
        self.assertEqual(row["revenue"], 1_822_800_000.0)
        self.assertEqual(row["gross_profit"], 1_347_300_000.0)
        self.assertEqual(row["operating_income"], 1_354_200_000.0)
        self.assertEqual(row["net_income"], 1_112_100_000.0)
        self.assertEqual(row["interest_expense"], 3_100_000.0)
        self.assertEqual(row["depreciation_amortization"], 306_700_000.0)
        self.assertEqual(row["ebitda"], 1_660_900_000.0)
        self.assertEqual(row["total_debt"], 0.0)
        self.assertAlmostEqual(row["net_debt"], -670_900_000.0)
        self.assertEqual(row["common_shares_out"], 192_798_692.0)

    def test_6k_xbrl_xml_fallback_and_non_consecutive_ttm_guard(self) -> None:
        init_workspace(self.config)
        conn = get_db_connection(self.config)
        try:
            upsert_company(conn, self.config, "FNV", company_name="Franco-Nevada", archetype="real_asset_royalty")
        finally:
            conn.close()

        vault = self.config.raw_vault_dir / "FNV"
        (vault / "sec" / "6-K").mkdir(parents=True, exist_ok=True)
        (vault / "market").mkdir(parents=True, exist_ok=True)

        # companyfacts ends at FY2025 & 2025 Q2 (like real EDGAR FNV)
        (vault / "sec" / "companyfacts.json").write_text(
            json.dumps(
                {
                    "cik": 1456346,
                    "entityName": "FRANCO NEVADA Corp",
                    "facts": {
                        "ifrs-full": {
                            "RevenueFromContractsWithCustomers": {
                                "units": {
                                    "USD": [
                                        {"start": "2024-04-01", "end": "2024-06-30", "val": 260_100_000, "form": "6-K", "filed": "2024-08-14"},
                                        {"start": "2025-04-01", "end": "2025-06-30", "val": 369_400_000, "form": "6-K", "filed": "2025-08-11"},
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 1_822_800_000, "form": "40-F", "filed": "2026-03-19"},
                                    ]
                                }
                            },
                            "ProfitLossFromOperatingActivities": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 1_354_200_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "ProfitLoss": {
                                "units": {
                                    "USD": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 1_112_100_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "Assets": {
                                "units": {
                                    "USD": [
                                        {"end": "2025-12-31", "val": 8_241_400_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "Liabilities": {
                                "units": {
                                    "USD": [
                                        {"end": "2025-12-31", "val": 606_100_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "Equity": {
                                "units": {
                                    "USD": [
                                        {"end": "2025-12-31", "val": 7_635_300_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                            "CashAndCashEquivalents": {
                                "units": {
                                    "USD": [
                                        {"end": "2025-12-31", "val": 670_900_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            },
                        },
                        "dei": {
                            "EntityCommonStockSharesOutstanding": {
                                "units": {
                                    "shares": [
                                        {"end": "2025-12-31", "val": 192_800_000, "form": "40-F", "filed": "2026-03-19"}
                                    ]
                                }
                            }
                        },
                    },
                }
            ),
            encoding="utf-8",
        )

        # Synthetic 2026 Q2 6-K inline XBRL XML (placed BEFORE companyfacts in manifest to also verify engine.py filter)
        (vault / "sec" / "6-K" / "2026-08-12_0001104659-26-094181_xbrl.xml").write_text(
            """<?xml version="1.0" encoding="utf-8"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
            xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
            xmlns:ifrs-full="http://xbrl.ifrs.org/taxonomy/2024-03-27/ifrs-full"
            xmlns:dei="http://xbrl.sec.gov/dei/2025">
  <xbrli:context id="c_q2_2026">
    <xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">0001456346</xbrli:identifier></xbrli:entity>
    <xbrli:period><xbrli:startDate>2026-04-01</xbrli:startDate><xbrli:endDate>2026-06-30</xbrli:endDate></xbrli:period>
  </xbrli:context>
  <xbrli:context id="c_q2_2026_dim">
    <xbrli:entity>
      <xbrli:identifier scheme="http://www.sec.gov/CIK">0001456346</xbrli:identifier>
      <xbrli:segment><xbrldi:explicitMember dimension="ifrs-full:SegmentsAxis">fnv:GoldMember</xbrldi:explicitMember></xbrli:segment>
    </xbrli:entity>
    <xbrli:period><xbrli:startDate>2026-04-01</xbrli:startDate><xbrli:endDate>2026-06-30</xbrli:endDate></xbrli:period>
  </xbrli:context>
  <xbrli:context id="c_inst_2026">
    <xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">0001456346</xbrli:identifier></xbrli:entity>
    <xbrli:period><xbrli:instant>2026-06-30</xbrli:instant></xbrli:period>
  </xbrli:context>
  <xbrli:unit id="u_usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
  <xbrli:unit id="u_cad"><xbrli:measure>iso4217:CAD</xbrli:measure></xbrli:unit>
  <xbrli:unit id="u_sh"><xbrli:measure>shares</xbrli:measure></xbrli:unit>
  <dei:DocumentFiscalPeriodFocus contextRef="c_q2_2026">Q2</dei:DocumentFiscalPeriodFocus>
  <ifrs-full:RevenueFromContractsWithCustomers contextRef="c_q2_2026" unitRef="u_usd">580900000</ifrs-full:RevenueFromContractsWithCustomers>
  <ifrs-full:RevenueFromContractsWithCustomers contextRef="c_q2_2026_dim" unitRef="u_usd">400000000</ifrs-full:RevenueFromContractsWithCustomers>
  <ifrs-full:RevenueFromContractsWithCustomers contextRef="c_q2_2026" unitRef="u_cad">999999999</ifrs-full:RevenueFromContractsWithCustomers>
  <ifrs-full:ProfitLossFromOperatingActivities contextRef="c_q2_2026" unitRef="u_usd">445700000</ifrs-full:ProfitLossFromOperatingActivities>
  <ifrs-full:ProfitLoss contextRef="c_q2_2026" unitRef="u_usd">354000000</ifrs-full:ProfitLoss>
  <ifrs-full:CashFlowsFromUsedInOperatingActivities contextRef="c_q2_2026" unitRef="u_usd">482500000</ifrs-full:CashFlowsFromUsedInOperatingActivities>
  <ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities contextRef="c_q2_2026" unitRef="u_usd">100000</ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities>
  <ifrs-full:AdjustedWeightedAverageShares contextRef="c_q2_2026" unitRef="u_sh">193300000</ifrs-full:AdjustedWeightedAverageShares>
  <ifrs-full:Assets contextRef="c_inst_2026" unitRef="u_usd">8922200000</ifrs-full:Assets>
  <ifrs-full:Liabilities contextRef="c_inst_2026" unitRef="u_usd">681500000</ifrs-full:Liabilities>
  <ifrs-full:Equity contextRef="c_inst_2026" unitRef="u_usd">8240700000</ifrs-full:Equity>
  <ifrs-full:CashAndCashEquivalents contextRef="c_inst_2026" unitRef="u_usd">1014200000</ifrs-full:CashAndCashEquivalents>
</xbrli:xbrl>
""",
            encoding="utf-8",
        )
        record_artifact(
            self.config,
            "FNV",
            {
                "artifact_id": "sec_6k_xbrl_2026-08-12_0001104659-26-094181",
                "source": "sec_edgar",
                "doc_type": "sec_company_facts",
                "relative_path": "sec/6-K/2026-08-12_0001104659-26-094181_xbrl.xml",
                "status": "ok",
            },
        )
        record_artifact(
            self.config,
            "FNV",
            {
                "artifact_id": "sec_company_facts_latest",
                "source": "sec_edgar",
                "doc_type": "sec_company_facts",
                "relative_path": "sec/companyfacts.json",
                "status": "ok",
            },
        )

        res = compute_ticker_metrics(self.config, "FNV")
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["quarterly_periods"], 3)

        conn = get_db_connection(self.config)
        try:
            q2_row = conn.execute(
                "SELECT * FROM financial_periods WHERE ticker='FNV' AND period_type='quarterly' AND period_end_date='2026-06-30'"
            ).fetchone()
            self.assertIsNotNone(q2_row)
            self.assertEqual(q2_row["fiscal_year"], 2026)
            self.assertEqual(q2_row["fiscal_period"], "Q2")
            self.assertEqual(q2_row["revenue"], 580_900_000.0)
            self.assertEqual(q2_row["operating_income"], 445_700_000.0)
            self.assertEqual(q2_row["net_income"], 354_000_000.0)
            self.assertEqual(q2_row["ocf"], 482_500_000.0)
            self.assertEqual(q2_row["capex"], 100_000.0)
            self.assertEqual(q2_row["total_debt"], 0.0)
            self.assertAlmostEqual(q2_row["net_debt"], -1_014_200_000.0)
        finally:
            conn.close()

        # Verify non-consecutive quarters do NOT get summed as fake TTM
        ann, qtrs = parse_company_facts(vault / "sec" / "companyfacts.json", ticker_vault=vault)
        snap = compute_valuation_snapshot(
            ticker="FNV",
            annual_rows=[enrich_financial_period(r) for r in ann],
            quarterly_rows=[enrich_financial_period(r) for r in qtrs],
            market_history={"daily_bars": [{"date": "2026-12-14", "close": 246.63}], "splits": [], "dividends": []},
            market_snapshot={"price": 246.63, "snapshot_date": "2026-12-14"},
        )
        # market_cap = 246.63 * 193.3M = ~47.6736B; rev_ttm must fall back to FY2025 1.8228B (ev_sales ~ 25.6x), NOT 2024Q2+2025Q2+2026Q2 sum
        self.assertIsNotNone(snap["ev_sales"])
        self.assertGreater(snap["ev_sales"], 20.0)

    def test_debt_no_double_count_zero_rev_override_10k_q4_guard_and_roic_guards(self) -> None:
        """覆盖本次审计修复的五大算账边界：总负债防翻倍、0占位营收覆盖、10-K 3个月错标、EPS防相减、ROIC缺值/极小分母保护。"""
        cf_path = self.tmp_dir / "audit_fixes_cf.json"
        cf_path.write_text(
            json.dumps(
                {
                    "facts": {
                        "us-gaap": {
                            "Revenues": {
                                "units": {
                                    "USD": [
                                        # 1. 零占位旧报 vs 正值 SalesRevenueNet
                                        {"start": "2024-01-01", "end": "2024-12-31", "val": 0, "form": "10-K", "filed": "2026-02-20"},
                                        # 2. 10-K fp='FY' 误标为 3 个月跨度却填全年数字（ORCL 模式）
                                        {"start": "2025-10-01", "end": "2025-12-31", "val": 20_000_000_000, "form": "10-K", "fp": "FY", "filed": "2026-02-20"},
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 20_000_000_000, "form": "10-K", "fp": "FY", "filed": "2026-02-20"},
                                        {"start": "2025-07-01", "end": "2025-09-30", "val": 5_000_000_000, "form": "10-Q", "fp": "Q3", "filed": "2025-11-05"},
                                        {"start": "2025-01-01", "end": "2025-09-30", "val": 14_500_000_000, "form": "10-Q", "fp": "Q3", "filed": "2025-11-05"},
                                    ]
                                }
                            },
                            "SalesRevenueNet": {
                                "units": {
                                    "USD": [
                                        {"start": "2024-01-01", "end": "2024-12-31", "val": 18_000_000_000, "form": "10-K", "filed": "2026-02-20"},
                                    ]
                                }
                            },
                            "OperatingIncomeLoss": {
                                "units": {
                                    "USD": [
                                        {"start": "2024-01-01", "end": "2024-12-31", "val": 2_000_000_000, "form": "10-K", "filed": "2026-02-20"},
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 2_500_000_000, "form": "10-K", "filed": "2026-02-20"},
                                    ]
                                }
                            },
                            "EarningsPerShareDiluted": {
                                "units": {
                                    "USD/shares": [
                                        {"start": "2025-01-01", "end": "2025-12-31", "val": 3.66, "form": "10-K", "fp": "FY", "filed": "2026-02-20"},
                                        {"start": "2025-01-01", "end": "2025-09-30", "val": 26.26, "form": "10-Q", "fp": "Q3", "filed": "2025-11-05"},
                                    ]
                                }
                            },
                            # 3. LongTermDebt + ConvertibleDebtCurrent 不可翻倍（PANW 模式）
                            "LongTermDebt": {
                                "units": {
                                    "USD": [{"end": "2025-12-31", "val": 3_682_100_000, "form": "10-K", "filed": "2026-02-20"}]
                                }
                            },
                            "ConvertibleDebtCurrent": {
                                "units": {
                                    "USD": [{"end": "2025-12-31", "val": 3_682_100_000, "form": "10-K", "filed": "2026-02-20"}]
                                }
                            },
                            # 4. 极微投入资本奇异点（CHKP FY2024 模式：Equity=2789.4M, Cash=2783.8M -> IC=5.6M）
                            "StockholdersEquity": {
                                "units": {
                                    "USD": [
                                        {"end": "2024-12-31", "val": 2_789_400_000, "form": "10-K", "filed": "2025-02-20"},
                                        {"end": "2025-12-31", "val": 10_000_000_000, "form": "10-K", "filed": "2026-02-20"},
                                    ]
                                }
                            },
                            "CashAndCashEquivalentsAtCarryingValue": {
                                "units": {
                                    "USD": [
                                        {"end": "2024-12-31", "val": 2_783_800_000, "form": "10-K", "filed": "2025-02-20"},
                                        {"end": "2025-12-31", "val": 4_000_000_000, "form": "10-K", "filed": "2026-02-20"},
                                    ]
                                }
                            },
                            "Assets": {
                                "units": {
                                    "USD": [
                                        {"end": "2024-12-31", "val": 6_000_000_000, "form": "10-K", "filed": "2025-02-20"},
                                    ]
                                }
                            },
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        ann, qtr = parse_company_facts(cf_path)
        by_fy = {r["fiscal_year"]: enrich_financial_period(r) for r in ann}
        by_q = {r["period_end_date"]: enrich_financial_period(r) for r in qtr}

        self.assertEqual(by_fy[2024]["revenue"], 18_000_000_000.0)
        self.assertIsNone(by_fy[2024]["roic"])  # 极微投入资本奇异点返回 None，绝不算 13,609%
        self.assertEqual(by_fy[2025]["total_debt"], 3_682_100_000.0)  # 绝不翻倍成 7.36B
        self.assertEqual(by_q["2025-12-31"]["revenue"], 5_500_000_000.0)  # Q4 = 20B - 14.5B，而非 20B
        self.assertIsNone(by_q["2025-12-31"]["eps_diluted"])  # EPS 不跨拆股做减法

        # 5. 缺失 cash 或 total_debt 时，_compute_roic 绝不静默填 0
        no_cash = dict(ann[1])
        no_cash["cash_and_st_inv"] = None
        self.assertIsNone(enrich_financial_period(no_cash)["roic"])

        # 6. TTM 估值快照绝不静默混入旧 FY 的 ebitda（防止 CME ev_ebitda > ev_ebit）
        ann_cme = [
            {"fiscal_year": 2025, "period_end_date": "2025-12-31", "revenue": 100.0, "operating_income": 60.0, "ebitda": 70.0, "net_income": 50.0, "shareholders_equity": 100.0, "net_debt": 0.0, "fcf_standard": 50.0, "fcf_ex_sbc": 45.0, "diluted_shares": 10.0}
        ]
        q_cme = [
            {"fiscal_year": 2025, "fiscal_period": "Q4", "period_end_date": "2025-12-31", "revenue": 30.0, "operating_income": 20.0, "ebitda": None, "net_income": 15.0, "diluted_shares": 10.0},
            {"fiscal_year": 2026, "fiscal_period": "Q1", "period_end_date": "2026-03-31", "revenue": 30.0, "operating_income": 20.0, "ebitda": 22.0, "net_income": 15.0, "diluted_shares": 10.0},
            {"fiscal_year": 2026, "fiscal_period": "Q2", "period_end_date": "2026-06-30", "revenue": 30.0, "operating_income": 20.0, "ebitda": 22.0, "net_income": 15.0, "diluted_shares": 10.0},
            {"fiscal_year": 2026, "fiscal_period": "Q3", "period_end_date": "2026-09-30", "revenue": 30.0, "operating_income": 20.0, "ebitda": 22.0, "net_income": 15.0, "shareholders_equity": 110.0, "net_debt": 0.0, "diluted_shares": 10.0},
        ]
        snap_cme = compute_valuation_snapshot(
            ticker="CME",
            annual_rows=ann_cme,
            quarterly_rows=q_cme,
            market_history={"daily_bars": [{"date": "2026-12-14", "close": 100.0}], "splits": [], "dividends": []},
            market_snapshot={"price": 100.0, "snapshot_date": "2026-12-14"},
        )
        self.assertIsNotNone(snap_cme["ev_ebit"])
        self.assertIsNone(snap_cme["ev_ebitda"])  # 不得回退旧 FY2025 制造 ev_ebitda > ev_ebit

    def test_first_filing_date_preserves_original_release_and_latest_restated_value(self) -> None:
        """RFC-007: 比较期副本不得将 filing_date 推迟 1 年，同时数值仍取最新重述口径。"""
        with tempfile.TemporaryDirectory() as tmp:
            cf_path = Path(tmp) / "companyfacts.json"
            cf_path.write_text(
                json.dumps(
                    {
                        "facts": {
                            "us-gaap": {
                                "Revenues": {
                                    "units": {
                                        "USD": [
                                            # 2023-04-30 季报：原报 2023-05-26，比较期副本 2024-05-29（含轻微重述）
                                            {"start": "2023-01-30", "end": "2023-04-30", "val": 7_192_000_000, "form": "10-Q", "fp": "Q1", "filed": "2023-05-26"},
                                            {"start": "2023-01-30", "end": "2023-04-30", "val": 7_200_000_000, "form": "10-Q", "fp": "Q1", "filed": "2024-05-29"},
                                            # 异常脏日期（filed < period_end_date），必须忽略
                                            {"start": "2023-01-30", "end": "2023-04-30", "val": 7_192_000_000, "form": "10-Q", "fp": "Q1", "filed": "2023-04-01"},
                                            # 年报原报 2024-02-21，次年比较期 2025-02-26；以及 10-K 中 fp='FY' 错标 3 个月记录
                                            {"start": "2023-01-30", "end": "2024-01-28", "val": 60_922_000_000, "form": "10-K", "fp": "FY", "filed": "2024-02-21"},
                                            {"start": "2023-01-30", "end": "2024-01-28", "val": 60_922_000_000, "form": "10-K", "fp": "FY", "filed": "2025-02-26"},
                                            {"start": "2023-10-30", "end": "2024-01-28", "val": 22_103_000_000, "form": "10-K", "fp": "FY", "filed": "2024-02-20"},
                                            # 非 Q4（Q3 2023-10-29）的 10-K fp='FY' 3 个月错标记录，必须被跳过以免遮蔽真实 10-Q 首报日 2023-11-21
                                            {"start": "2023-07-31", "end": "2023-10-29", "val": 18_120_000_000, "form": "10-K", "fp": "FY", "filed": "2023-11-10"},
                                            {"start": "2023-07-31", "end": "2023-10-29", "val": 18_120_000_000, "form": "10-Q", "fp": "Q3", "filed": "2023-11-21"},
                                            {"start": "2023-01-30", "end": "2023-10-29", "val": 38_819_000_000, "form": "10-Q", "fp": "Q3", "filed": "2023-11-21"},
                                        ]
                                    }
                                }
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            ann, qtr = parse_company_facts(cf_path, min_year=2023)
            ann_map = {r["period_end_date"]: r for r in ann}
            qtr_map = {r["period_end_date"]: r for r in qtr}

            # 季度：filing_date 恢复原报日 2023-05-26，但 val 保留最新重述值 7.20B
            self.assertEqual(qtr_map["2023-04-30"]["filing_date"], "2023-05-26")
            self.assertEqual(qtr_map["2023-04-30"]["revenue"], 7_200_000_000.0)

            # 年度：filing_date 恢复原报日 2024-02-21（不被 2025-02-26 覆盖）
            self.assertEqual(ann_map["2024-01-28"]["filing_date"], "2024-02-21")
            # Q3：验证非 Q4 10-K fp='FY' 3 个月错标记录 2023-11-10 已被跳过，返回真实 10-Q 首报日 2023-11-21
            self.assertEqual(qtr_map["2023-10-29"]["filing_date"], "2023-11-21")
            # Q4：优先对齐年报首报日 2024-02-21，忽略 10-K fp='FY' 的 3 个月错标记录 2024-02-20
            self.assertEqual(qtr_map["2024-01-28"]["fiscal_period"], "Q4")
            self.assertEqual(qtr_map["2024-01-28"]["filing_date"], "2024-02-21")

    def test_segmented_cogs_prefers_closest_revenue_when_original_10q_missing(self) -> None:
        """RFC-007 回归：缺失原报 10-Q 时，不得因新文件披露日更近而把 0.5% 相近的 Q3 成本错配给 Q2。"""
        from modules.metrics_engine.xbrl_parser import _extract_segmented_cost_of_revenue_from_filings

        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            q_dir = vault / "sec" / "10-Q"
            q_dir.mkdir(parents=True)
            # 模拟 ORCL 磁盘仅含 2025-12-11 (Q2 FY25 比较期 rev=14059, COGS=4085) 与 2026-03-11 (Q3 FY25 rev=14130, COGS=4195)
            (q_dir / "2025-12-11_10-Q.txt").write_text(
                "\n".join(
                    [
                        "FilingDate: 2025-12-11",
                        "Total revenues",
                        "14,059",
                        "Operating expenses:",
                        "Cloud services and license support",
                        "2,746",
                        "Services",
                        "172",
                        "Hardware",
                        "1,167",
                        "Sales and marketing",
                        "2,000",
                        "Total operating expenses",
                        "6,085",
                        "Operating income",
                        "7,974",
                    ]
                ),
                encoding="utf-8",
            )
            (q_dir / "2026-03-11_10-Q.txt").write_text(
                "\n".join(
                    [
                        "FilingDate: 2026-03-11",
                        "Total revenues",
                        "14,130",
                        "Operating expenses:",
                        "Cloud services and license support",
                        "2,882",
                        "Services",
                        "197",
                        "Hardware",
                        "1,116",
                        "Sales and marketing",
                        "2,000",
                        "Total operating expenses",
                        "6,195",
                        "Operating income",
                        "7,935",
                    ]
                ),
                encoding="utf-8",
            )
            q_rows = [
                {
                    "period_type": "quarterly",
                    "fiscal_year": 2025,
                    "fiscal_period": "Q2",
                    "period_end_date": "2024-11-30",
                    "filing_date": "2024-12-10",  # 原报日磁盘不存在
                    "revenue": 14_059_000_000.0,
                    "cost_of_revenue": None,
                    "gross_profit": None,
                }
            ]
            filled = _extract_segmented_cost_of_revenue_from_filings(vault, [], q_rows)
            self.assertEqual(filled, 1)
            self.assertEqual(q_rows[0]["cost_of_revenue"], 4_085_000_000.0)
            self.assertEqual(q_rows[0]["gross_profit"], 9_974_000_000.0)



if __name__ == "__main__":
    unittest.main()

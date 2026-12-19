"""briefing_engine 单元测试：覆盖委托单校验、置信度体检、双链防幻觉过滤、反链查询与全流程落盘。"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from modules.briefing_engine import (
    MandateValidationError,
    build_anchor_catalog,
    build_confidence_audit,
    compute_period_alignment,
    evaluate_hard_exclusions,
    generate_briefing,
    query_links_for_anchor,
    query_links_for_ticker,
    validate_and_merge_links,
    validate_mandate,
)
from modules.core_store import (
    get_db_connection,
    init_workspace,
    load_config,
    seed_golden_samples,
)
from modules.qualitative_curator.llm_client import LlmClient, LlmResponse

REPO_ROOT = Path(__file__).resolve().parents[3]


class _FakeReasonerClient(LlmClient):
    def __init__(self, config, payload: dict) -> None:
        super().__init__(config, max_retries=0)
        self._payload = payload

    def chat_json(self, tier: str, system_prompt: str, user_prompt: str, *, max_tokens: int = 32768):
        return (
            self._payload,
            LlmResponse(
                tier=tier,
                provider="mock",
                model="mock-reasoner",
                content=json.dumps(self._payload, ensure_ascii=False),
            ),
        )


class BriefingEngineTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="harness_briefing_test_"))
        shutil.copytree(REPO_ROOT / "contracts", self.tmp_dir / "contracts")
        self._env_patch = mock.patch.dict(os.environ, {}, clear=True)
        self._env_patch.start()
        self.config = load_config(project_root=self.tmp_dir)
        init_workspace(self.config)
        seed_golden_samples(self.config)

        # 写入最小真实模拟指标供 MU 与 ORCL 联调
        conn = get_db_connection(self.config)
        try:
            for ticker, rev, roic, cap_dep, nd_eb, fcf_ex in (
                ("MU", 133_000_000_000, 0.84, 3.23, -0.35, 57_000_000_000),
                ("ORCL", 67_000_000_000, 0.11, 5.99, 3.27, -28_000_000_000),
            ):
                conn.execute(
                    """
                    INSERT INTO financial_periods (
                        ticker, period_type, fiscal_year, fiscal_period, period_end_date,
                        source, revenue, roic, capex_to_dep, net_debt_to_ebitda, fcf_ex_sbc,
                        rpo_backlog, updated_at
                    ) VALUES (?, 'annual', 2026, 'FY', '2026-09-01', 'sec_edgar', ?, ?, ?, ?, ?, ?, '2026-12-11T00:00:00Z')
                    """,
                    (ticker, rev, roic, cap_dep, nd_eb, fcf_ex, 664_000_000_000 if ticker == "ORCL" else 134_000_000_000),
                )
                conn.execute(
                    """
                    INSERT INTO valuation_snapshots (
                        ticker, snapshot_date, price, market_cap, enterprise_value,
                        pb, pb_hist_percentile, ev_sales, ev_sales_hist_percentile,
                        fcf_yield_ex_sbc, history_years_used, source, updated_at
                    ) VALUES (?, '2026-12-10', 100.0, 300000000000, 350000000000,
                              5.0, 0.9, 5.5, 0.9, 0.05, 10.0, 'sec_edgar+yahoo_finance', '2026-12-11T00:00:00Z')
                    """,
                    (ticker,),
                )
            # 插入一笔自主卖出与一笔 10b5-1 计划卖出
            conn.execute(
                """
                INSERT INTO insider_trades (
                    ticker, trade_uid, transaction_date, transaction_type, is_10b5_1,
                    shares, price, total_value, source, updated_at
                ) VALUES
                    ('MU', 't1', '2026-10-15', 'S-Sale', 0, 1000, 700, 700000, 'sec_edgar', '2026-12-11T00:00:00Z'),
                    ('MU', 't2', '2026-10-16', 'S-Sale', 1, 2000, 700, 1400000, 'sec_edgar', '2026-12-11T00:00:00Z')
                """
            )
            conn.commit()
        finally:
            conn.close()

    def tearDown(self) -> None:
        self._env_patch.stop()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # --- 1. 委托单契约校验 ---

    def test_mandate_validation_accepts_valid_and_rejects_invalid(self) -> None:
        valid = validate_mandate(
            {
                "mandate_id": "test_01",
                "domain": "AI算力周期",
                "tickers": ["mu", "ORCL", "MU"],
                "holding_horizon": "medium",
                "cycle_thesis": "算力资本开支扩张",
            }
        )
        self.assertEqual(valid["tickers"], ["MU", "ORCL"])

        with self.assertRaises(MandateValidationError):
            validate_mandate(
                {
                    "mandate_id": "bad_horizon",
                    "domain": "Test",
                    "tickers": ["MU"],
                    "holding_horizon": "forever",
                    "cycle_thesis": "x",
                }
            )
        with self.assertRaises(MandateValidationError):
            validate_mandate(
                {
                    "mandate_id": "bad id with space",
                    "domain": "Test",
                    "tickers": ["MU"],
                    "holding_horizon": "short",
                    "cycle_thesis": "x",
                }
            )

    # --- 2. 双链防幻觉节点过滤与双向反查 ---

    def test_evidence_links_reject_hallucinated_anchors_and_support_backlinks(self) -> None:
        catalog = {
            "MU:metric:FY2026:capex_to_dep": {"anchor_id": "MU:metric:FY2026:capex_to_dep", "ticker": "MU", "grade": "A", "label": "CapEx/Dep 3.23x"},
            "ORCL:metric:latest:rpo_backlog": {"anchor_id": "ORCL:metric:latest:rpo_backlog", "ticker": "ORCL", "grade": "A", "label": "RPO $664B"},
        }
        existing = {"schema_version": "1.0.0", "updated_at": "2026-12-11T00:00:00Z", "links": []}
        raw_links = [
            {
                "source_id": "MU:metric:FY2026:capex_to_dep",
                "relation": "depends_on",
                "target_id": "ORCL:metric:latest:rpo_backlog",
                "rationale": "上游存储大幅扩产高度依赖下游云厂积压算力订单持续兑现",
            },
            {
                "source_id": "MU:fake_hallucinated_node",
                "relation": "supports",
                "target_id": "ORCL:metric:latest:rpo_backlog",
                "rationale": "编造节点应被门禁拦截",
            },
        ]
        merged, accepted, rejected = validate_and_merge_links(
            existing, raw_links, catalog, mandate_id="m1"
        )
        self.assertEqual(len(accepted), 1)
        self.assertEqual(len(rejected), 1)
        self.assertEqual(accepted[0]["source_grade"], "A")

        # 反向链接查询：查 ORCL RPO 必须能反查到 MU 对它的依赖！
        bl = query_links_for_anchor(merged, "ORCL:metric:latest:rpo_backlog")
        self.assertEqual(len(bl["incoming"]), 1)
        self.assertEqual(bl["incoming"][0]["source_id"], "MU:metric:FY2026:capex_to_dep")

        by_ticker = query_links_for_ticker(merged, "ORCL")
        self.assertEqual(len(by_ticker["cross_company"]), 1)

    def test_theme_hub_links_and_upcoming_30d_calendar(self) -> None:
        from datetime import date
        from modules.briefing_engine import build_theme_hub_catalog, estimate_upcoming_catalysts

        catalog = build_theme_hub_catalog()
        catalog["MU:metric:latest:rpo_backlog"] = {
            "anchor_id": "MU:metric:latest:rpo_backlog",
            "ticker": "MU",
            "grade": "A",
            "label": "MU RPO",
        }
        merged, accepted, rejected = validate_and_merge_links(
            {"schema_version": "1.0.0", "updated_at": "2026-12-11T00:00:00Z", "links": []},
            [
                {
                    "source_id": "MU:metric:latest:rpo_backlog",
                    "relation": "depends_on",
                    "target_id": "Theme:Hyperscaler_AI_CapEx",
                    "rationale": "上游存储长约需求经由 AI 算力资本开支主题枢纽传导",
                }
            ],
            catalog,
            mandate_id="m_theme",
        )
        self.assertEqual(len(accepted), 1)
        self.assertEqual(len(rejected), 0)
        self.assertEqual(accepted[0]["target_ticker"], "THEME")
        bl_theme = query_links_for_anchor(merged, "Theme:Hyperscaler_AI_CapEx")
        self.assertEqual(len(bl_theme["incoming"]), 1)

        # 去年 2025-12-18 发过 10-Q -> 2026-12-11 应预警 7 天后的财报窗口
        fake_bundle = {
            "ticker": "MU",
            "submissions": {
                "filings": {
                    "recent": {
                        "form": ["10-Q"],
                        "filingDate": ["2025-12-18"],
                    }
                }
            },
        }
        events = estimate_upcoming_catalysts(fake_bundle, as_of_date=date(2026, 12, 11))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["urgency"], "IMMINENT")
        self.assertEqual(events[0]["days_until"], 7)

    # --- 3. 硬排雷与置信度体检测试 ---

    def test_hard_exclusions_and_confidence_audit(self) -> None:
        fake_bundle = {
            "ticker": "ORCL",
            "manifest": {"artifacts": []},
            "valuation_snapshot": {"market_cap": 290e9, "history_years_used": 4.0, "pb": 4.3},
            "annuals": [{"fiscal_year": 2026, "net_debt_to_ebitda": 3.27, "fcf_ex_sbc": -28e9}],
            "insider_trades": [
                {"transaction_type": "S-Sale", "is_10b5_1": 0, "total_value": 500000},
                {"transaction_type": "S-Sale", "is_10b5_1": 1, "total_value": 1000000},
            ],
            "knowledge": None,
            "owner_note": None,
        }
        ex = evaluate_hard_exclusions(
            fake_bundle, {"max_net_debt_to_ebitda": 3.0, "require_positive_fcf_ex_sbc": True}
        )
        self.assertEqual(ex["status"], "FLAGGED")
        self.assertEqual(len(ex["flags"]), 2)

        conf = build_confidence_audit(fake_bundle)
        self.assertEqual(conf["overall_coverage"], "LOW")
        self.assertEqual(conf["insider_summary"]["autonomous_sells_count"], 1)
        self.assertEqual(conf["insider_summary"]["planned_10b5_1_sells_count"], 1)

        # 历史分位样本 < 6 年时，估值锚点权威等级自动降为 Grade C
        cat = build_anchor_catalog(fake_bundle)
        self.assertEqual(cat["ORCL:valuation:pb"]["grade"], "C")

    def test_ttm_leverage_roic_parity_and_post_period_capital_event_gap(self) -> None:
        fake_bundle = {
            "ticker": "ORCL",
            "company": {"archetype": "transition_capex"},
            "manifest": {"artifacts": []},
            "valuation_snapshot": {"market_cap": 290e9, "history_years_used": 10.0, "pb": 4.3},
            "annuals": [
                {
                    "fiscal_year": 2026,
                    "period_end_date": "2026-05-31",
                    "ebitda": 29900e6,
                    "operating_income": 20606e6,
                    "interest_expense": 4599e6,
                    "roic": 0.1161,
                    "net_debt": 97647e6,
                    "net_debt_to_ebitda": 3.27,
                    "fcf_ex_sbc": -28497e6,
                }
            ],
            "quarterlies": [
                {
                    "fiscal_year": 2027,
                    "fiscal_period": "Q1",
                    "period_end_date": "2026-08-31",
                    "ebitda": 10086e6,
                    "operating_income": 6728e6,
                    "interest_expense": 1428e6,
                    "net_debt": 88260e6,
                    "total_debt": 125337e6,
                    "shareholders_equity": 66772e6,
                    "cash_and_st_inv": 37077e6,
                    "fcf_ex_sbc": -6520e6,
                },
                {
                    "fiscal_year": 2026,
                    "fiscal_period": "Q4",
                    "period_end_date": "2026-05-31",
                    "ebitda": 8980e6,
                    "operating_income": 6133e6,
                    "interest_expense": 1439e6,
                    "fcf_ex_sbc": -3080e6,
                },
                {
                    "fiscal_year": 2026,
                    "fiscal_period": "Q3",
                    "period_end_date": "2026-02-28",
                    "ebitda": 8030e6,
                    "operating_income": 5464e6,
                    "interest_expense": 1180e6,
                    "fcf_ex_sbc": -10000e6,
                },
                {
                    "fiscal_year": 2026,
                    "fiscal_period": "Q2",
                    "period_end_date": "2025-11-30",
                    "ebitda": 6842e6,
                    "operating_income": 4731e6,
                    "interest_expense": 1057e6,
                    "fcf_ex_sbc": -13934e6,
                },
            ],
            "submissions": {
                "filings": {
                    "recent": {
                        "form": ["424B5", "8-K"],
                        "filingDate": ["2026-11-04", "2026-11-04"],
                        "items": ["", "8.01"],
                        "primaryDocument": ["prop.htm", "8k.htm"],
                    }
                }
            },
            "knowledge": None,
            "owner_note": None,
        }
        pa = compute_period_alignment(fake_bundle)
        fake_bundle["period_alignment"] = pa
        self.assertEqual(pa["ttm_ebitda"], 33938e6)
        self.assertEqual(pa["ttm_net_debt_to_ebitda"], 2.6006)
        self.assertEqual(pa["ttm_interest_coverage"], 4.5172)
        self.assertAlmostEqual(pa["ttm_roic"], 0.1175, places=4)

        cat = build_anchor_catalog(fake_bundle)
        self.assertIn("ORCL:metric:TTM:net_debt_to_ebitda", cat)
        self.assertIn("ORCL:metric:TTM:roic", cat)

        conf = build_confidence_audit(fake_bundle)
        self.assertEqual(len(conf["post_period_capital_events"]), 1)
        self.assertTrue(any("424B5" in g for g in conf["gaps"]))

    def test_already_filed_catalyst_suppressed_and_negative_invested_capital_roic(self) -> None:
        """ADR-013: RBRK 提前交 10-Q 不再报过期负天数，且 FTNT 负投入资本明确说明原因。"""
        from datetime import date
        from modules.briefing_engine.confidence import estimate_upcoming_catalysts

        # RBRK 去年 2025-12-08 交 10-Q，今年已于 2026-12-02 提前交表，2026-12-11 不应再提示 days_until=-3
        rbrk_bundle = {
            "ticker": "RBRK",
            "submissions": {
                "filings": {
                    "recent": {
                        "form": ["10-Q", "10-Q"],
                        "filingDate": ["2026-12-02", "2025-12-08"],
                    }
                }
            },
        }
        self.assertEqual(estimate_upcoming_catalysts(rbrk_bundle, as_of_date=date(2026, 12, 11)), [])

        # ORCL 去年 2025-12-11 交 10-Q，今年尚未交表，应保留 IMMINENT 提醒
        orcl_bundle = {
            "ticker": "ORCL",
            "submissions": {
                "filings": {
                    "recent": {
                        "form": ["10-Q"],
                        "filingDate": ["2025-12-11"],
                    }
                }
            },
        }
        orcl_events = estimate_upcoming_catalysts(orcl_bundle, as_of_date=date(2026, 12, 11))
        self.assertEqual(len(orcl_events), 1)
        self.assertEqual(orcl_events[0]["days_until"], 0)
        self.assertEqual(orcl_events[0]["urgency"], "IMMINENT")

        # 若 4 天后（2026-12-15）仍未披露新 10-Q，应标为 AWAITING_FILING 而非静默消失
        orcl_overdue = estimate_upcoming_catalysts(orcl_bundle, as_of_date=date(2026, 12, 15))
        self.assertEqual(len(orcl_overdue), 1)
        self.assertEqual(orcl_overdue[0]["days_until"], -4)
        self.assertEqual(orcl_overdue[0]["urgency"], "AWAITING_FILING")
        # 已提前交表的 RBRK 在 2026-12-15 依然不应误报
        self.assertEqual(estimate_upcoming_catalysts(rbrk_bundle, as_of_date=date(2026, 12, 15)), [])

        # FTNT 负投入资本（净现金 $3.25B > 净资产 $2.25B）
        ftnt_bundle = {
            "ticker": "FTNT",
            "annuals": [
                {
                    "fiscal_year": 2025,
                    "period_end_date": "2025-12-31",
                    "total_debt": 1_000e6,
                    "cash_and_st_inv": 4_250e6,
                    "net_debt": -3_250e6,
                    "shareholders_equity": 2_250e6,
                    "operating_income": 1_800e6,
                    "roic": None,
                }
            ],
            "quarterlies": [],
        }
        pa = compute_period_alignment(ftnt_bundle)
        self.assertIsNone(pa["ttm_roic"])
        self.assertIn("负投入资本", pa["ttm_roic_basis"])

    # --- 4. 端到端简报生成与落盘 ---

    def test_generate_briefing_end_to_end(self) -> None:
        mock_out = {
            "executive_summary": "测试总览：MU 与 ORCL 处于 AI 算力资本开支周期的不同节点。",
            "horizon_consistency_check": [
                {"ticker": "MU", "alignment": "MISMATCH", "assessment": "周期高位 90% 分位存在回撤风险"},
                {"ticker": "ORCL", "alignment": "MATCHED", "assessment": "1-3年重资本投入兑现 RPO"},
            ],
            "words_vs_numbers_audit": [
                {
                    "ticker": "MU",
                    "verdict": "MIXED",
                    "management_claim_grade_bc": "供不应求",
                    "hard_fact_grade_a": "CapEx/Dep 3.23x 且存在自主卖出",
                    "audit_note": "景气强但资本开支加速",
                }
            ],
            "cross_company_synthesis": ["ORCL 巨额 RPO 与 CapEx 印证了上游 MU 的短期需求，但杠杆抬升构成下游传导隐患。"],
            "evidence_links": [
                {
                    "source_id": "MU:metric:FY2026:capex_to_dep",
                    "relation": "depends_on",
                    "target_id": "ORCL:metric:latest:rpo_backlog",
                    "rationale": "MU 高强度扩产依赖云厂积压订单持续转化为真实采购",
                }
            ],
            "focus_question_answers": [
                {"question": "谁杠杆更高？", "answer": "ORCL Net Debt/EBITDA 为 3.27x，MU 为净现金 -0.35x。"}
            ],
            "per_ticker_briefs": [
                {
                    "ticker": "MU",
                    "zone_a_hard_facts": "净现金，P/B 90% 分位",
                    "zone_b_management_narrative": "尚未抽取定性档案",
                    "zone_c_red_team_and_kill_switch": "盯紧 CapEx/折旧 与 DIO",
                },
                {
                    "ticker": "ORCL",
                    "zone_a_hard_facts": "RPO $664B，Net Debt/EBITDA 3.27x",
                    "zone_b_management_narrative": "尚未抽取定性档案",
                    "zone_c_red_team_and_kill_switch": "盯紧利息覆盖与 FCF 止血",
                },
            ],
        }
        mandate = {
            "mandate_id": "e2e_test",
            "domain": "AI 周期测试",
            "tickers": ["MU", "ORCL"],
            "holding_horizon": "medium",
            "cycle_thesis": "测试跨公司双链与简报落盘",
            "focus_questions": ["谁杠杆更高？"],
        }
        res = generate_briefing(
            self.config, mandate, llm_client=_FakeReasonerClient(self.config, mock_out)
        )
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["accepted_links_count"], 1)
        self.assertTrue(Path(res["briefing_report_md"]).is_file())
        self.assertTrue(Path(res["obsidian_briefing_md"]).is_file())
        self.assertTrue(Path(res["obsidian_vault_home_md"]).is_file())
        self.assertTrue(Path(res["peer_matrix_csv"]).is_file())
        self.assertTrue(Path(res["evidence_links_json"]).is_file())
        self.assertTrue(Path(res["evidence_links_md"]).is_file())
        self.assertTrue((self.config.curated_kb_dir / "MU" / "backlinks.md").is_file())
        self.assertTrue((self.config.curated_kb_dir / "ORCL" / "backlinks.md").is_file())
        md_text = Path(res["briefing_report_md"]).read_text(encoding="utf-8")
        self.assertIn("does **not** provide investment advice", md_text)
        self.assertIn("buy/sell recommendations", md_text)
        self.assertIn("ORCL:metric:latest:rpo_backlog", md_text)
        self.assertIn("[[04_owner_notes/MU|MU]]", md_text)
        self.assertNotIn("ORCL TTM 已纳入最新", md_text)

        # Verify output_lang='zh' renders neutral Simplified Chinese report and preserves backlinks
        res_zh = generate_briefing(
            self.config,
            mandate,
            llm_client=_FakeReasonerClient(self.config, mock_out),
            output_lang="zh",
        )
        md_zh = Path(res_zh["briefing_report_md"]).read_text(encoding="utf-8")
        self.assertIn("不含任何买卖推荐", md_zh)
        self.assertIn("## 1. 核心摘要（Executive Summary）", md_zh)

    def test_briefing_link_only_repair_uses_repair_tier_without_rerunning_reasoner(self) -> None:
        class _SequenceBriefingClient(LlmClient):
            def __init__(self, config, payloads: list[dict]) -> None:
                super().__init__(config, max_retries=0)
                self._payloads = list(payloads)
                self.calls: list[str] = []

            def chat_json(self, tier: str, system_prompt: str, user_prompt: str, *, max_tokens: int = 32768):
                self.calls.append(tier)
                p = self._payloads.pop(0)
                return p, LlmResponse(
                    tier=tier,
                    provider="mock",
                    model=f"mock-{tier}",
                    content=json.dumps(p, ensure_ascii=False),
                    prompt_tokens=2000 if tier == "reasoner" else 200,
                    completion_tokens=1000 if tier == "reasoner" else 80,
                )

        first_out = {
            "executive_summary": "原始高阶推演结论（不应被覆盖）。",
            "horizon_consistency_check": [
                {"ticker": "MU", "alignment": "MATCHED", "assessment": "ok"},
                {"ticker": "ORCL", "alignment": "MATCHED", "assessment": "ok"},
            ],
            "words_vs_numbers_audit": [
                {
                    "ticker": "MU",
                    "verdict": "CONSISTENT",
                    "management_claim_grade_bc": "ok",
                    "hard_fact_grade_a": "ok",
                    "audit_note": "ok",
                }
            ],
            "cross_company_synthesis": ["跨公司总结。"],
            "evidence_links": [
                {
                    "source_id": "MU:bad_wrong_anchor",
                    "relation": "depends_on",
                    "target_id": "ORCL:metric:latest:rpo_backlog",
                    "rationale": "依赖下游算力积压订单",
                }
            ],
            "focus_question_answers": [{"question": "Q", "answer": "A"}],
            "per_ticker_briefs": [
                {
                    "ticker": "MU",
                    "zone_a_hard_facts": "A",
                    "zone_b_management_narrative": "B",
                    "zone_c_red_team_and_kill_switch": "C",
                },
                {
                    "ticker": "ORCL",
                    "zone_a_hard_facts": "A",
                    "zone_b_management_narrative": "B",
                    "zone_c_red_team_and_kill_switch": "C",
                },
            ],
        }
        repaired_links_only = {
            "evidence_links": [
                {
                    "source_id": "MU:metric:FY2026:capex_to_dep",
                    "relation": "depends_on",
                    "target_id": "ORCL:metric:latest:rpo_backlog",
                    "rationale": "依赖下游算力积压订单",
                }
            ]
        }
        client = _SequenceBriefingClient(self.config, [first_out, repaired_links_only])
        mandate = {
            "mandate_id": "link_repair_test",
            "domain": "局部修边测试",
            "tickers": ["MU", "ORCL"],
            "holding_horizon": "medium",
            "cycle_thesis": "测试仅双链报错时走 repair 层而不重跑 reasoner",
            "focus_questions": ["Q"],
        }
        res = generate_briefing(self.config, mandate, llm_client=client)
        self.assertEqual(client.calls, ["reasoner", "repair"])
        self.assertTrue(res["repair_attempted"])
        self.assertEqual(res["reasoner_model"], "mock:mock-reasoner")
        self.assertEqual(res["repaired_by_model"], "mock:mock-repair")
        self.assertEqual(res["accepted_links_count"], 1)
        self.assertEqual(res["llm_usage"]["total_calls"], 2)
        md_text = Path(res["briefing_report_md"]).read_text(encoding="utf-8")
        self.assertIn("原始高阶推演结论（不应被覆盖）", md_text)

    def test_layered_owner_notes_and_custom_theme_catalog(self) -> None:
        from modules.briefing_engine import build_theme_hub_catalog, load_layered_owner_notes

        macro_dir = self.config.owner_notes_dir / "_macro"
        themes_dir = self.config.owner_notes_dir / "_themes"
        macro_dir.mkdir(parents=True, exist_ok=True)
        themes_dir.mkdir(parents=True, exist_ok=True)

        (macro_dir / "MARKET.md").write_text(
            "# Market Macro Notes: 全市场宏观判断 (MARKET)\n\n"
            "## 当前宏观周期与流动性判断\n- 高利率平台期，对高杠杆资产维持审慎。\n",
            encoding="utf-8",
        )
        (themes_dir / "Cybersecurity_Platformization.md").write_text(
            "# Theme Owner Notes: Theme:Cybersecurity_Platformization\n\n"
            "- **主题定义**：网络安全平台化整合与单点工具出清周期\n\n"
            "## 当前行业周期位置与核心判断\n- 头部平台商份额持续集中。\n",
            encoding="utf-8",
        )
        (themes_dir / "US_Payment_Regulation.md").write_text(
            "# Theme Owner Notes: Theme:US_Payment_Regulation\n\n"
            "- **主题定义**：美国支付监管\n",
            encoding="utf-8",
        )
        # MU 笔记挂载自定义 Theme
        (self.config.owner_notes_dir / "MU.md").write_text(
            "# Owner Notes: MU\n"
            "- **挂载的行业/宏观主题（Themes）**：`Theme:Cybersecurity_Platformization`\n",
            encoding="utf-8",
        )

        # 1. 动态 Theme 目录应合并内置 6 个 + 自定义 Cybersecurity_Platformization
        cat = build_theme_hub_catalog(self.config)
        self.assertIn("Theme:Hyperscaler_AI_CapEx", cat)
        self.assertIn("Theme:Cybersecurity_Platformization", cat)
        self.assertEqual(
            cat["Theme:Cybersecurity_Platformization"]["label"],
            "网络安全平台化整合与单点工具出清周期",
        )

        # 2. 分层加载：通过 evidence_links + 笔记挂载精准匹配相关 Theme，不混入无关 Theme
        fake_links = {
            "links": [
                {
                    "source_ticker": "MU",
                    "source_id": "MU:metric:FY2026:capex_to_dep",
                    "target_ticker": "THEME",
                    "target_id": "Theme:Memory_Supply_Discipline",
                }
            ]
        }
        layered = load_layered_owner_notes(
            self.config, tickers=["MU"], evidence_links_doc=fake_links
        )
        self.assertTrue(layered["has_market_macro"])
        self.assertIn("高利率平台期", layered["market_macro"])
        self.assertEqual(
            layered["linked_themes_by_ticker"]["MU"],
            ["Theme:Cybersecurity_Platformization", "Theme:Memory_Supply_Discipline"],
        )
        self.assertIn("Theme:Cybersecurity_Platformization", layered["relevant_theme_notes"])
        self.assertNotIn("Theme:US_Payment_Regulation", layered["relevant_theme_notes"])

    def test_map_reduce_briefing_and_checkpoint_resume(self) -> None:
        from modules.core_store import upsert_company

        # 补充 2 家标的（共 4 家：MU, ORCL, V, FTNT），自动触发 >3 家的 Map-Reduce 路径
        conn = get_db_connection(self.config)
        try:
            upsert_company(conn, self.config, "FTNT", company_name="Fortinet", archetype="compounder")
            for ticker in ("V", "FTNT"):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO financial_periods (
                        ticker, period_type, fiscal_year, fiscal_period, period_end_date,
                        source, revenue, roic, capex_to_dep, net_debt_to_ebitda, fcf_ex_sbc,
                        rpo_backlog, updated_at
                    ) VALUES (?, 'annual', 2026, 'FY', '2026-09-01', 'sec_edgar', 35000000000, 0.35, 1.1, -0.2, 12000000000, NULL, '2026-12-11T00:00:00Z')
                    """,
                    (ticker,),
                )
                conn.execute(
                    """
                    INSERT OR REPLACE INTO valuation_snapshots (
                        ticker, snapshot_date, price, market_cap, enterprise_value,
                        pb, pb_hist_percentile, ev_sales, ev_sales_hist_percentile,
                        fcf_yield_ex_sbc, history_years_used, source, updated_at
                    ) VALUES (?, '2026-12-10', 100.0, 80000000000, 78000000000,
                              6.0, 0.5, 8.0, 0.5, 0.04, 10.0, 'sec_edgar+yahoo_finance', '2026-12-11T00:00:00Z')
                    """,
                    (ticker,),
                )
            conn.commit()
        finally:
            conn.close()

        class _MapReduceFakeClient(LlmClient):
            def __init__(self, cfg, fail_second_batch: bool) -> None:
                super().__init__(cfg, max_retries=0)
                self.fail_second_batch = fail_second_batch
                self.calls: list[str] = []
                self.max_tokens_by_tier: list[tuple[str, int]] = []

            def chat_json(self, tier: str, system_prompt: str, user_prompt: str, *, max_tokens: int = 32768):
                self.calls.append(tier)
                self.max_tokens_by_tier.append((tier, max_tokens))
                if tier == "auditor":
                    if "V, FTNT" in user_prompt:
                        if self.fail_second_batch:
                            raise RuntimeError("simulated transient network failure on batch 2")
                        batch_ts = ["V", "FTNT"]
                    else:
                        batch_ts = ["MU", "ORCL"]
                    payload = {
                        "horizon_consistency_check": [
                            {"ticker": t, "alignment": "MATCHED", "assessment": f"{t} 久期匹配"}
                            for t in batch_ts
                        ],
                        "words_vs_numbers_audit": [
                            {
                                "ticker": t,
                                "verdict": "CONFIRMED",
                                "management_claim_grade_bc": f"{t} 口径",
                                "hard_fact_grade_a": f"{t} 硬数据",
                                "audit_note": "一致",
                            }
                            for t in batch_ts
                        ],
                        "per_ticker_briefs": [
                            {
                                "ticker": t,
                                "zone_a_hard_facts": f"{t} 一区事实",
                                "zone_b_management_narrative": f"{t} 二区叙事",
                                "zone_c_red_team_and_kill_switch": f"{t} 三区红队",
                            }
                            for t in batch_ts
                        ],
                        "evidence_links": [
                            {
                                "source_id": f"{batch_ts[0]}:metric:FY2026:roic",
                                "relation": "supports",
                                "target_id": "Theme:Hyperscaler_AI_CapEx",
                                "rationale": f"{batch_ts[0]} 支撑主题",
                            }
                        ],
                    }
                    return payload, LlmResponse(
                        tier="auditor",
                        provider="google",
                        model="gemini-4-hydrogen",
                        content=json.dumps(payload, ensure_ascii=False),
                        prompt_tokens=1000,
                        completion_tokens=400,
                    )

                # Reduce stage (reasoner)
                reduce_payload = {
                    "executive_summary": "4家标的 Map-Reduce 全局总览结论。",
                    "cross_company_synthesis": ["跨 4 家产业链与估值横向对比洞见"],
                    "focus_question_answers": [{"question": "Q1", "answer": "综合回答"}],
                    "evidence_links": [
                        {
                            "source_id": "ORCL:metric:FY2026:capex_to_dep",
                            "relation": "supports",
                            "target_id": "Theme:Hyperscaler_AI_CapEx",
                            "rationale": "云资本开支印证",
                        }
                    ],
                }
                return reduce_payload, LlmResponse(
                    tier="reasoner",
                    provider="google",
                    model="gemini-4-neon",
                    content=json.dumps(reduce_payload, ensure_ascii=False),
                    prompt_tokens=1500,
                    completion_tokens=500,
                )

        mandate = {
            "schema_version": "1.0.0",
            "mandate_id": "2026_12_mr_4ticker_test",
            "domain": "4标的 Map-Reduce 断点续跑测试",
            "tickers": ["MU", "ORCL", "V", "FTNT"],
            "holding_horizon": "medium",
            "cycle_thesis": "验证大标的数自动分段与断点复用",
            "focus_questions": ["Q1"],
        }

        # 第 1 次运行：批次 1 (MU, ORCL) 成功落盘断点，批次 2 (V, FTNT) 模拟失败
        client1 = _MapReduceFakeClient(self.config, fail_second_batch=True)
        with self.assertRaises(RuntimeError):
            generate_briefing(self.config, mandate, llm_client=client1)
        self.assertEqual(client1.calls, ["auditor", "auditor"])
        ckpt_dir = self.config.data_dir / "_mcp_state" / "briefing_checkpoints"
        ckpt_files = list(ckpt_dir.glob("2026_12_mr_4ticker_test_*.json"))
        self.assertEqual(len(ckpt_files), 1)

        # 第 2 次重跑：应复用 MU, ORCL 断点，只调用 1 次 auditor (V, FTNT) + 1 次 reasoner (Reduce)
        client2 = _MapReduceFakeClient(self.config, fail_second_batch=False)
        res = generate_briefing(self.config, mandate, llm_client=client2)
        self.assertEqual(res["execution_mode"], "map_reduce")
        self.assertEqual(res["checkpoint_reused_tickers"], ["MU", "ORCL"])
        self.assertEqual(client2.calls, ["auditor", "reasoner"])
        self.assertIn(("reasoner", 32768), client2.max_tokens_by_tier)
        self.assertEqual(res["auditor_model"], "google:gemini-4-hydrogen")
        self.assertEqual(res["reasoner_model"], "google:gemini-4-neon")
        self.assertGreaterEqual(res["accepted_links_count"], 2)
        # 成功后临时断点应自动清理
        self.assertEqual(list(ckpt_dir.glob("2026_12_mr_4ticker_test_*.json")), [])
        md_text = Path(res["briefing_report_md"]).read_text(encoding="utf-8")
        for t in ("MU", "ORCL", "V", "FTNT"):
            self.assertIn(f"{t} 一区事实", md_text)

    def test_prompts_are_debiased_and_bilingual_obsidian_helpers_work(self) -> None:
        from modules.briefing_engine.briefing import (
            _build_map_batch_prompts,
            _build_reasoner_prompts,
            _build_reduce_prompts,
            _clean_zone_prefix,
            _collect_briefing_ids_by_ticker,
        )

        # Build neutral synthetic inputs for an unrelated ticker ACME
        packet = [
            {
                "ticker": "ACME",
                "bundle": {
                    "ticker": "ACME",
                    "company": {"ticker": "ACME", "company_name": "Acme Corp", "archetype": "compounder"},
                    "period_alignment": {"fy_end_month": "12月"},
                    "valuation_snapshot": {"price": 100.0},
                    "annuals": [{"fiscal_year": 2026, "roic": 0.25}],
                    "quarterlies": [],
                    "latest_rpo": None,
                    "knowledge": None,
                    "owner_note": None,
                },
                "exclusion": {"status": "PASS", "flags": []},
                "confidence": {"overall_coverage": "LOW", "gaps": []},
            }
        ]
        mandate = {
            "mandate_id": "debias_test",
            "domain": "Industrial Software",
            "tickers": ["ACME"],
            "holding_horizon": "medium",
            "cycle_thesis": "Evaluate recurring margin durability",
            "focus_questions": ["How durable is FCF conversion?"],
        }
        anchors = {"ACME:metric:FY2026:roic": {"grade": "A", "ticker": "ACME", "label": "ROIC"}}
        archetypes = {"compounder": {"primary_metrics": ["roic"]}}

        rs_sys, rs_usr = _build_reasoner_prompts(mandate, packet, anchors, archetypes, output_lang="en")
        mp_sys, mp_usr = _build_map_batch_prompts(mandate, packet, anchors, archetypes, output_lang="en")
        rd_sys, rd_usr = _build_reduce_prompts(mandate, packet, {"ACME": {}}, [], anchors, output_lang="en")

        for txt in (rs_sys, rs_usr, mp_sys, mp_usr, rd_sys, rd_usr):
            for bad_case in ("ORCL", "MU", "FY27Q1", "CHIPS", "Taiwan", "台湾", "Hyperscaler_AI_CapEx", "铁律", "言行对撞", "实体硬雷"):
                self.assertNotIn(bad_case, txt)

        rs_sys_zh, _ = _build_reasoner_prompts(mandate, packet, anchors, archetypes, output_lang="zh")
        self.assertIn("Simplified Chinese", rs_sys_zh)

        self.assertEqual(_clean_zone_prefix("【一区 · 确定性财务事实 Grade A】：Test body"), "Test body")
        self.assertEqual(_clean_zone_prefix("[Zone A: Deterministic Financial Facts]: Test body"), "Test body")
        self.assertEqual(_clean_zone_prefix("Deterministic Financial Facts: Test body"), "Test body")

        bdir = self.config.data_dir / "05_briefings"
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "en_briefing.md").write_text("- **Covered Tickers**: `ACME`, `BETA`\n", encoding="utf-8")
        (bdir / "zh_briefing.md").write_text("- **覆盖标的**：`ACME`\n", encoding="utf-8")
        collected = _collect_briefing_ids_by_ticker(bdir)
        self.assertEqual(sorted(collected["ACME"]), ["en_briefing", "zh_briefing"])
        self.assertEqual(collected["BETA"], ["en_briefing"])

    def test_default_briefing_llm_client_uses_extended_first_token_timeout(self) -> None:
        from unittest import mock

        created_clients: list[dict[str, Any]] = []

        class _StubClient:
            def __init__(self, cfg: Any, **kwargs: Any) -> None:
                created_clients.append(kwargs)
                raise RuntimeError("stop after client init")

        mandate = {
            "schema_version": "1.0.0",
            "mandate_id": "timeout_init_test",
            "domain": "Semiconductors",
            "tickers": ["MU"],
            "holding_horizon": "medium",
            "cycle_thesis": "Test client timeout initialization",
        }
        with (
            mock.patch.object(type(self.config), "require_credentials", return_value=None),
            mock.patch("modules.briefing_engine.briefing.LlmClient", side_effect=_StubClient),
        ):
            with self.assertRaises(RuntimeError):
                generate_briefing(self.config, mandate)

        self.assertEqual(len(created_clients), 1)
        self.assertEqual(created_clients[0].get("timeout_sec"), 360.0)

    def test_period_alignment_ttm_guards_owner_note_isolation_catalysts_and_mandate_nan(self) -> None:
        from datetime import date, timedelta
        from modules.briefing_engine.briefing import (
            _validate_reasoner_payload,
            sync_obsidian_views,
        )
        from modules.briefing_engine.confidence import (
            build_confidence_audit,
            compute_period_alignment,
            estimate_upcoming_catalysts,
            gather_ticker_dossier_inputs,
        )
        from modules.briefing_engine.mandate import MandateValidationError

        # 1. include_owner_notes=False must not read 04_owner_notes/MU.md
        (self.config.owner_notes_dir / "MU.md").write_text("SECRET_OWNER_NOTE", encoding="utf-8")
        blind_bundle = gather_ticker_dossier_inputs(self.config, "MU", include_owner_notes=False)
        self.assertIsNone(blind_bundle["owner_note"])
        full_bundle = gather_ticker_dossier_inputs(self.config, "MU", include_owner_notes=True)
        self.assertEqual(full_bundle["owner_note"], "SECRET_OWNER_NOTE")

        # 2. Non-contiguous 4Q disables quarter TTM; missing debt/cash disables TTM ROIC
        non_contig_bundle = {
            "annuals": [{"fiscal_year": 2025, "period_end_date": "2025-12-31", "revenue": 100.0, "roic": 0.25, "source": "sec_edgar+10k_fallback"}],
            "quarterlies": [
                {"fiscal_year": 2026, "fiscal_period": "Q3", "period_end_date": "2026-09-30", "revenue": 30.0},
                {"fiscal_year": 2026, "fiscal_period": "Q2", "period_end_date": "2026-06-30", "revenue": 30.0},
                {"fiscal_year": 2025, "fiscal_period": "Q4", "period_end_date": "2025-12-31", "revenue": 25.0},
                {"fiscal_year": 2025, "fiscal_period": "Q3", "period_end_date": "2025-09-30", "revenue": 25.0},
            ],
        }
        pa_nc = compute_period_alignment(non_contig_bundle)
        self.assertFalse(pa_nc["ttm_uses_newer_quarters"])
        self.assertTrue(pa_nc["uses_10k_share_fallback"])

        contig_missing_debt = {
            "annuals": [{"fiscal_year": 2025, "period_end_date": "2025-12-31", "revenue": 100.0, "roic": 0.25}],
            "quarterlies": [
                {"fiscal_year": 2026, "fiscal_period": "Q2", "period_end_date": "2026-06-30", "operating_income": 12.0, "shareholders_equity": 100e6, "total_debt": None, "cash_and_st_inv": 20e6},
                {"fiscal_year": 2026, "fiscal_period": "Q1", "period_end_date": "2026-03-31", "operating_income": 12.0},
                {"fiscal_year": 2025, "fiscal_period": "Q4", "period_end_date": "2025-12-31", "operating_income": 12.0},
                {"fiscal_year": 2025, "fiscal_period": "Q3", "period_end_date": "2025-09-30", "operating_income": 12.0},
            ],
        }
        pa_c = compute_period_alignment(contig_missing_debt)
        self.assertTrue(pa_c["ttm_uses_newer_quarters"])
        self.assertIsNone(pa_c["ttm_roic"])
        self.assertIsNone(pa_c["ttm_revenue"])

        # 3. estimate_upcoming_catalysts with window_days=90 (age ~ 290 days) & post-period F-3/Item 2.03
        today = date(2026, 6, 1)
        last_yr = (today + timedelta(days=75) - timedelta(days=365)).isoformat()
        cat_bundle = {
            "ticker": "MU",
            "annuals": [{"period_end_date": "2025-12-31"}],
            "quarterlies": [],
            "manifest": {"artifacts": []},
            "valuation_snapshot": {},
            "company": {},
            "submissions": {
                "filings": {
                    "recent": {
                        "form": ["10-Q", "F-3", "8-K"],
                        "filingDate": [last_yr, "2026-02-01", "2026-03-01"],
                        "items": ["", "", "2.03"],
                        "primaryDocument": ["q.htm", "f3.htm", "8k.htm"],
                    }
                }
            },
        }
        cats = estimate_upcoming_catalysts(cat_bundle, as_of_date=today, window_days=90)
        self.assertEqual(len(cats), 1)
        self.assertEqual(cats[0]["days_until"], 75)
        conf = build_confidence_audit(cat_bundle, as_of_date=today)
        self.assertEqual({e["form"] for e in conf["post_period_capital_events"]}, {"F-3", "8-K"})

        # 4. evaluate_hard_exclusions prefers ttm_net_debt_to_ebitda and flags missing metric
        ex_res = evaluate_hard_exclusions(
            {
                "valuation_snapshot": {"market_cap": 20e9},
                "annuals": [{"net_debt_to_ebitda": 1.0}],
                "period_alignment": {"ttm_net_debt_to_ebitda": 4.2},
            },
            {"max_net_debt_to_ebitda": 3.0, "max_sbc_to_revenue": 0.1},
        )
        self.assertFalse(ex_res["passed"])
        self.assertTrue(any("4.20x" in f for f in ex_res["flags"]))
        self.assertTrue(any("SBC/营收 缺失" in f for f in ex_res["flags"]))

        # 5. validate_mandate rejects NaN & _validate_reasoner_payload checks field types
        with self.assertRaises(MandateValidationError):
            validate_mandate(
                {
                    "mandate_id": "nan_test",
                    "domain": "Tech",
                    "tickers": ["MU"],
                    "holding_horizon": "medium",
                    "cycle_thesis": "Valid thesis",
                    "hard_exclusions": {"min_market_cap_usd": float("nan")},
                }
            )
        payload_errs = _validate_reasoner_payload(
            {
                "executive_summary": "Summary",
                "horizon_consistency_check": "bad_not_list",
                "words_vs_numbers_audit": [{}],
                "cross_company_synthesis": [{}],
                "evidence_links": [{}],
                "per_ticker_briefs": [{"ticker": "MU", "zone_a_hard_facts": ""}],
            },
            ["MU"],
        )
        self.assertTrue(any("horizon_consistency_check" in e for e in payload_errs))
        self.assertTrue(any("zone_a_hard_facts" in e for e in payload_errs))

        # 6. sync_obsidian_views skips corrupt briefing_data.json gracefully
        bad_run = self.config.runs_dir / "20261215_000000_briefing_corrupt"
        bad_run.mkdir(parents=True, exist_ok=True)
        (bad_run / "briefing_data.json").write_text("{corrupt", encoding="utf-8")
        (bad_run / "briefing_report.md").write_text("# broken", encoding="utf-8")
        sync_res = sync_obsidian_views(self.config)
        self.assertEqual(sync_res["status"], "success")

    def test_standard_theme_hubs_include_ai_paradigm(self) -> None:
        from modules.briefing_engine import build_theme_hub_catalog

        cat = build_theme_hub_catalog()
        self.assertIn("Theme:AI_Open_Weight_And_Harness", cat)
        self.assertIn("开源权重", cat["Theme:AI_Open_Weight_And_Harness"]["label"])

    def test_reduce_prompt_deduplicates_stage_a_evidence_links(self) -> None:
        from modules.briefing_engine.briefing import _build_reduce_prompts

        packet = [
            {
                "ticker": "MU",
                "bundle": {
                    "ticker": "MU",
                    "company": {"archetype": "cyclical"},
                    "valuation_snapshot": {"price": 100.0},
                    "annuals": [{"roic": 0.15}],
                    "period_alignment": {},
                },
                "exclusion": {"status": "PASS"},
                "confidence": {"overall_coverage": "HIGH"},
            }
        ]
        mandate = {
            "mandate_id": "dedup_links_test",
            "domain": "Semiconductors",
            "tickers": ["MU"],
            "holding_horizon": "medium",
            "cycle_thesis": "Test reduce dedup",
            "focus_questions": ["Q1"],
        }
        unique_link = {
            "source_id": "MU:metric:FY2026:roic",
            "relation": "supports",
            "target_id": "Theme:AI_Open_Weight_And_Harness",
            "rationale": "UNIQUE_LINK_MARKER_RATIONALE",
        }
        stage_a_by_ticker = {
            "MU": {
                "horizon_consistency_check": {"ticker": "MU", "alignment": "ALIGNED"},
                "words_vs_numbers_audit": {"ticker": "MU", "verdict": "ALIGNED"},
                "per_ticker_brief": {"ticker": "MU", "zone_a_hard_facts": "ok"},
                "evidence_links": [unique_link],
            }
        }
        anchors = {"MU:metric:FY2026:roic": {"grade": "A", "ticker": "MU", "label": "ROIC"}}
        _, rd_usr = _build_reduce_prompts(
            mandate,
            packet,
            stage_a_by_ticker,
            [unique_link],
            anchors,
            output_lang="en",
        )
        self.assertEqual(rd_usr.count("UNIQUE_LINK_MARKER_RATIONALE"), 1)

    def test_generate_briefing_blocks_google_free_under_private_scope(self) -> None:
        from modules.core_store import ConfigError, load_config

        mandate = {
            "mandate_id": "privacy_guard_test",
            "domain": "Semiconductors",
            "tickers": ["MU"],
            "holding_horizon": "medium",
            "cycle_thesis": "Private owner thesis",
            "focus_questions": ["Q1"],
        }
        # 1. 纯 google_free 路由必须被 generate_briefing 显式拦截（绝不外发私有笔记）
        free_env = self.tmp_dir / ".env.free_only"
        free_env.write_text(
            "\n".join(
                [
                    f"DATA_DIR={self.config.data_dir}",
                    f"RUNS_DIR={self.config.runs_dir}",
                    "GOOGLE_FREE_API_KEY=AIza-free-only-123456",
                    "LLM_MODEL_REASONER=google_free:gemini-helium",
                    "LLM_MODEL_REPAIR=google_free:gemini-3.5-flash-lite",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        cfg_free = load_config(project_root=self.config.project_root, env_file=free_env)
        with self.assertRaises(ConfigError) as ctx:
            generate_briefing(cfg_free, mandate)
        self.assertIn("private", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()

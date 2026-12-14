"""动态实时跟踪（policy / events / triage / tracker）离线单元测试与边界回归测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from typing import Any

from modules.briefing_engine.links import save_evidence_links
from modules.core_store import (
    get_db_connection,
    init_workspace,
    load_config,
    upsert_company,
)
from modules.delta_monitor import (
    EventInboxError,
    TrackingPolicyError,
    classify_event_noise,
    get_ticker_policy,
    ingest_events,
    ingest_manual_event,
    load_event_inbox,
    load_tracking_policy,
    parse_yahoo_rss_xml,
    run_tracking_cycle,
    set_ticker_policy,
    should_escalate_ticker,
    sync_policy_with_db_companies,
)
from modules.qualitative_curator.llm_client import LlmResponse


class _FakeTrackerLlm:
    """可控离线桩：区分 triage 批量撞针与 auditor 局部高阶裁决。"""

    def __init__(self, *, challenge_keyword: str = "cut capex") -> None:
        self.challenge_keyword = challenge_keyword.lower()
        self.calls: list[dict[str, Any]] = []

    def chat_json(
        self,
        tier: str,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 4096,
    ) -> tuple[dict[str, Any], LlmResponse]:
        self.calls.append({"tier": tier, "system_prompt": system_prompt, "user_prompt": user_prompt})
        payload = json.loads(user_prompt)

        if tier == "triage" and "pending_events" in payload:
            assessments = []
            for ev in payload["pending_events"]:
                blob = f"{ev.get('title', '')} {ev.get('summary', '')}".lower()
                if self.challenge_keyword in blob:
                    assessments.append(
                        {
                            "event_id": ev["event_id"],
                            "verdict": "CHALLENGES",
                            "severity": "CRITICAL",
                            "matched_criterion": "RPO 积压订单 / AI CapEx 需求",
                            "rationale": "新事件显示下游云厂削减资本开支，直接冲击既定假设。",
                        }
                    )
                else:
                    assessments.append(
                        {
                            "event_id": ev["event_id"],
                            "verdict": "NO_IMPACT",
                            "severity": "NONE",
                            "matched_criterion": "",
                            "rationale": "常规行业动态，不影响核心投资假设。",
                        }
                    )
            out = {"event_assessments": assessments}
        elif tier == "auditor" and "challenged_events" in payload:
            out = {
                "thesis_impact_level": "THESIS_IMPAIRED",
                "summary": "上游资本开支放缓信号已实质削弱短期订单能见度，但尚未跌破长期偿债红线。",
                "affected_criteria": ["RPO 积压订单"],
                "suggested_next_check": "核查下一份 10-Q 中 RPO 余额与单季 CapEx 指引。",
            }
        else:
            # kill_criteria 评估桩
            checks = [
                {
                    "metric_or_event": kc["metric_or_event"],
                    "threshold": kc["threshold"],
                    "status": "SAFE",
                    "evidence_note": "快照数据仍在安全区间。",
                }
                for kc in (payload.get("kill_criteria") or [])
            ]
            out = {"overall_risk_note": "安全。", "kill_criteria_checks": checks}

        return (
            out,
            LlmResponse(
                tier=tier,
                provider="mock",
                model=f"mock-{tier}",
                content=json.dumps(out, ensure_ascii=False),
                prompt_tokens=200 if tier == "triage" else 500,
                completion_tokens=80 if tier == "triage" else 160,
            ),
        )


class DynamicTrackerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        src_contracts = Path(__file__).resolve().parents[3] / "contracts"
        dst_contracts = self.root / "contracts"
        dst_contracts.mkdir(parents=True, exist_ok=True)
        for f in src_contracts.iterdir():
            if f.is_file():
                (dst_contracts / f.name).write_bytes(f.read_bytes())

        self.config = load_config(project_root=self.root)
        init_workspace(self.config)
        self._seed_company("ORCL", "transition_capex", pb_pctile=0.65)
        self._seed_company("MU", "cyclical", pb_pctile=0.20)
        self._seed_theme_links()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _seed_company(self, ticker: str, archetype: str, *, pb_pctile: float) -> None:
        conn = get_db_connection(self.config)
        try:
            with conn:
                upsert_company(conn, self.config, ticker, company_name=f"{ticker} Corp", archetype=archetype)
                conn.execute(
                    """
                    INSERT INTO financial_periods (
                        ticker, period_type, fiscal_year, fiscal_period, period_end_date,
                        revenue, gross_margin, operating_margin, capex, capex_to_dep,
                        fcf_ex_sbc, roic, net_debt_to_ebitda, interest_coverage,
                        dio, rpo_backlog, source, updated_at
                    ) VALUES (?, 'annual', 2026, 'FY', '2026-08-31',
                        50000000000, 0.50, 0.25, 8000000000, 1.5,
                        9000000000, 0.22, 1.2, 8.0,
                        80.0, 100000000000, 'sec_edgar', '2026-12-10T00:00:00Z')
                    """,
                    (ticker,),
                )
                conn.execute(
                    """
                    INSERT INTO valuation_snapshots (
                        ticker, snapshot_date, price, market_cap, enterprise_value,
                        pb, pb_hist_percentile, ev_ebitda, ev_ebitda_hist_percentile,
                        fcf_yield_ex_sbc, source, updated_at
                    ) VALUES (?, '2026-12-10', 100.0, 200000000000, 210000000000,
                        4.0, ?, 14.0, ?, 0.04, 'yahoo_finance', '2026-12-10T00:00:00Z')
                    """,
                    (ticker, pb_pctile, pb_pctile),
                )
        finally:
            conn.close()

        kb_dir = self.config.curated_kb_dir / ticker
        kb_dir.mkdir(parents=True, exist_ok=True)
        kb = {
            "schema_version": "1.0.0",
            "ticker": ticker,
            "archetype": archetype,
            "updated_at": "2026-12-10T00:00:00Z",
            "profile": {
                "business_model": f"{ticker} 核心业务",
                "moat_erosion_signs": ["竞争加剧"],
            },
            "cycle_timeline": [
                {
                    "fiscal_period": "FY2026Q4",
                    "demand_tone": "云算力需求稳健",
                    "pricing_power_tone": "稳定",
                    "capex_guidance_note": "维持高强度投入",
                }
            ],
            "promise_tracker": [
                {
                    "made_in_period": "FY2026",
                    "commitment": "维持 AI 基础设施高增长",
                    "target_window": "FY2027",
                    "status": "pending",
                }
            ],
            "red_team": {
                "top_failure_paths": [
                    {
                        "scenario": "下游云厂削减 AI CapEx",
                        "mechanism": "订单萎缩引发业绩与估值双杀",
                        "early_warning_signal": "大客户下修资本开支指引",
                    }
                ],
                "kill_criteria": [
                    {
                        "metric_or_event": "RPO 积压订单",
                        "threshold": "环比萎缩 >= 10%",
                        "rationale": "AI 基础设施需求兑现不及预期",
                    }
                ],
            },
        }
        (kb_dir / "knowledge.json").write_text(json.dumps(kb, ensure_ascii=False, indent=2), encoding="utf-8")

    def _seed_theme_links(self) -> None:
        save_evidence_links(
            self.config,
            {
                "schema_version": "1.0.0",
                "updated_at": "2026-12-10T00:00:00Z",
                "links": [
                    {
                        "link_id": "lnk_orcl_ai",
                        "source_ticker": "ORCL",
                        "source_id": "ORCL:rpo_backlog",
                        "source_grade": "A",
                        "target_ticker": "THEME",
                        "target_id": "Theme:Hyperscaler_AI_CapEx",
                        "target_grade": "A",
                        "relation": "supports",
                        "link_grade": "A",
                        "rationale": "ORCL 算力订单反映云厂 AI 资本开支",
                        "created_by": "test",
                        "created_at": "2026-12-10T00:00:00Z",
                    },
                    {
                        "link_id": "lnk_mu_ai",
                        "source_ticker": "MU",
                        "source_id": "MU:rpo_backlog",
                        "source_grade": "A",
                        "target_ticker": "THEME",
                        "target_id": "Theme:Hyperscaler_AI_CapEx",
                        "target_grade": "A",
                        "relation": "depends_on",
                        "link_grade": "A",
                        "rationale": "MU HBM 需求依赖云厂 AI 资本开支",
                        "created_by": "test",
                        "created_at": "2026-12-10T00:00:00Z",
                    },
                ],
            },
        )

    # --- 1. 0 Token 噪音过滤 + RSS 解析 + 幂等去重 ---

    def test_rss_parsing_noise_filter_and_idempotent_dedup(self) -> None:
        sample_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>If You Had Invested $1,000 in Micron Stock 5 Years Ago, Here's How Much You Would Have</title>
            <description>Clickbait backtest article.</description>
            <link>https://example.com/clickbait</link>
            <pubDate>Fri, 11 Dec 2026 12:00:00 +0000</pubDate>
          </item>
          <item>
            <title>Micron Updates FY2027 CapEx Guidance Amid HBM Supply Constraint</title>
            <description>Management raised HBM wafer allocation and updated guidance.</description>
            <link>https://example.com/guidance</link>
            <pubDate>Fri, 11 Dec 2026 13:00:00 +0000</pubDate>
          </item>
        </channel></rss>"""
        parsed = parse_yahoo_rss_xml("MU", sample_xml)
        self.assertEqual(len(parsed), 2)

        r1 = ingest_events(self.config, "MU", parsed)
        self.assertEqual(r1["filtered_noise_count"], 1)
        self.assertEqual(r1["added_pending_count"], 1)
        self.assertTrue(r1["added_pending"][0]["high_signal"])

        # 重复入箱必须 100% 幂等去重
        r2 = ingest_events(self.config, "MU", parsed)
        self.assertEqual(r2["added_pending_count"], 0)
        self.assertEqual(r2["duplicates_skipped"], 2)

        # 人工投喂的事件即使包含普通表述也绝不被自动标题党过滤器误删
        self.assertIsNone(classify_event_noise("Should you buy after this dip?", "", "manual"))

    # --- 2. 优先级策略同步、预算门控与击球区自动解锁 ---

    def test_policy_sync_budget_gate_and_strike_zone_unlock(self) -> None:
        sync = sync_policy_with_db_companies(self.config)
        self.assertEqual(set(sync["added_tickers"]), {"MU", "ORCL"})
        doc = load_tracking_policy(self.config)
        orcl_pol = get_ticker_policy(doc, "ORCL")
        self.assertEqual(orcl_pol["tier"], "watchlist")
        self.assertFalse(orcl_pol["auto_escalate"])

        # watchlist 默认拦住高阶升级
        ok, _ = should_escalate_ticker(orcl_pol, {"pb_hist_percentile": 0.65})
        self.assertFalse(ok)

        # 设置估值击球区阈值 0.25：MU(0.20) 触发自动解锁，ORCL(0.65) 仍拦住
        set_ticker_policy(self.config, "MU", tier="watchlist", strike_zone_val_pctile=0.25)
        mu_pol = get_ticker_policy(load_tracking_policy(self.config), "MU")
        ok_mu, reason_mu = should_escalate_ticker(mu_pol, {"pb_hist_percentile": 0.20})
        self.assertTrue(ok_mu)
        self.assertIn("击球区", reason_mu)

        # 升为 core 自动开启 auto_escalate
        set_ticker_policy(self.config, "ORCL", tier="core")
        orcl_core = get_ticker_policy(load_tracking_policy(self.config), "ORCL")
        ok_core, _ = should_escalate_ticker(orcl_core, {"pb_hist_percentile": 0.65})
        self.assertTrue(ok_core)

        # 非法参数必须显式报错
        with self.assertRaises(TrackingPolicyError):
            set_ticker_policy(self.config, "ORCL", tier="invalid_tier")
        with self.assertRaises(EventInboxError):
            ingest_manual_event(self.config, "ORCL", title="   ", summary="empty")

    # --- 3. 端到端动态跟踪周期：watchlist 拦截高阶调用 vs core 升级 Auditor + Theme 跨公司传导 ---

    def test_tracking_cycle_budget_gate_escalation_and_theme_ripple(self) -> None:
        # 1) 默认全为 watchlist：ORCL 收到重大 CHALLENGES 事件 -> 只跑 triage(flash-lite)，不升级 auditor，但触发 Theme 传导给 MU！
        fake_rss_events = {
            "ORCL": [
                {
                    "source": "yahoo_rss",
                    "title": "3 Tech Stocks to Buy Right Now",
                    "summary": "Clickbait fluff",
                    "published_at": "2026-12-11T10:00:00Z",
                },
                {
                    "source": "yahoo_rss",
                    "title": "Oracle Major Cloud Customer Plans to Cut CapEx Guidance",
                    "summary": "Key hyperscaler signals slower AI data center rollout.",
                    "published_at": "2026-12-11T11:00:00Z",
                },
            ],
            "MU": [
                {
                    "source": "yahoo_rss",
                    "title": "Micron Announces Routine Industry Conference Schedule",
                    "summary": "Executives will speak at investor conference.",
                    "published_at": "2026-12-11T11:30:00Z",
                }
            ],
        }
        llm1 = _FakeTrackerLlm()
        res1 = run_tracking_cycle(
            self.config,
            refresh_market=False,
            refresh_sec=False,
            refresh_rss=True,
            with_ai=True,
            llm_client=llm1,  # type: ignore[arg-type]
            rss_fetcher=lambda t: fake_rss_events.get(t, []),
            as_of_date=date(2026, 12, 11),
        )
        self.assertEqual(res1["status"], "success")
        self.assertEqual(res1["filtered_noise_total"], 1)
        self.assertEqual(res1["triaged_events_total"], 2)
        self.assertEqual(res1["challenged_tickers"], ["ORCL"])
        # watchlist 预算门控生效：0 次 auditor 高阶调用！
        self.assertEqual(res1["escalated_tickers"], [])
        self.assertEqual([c["tier"] for c in llm1.calls], ["triage", "triage"])
        # 动态 CHALLENGES 事件同样触发 Theme:Hyperscaler_AI_CapEx 传导给 MU！
        self.assertEqual(res1["theme_ripples_count"], 1)
        report1 = Path(res1["obsidian_tracker_md"]).read_text(encoding="utf-8")
        self.assertIn("Budget Gate Notice", report1)
        self.assertIn("Theme:Hyperscaler_AI_CapEx", report1)
        for c in llm1.calls:
            for slang in ("铁律", "撞针", "活假设包", "虚惊一场"):
                self.assertNotIn(slang, c["system_prompt"])

        # 2) 无新事件二次重跑：0 Token 完全静默！
        llm2 = _FakeTrackerLlm()
        res2 = run_tracking_cycle(
            self.config,
            refresh_market=False,
            refresh_sec=False,
            refresh_rss=True,
            with_ai=True,
            llm_client=llm2,  # type: ignore[arg-type]
            rss_fetcher=lambda t: fake_rss_events.get(t, []),
            as_of_date=date(2026, 12, 11),
        )
        self.assertEqual(res2["triaged_events_total"], 0)
        self.assertEqual(len(llm2.calls), 0)
        self.assertEqual(res2["llm_usage"]["total_calls"], 0)

        # 3) 将 ORCL 升为 core 后再注入一条新的 CHALLENGES 事件：自动升级 Auditor 局部裁决！
        set_ticker_policy(self.config, "ORCL", tier="core")
        ingest_manual_event(
            self.config,
            "ORCL",
            title="Second Hyperscaler Signals Cut CapEx For Q2",
            summary="Another major cloud partner revised AI server spending down 15%.",
            source="mcp",
            published_at="2026-12-12T08:00:00Z",
        )
        llm3 = _FakeTrackerLlm()
        res3 = run_tracking_cycle(
            self.config,
            ["ORCL"],
            refresh_market=False,
            refresh_sec=False,
            refresh_rss=False,
            with_ai=True,
            llm_client=llm3,  # type: ignore[arg-type]
            as_of_date=date(2026, 12, 12),
        )
        self.assertEqual(res3["escalated_tickers"], ["ORCL"])
        self.assertEqual([c["tier"] for c in llm3.calls], ["triage", "auditor"])
        report3 = Path(res3["obsidian_tracker_md"]).read_text(encoding="utf-8")
        self.assertIn("THESIS_IMPAIRED", report3)

        # 验证事件收件箱状态已更新为 triaged
        inbox = load_event_inbox(self.config, "ORCL")
        self.assertTrue(all(r["status"] in ("triaged", "filtered_noise") for r in inbox))

        # 4) 验证 output_lang="zh" 在中文报告与提示词中正常工作且无个人口语暗语
        ingest_manual_event(
            self.config,
            "ORCL",
            title="Cloud CapEx Pressure Continues",
            summary="Follow-up spending slowdown.",
            source="mcp",
            published_at="2026-12-13T08:00:00Z",
        )
        llm_zh = _FakeTrackerLlm()
        res_zh = run_tracking_cycle(
            self.config,
            ["ORCL"],
            refresh_market=False,
            refresh_sec=False,
            refresh_rss=False,
            with_ai=True,
            output_lang="zh",
            llm_client=llm_zh,  # type: ignore[arg-type]
            as_of_date=date(2026, 12, 13),
        )
        self.assertIn("Simplified Chinese", llm_zh.calls[0]["system_prompt"])
        report_zh = Path(res_zh["obsidian_tracker_md"]).read_text(encoding="utf-8")
        self.assertIn("动态市场跟踪与假设验证简报", report_zh)
        self.assertNotIn("撞针", report_zh)


if __name__ == "__main__":
    unittest.main()

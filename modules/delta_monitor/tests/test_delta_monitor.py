"""delta_monitor 单元测试与边界/反链传导/零消耗回归测试（离线，零真实网络请求）。"""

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
    record_artifact,
    upsert_company,
)
from modules.delta_monitor import (
    DeltaMonitorError,
    detect_ticker_deltas,
    load_baseline,
    propagate_theme_ripples,
    run_delta_monitor,
)
from modules.qualitative_curator.llm_client import LlmResponse


class FakeKillCheckLlmClient:
    """离线桩客户端：记录调用次数并返回合法 Kill Criteria 评估结果。"""

    def __init__(self, status_override: str = "APPROACHING") -> None:
        self.calls: list[dict[str, Any]] = []
        self.status_override = status_override

    def chat_json(
        self,
        tier: str,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.0,
        max_tokens: int = 8192,
    ) -> tuple[dict[str, Any], LlmResponse]:
        self.calls.append(
            {
                "tier": tier,
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "max_tokens": max_tokens,
            }
        )
        payload_in = json.loads(user_prompt)
        checks = []
        for kc in payload_in.get("kill_criteria") or []:
            checks.append(
                {
                    "metric_or_event": kc["metric_or_event"],
                    "threshold": kc["threshold"],
                    "status": self.status_override,
                    "evidence_note": "基于当前确定性快照与异动信号的离线桩核查。",
                }
            )
        parsed = {
            "overall_risk_note": f"{payload_in['ticker']} 出现实质性异动，已对照既定证伪红线逐条核查。",
            "kill_criteria_checks": checks,
        }
        return (
            parsed,
            LlmResponse(
                tier=tier,
                provider="mock",
                model=f"mock-{tier}",
                content=json.dumps(parsed, ensure_ascii=False),
                prompt_tokens=100,
                completion_tokens=50,
            ),
        )


class DeltaMonitorTests(unittest.TestCase):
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
        self._seed_company_fixture("ORCL", "transition_capex", nd_ebitda=3.80, capex_to_dep_q1=4.5, capex_to_dep_q0=3.1)
        self._seed_company_fixture("MU", "cyclical", nd_ebitda=-0.20, capex_to_dep_q1=1.4, capex_to_dep_q0=1.3)
        self._seed_theme_links()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _seed_company_fixture(
        self,
        ticker: str,
        archetype: str,
        *,
        nd_ebitda: float,
        capex_to_dep_q1: float,
        capex_to_dep_q0: float,
    ) -> None:
        # Layer 1: Raw Vault manifest + 10-K
        raw_dir = self.config.raw_vault_dir / ticker
        raw_dir.mkdir(parents=True, exist_ok=True)
        f10k = raw_dir / "sec_10k_2026.htm"
        f10k.write_text("<html>10-K sample content</html>", encoding="utf-8")
        record_artifact(
            self.config,
            ticker,
            {
                "artifact_id": "sec_10k_2026-07-01_acc1",
                "doc_type": "sec_10k",
                "source": "sec_edgar",
                "source_url": "https://sec.gov/example",
                "relative_path": "sec_10k_2026.htm",
                "period_end_date": "2026-05-31",
                "filing_date": "2026-07-01",
                "status": "ok",
            },
        )

        conn = get_db_connection(self.config)
        try:
            upsert_company(
                conn,
                self.config,
                ticker,
                company_name=f"{ticker} Corp",
                archetype=archetype,
            )
            conn.execute(
                """
                INSERT INTO financial_periods (
                    ticker, period_type, fiscal_year, fiscal_period, period_end_date,
                    filing_date, source, revenue, gross_profit, gross_margin,
                    operating_income, operating_margin, net_income, ebitda, ocf, capex,
                    fcf_standard, sbc, fcf_ex_sbc, total_debt, cash_and_st_inv, net_debt,
                    net_debt_to_ebitda, interest_coverage, capex_to_dep, roic,
                    diluted_shares, rpo_backlog, updated_at
                ) VALUES (?, 'annual', 2026, 'FY', '2026-05-31',
                    '2026-07-01', 'sec_edgar', 60000000000, 42000000000, 0.70,
                    20000000000, 0.33, 15000000000, 26000000000, 22000000000, 18000000000,
                    4000000000, 3000000000, 1000000000, 105000000000, 6000000000, 99000000000,
                    ?, 5.5, 3.0, 0.14, 2800000000, 95000000000, '2026-12-10T00:00:00Z')
                """,
                (ticker, nd_ebitda),
            )
            conn.execute(
                """
                INSERT INTO financial_periods (
                    ticker, period_type, fiscal_year, fiscal_period, period_end_date,
                    filing_date, source, revenue, gross_profit, gross_margin,
                    operating_income, operating_margin, capex, capex_to_dep,
                    fcf_ex_sbc, dio, net_debt_to_ebitda, interest_coverage,
                    rpo_backlog, updated_at
                ) VALUES (?, 'quarterly', 2026, 'Q4', '2026-05-31',
                    '2026-07-01', 'sec_edgar', 15000000000, 10500000000, 0.70,
                    5000000000, 0.33, 4500000000, ?, 500000000, 110.0, ?, 5.5,
                    95000000000, '2026-12-10T00:00:00Z')
                """,
                (ticker, capex_to_dep_q0, nd_ebitda),
            )
            conn.execute(
                """
                INSERT INTO financial_periods (
                    ticker, period_type, fiscal_year, fiscal_period, period_end_date,
                    filing_date, source, revenue, gross_profit, gross_margin,
                    operating_income, operating_margin, capex, capex_to_dep,
                    fcf_ex_sbc, dio, net_debt_to_ebitda, interest_coverage,
                    rpo_backlog, updated_at
                ) VALUES (?, 'quarterly', 2027, 'Q1', '2026-08-31',
                    '2026-09-25', 'sec_edgar', 16000000000, 11200000000, 0.70,
                    5200000000, 0.325, 7000000000, ?, -2000000000, 112.0, ?, 5.2,
                    100000000000, '2026-12-10T00:00:00Z')
                """,
                (ticker, capex_to_dep_q1, nd_ebitda),
            )
            conn.execute(
                """
                INSERT INTO valuation_snapshots (
                    ticker, snapshot_date, price, market_cap, enterprise_value,
                    pb, pb_hist_percentile, ev_ebitda, ev_ebitda_hist_percentile,
                    fcf_yield_ex_sbc, source, updated_at
                ) VALUES (?, '2026-12-10', 100.0, 280000000000, 350000000000,
                    5.0, 0.50, 14.0, 0.50, 0.02, 'yahoo_finance', '2026-12-10T00:00:00Z')
                """,
                (ticker,),
            )
            conn.commit()
        finally:
            conn.close()

        # Layer 3: Curated Knowledge with red_team.kill_criteria
        kb_dir = self.config.curated_kb_dir / ticker
        kb_dir.mkdir(parents=True, exist_ok=True)
        kb = {
            "schema_version": "1.0.0",
            "ticker": ticker,
            "archetype": archetype,
            "updated_at": "2026-12-10T00:00:00Z",
            "red_team": {
                "kill_criteria": [
                    {
                        "metric_or_event": "Net Debt/EBITDA",
                        "threshold": ">= 3.5x",
                        "why_it_kills_thesis": "高杠杆下再融资与降级风险失控",
                    },
                    {
                        "metric_or_event": "RPO 积压订单",
                        "threshold": "环比或较基线萎缩 >= 10%",
                        "why_it_kills_thesis": "AI 基础设施需求兑现不及预期",
                    },
                ]
            },
            "promise_tracker": [],
        }
        (kb_dir / "knowledge.json").write_text(json.dumps(kb, ensure_ascii=False, indent=2), encoding="utf-8")

    def _seed_theme_links(self) -> None:
        links_doc = {
            "schema_version": "1.0.0",
            "updated_at": "2026-12-10T00:00:00Z",
            "links": [
                {
                    "link_id": "lnk_orcl_theme",
                    "source_ticker": "ORCL",
                    "source_id": "ORCL:rpo_backlog",
                    "source_grade": "A",
                    "target_ticker": "THEME",
                    "target_id": "Theme:Hyperscaler_AI_CapEx",
                    "target_grade": "A",
                    "relation": "supports",
                    "link_grade": "A",
                    "rationale": "ORCL 资本开支与 RPO 是云巨头 AI 资本开支主题的核心需求侧驱动因子。",
                    "created_by": "test",
                    "created_at": "2026-12-10T00:00:00Z",
                },
                {
                    "link_id": "lnk_mu_theme",
                    "source_ticker": "MU",
                    "source_id": "MU:rpo_backlog",
                    "source_grade": "A",
                    "target_ticker": "THEME",
                    "target_id": "Theme:Hyperscaler_AI_CapEx",
                    "target_grade": "A",
                    "relation": "depends_on",
                    "link_grade": "A",
                    "rationale": "MU 的 HBM/DRAM 需求高度依赖该主题下的下游云厂商资本开支兑现。",
                    "created_by": "test",
                    "created_at": "2026-12-10T00:00:00Z",
                },
            ],
        }
        save_evidence_links(self.config, links_doc)

    def test_initial_run_theme_ripple_and_zero_change_silent_rerun(self) -> None:
        fake_llm = FakeKillCheckLlmClient(status_override="TRIGGERED")

        # 第一次运行：建立基线，ORCL 触发杠杆红线(3.8x >= 3.5x) + QoQ CapEx/Dep 飙升，MU 正常但收到 Theme 传导
        res1 = run_delta_monitor(
            self.config,
            ["ORCL", "MU"],
            with_ai=True,
            llm_client=fake_llm,  # type: ignore[arg-type]
            as_of_date=date(2026, 12, 11),
        )
        self.assertEqual(res1["status"], "success")
        self.assertEqual(set(res1["committed_baselines"]), {"ORCL", "MU"})
        self.assertEqual(res1["ai_checked_tickers"], ["ORCL"])
        self.assertEqual(res1["escalated_tickers"], ["ORCL"])
        self.assertEqual([c["tier"] for c in fake_llm.calls], ["triage", "auditor"])
        self.assertEqual(res1["llm_usage"]["total_calls"], 2)
        self.assertEqual(res1["theme_ripples_count"], 1)

        # 验证报告正文同时包含 Theme 枢纽传导与 AI 证伪红线评估（默认英文输出）
        report1 = Path(res1["obsidian_delta_md"]).read_text(encoding="utf-8")
        self.assertIn("Theme:Hyperscaler_AI_CapEx", report1)
        self.assertIn("affecting **[[04_owner_notes/MU|MU]]**", report1)
        self.assertIn("`TRIGGERED`", report1)
        self.assertIn("Triage -> Auditor Escalation", report1)
        self.assertIn("Holding-Period Delta & Falsification Monitor", report1)
        for call in fake_llm.calls:
            for slang in ("铁律", "撞针", "活假设包", "虚惊一场"):
                self.assertNotIn(slang, call["system_prompt"])

        # 验证基线文件已落盘
        self.assertIsNotNone(load_baseline(self.config, "ORCL"))
        self.assertIsNotNone(load_baseline(self.config, "MU"))

        # 第二次运行（无任何新数据变化）：必须完全静默，0 AI Token 消耗！
        res2 = run_delta_monitor(
            self.config,
            ["ORCL", "MU"],
            with_ai=True,
            llm_client=fake_llm,  # type: ignore[arg-type]
            as_of_date=date(2026, 12, 11),
        )
        self.assertEqual(res2["material_signals_total"], 0)
        self.assertEqual(res2["theme_ripples_count"], 0)
        self.assertEqual(res2["ai_checked_tickers"], [])
        self.assertEqual(res2["escalated_tickers"], [])
        self.assertEqual(len(fake_llm.calls), 2)  # 未增加任何 LLM 调用！
        self.assertEqual(res2["committed_baselines"], [])

        report2 = Path(res2["obsidian_delta_md"]).read_text(encoding="utf-8")
        self.assertIn("0 AI tokens", report2)

        # 验证显式 output_lang="zh" 渲染中文报告且指令携带 Simplified Chinese
        res_zh = run_delta_monitor(
            self.config,
            ["ORCL", "MU"],
            with_ai=False,
            output_lang="zh",
            as_of_date=date(2026, 12, 11),
        )
        report_zh = Path(res_zh["obsidian_delta_md"]).read_text(encoding="utf-8")
        self.assertIn("0 AI Token 消耗", report_zh)

    def test_incremental_material_changes_and_baseline_protection(self) -> None:
        # 先建立基线
        run_delta_monitor(self.config, ["MU"], with_ai=False, as_of_date=date(2026, 12, 11))
        base_before = load_baseline(self.config, "MU")
        assert base_before is not None

        # 注入多项真实增量异动：新 10-Q + 高管自主卖出 + 估值分位跳变 + RPO 暴跌 20%
        raw_dir = self.config.raw_vault_dir / "MU"
        f10q = raw_dir / "sec_10q_2027q1.htm"
        f10q.write_text("<html>New 10-Q</html>", encoding="utf-8")
        record_artifact(
            self.config,
            "MU",
            {
                "artifact_id": "sec_10q_2026-12-18_acc2",
                "doc_type": "sec_10q",
                "source": "sec_edgar",
                "source_url": "https://sec.gov/q1",
                "relative_path": "sec_10q_2027q1.htm",
                "period_end_date": "2026-11-30",
                "filing_date": "2026-12-18",
                "status": "ok",
            },
        )

        conn = get_db_connection(self.config)
        try:
            conn.execute(
                """
                INSERT INTO insider_trades (
                    trade_uid, ticker, filing_date, transaction_date, insider_name,
                    insider_title, transaction_type, shares, price, total_value,
                    is_10b5_1, source, updated_at
                ) VALUES ('uid_auto_sell_1', 'MU', '2026-12-15', '2026-12-14', 'CEO',
                    'CEO', 'S-Sale', 50000, 120.0, 6000000.0, 0, 'sec_form4', '2026-12-15T00:00:00Z')
                """
            )
            conn.execute(
                """
                UPDATE financial_periods SET rpo_backlog = 80000000000
                WHERE ticker = 'MU' AND period_type = 'quarterly'
                  AND fiscal_year = 2027 AND fiscal_period = 'Q1'
                """
            )
            conn.execute(
                """
                INSERT INTO valuation_snapshots (
                    ticker, snapshot_date, price, market_cap, enterprise_value,
                    pb, pb_hist_percentile, ev_ebitda, ev_ebitda_hist_percentile,
                    fcf_yield_ex_sbc, source, updated_at
                ) VALUES ('MU', '2026-12-18', 135.0, 340000000000, 360000000000,
                    6.5, 0.72, 18.0, 0.75, 0.015, 'yahoo_finance', '2026-12-18T00:00:00Z')
                """
            )
            conn.commit()
        finally:
            conn.close()

        fake_llm = FakeKillCheckLlmClient(status_override="APPROACHING")
        res = run_delta_monitor(
            self.config,
            ["MU"],
            with_ai=True,
            commit_baseline=False,
            llm_client=fake_llm,  # type: ignore[arg-type]
            as_of_date=date(2026, 12, 18),
        )
        self.assertEqual(res["ai_checked_tickers"], ["MU"])
        self.assertEqual([c["tier"] for c in fake_llm.calls], ["triage", "auditor"])
        self.assertTrue(all(c["max_tokens"] >= 16384 for c in fake_llm.calls))
        self.assertGreaterEqual(res["material_signals_total"], 4)
        self.assertEqual(res["committed_baselines"], [])

        # 确认未传 --commit-baseline 时旧基线未被覆盖（防异动被吞）
        base_after_uncommitted = load_baseline(self.config, "MU")
        assert base_after_uncommitted is not None
        self.assertEqual(base_after_uncommitted["artifact_ids"], base_before["artifact_ids"])

        # 确认传导到了同在 Theme:Hyperscaler_AI_CapEx 上的 ORCL
        self.assertEqual(res["theme_ripples_count"], 1)
        data = json.loads(Path(res["delta_data_json"]).read_text(encoding="utf-8"))
        self.assertEqual(data["theme_ripples"][0]["affected_ticker"], "ORCL")

        # 显式传入 commit_baseline=True 后，基线推进到最新状态
        res_commit = run_delta_monitor(
            self.config,
            ["MU"],
            with_ai=False,
            commit_baseline=True,
            as_of_date=date(2026, 12, 18),
        )
        self.assertEqual(res_commit["committed_baselines"], ["MU"])
        base_committed = load_baseline(self.config, "MU")
        assert base_committed is not None
        self.assertIn("sec_10q_2026-12-18_acc2", base_committed["artifact_ids"])

    def test_10b5_1_only_trade_stays_info_and_skips_ai(self) -> None:
        run_delta_monitor(self.config, ["MU"], with_ai=False, as_of_date=date(2026, 12, 11))
        conn = get_db_connection(self.config)
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO insider_trades (
                        trade_uid, ticker, filing_date, transaction_date, insider_name,
                        insider_title, transaction_type, shares, price, total_value,
                        is_10b5_1, source, updated_at
                    ) VALUES ('uid_planned_1', 'MU', '2026-12-15', '2026-12-14', 'CFO',
                        'CFO', 'S-Sale', 10000, 100.0, 1000000.0, 1, 'sec_form4', '2026-12-15T00:00:00Z')
                    """
                )
        finally:
            conn.close()
        fake_llm = FakeKillCheckLlmClient()
        res = run_delta_monitor(
            self.config,
            ["MU"],
            with_ai=True,
            llm_client=fake_llm,  # type: ignore[arg-type]
            as_of_date=date(2026, 12, 15),
        )
        self.assertEqual(res["material_signals_total"], 0)
        self.assertEqual(len(fake_llm.calls), 0)
        report = Path(res["obsidian_delta_md"]).read_text(encoding="utf-8")
        self.assertIn("10b5-1 预设自动计划卖出", report)

    def test_fail_loudly_on_empty_tickers_or_corrupt_baseline(self) -> None:
        with self.assertRaises(DeltaMonitorError):
            run_delta_monitor(self.config, [])

        bad_path = self.config.curated_kb_dir / "MU" / "monitor_baseline.json"
        bad_path.write_text("{corrupt json", encoding="utf-8")
        with self.assertRaises(DeltaMonitorError):
            load_baseline(self.config, "MU")

    def test_propagate_theme_ripples_ignores_info_only_triggers(self) -> None:
        links_doc = {
            "links": [
                {
                    "source_ticker": "ORCL",
                    "source_id": "ORCL:rpo_backlog",
                    "target_ticker": "THEME",
                    "target_id": "Theme:Hyperscaler_AI_CapEx",
                    "relation": "supports",
                    "rationale": "x",
                },
                {
                    "source_ticker": "MU",
                    "source_id": "MU:rpo_backlog",
                    "target_ticker": "THEME",
                    "target_id": "Theme:Hyperscaler_AI_CapEx",
                    "relation": "depends_on",
                    "rationale": "y",
                },
            ]
        }
        ripples = propagate_theme_ripples(
            [{"ticker": "ORCL", "max_severity": "INFO", "signals": []}],
            links_doc,
        )
        self.assertEqual(ripples, [])

    def test_triage_safe_early_exit_and_no_escalate_switch(self) -> None:
        # 场景 A：Triage 判定全部 SAFE，必须早停，严禁升级调用高阶 Auditor
        safe_llm = FakeKillCheckLlmClient(status_override="SAFE")
        res_safe = run_delta_monitor(
            self.config,
            ["ORCL"],
            with_ai=True,
            escalate_on_alert=True,
            llm_client=safe_llm,  # type: ignore[arg-type]
            as_of_date=date(2026, 12, 11),
        )
        self.assertEqual([c["tier"] for c in safe_llm.calls], ["triage"])
        self.assertEqual(res_safe["escalated_tickers"], [])
        self.assertEqual(res_safe["llm_usage"]["total_calls"], 1)
        report_safe = Path(res_safe["obsidian_delta_md"]).read_text(encoding="utf-8")
        self.assertIn("Triage Check", report_safe)

        # 场景 B：清除基线后以 escalate_on_alert=False 重跑 TRIGGERED，同样停留在 Triage 层
        (self.config.curated_kb_dir / "ORCL" / "monitor_baseline.json").unlink()
        alert_no_esc_llm = FakeKillCheckLlmClient(status_override="TRIGGERED")
        res_no_esc = run_delta_monitor(
            self.config,
            ["ORCL"],
            with_ai=True,
            escalate_on_alert=False,
            llm_client=alert_no_esc_llm,  # type: ignore[arg-type]
            as_of_date=date(2026, 12, 11),
        )
        self.assertEqual([c["tier"] for c in alert_no_esc_llm.calls], ["triage"])
        self.assertEqual(res_no_esc["escalated_tickers"], [])
        self.assertEqual(res_no_esc["llm_usage"]["total_calls"], 1)

        # 场景 C：output_lang="zh" 时 prompt 含 Simplified Chinese 指令，报告含中文标签
        (self.config.curated_kb_dir / "ORCL" / "monitor_baseline.json").unlink()
        zh_llm = FakeKillCheckLlmClient(status_override="TRIGGERED")
        res_zh = run_delta_monitor(
            self.config,
            ["ORCL"],
            with_ai=True,
            escalate_on_alert=True,
            output_lang="zh",
            llm_client=zh_llm,  # type: ignore[arg-type]
            as_of_date=date(2026, 12, 11),
        )
        self.assertIn("Simplified Chinese", zh_llm.calls[0]["system_prompt"])
        report_zh = Path(res_zh["obsidian_delta_md"]).read_text(encoding="utf-8")
        self.assertIn("已触及 (TRIGGERED)", report_zh)
        self.assertIn("Triage 初筛 → Auditor 升级复核", report_zh)


if __name__ == "__main__":
    unittest.main()

"""动态跟踪弹性隔离测试：单标的 AI 失败隔离与子集运行不覆写全库总览。"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from typing import Any

from modules.briefing_engine.links import save_evidence_links
from modules.core_store import get_db_connection, init_workspace, load_config, upsert_company
from modules.delta_monitor import ingest_manual_event, run_tracking_cycle
from modules.qualitative_curator.llm_client import LlmClientError, LlmResponse


class _PartiallyFailingTrackerLlm:
    """模拟单只标的在 triage 时抛错，验证其余标的继续完成且报告正常生成。"""

    def __init__(self, fail_ticker: str) -> None:
        self.fail_ticker = fail_ticker
        self.seen_tickers: list[str] = []

    def chat_json(
        self,
        tier: str,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 4096,
    ) -> tuple[dict[str, Any], LlmResponse]:
        payload = json.loads(user_prompt)
        ticker = str((payload.get("active_thesis_context") or {}).get("ticker") or "")
        self.seen_tickers.append(ticker)
        if ticker == self.fail_ticker:
            raise LlmClientError("simulated max_tokens truncation")
        assessments = [
            {
                "event_id": ev["event_id"],
                "verdict": "NO_IMPACT",
                "severity": "NONE",
                "matched_criterion": "",
                "rationale": "Routine update.",
            }
            for ev in (payload.get("pending_events") or [])
        ]
        out = {"event_assessments": assessments}
        return (
            out,
            LlmResponse(
                tier=tier,
                provider="mock",
                model="mock-triage",
                content=json.dumps(out),
                prompt_tokens=100,
                completion_tokens=40,
            ),
        )


class TrackerResilienceTests(unittest.TestCase):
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
        self._seed_company("ORCL", "transition_capex")
        self._seed_company("MU", "cyclical")
        save_evidence_links(
            self.config,
            {"schema_version": "1.0.0", "updated_at": "2026-12-10T00:00:00Z", "links": []},
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _seed_company(self, ticker: str, archetype: str) -> None:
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
                        4.0, 0.5, 14.0, 0.5, 0.04, 'yahoo_finance', '2026-12-10T00:00:00Z')
                    """,
                    (ticker,),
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
            "profile": {"business_model": f"{ticker} core", "moat_erosion_signs": ["Competition"]},
            "cycle_timeline": [],
            "promise_tracker": [],
            "red_team": {"top_failure_paths": [], "kill_criteria": []},
        }
        (kb_dir / "knowledge.json").write_text(json.dumps(kb), encoding="utf-8")

    def test_phase3_ticker_failure_isolation_and_subset_output_protection(self) -> None:
        # 1. Full-pool run creates dynamic_tracker_latest.md containing both MU and ORCL
        full_res = run_tracking_cycle(
            self.config,
            refresh_market=False,
            refresh_sec=False,
            refresh_rss=False,
            with_ai=False,
            as_of_date=date(2026, 12, 14),
        )
        self.assertFalse(full_res["is_subset_run"])
        latest_path = self.config.data_dir / "05_briefings" / "dynamic_tracker_latest.md"
        self.assertEqual(Path(full_res["obsidian_tracker_md"]), latest_path)
        latest_before = latest_path.read_text(encoding="utf-8")
        self.assertIn("MU", latest_before)
        self.assertIn("ORCL", latest_before)

        # 2. Subset run with single-ticker LLM failure isolates error & protects dynamic_tracker_latest.md
        ingest_manual_event(
            self.config,
            "ORCL",
            title="ORCL Event That Triggers Failure",
            summary="Synthetic event for ORCL.",
            published_at="2026-12-15T01:00:00Z",
        )
        ingest_manual_event(
            self.config,
            "MU",
            title="MU Event That Succeeds",
            summary="Synthetic event for MU.",
            published_at="2026-12-15T01:05:00Z",
        )

        llm = _PartiallyFailingTrackerLlm(fail_ticker="MU")
        full_with_fail = run_tracking_cycle(
            self.config,
            refresh_market=False,
            refresh_sec=False,
            refresh_rss=False,
            with_ai=True,
            llm_client=llm,  # type: ignore[arg-type]
            as_of_date=date(2026, 12, 15),
        )
        self.assertEqual(full_with_fail["status"], "success")
        self.assertEqual(sorted(llm.seen_tickers), ["MU", "ORCL"])
        self.assertEqual(full_with_fail["triaged_events_total"], 1)
        self.assertTrue(
            any(
                iss["ticker"] == "MU" and iss["stage"] == "event_triage"
                for iss in full_with_fail["refresh_issues"]
            )
        )

        # 3. Subset run writes dynamic_tracker_subset_ORCL.md and leaves dynamic_tracker_latest.md untouched
        latest_snapshot = latest_path.read_text(encoding="utf-8")
        sub_res = run_tracking_cycle(
            self.config,
            ["ORCL"],
            refresh_market=False,
            refresh_sec=False,
            refresh_rss=False,
            with_ai=False,
            as_of_date=date(2026, 12, 15),
        )
        self.assertTrue(sub_res["is_subset_run"])
        expected_sub_path = self.config.data_dir / "05_briefings" / "dynamic_tracker_subset_ORCL.md"
        self.assertEqual(Path(sub_res["obsidian_tracker_md"]), expected_sub_path)
        self.assertTrue(expected_sub_path.is_file())
        self.assertEqual(latest_path.read_text(encoding="utf-8"), latest_snapshot)

    def test_excluded_tier_and_strict_strike_zone_gating(self) -> None:
        from modules.delta_monitor import (
            get_ticker_policy,
            load_tracking_policy,
            set_ticker_policy,
            should_escalate_ticker,
        )

        # 1. strike_zone 必须严格受 strike_zone_val_pctile 阈值门控（高估值时不得放行）
        set_ticker_policy(self.config, "ORCL", tier="strike_zone", strike_zone_val_pctile=0.30)
        orcl_pol = get_ticker_policy(load_tracking_policy(self.config), "ORCL")
        self.assertFalse(orcl_pol["auto_escalate"])
        ok_hi, reason_hi = should_escalate_ticker(
            orcl_pol, {"pb_hist_percentile": 0.70, "ev_ebitda_hist_percentile": 0.80}
        )
        self.assertFalse(ok_hi)
        self.assertIn("尚未跌破", reason_hi)

        ok_lo, reason_lo = should_escalate_ticker(
            orcl_pol, {"pb_hist_percentile": 0.50, "ev_ebitda_hist_percentile": 0.20}
        )
        self.assertTrue(ok_lo)
        self.assertIn("击球区", reason_lo)

        # 2. archived 与 excluded 均自动关闭 RSS、拦截升级并在全库巡检中被自动跳过（且报告字段各自区分）
        set_ticker_policy(self.config, "ORCL", tier="excluded", notes="价值陷阱淘汰")
        orcl_ex = get_ticker_policy(load_tracking_policy(self.config), "ORCL")
        self.assertFalse(orcl_ex["rss_enabled"])
        self.assertFalse(orcl_ex["auto_escalate"])
        ok_ex, reason_ex = should_escalate_ticker(
            orcl_ex, {"pb_hist_percentile": 0.0, "ev_ebitda_hist_percentile": 0.0}
        )
        self.assertFalse(ok_ex)
        self.assertIn("已排除", reason_ex)

        set_ticker_policy(self.config, "MU", tier="archived", notes="好公司暂冷处理归档")
        mu_ar = get_ticker_policy(load_tracking_policy(self.config), "MU")
        self.assertFalse(mu_ar["rss_enabled"])
        self.assertFalse(mu_ar["auto_escalate"])
        ok_ar, reason_ar = should_escalate_ticker(
            mu_ar, {"pb_hist_percentile": 0.0, "ev_ebitda_hist_percentile": 0.0}
        )
        self.assertFalse(ok_ar)
        self.assertIn("冷处理归档", reason_ar)

        # 全库均为非活跃级别时报错提示 archived/excluded
        with self.assertRaises(Exception):
            run_tracking_cycle(
                self.config,
                refresh_market=False,
                refresh_sec=False,
                refresh_rss=False,
                with_ai=False,
                as_of_date=date(2026, 12, 15),
            )

        # 恢复 MU 为 watchlist，并将 ORCL 设为 archived、新建一个 excluded 对照，或分别验证：
        # 先验证 MU=watchlist + ORCL=excluded
        set_ticker_policy(self.config, "MU", tier="watchlist")
        res = run_tracking_cycle(
            self.config,
            refresh_market=False,
            refresh_sec=False,
            refresh_rss=False,
            with_ai=False,
            as_of_date=date(2026, 12, 15),
        )
        self.assertEqual(res["tickers"], ["MU"])
        self.assertEqual(res["excluded_tickers_skipped"], ["ORCL"])
        self.assertEqual(res["archived_tickers_skipped"], [])
        self.assertFalse(res["is_subset_run"])

        # 再验证 ORCL=archived 时由 archived_tickers_skipped 单独报告，且手动传 tickers=['ORCL'] 仍可按需懒加载运行
        set_ticker_policy(self.config, "ORCL", tier="archived", notes="暂冷存等待周期")
        res_ar = run_tracking_cycle(
            self.config,
            refresh_market=False,
            refresh_sec=False,
            refresh_rss=False,
            with_ai=False,
            as_of_date=date(2026, 12, 15),
        )
        self.assertEqual(res_ar["tickers"], ["MU"])
        self.assertEqual(res_ar["archived_tickers_skipped"], ["ORCL"])
        self.assertEqual(res_ar["excluded_tickers_skipped"], [])

        res_wakeup = run_tracking_cycle(
            self.config,
            tickers=["ORCL"],
            refresh_market=False,
            refresh_sec=False,
            refresh_rss=False,
            with_ai=False,
            as_of_date=date(2026, 12, 15),
        )
        self.assertEqual(res_wakeup["tickers"], ["ORCL"])

    def test_independent_patrol_switch_and_batch_policy(self) -> None:
        from modules.delta_monitor import (
            TrackingPolicyError,
            get_ticker_policy,
            load_tracking_policy,
            set_ticker_policy,
            set_tickers_policy_batch,
        )

        # 1. 单独暂停 ORCL 的每日巡检，必须保留其 strike_zone 分类与阈值
        set_ticker_policy(self.config, "ORCL", tier="strike_zone", strike_zone_val_pctile=0.30)
        paused = set_ticker_policy(self.config, "ORCL", patrol_enabled=False)
        self.assertEqual(paused["policy"]["tier"], "strike_zone")
        self.assertEqual(paused["policy"]["strike_zone_val_pctile"], 0.30)
        self.assertFalse(paused["policy"]["patrol_enabled"])

        # 在活跃分类之间切换时，未显式传 patrol_enabled 则保留原暂停状态
        promoted = set_ticker_policy(self.config, "ORCL", tier="core")
        self.assertEqual(promoted["policy"]["tier"], "core")
        self.assertFalse(promoted["policy"]["patrol_enabled"])

        # archived/excluded 不可强行开启每日巡检
        set_ticker_policy(self.config, "ORCL", tier="archived")
        with self.assertRaises(TrackingPolicyError):
            set_ticker_policy(self.config, "ORCL", patrol_enabled=True)

        # 切回 watchlist 后自动恢复巡检
        restored = set_ticker_policy(self.config, "ORCL", tier="watchlist")
        self.assertTrue(restored["policy"]["patrol_enabled"])

        # 2. 批量关闭 ORCL 巡检并保留 MU 开启，全池巡检必须跳过 ORCL 并汇报 paused_tickers_skipped
        batch = set_tickers_policy_batch(
            self.config,
            ["ORCL", "MU"],
            tier="watchlist",
            patrol_enabled=False,
        )
        self.assertEqual(batch["updated_count"], 2)
        set_ticker_policy(self.config, "MU", patrol_enabled=True)

        res = run_tracking_cycle(
            self.config,
            refresh_market=False,
            refresh_sec=False,
            refresh_rss=False,
            with_ai=False,
            as_of_date=date(2026, 12, 15),
        )
        self.assertEqual(res["tickers"], ["MU"])
        self.assertEqual(res["paused_tickers_skipped"], ["ORCL"])
        # 方案 A 归档命名：2026_12_15_dynamic_tracker_1tickers_stable.md（同日重跑不覆盖）
        self.assertEqual(res["briefing_name"], "2026_12_15_dynamic_tracker_1tickers_stable.md")
        arch1 = Path(res["obsidian_tracker_archive_md"])
        self.assertTrue(arch1.is_file())
        self.assertIn("2026-12-15", arch1.read_text(encoding="utf-8"))

        res_rerun = run_tracking_cycle(
            self.config,
            refresh_market=False,
            refresh_sec=False,
            refresh_rss=False,
            with_ai=False,
            as_of_date=date(2026, 12, 15),
        )
        self.assertTrue(res_rerun["briefing_name"].startswith("2026_12_15_dynamic_tracker_1tickers_stable_"))
        self.assertTrue(Path(res_rerun["obsidian_tracker_archive_md"]).is_file())
        self.assertTrue(arch1.is_file())

        # 手动显式指定 tickers=["ORCL"] 仍可按需巡检已暂停标的，生成子集归档名
        sub = run_tracking_cycle(
            self.config,
            tickers=["ORCL"],
            refresh_market=False,
            refresh_sec=False,
            refresh_rss=False,
            with_ai=False,
            as_of_date=date(2026, 12, 15),
        )
        self.assertEqual(sub["tickers"], ["ORCL"])
        self.assertEqual(sub["briefing_name"], "2026_12_15_dynamic_tracker_subset_ORCL.md")
        self.assertTrue(Path(sub["obsidian_tracker_archive_md"]).is_file())
        self.assertEqual(
            get_ticker_policy(load_tracking_policy(self.config), "ORCL")["tier"],
            "watchlist",
        )

        # 3. 全部活跃标的均关闭每日巡检时，优雅跳过而不报错崩溃
        set_ticker_policy(self.config, "MU", patrol_enabled=False)
        skipped_res = run_tracking_cycle(
            self.config,
            refresh_market=False,
            refresh_sec=False,
            refresh_rss=False,
            with_ai=False,
            as_of_date=date(2026, 12, 16),
        )
        self.assertEqual(skipped_res["status"], "skipped_all_paused")
        self.assertEqual(skipped_res["tickers"], [])
        self.assertEqual(set(skipped_res["paused_tickers_skipped"]), {"MU", "ORCL"})


if __name__ == "__main__":
    unittest.main()

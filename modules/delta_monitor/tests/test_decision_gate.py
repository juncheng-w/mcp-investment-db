"""RFC-004 Slice 3 离线单测：delta_monitor Decisions 零输出概率门控与无损降级。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from modules.core_store import init_workspace, load_config
from modules.delta_monitor.evaluator import evaluate_kill_criteria_with_llm
from modules.delta_monitor.events import ingest_events, load_event_inbox
from modules.delta_monitor.triage import triage_pending_events_for_ticker
from modules.qualitative_curator.decisions_client import (
    DecisionAnswer,
    DecisionResponse,
    DecisionsClientError,
)
from modules.qualitative_curator.llm_client import LlmResponse


class _FakeDecisionsClient:
    def __init__(self, answers_map: dict[str, DecisionAnswer] | None = None, *, fail: bool = False) -> None:
        self.answers_map = answers_map or {}
        self.fail = fail
        self.calls: list[dict[str, Any]] = []

    def evaluate(
        self,
        shared_input: str,
        questions: dict[str, Any],
        *,
        tier: str = "decision",
        privacy_scope: str | None = None,
    ) -> DecisionResponse:
        self.calls.append({"input": shared_input, "questions": dict(questions), "scope": privacy_scope})
        if self.fail:
            raise DecisionsClientError("HTTP 503 upstream unavailable")
        return DecisionResponse(
            tier=tier,
            provider="google_free",
            model="gemini-decision-2",
            answers=self.answers_map,
            input_tokens=320,
            output_tokens=0,
        )


class _RecordingLlmClient:
    def __init__(self, config: Any, response_payload: dict[str, Any]) -> None:
        self.config = config
        self.response_payload = response_payload
        self.calls: list[tuple[str, str]] = []

    def chat_json(
        self,
        tier: str,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 16384,
    ) -> tuple[dict[str, Any], LlmResponse]:
        self.calls.append((tier, user_prompt))
        return self.response_payload, LlmResponse(
            tier=tier,
            provider="deepseek",
            model="deepseek-flash",
            content=json.dumps(self.response_payload),
            prompt_tokens=200,
            completion_tokens=60,
        )


def _sample_bundle(ticker: str = "V") -> dict[str, Any]:
    return {
        "ticker": ticker,
        "company": {"ticker": ticker, "archetype": "compounder"},
        "knowledge": {
            "profile": {"business_model": "Global payment network", "moat_erosion_signs": ["Regulatory cap"]},
            "cycle_timeline": [{"fiscal_period": "FY2025", "demand_tone": "steady", "pricing_power_tone": "strong"}],
            "promise_tracker": [{"made_in_period": "FY2025", "commitment": "Maintain margin", "target_window": "FY2026", "status": "pending"}],
            "red_team": {
                "top_failure_paths": ["DOJ antitrust cap on debit fees"],
                "kill_criteria": [
                    {"metric_or_event": "operating_margin", "threshold": "< 60% for 2 quarters"},
                    {"metric_or_event": "net_debt_to_ebitda", "threshold": "> 3.0x"},
                ],
            },
        },
        "annuals": [{"period_end_date": "2025-09-30", "roic": 0.42, "net_debt_to_ebitda": 0.5, "interest_coverage": 35.0}],
        "quarterlies": [{"fiscal_year": 2026, "fiscal_period": "Q1", "gross_margin": 0.80}],
        "valuation_snapshot": {"price": 300.0, "pb_hist_percentile": 0.55, "ev_ebitda_hist_percentile": 0.52},
    }


class DecisionGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        env_path = self.tmp_dir / ".env"
        env_path.write_text(
            "\n".join(
                [
                    f"DATA_DIR={self.tmp_dir / 'data'}",
                    f"RUNS_DIR={self.tmp_dir / 'runs'}",
                    "GOOGLE_FREE_API_KEY=AIza-free-key-123456",
                    "DEEPSEEK_API_KEY=sk-ds-key-123456",
                    "LLM_MODEL_TRIAGE=deepseek:deepseek-flash",
                    "LLM_MODEL_AUDITOR=deepseek:deepseek-flash",
                    "LLM_MODEL_DECISION=google_free:gemini-decision-2",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        repo_root = Path(__file__).resolve().parents[3]
        self.config = load_config(project_root=repo_root, env_file=env_path)
        init_workspace(self.config)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _seed_events(self, ticker: str, titles: list[str]) -> list[dict[str, Any]]:
        raw = [
            {
                "source": "yahoo_rss",
                "title": t,
                "summary": f"Summary for {t}",
                "published_at": f"2026-12-1{i}T00:00:00Z",
                "url": f"https://example.test/{ticker}/{i}",
            }
            for i, t in enumerate(titles)
        ]
        ingest_events(self.config, ticker, raw)
        return load_event_inbox(self.config, ticker)

    def test_fast_drop_high_confidence_noise_and_passthrough_challenges_and_low_conf(self) -> None:
        recs = self._seed_events(
            "V",
            [
                "Visa stock moves 0.3% on quiet Tuesday",
                "DOJ files major debit routing antitrust injunction against Visa",
                "Visa announces new regional partnership with ambiguous fee terms",
            ],
        )
        # _select_pending_batch 按 (high_signal, published_at) 倒序排列
        sorted_recs = sorted(
            recs,
            key=lambda r: (1 if r.get("high_signal") else 0, str(r.get("published_at") or "")),
            reverse=True,
        )
        idx_by_title = {r["title"]: i for i, r in enumerate(sorted_recs)}
        eid_by_title = {r["title"]: r["event_id"] for r in sorted_recs}
        t_noise = "Visa stock moves 0.3% on quiet Tuesday"
        t_doj = "DOJ files major debit routing antitrust injunction against Visa"
        t_ambig = "Visa announces new regional partnership with ambiguous fee terms"
        i_noise, i_doj, i_ambig = idx_by_title[t_noise], idx_by_title[t_doj], idx_by_title[t_ambig]
        eid_noise, eid_doj, eid_ambig = eid_by_title[t_noise], eid_by_title[t_doj], eid_by_title[t_ambig]

        answers = {
            f"ev_{i_ambig}_verdict": DecisionAnswer(
                f"ev_{i_ambig}_verdict", "choice", choice="NO_IMPACT",
                probabilities={"NO_IMPACT": 0.62, "REINFORCES": 0.20, "CHALLENGES": 0.18},
                confidence=0.60,
            ),
            f"ev_{i_ambig}_severity": DecisionAnswer(
                f"ev_{i_ambig}_severity", "choice", choice="NONE", probabilities={"NONE": 0.70}, confidence=0.70
            ),
            f"ev_{i_doj}_verdict": DecisionAnswer(
                f"ev_{i_doj}_verdict", "choice", choice="CHALLENGES",
                probabilities={"NO_IMPACT": 0.05, "REINFORCES": 0.02, "CHALLENGES": 0.93},
                confidence=0.94,
            ),
            f"ev_{i_doj}_severity": DecisionAnswer(
                f"ev_{i_doj}_severity", "choice", choice="CRITICAL", probabilities={"CRITICAL": 0.91}, confidence=0.90
            ),
            f"ev_{i_noise}_verdict": DecisionAnswer(
                f"ev_{i_noise}_verdict", "choice", choice="NO_IMPACT",
                probabilities={"NO_IMPACT": 0.96, "REINFORCES": 0.02, "CHALLENGES": 0.02},
                confidence=0.97,
            ),
            f"ev_{i_noise}_severity": DecisionAnswer(
                f"ev_{i_noise}_severity", "choice", choice="NONE", probabilities={"NONE": 0.98}, confidence=0.97
            ),
        }
        fake_dec = _FakeDecisionsClient(answers)
        fake_llm = _RecordingLlmClient(
            self.config,
            {
                "event_assessments": [
                    {
                        "event_id": eid_ambig,
                        "verdict": "NO_IMPACT",
                        "severity": "NONE",
                        "matched_criterion": "",
                        "rationale": "Partnership terms immaterial to consolidated revenue.",
                    },
                    {
                        "event_id": eid_doj,
                        "verdict": "CHALLENGES",
                        "severity": "CRITICAL",
                        "matched_criterion": "DOJ antitrust cap on debit fees",
                        "rationale": "Directly challenges debit network moat.",
                    },
                ]
            },
        )

        res = triage_pending_events_for_ticker(
            self.config,
            fake_llm,
            ticker="V",
            bundle=_sample_bundle("V"),
            policy_entry={"tier": "watchlist", "auto_escalate": False},
            decisions_client=fake_dec,
        )
        self.assertEqual(res["triaged_count"], 3)
        self.assertEqual(res["remaining_pending"], 0)
        self.assertEqual(res["decision_gate"]["fast_dropped"], 1)
        self.assertEqual(res["decision_gate"]["passed_through"], 2)
        self.assertEqual(res["verdict_counts"], {"NO_IMPACT": 2, "REINFORCES": 0, "CHALLENGES": 1})
        self.assertEqual(len(fake_llm.calls), 1)
        # Noise event must NOT have been sent to generative LLM
        self.assertNotIn(eid_noise, fake_llm.calls[0][1])
        self.assertIn(eid_ambig, fake_llm.calls[0][1])
        self.assertIn(eid_doj, fake_llm.calls[0][1])

        saved = {r["event_id"]: r for r in load_event_inbox(self.config, "V")}
        self.assertEqual(saved[eid_noise]["triage_result"]["gate_action"], "fast_dropped")
        self.assertEqual(saved[eid_noise]["triage_result"]["triage_model"], "google_free:gemini-decision-2")
        self.assertEqual(saved[eid_doj]["triage_result"]["gate_action"], "escalated_to_triage")
        self.assertAlmostEqual(saved[eid_doj]["triage_result"]["decision_confidence"], 0.94)
        self.assertIn("google_free:gemini-decision-2", res["llm_usage"]["by_model"])

    def test_all_events_fast_dropped_consumes_zero_generative_calls(self) -> None:
        self._seed_events("MU", ["Routine analyst price target tweak", "Daily market recap"])
        answers = {
            f"ev_{i}_verdict": DecisionAnswer(
                f"ev_{i}_verdict", "choice", choice="NO_IMPACT",
                probabilities={"NO_IMPACT": 0.95, "REINFORCES": 0.03, "CHALLENGES": 0.02},
                confidence=0.95,
            )
            for i in range(2)
        }
        for i in range(2):
            answers[f"ev_{i}_severity"] = DecisionAnswer(
                f"ev_{i}_severity", "choice", choice="NONE", probabilities={"NONE": 0.97}, confidence=0.96
            )
        fake_dec = _FakeDecisionsClient(answers)
        fake_llm = _RecordingLlmClient(self.config, {})
        res = triage_pending_events_for_ticker(
            self.config,
            fake_llm,
            ticker="MU",
            bundle=_sample_bundle("MU"),
            policy_entry={"tier": "core", "auto_escalate": True},
            decisions_client=fake_dec,
        )
        self.assertEqual(res["triaged_count"], 2)
        self.assertEqual(res["decision_gate"]["fast_dropped"], 2)
        self.assertEqual(res["decision_gate"]["passed_through"], 0)
        self.assertEqual(len(fake_llm.calls), 0)
        self.assertEqual(res["llm_usage"]["total_completion_tokens"], 0)

    def test_decisions_outage_degrades_gracefully_to_generative_triage(self) -> None:
        recs = self._seed_events("ORCL", ["Oracle announces cloud capex expansion"])
        eid = recs[0]["event_id"]
        fake_dec = _FakeDecisionsClient(fail=True)
        fake_llm = _RecordingLlmClient(
            self.config,
            {
                "event_assessments": [
                    {
                        "event_id": eid,
                        "verdict": "REINFORCES",
                        "severity": "WATCH",
                        "matched_criterion": "",
                        "rationale": "Cloud backlog demand expansion.",
                    }
                ]
            },
        )
        res = triage_pending_events_for_ticker(
            self.config,
            fake_llm,
            ticker="ORCL",
            bundle=_sample_bundle("ORCL"),
            policy_entry={"tier": "watchlist", "auto_escalate": False},
            decisions_client=fake_dec,
        )
        self.assertEqual(res["triaged_count"], 1)
        self.assertFalse(res["decision_gate"]["enabled"])
        self.assertIn("DecisionsClientError", res["decision_gate"]["degraded_reason"])
        self.assertEqual(len(fake_llm.calls), 1)
        self.assertEqual(res["verdict_counts"]["REINFORCES"], 1)

    def test_kill_criteria_prescreen_early_exit_and_alert_passthrough(self) -> None:
        bundle = _sample_bundle("V")
        delta_res = {
            "signals": [],
            "current_snapshot": {
                "latest_annual_metrics": {"roic": 0.42},
                "latest_quarter": {"gross_margin": 0.80},
                "prior_quarter": {"gross_margin": 0.80},
                "ttm_fcf_ex_sbc": 18_000_000_000,
                "latest_rpo": None,
                "valuation": {"price": 300.0},
            },
        }
        # 1. All SAFE at high confidence -> 0 generative calls
        dec_safe = _FakeDecisionsClient(
            {
                "kc_0": DecisionAnswer("kc_0", "choice", choice="SAFE", probabilities={"SAFE": 0.96}, confidence=0.95),
                "kc_1": DecisionAnswer("kc_1", "choice", choice="SAFE", probabilities={"SAFE": 0.98}, confidence=0.97),
            }
        )
        llm_unused = _RecordingLlmClient(self.config, {})
        res_safe = evaluate_kill_criteria_with_llm(
            llm_unused,
            ticker="V",
            archetype="compounder",
            delta_result=delta_res,
            knowledge=bundle["knowledge"],
            decisions_client=dec_safe,
        )
        self.assertEqual(len(llm_unused.calls), 0)
        self.assertFalse(res_safe["escalated"])
        self.assertEqual(len(res_safe["evaluations"]), 2)
        self.assertEqual(res_safe["model"], "google_free:gemini-decision-2")

        # 2. One APPROACHING -> passes through to generative triage
        dec_alert = _FakeDecisionsClient(
            {
                "kc_0": DecisionAnswer("kc_0", "choice", choice="APPROACHING", probabilities={"APPROACHING": 0.82}, confidence=0.85),
                "kc_1": DecisionAnswer("kc_1", "choice", choice="SAFE", probabilities={"SAFE": 0.95}, confidence=0.95),
            }
        )
        llm_gen = _RecordingLlmClient(
            self.config,
            {
                "overall_risk_note": "Operating margin tightening slightly.",
                "kill_criteria_checks": [
                    {"metric_or_event": "operating_margin", "threshold": "< 60% for 2 quarters", "status": "SAFE", "evidence_note": "Still at 65%."},
                    {"metric_or_event": "net_debt_to_ebitda", "threshold": "> 3.0x", "status": "SAFE", "evidence_note": "At 0.5x."},
                ],
            },
        )
        res_alert = evaluate_kill_criteria_with_llm(
            llm_gen,
            ticker="V",
            archetype="compounder",
            delta_result=delta_res,
            knowledge=bundle["knowledge"],
            decisions_client=dec_alert,
        )
        self.assertEqual(len(llm_gen.calls), 1)
        self.assertEqual(res_alert["triage_model"], "deepseek:deepseek-flash")

        # 3. API 缺失 choice 字段时绝不能静默当成 INSUFFICIENT_DATA 早停
        dec_missing_choice = _FakeDecisionsClient(
            {
                "kc_0": DecisionAnswer("kc_0", "choice", choice=None, probabilities={}, confidence=0.95),
                "kc_1": DecisionAnswer("kc_1", "choice", choice="SAFE", probabilities={"SAFE": 0.95}, confidence=0.95),
            }
        )
        llm_gen2 = _RecordingLlmClient(
            self.config,
            {
                "overall_risk_note": "Checked.",
                "kill_criteria_checks": [
                    {"metric_or_event": "operating_margin", "threshold": "< 60% for 2 quarters", "status": "SAFE", "evidence_note": "Ok."},
                    {"metric_or_event": "net_debt_to_ebitda", "threshold": "> 3.0x", "status": "SAFE", "evidence_note": "Ok."},
                ],
            },
        )
        evaluate_kill_criteria_with_llm(
            llm_gen2,
            ticker="V",
            archetype="compounder",
            delta_result=delta_res,
            knowledge=bundle["knowledge"],
            decisions_client=dec_missing_choice,
        )
        self.assertEqual(len(llm_gen2.calls), 1)

    def test_unset_decision_model_and_manual_event_never_fast_dropped(self) -> None:
        # 1. 未配置 LLM_MODEL_DECISION 时 0 Decisions 调用，直接走生成式 triage
        no_dec_env = self.tmp_dir / ".env.nodec"
        no_dec_env.write_text(
            "\n".join(
                [
                    f"DATA_DIR={self.tmp_dir / 'data_nodec'}",
                    f"RUNS_DIR={self.tmp_dir / 'runs_nodec'}",
                    "DEEPSEEK_API_KEY=sk-ds-key-123456",
                    "LLM_MODEL_TRIAGE=deepseek:deepseek-flash",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        cfg_nodec = load_config(project_root=Path(__file__).resolve().parents[3], env_file=no_dec_env)
        init_workspace(cfg_nodec)
        ingest_events(
            cfg_nodec,
            "V",
            [{"source": "yahoo_rss", "title": "Routine update", "summary": "Quiet", "published_at": "2026-12-18T00:00:00Z"}],
        )
        eid = load_event_inbox(cfg_nodec, "V")[0]["event_id"]
        llm_nodec = _RecordingLlmClient(
            cfg_nodec,
            {
                "event_assessments": [
                    {"event_id": eid, "verdict": "NO_IMPACT", "severity": "NONE", "matched_criterion": "", "rationale": "Routine."}
                ]
            },
        )
        res_nodec = triage_pending_events_for_ticker(
            cfg_nodec,
            llm_nodec,
            ticker="V",
            bundle=_sample_bundle("V"),
            policy_entry={"tier": "watchlist", "auto_escalate": False},
        )
        self.assertFalse(res_nodec["decision_gate"]["enabled"])
        self.assertEqual(len(llm_nodec.calls), 1)

        # 2. 手工/MCP 投喂事件即使 Decisions 判 NO_IMPACT 也不快筛丢弃，必须透传生成式 triage
        ingest_events(
            self.config,
            "COIN",
            [{"source": "manual", "title": "Owner flagged SEC inquiry note", "summary": "Check this", "published_at": "2026-12-18T00:00:00Z"}],
        )
        eid_man = load_event_inbox(self.config, "COIN")[0]["event_id"]
        fake_dec = _FakeDecisionsClient(
            {
                "ev_0_verdict": DecisionAnswer("ev_0_verdict", "choice", choice="NO_IMPACT", probabilities={"NO_IMPACT": 0.99}, confidence=0.99),
                "ev_0_severity": DecisionAnswer("ev_0_severity", "choice", choice="NONE", probabilities={"NONE": 0.99}, confidence=0.99),
            }
        )
        llm_man = _RecordingLlmClient(
            self.config,
            {
                "event_assessments": [
                    {"event_id": eid_man, "verdict": "NO_IMPACT", "severity": "NONE", "matched_criterion": "", "rationale": "Reviewed manually."}
                ]
            },
        )
        res_man = triage_pending_events_for_ticker(
            self.config,
            llm_man,
            ticker="COIN",
            bundle=_sample_bundle("COIN"),
            policy_entry={"tier": "watchlist", "auto_escalate": False},
            decisions_client=fake_dec,
        )
        self.assertEqual(res_man["decision_gate"]["fast_dropped"], 0)
        self.assertEqual(res_man["decision_gate"]["passed_through"], 1)
        self.assertEqual(len(llm_man.calls), 1)


if __name__ == "__main__":
    unittest.main()

"""Offline unit tests for modules.logic_distiller.event_bridge."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.logic_distiller.event_bridge import (
    apply_event_bridge_report,
    scan_event_bridge_candidates,
)
from modules.logic_vcs import (
    FixedClock,
    create_claim,
    create_claim_rule,
    evaluate_claim_rules,
    init_vcs_db,
    record_commit,
)


def _make_cfg(tmp: Path):
    repo_root = Path(__file__).resolve().parents[3]
    cfg = load_config(project_root=repo_root)
    scoped = cfg.__class__(
        **{
            **cfg.__dict__,
            "data_dir": tmp / "data",
            "raw_vault_dir": tmp / "data/01_raw_vault",
            "metrics_db_dir": tmp / "data/02_metrics_db",
            "metrics_db_path": tmp / "data/02_metrics_db/metrics.sqlite",
            "metrics_exports_dir": tmp / "data/02_metrics_db/exports",
            "curated_kb_dir": tmp / "data/03_curated_kb",
            "owner_notes_dir": tmp / "data/04_owner_notes",
            "mandates_dir": tmp / "data/04_owner_notes/mandates",
            "runs_dir": tmp / "runs",
        }
    )
    init_workspace(scoped)
    return scoped


class _FakeLlm:
    def __init__(self, payload):
        self._payload = payload
        self.call_history = []
        self.privacy_scopes = []

    def chat_json(self, tier, sys_p, user_p, *, max_tokens=4096, privacy_scope="public"):
        self.privacy_scopes.append(privacy_scope)
        return self._payload, None


class TestEventBridge(unittest.TestCase):
    def _seed_rules_and_inbox(self, cfg):
        t0 = FixedClock("2026-12-23T00:00:00Z")
        init_vcs_db(cfg, clock=t0)
        c_cme = record_commit(
            cfg,
            scope="ticker",
            target_id="CME",
            content="# CME\n",
            action_type="create",
            commit_message="seed",
            source_channel="mcp_commit",
            clock=t0,
        )
        clm_cme = create_claim(
            cfg,
            scope="ticker",
            target_id="CME",
            created_commit_id=c_cme["commit_id"],
            short_label="Securities Clearing launch",
            claim_text="Monitor Treasury clearing launch.",
            claim_type="catalyst_event",
            review_date="2027-03-31",
            clock=t0,
        )
        r_cme = create_claim_rule(
            cfg,
            claim_id=clm_cme["claim_id"],
            rule_kind="event_watch",
            label="CME Securities Clearing launch",
            rule_spec={
                "entities": ["CME", "SEC"],
                "keywords": ["Treasury clearing", "Securities Clearing"],
                "trigger_pattern": "commercial launch progress or delay",
            },
            clock=t0,
        )
        c_th = record_commit(
            cfg,
            scope="theme",
            target_id="Theme:US_Payment_Regulation",
            content="# Payment\n",
            action_type="create",
            commit_message="seed",
            source_channel="mcp_commit",
            clock=t0,
        )
        clm_th = create_claim(
            cfg,
            scope="theme",
            target_id="Theme:US_Payment_Regulation",
            created_commit_id=c_th["commit_id"],
            short_label="Stablecoin rails",
            claim_text="Watch stablecoin settlement.",
            claim_type="industry_cycle",
            review_date="2027-06-30",
            clock=t0,
        )
        r_th = create_claim_rule(
            cfg,
            claim_id=clm_th["claim_id"],
            rule_kind="event_watch",
            label="GENIUS Act stablecoin",
            rule_spec={
                "entities": ["V", "COIN"],
                "keywords": ["stablecoin settlement", "GENIUS Act"],
                "trigger_pattern": "stablecoin settlement scales",
            },
            clock=t0,
        )

        # Write real-shaped event_inbox.jsonl
        cme_dir = cfg.curated_kb_dir / "CME"
        cme_dir.mkdir(parents=True, exist_ok=True)
        events = [
            {
                "event_id": "evt_cme_good",
                "ticker": "CME",
                "source": "yahoo_rss",
                "published_at": "2026-12-22T21:15:00Z",
                "title": "Inaugural CME Securities Clearing Transaction",
                "summary": "First trade cleared.",
                "status": "triaged",
                "triage_result": {
                    "verdict": "REINFORCES",
                    "severity": "WATCH",
                    "rationale": "Securities Clearing launched cleanly.",
                },
            },
            {
                "event_id": "evt_cme_noise",
                "ticker": "CME",
                "source": "yahoo_rss",
                "published_at": "2026-12-22T12:00:00Z",
                "title": "Random analyst commentary",
                "summary": "No thesis change.",
                "status": "triaged",
                "triage_result": {"verdict": "NO_IMPACT", "severity": "NONE", "rationale": "Noise"},
            },
            {
                "event_id": "evt_cme_future",
                "ticker": "CME",
                "source": "yahoo_rss",
                "published_at": "2026-12-29T12:00:00Z",
                "title": "Future CME Securities Clearing news",
                "summary": "Should be invisible on 2026-12-23.",
                "status": "triaged",
                "triage_result": {"verdict": "CHALLENGES", "severity": "WATCH", "rationale": "Future"},
            },
        ]
        (cme_dir / "event_inbox.jsonl").write_text(
            "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8"
        )
        return clm_cme, r_cme, clm_th, r_th

    def test_deterministic_link_apply_idempotent_and_pot_safe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            clm_cme, r_cme, _, _ = self._seed_rules_and_inbox(cfg)
            clk = FixedClock("2026-12-23T00:00:00Z")

            rep = scan_event_bridge_candidates(cfg, use_ai=False, clock=clk)
            # Only evt_cme_good matches (noise skipped, future PoT skipped)
            self.assertEqual(rep["matched_links"], 1)
            self.assertEqual(rep["matches"][0]["event_id"], "evt_cme_good")
            self.assertEqual(rep["matches"][0]["rule_id"], r_cme["rule_id"])

            app1 = apply_event_bridge_report(cfg, Path(rep["report_path"]), clock=clk)
            self.assertEqual(app1["inserted"], 1)
            self.assertEqual(app1["reused"], 0)
            self.assertEqual(app1["errors"], [])

            # Re-apply is idempotent
            app2 = apply_event_bridge_report(cfg, Path(rep["report_path"]), clock=clk)
            self.assertEqual(app2["inserted"], 0)
            self.assertEqual(app2["reused"], 1)

            # Re-scan skips already-linked pairs (0 candidates)
            rep_again = scan_event_bridge_candidates(cfg, use_ai=False, clock=clk)
            self.assertEqual(rep_again["matched_links"], 0)

            # Rule evaluator lights up safe (green) on 2026-12-23, unverified on 2026-12-20
            ev_now = evaluate_claim_rules(cfg, clm_cme["claim_id"], clock=clk)["evaluations"][0]
            self.assertEqual(ev_now["verdict"], "safe")
            self.assertEqual(ev_now["impacts_count"], 1)
            ev_past = evaluate_claim_rules(
                cfg, clm_cme["claim_id"], clock=FixedClock("2026-12-20T00:00:00Z")
            )["evaluations"][0]
            self.assertEqual(ev_past["verdict"], "unverified")

    def test_ai_mode_uses_private_scope_rejects_hallucinations_and_caps_rss(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            clm_cme, r_cme, _, _ = self._seed_rules_and_inbox(cfg)
            clk = FixedClock("2026-12-23T00:00:00Z")

            fake_llm = _FakeLlm(
                {
                    "matches": [
                        {
                            "event_id": "evt_cme_good",
                            "rule_id": r_cme["rule_id"],
                            "impact_on_thesis": "fatal_disproof",  # mapped -> invalidates, capped -> challenges for yahoo_rss!
                            "expected_light": "red",
                            "weight": "high",
                            "summary": "RSS headline claims delay.",
                        },
                        {
                            "event_id": "evt_hallucinated",
                            "rule_id": "rul_fake",
                            "impact_on_thesis": "unfavorable",
                            "expected_light": "yellow",
                            "weight": "low",
                            "summary": "Must be dropped.",
                        },
                    ]
                }
            )
            rep = scan_event_bridge_candidates(
                cfg, use_ai=True, client=fake_llm, clock=clk
            )
            self.assertEqual(fake_llm.privacy_scopes, ["private"])
            self.assertEqual(rep["matched_links"], 1)
            self.assertEqual(rep["rejected_polarity_mismatch"], [])
            m = rep["matches"][0]
            self.assertEqual(m["impact_on_thesis"], "fatal_disproof")
            self.assertEqual(m["impact_direction"], "challenges")
            self.assertEqual(m["direction_capped_from"], "invalidates")

            applied = apply_event_bridge_report(cfg, Path(rep["report_path"]), clock=clk)
            self.assertEqual(applied["inserted"], 1)
            ev = evaluate_claim_rules(cfg, clm_cme["claim_id"], clock=clk)["evaluations"][0]
            self.assertEqual(ev["verdict"], "approaching")  # NOT breached red!

    def test_inconclusive_stays_unverified_and_priority_dedup_and_case_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            clm_cme, r_cme, _, _ = self._seed_rules_and_inbox(cfg)
            clk = FixedClock("2026-12-23T12:00:00Z")
            r_cme_2 = create_claim_rule(
                cfg,
                claim_id=clm_cme["claim_id"],
                rule_kind="event_watch",
                label="Secondary Securities Clearing check",
                rule_spec={
                    "entities": ["CME"],
                    "keywords": ["Securities Clearing"],
                    "trigger_pattern": "secondary check",
                },
                clock=clk,
            )
            # Same-day future timestamp must be skipped by PoT check
            inbox_path = cfg.curated_kb_dir / "CME" / "event_inbox.jsonl"
            existing = inbox_path.read_text(encoding="utf-8")
            inbox_path.write_text(
                existing
                + json.dumps(
                    {
                        "event_id": "evt_cme_same_day_future",
                        "ticker": "CME",
                        "source": "Yahoo_RSS",
                        "published_at": "2026-12-23T18:00:00Z",
                        "title": "CME Securities Clearing future hour",
                        "summary": "Later today.",
                        "status": "triaged",
                        "triage_result": {"verdict": "CHALLENGES", "severity": "WATCH", "rationale": "Future"},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            # Priority dedup: favorable (low) then unfavorable (high) -> challenges wins!
            # Also verify polarity/light mismatch (favorable + yellow) is deterministically rejected!
            fake_llm = _FakeLlm(
                {
                    "matches": [
                        {
                            "event_id": "evt_cme_good",
                            "rule_id": r_cme["rule_id"],
                            "impact_on_thesis": "favorable",
                            "expected_light": "yellow",  # mismatch -> rejected!
                            "weight": "high",
                            "summary": "Polarity contradiction.",
                        },
                        {
                            "event_id": "evt_cme_good",
                            "rule_id": r_cme["rule_id"],
                            "impact_on_thesis": "favorable",
                            "expected_light": "green",
                            "weight": "low",
                            "summary": "Weaker positive.",
                        },
                        {
                            "event_id": "evt_cme_good",
                            "rule_id": r_cme_2["rule_id"],
                            "impact_on_thesis": "unfavorable",
                            "expected_light": "yellow",
                            "weight": "high",
                            "summary": "Stronger risk.",
                        },
                    ]
                }
            )
            rep = scan_event_bridge_candidates(cfg, use_ai=True, client=fake_llm, clock=clk)
            self.assertEqual(rep["matched_links"], 1)
            self.assertEqual(len(rep["rejected_polarity_mismatch"]), 1)
            self.assertIn("polarity_light_mismatch", rep["rejected_polarity_mismatch"][0]["reason"])
            self.assertEqual(rep["matches"][0]["impact_direction"], "challenges")
            self.assertEqual(rep["matches"][0]["impact_weight"], "high")
            self.assertNotIn("evt_cme_same_day_future", [m["event_id"] for m in rep["matches"]])

            # Mixed-case Yahoo_RSS source is capped from invalidates -> challenges
            from modules.logic_distiller.event_bridge import _cap_direction
            self.assertEqual(_cap_direction("invalidates", " Yahoo_RSS "), "challenges")
            self.assertEqual(_cap_direction("invalidates", "sec_filing"), "invalidates")

            # inconclusive-only impact must NOT flip rule to green 'safe'
            from modules.logic_vcs import record_claim_impact
            record_claim_impact(
                cfg,
                claim_id=clm_cme["claim_id"],
                event_source="delta_event_inbox",
                event_ref="evt_inc_only",
                event_published_at="2026-12-22T10:00:00Z",
                impact_direction="inconclusive",
                impact_weight="low",
                summary="Unclear impact.",
                clock=clk,
            )
            ev_inc = evaluate_claim_rules(cfg, clm_cme["claim_id"], clock=clk)["evaluations"][0]
            self.assertEqual(ev_inc["verdict"], "unverified")

    def test_corrupted_jsonl_raises_explicitly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            self._seed_rules_and_inbox(cfg)
            (cfg.curated_kb_dir / "CME" / "event_inbox.jsonl").write_text("{bad json\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                scan_event_bridge_candidates(cfg, use_ai=False, clock=FixedClock("2026-12-23T00:00:00Z"))


if __name__ == "__main__":
    unittest.main()

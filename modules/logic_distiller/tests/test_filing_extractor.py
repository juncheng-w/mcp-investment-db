"""Offline unit tests for modules.logic_distiller.filing_extractor."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.logic_distiller.filing_extractor import (
    apply_filing_facts_report,
    backfill_filing_facts,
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
        self.tiers = []

    def chat_json(self, tier, sys_p, user_p, *, max_tokens=4096, privacy_scope="public"):
        self.tiers.append(tier)
        self.privacy_scopes.append(privacy_scope)
        return self._payload, None


class TestFilingExtractor(unittest.TestCase):
    def _seed_vault_and_rules(self, cfg):
        t0 = FixedClock("2026-12-23T00:00:00Z")
        init_vcs_db(cfg, clock=t0)
        c = record_commit(
            cfg,
            scope="ticker",
            target_id="ACME",
            content="# ACME\n",
            action_type="create",
            commit_message="seed",
            source_channel="mcp_commit",
            clock=t0,
        )
        clm_guard = create_claim(
            cfg,
            scope="ticker",
            target_id="ACME",
            created_commit_id=c["commit_id"],
            short_label="Service margin & RPO guardrail",
            claim_text="Monitor service gross margin and RPO growth.",
            claim_type="kill_condition",
            review_date="2027-03-31",
            clock=t0,
        )
        clm_fc = create_claim(
            cfg,
            scope="ticker",
            target_id="ACME",
            created_commit_id=c["commit_id"],
            short_label="2026Q4 forecast",
            claim_text="Wait for Q4.",
            claim_type="fundamental_metric",
            horizon_precision="quarter",
            horizon_end_date="2027-02-15",
            review_date="2027-02-15",
            clock=t0,
        )
        r_gm = create_claim_rule(
            cfg,
            claim_id=clm_guard["claim_id"],
            rule_kind="filing_fact",
            label="Service gross margin < 84%",
            rule_spec={
                "fact_name": "service_gross_margin",
                "op": "<",
                "threshold": 0.84,
                "warn_threshold": 0.85,
                "unit": "%",
                "cadence_days": 105,
                "search_keywords": ["service gross margin", "gross margin"],
            },
            clock=t0,
        )
        r_rpo = create_claim_rule(
            cfg,
            claim_id=clm_guard["claim_id"],
            rule_kind="filing_fact",
            label="RPO YoY < 15%",
            rule_spec={
                "fact_name": "rpo_yoy",
                "op": "<",
                "threshold": 0.15,
                "unit": "%",
                "cadence_days": 105,
                "search_keywords": ["remaining performance obligations", "RPO"],
            },
            clock=t0,
        )
        r_fc = create_claim_rule(
            cfg,
            claim_id=clm_fc["claim_id"],
            rule_kind="filing_fact",
            label="2026Q4 service margin forecast",
            rule_spec={
                "fact_name": "service_gross_margin_q4",
                "op": "<",
                "threshold": 0.84,
                "unit": "%",
                "search_keywords": ["service gross margin"],
            },
            clock=t0,
        )

        # Seed SEC 10-Q + a future 10-Q that MUST be excluded by PoT
        sec_dir = cfg.raw_vault_dir / "ACME" / "sec" / "10-Q"
        sec_dir.mkdir(parents=True, exist_ok=True)
        rel_10q = "sec/10-Q/2026-11-05_0001-26-000010.txt"
        rel_future = "sec/10-Q/2026-12-30_0001-26-000099.txt"
        (cfg.raw_vault_dir / "ACME" / rel_10q).write_text(
            "Item 2. MD&A\n"
            "Service gross margin was 86.2% for the three months ended September 30, 2026.\n"
            "Remaining performance obligations increased 18.4% year-over-year to $12.5 billion.\n",
            encoding="utf-8",
        )
        (cfg.raw_vault_dir / "ACME" / rel_future).write_text(
            "Service gross margin collapsed to 70.0% in future filing.\n",
            encoding="utf-8",
        )
        manifest = {
            "schema_version": "1.0.0",
            "ticker": "ACME",
            "updated_at": "2026-12-23T00:00:00Z",
            "artifacts": [
                {
                    "artifact_id": "a1",
                    "source": "sec_edgar",
                    "doc_type": "sec_10q",
                    "filing_date": "2026-11-05",
                    "relative_path": rel_10q,
                    "fetched_at": "2026-11-06T00:00:00Z",
                    "sha256": "a" * 64,
                    "status": "ok",
                },
                {
                    "artifact_id": "a_future",
                    "source": "sec_edgar",
                    "doc_type": "sec_10q",
                    "filing_date": "2026-12-30",
                    "relative_path": rel_future,
                    "fetched_at": "2026-12-30T00:00:00Z",
                    "sha256": "b" * 64,
                    "status": "ok",
                },
            ],
        }
        (cfg.raw_vault_dir / "ACME" / "manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        return clm_guard, r_gm, r_rpo, r_fc, rel_10q, rel_future

    def test_valid_extraction_quote_anchor_apply_and_forecast_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            clm_guard, r_gm, r_rpo, r_fc, rel_10q, _ = self._seed_vault_and_rules(cfg)
            clk = FixedClock("2026-12-23T00:00:00Z")

            fake_llm = _FakeLlm(
                {
                    "results": [
                        {
                            "rule_id": r_gm["rule_id"],
                            "extraction_status": "found",
                            "extracted_value": 0.862,
                            "period_label": "FY2026Q3",
                            "source_doc": rel_10q,
                            "quote_snippet": "Service gross margin was 86.2% for the three months ended September 30, 2026.",
                            "observed_summary": "FY2026Q3 服务毛利率为 86.2%，高于 84% 红线。",
                            "expected_light_now": "green",
                        },
                        {
                            "rule_id": r_rpo["rule_id"],
                            "extraction_status": "found",
                            "extracted_value": 0.184,
                            "period_label": "FY2026Q3",
                            "source_doc": rel_10q,
                            "quote_snippet": "Remaining performance obligations increased 18.4% year-over-year to $12.5 billion.",
                            "observed_summary": "FY2026Q3 期末 RPO 同比增长 18.4% 至 $12.5B。",
                            "expected_light_now": "green",
                        },
                    ]
                }
            )
            rep = backfill_filing_facts(cfg, client=fake_llm, clock=clk)
            self.assertEqual(fake_llm.privacy_scopes, ["private"])
            self.assertEqual(fake_llm.tiers, ["extractor"])
            self.assertEqual(rep["selected_rules"], 2)  # forecast skipped!
            self.assertEqual(rep["passed_items"], 2)
            skipped_reasons = {s["rule_id"]: s["reason"] for s in rep["skipped"]}
            self.assertEqual(skipped_reasons[r_fc["rule_id"]], "skipped_forecast")

            applied = apply_filing_facts_report(cfg, Path(rep["report_path"]), clock=clk)
            self.assertEqual(applied["updated_count"], 2)
            self.assertEqual(applied["errors"], [])

            evals = {
                e["rule_id"]: e
                for e in evaluate_claim_rules(cfg, clm_guard["claim_id"], clock=clk)["evaluations"]
            }
            self.assertEqual(evals[r_gm["rule_id"]]["verdict"], "safe")
            self.assertAlmostEqual(evals[r_gm["rule_id"]]["current_value"], 0.862, places=4)
            self.assertEqual(evals[r_rpo["rule_id"]]["verdict"], "safe")

    def test_gate_rejects_bad_quote_scale_light_future_doc_and_not_found(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            _, r_gm, r_rpo, _, rel_10q, rel_future = self._seed_vault_and_rules(cfg)
            clk = FixedClock("2026-12-23T00:00:00Z")

            fake_llm = _FakeLlm(
                {
                    "results": [
                        {
                            "rule_id": r_gm["rule_id"],
                            "extraction_status": "found",
                            "extracted_value": 86.2,  # wrong percent scale!
                            "period_label": "FY2026Q3",
                            "source_doc": rel_future,  # future filing excluded by PoT!
                            "quote_snippet": "Service gross margin collapsed to 70.0% in future filing.",
                            "observed_summary": "Bad.",
                            "expected_light_now": "red",  # light mismatch vs safe!
                        },
                        {
                            "rule_id": r_rpo["rule_id"],
                            "extraction_status": "found",
                            "extracted_value": 0.12,  # < 0.15 -> engine red
                            "period_label": "FY2026Q3",
                            "source_doc": rel_10q,
                            "quote_snippet": "Fabricated quote not in filing at all.",
                            "observed_summary": "Mismatch light test.",
                            "expected_light_now": "green",  # disagrees with engine red!
                        },
                    ]
                }
            )
            rep = backfill_filing_facts(cfg, client=fake_llm, clock=clk)
            self.assertEqual(rep["passed_items"], 0)
            by_rid = {it["rule_id"]: it["reject_reasons"] for it in rep["items"]}
            gm_errs = " ".join(by_rid[r_gm["rule_id"]])
            self.assertIn("percent_scale_mismatch", gm_errs)
            self.assertIn("source_doc_not_in_pot_manifest", gm_errs)
            self.assertIn("light_mismatch", gm_errs)
            rpo_errs = " ".join(by_rid[r_rpo["rule_id"]])
            self.assertIn("quote_not_found_on_disk", rpo_errs)
            self.assertIn("light_mismatch", rpo_errs)

            # not_found_in_snippets cleanly stays non-applied (never fabricates 0)
            fake_nf = _FakeLlm(
                {
                    "results": [
                        {
                            "rule_id": r_gm["rule_id"],
                            "extraction_status": "not_found_in_snippets",
                            "extracted_value": None,
                            "expected_light_now": "gray",
                            "observed_summary": "No margin disclosure found.",
                        },
                        {
                            "rule_id": r_rpo["rule_id"],
                            "extraction_status": "not_found_in_snippets",
                            "extracted_value": None,
                            "expected_light_now": "gray",
                            "observed_summary": "No RPO disclosure found.",
                        },
                    ]
                }
            )
            rep_nf = backfill_filing_facts(cfg, client=fake_nf, clock=clk)
            self.assertEqual(rep_nf["passed_items"], 0)
            applied_nf = apply_filing_facts_report(cfg, Path(rep_nf["report_path"]), clock=clk)
            self.assertEqual(applied_nf["updated_count"], 0)

    def test_small_pct_value_in_quote_allowlist_and_apply_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            clm_guard, r_gm, r_rpo, _, rel_10q, _ = self._seed_vault_and_rules(cfg)
            clk = FixedClock("2026-12-23T00:00:00Z")

            # Small percent scale mistake (2.4 when quote says '2.4%'), value-in-quote mismatch,
            # and hallucinated rule_id must all be rejected/dropped.
            fake_llm = _FakeLlm(
                {
                    "results": [
                        {
                            "rule_id": "rul_hallucinated",
                            "extraction_status": "found",
                            "extracted_value": 0.5,
                            "period_label": "FY2026Q3",
                            "source_doc": rel_10q,
                            "quote_snippet": "Service gross margin was 86.2%",
                            "observed_summary": "Fake id.",
                            "expected_light_now": "green",
                        },
                        {
                            "rule_id": r_gm["rule_id"],
                            "extraction_status": "found",
                            "extracted_value": 0.812,  # wrong figure vs 86.2% in quote!
                            "period_label": "FY2026Q3",
                            "source_doc": rel_10q,
                            "quote_snippet": "Service gross margin was 86.2% for the three months ended September 30, 2026.",
                            "observed_summary": "Wrong number.",
                            "expected_light_now": "red",
                        },
                        {
                            "rule_id": r_rpo["rule_id"],
                            "extraction_status": "found",
                            "extracted_value": 2.4,  # percentage points pasted!
                            "period_label": "FY2026Q3",
                            "source_doc": rel_10q,
                            "quote_snippet": "Remaining performance obligations increased 18.4% year-over-year",
                            "observed_summary": "Wrong scale.",
                            "expected_light_now": "green",
                        },
                    ]
                }
            )
            rep = backfill_filing_facts(cfg, client=fake_llm, clock=clk)
            self.assertEqual(rep["passed_items"], 0)
            self.assertEqual(len(rep["items"]), 2)  # hallucinated rule_id dropped
            by_rid = {it["rule_id"]: " ".join(it["reject_reasons"]) for it in rep["items"]}
            self.assertIn("value_not_found_in_quote", by_rid[r_gm["rule_id"]])
            self.assertIn("value_not_found_in_quote", by_rid[r_rpo["rule_id"]])

            # apply_filing_facts_report guards: future filing_date & backward overwrite blocked
            bad_report = Path(tmp) / "bad_report.json"
            bad_report.write_text(
                json.dumps(
                    {
                        "schema_version": "1.0.0",
                        "items": [
                            {
                                "rule_id": r_gm["rule_id"],
                                "gate_ok": True,
                                "extraction_status": "found",
                                "extracted_value": 0.862,
                                "period_label": "FY2026Q4",
                                "source_doc": rel_10q,
                                "filing_date": "2026-12-30",
                                "quote_snippet": "Service gross margin was 86.2%",
                                "observed_summary": "Future.",
                                "expected_light_now": "green",
                                "engine_light": "green",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            bad_res = apply_filing_facts_report(cfg, bad_report, clock=clk)
            self.assertEqual(bad_res["updated_count"], 0)
            self.assertIn("future_filing_date", bad_res["errors"][0]["error"])

            # Verify valid older filing cannot overwrite newer observation
            from modules.logic_vcs import record_rule_observation
            record_rule_observation(
                cfg,
                rule_id=r_gm["rule_id"],
                observed_value=0.87,
                observed_text="newer",
                observed_period="FY2026Q4",
                observed_source="newer_src",
                observed_at="2026-12-10T00:00:00Z",
                clock=clk,
            )
            older_report = Path(tmp) / "older_report.json"
            older_report.write_text(
                json.dumps(
                    {
                        "schema_version": "1.0.0",
                        "items": [
                            {
                                "rule_id": r_gm["rule_id"],
                                "gate_ok": True,
                                "extraction_status": "found",
                                "extracted_value": 0.862,
                                "period_label": "FY2026Q3",
                                "source_doc": rel_10q,
                                "filing_date": "2026-11-05",
                                "quote_snippet": "Service gross margin was 86.2%",
                                "observed_summary": "Older.",
                                "expected_light_now": "green",
                                "engine_light": "green",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            old_res = apply_filing_facts_report(cfg, older_report, clock=clk)
            self.assertEqual(old_res["updated_count"], 0)
            self.assertIn("backward_overwrite_blocked", old_res["errors"][0]["error"])

            # Direct % unit check: literal '2.4%' in quote with val=2.4 must fail scale check
            from modules.logic_distiller.filing_extractor import _value_supported_by_quote
            ok_pct, err_pct = _value_supported_by_quote(2.4, "%", "Revenue grew 2.4% year over year.")
            self.assertFalse(ok_pct)
            self.assertIn("percent_scale_mismatch", err_pct)

            # Confirm parent claim status unchanged
            from modules.logic_vcs import get_claim
            self.assertEqual(get_claim(cfg, clm_guard["claim_id"])["status"], "open")


if __name__ == "__main__":
    unittest.main()

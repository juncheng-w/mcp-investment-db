"""Tests for filing_fact series_key binding to macro_series.sqlite with PoT strictness."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.logic_vcs import (
    FixedClock,
    LogicVcsError,
    create_claim,
    create_claim_rule,
    evaluate_claim_rules,
    init_vcs_db,
    record_commit,
    update_claim_rule_spec,
)
from modules.macro_ingestor import RawObservation, init_macro_db
from modules.macro_ingestor.schema import _open_rw, insert_observations


def _make_cfg(tmp: Path):
    repo_root = Path(__file__).resolve().parents[3]
    cfg = load_config(project_root=repo_root)
    return cfg.__class__(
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


class TestMacroSeriesRules(unittest.TestCase):
    def _seed_claim(self, cfg):
        init_workspace(cfg)
        clk = FixedClock("2026-12-23T00:00:00Z")
        init_vcs_db(cfg, clock=clk)
        c = record_commit(
            cfg,
            scope="macro",
            target_id="MARKET",
            content="# Market\n",
            action_type="create",
            commit_message="seed",
            source_channel="mcp_commit",
            clock=clk,
        )
        return create_claim(
            cfg,
            scope="macro",
            target_id="MARKET",
            created_commit_id=c["commit_id"],
            short_label="SPR cushion",
            claim_text="SPR <= 250M bbl.",
            claim_type="kill_condition",
            review_date="2027-02-15",
            clock=clk,
        )

    def test_series_key_evaluates_pot_and_updates_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            claim = self._seed_claim(cfg)
            rule = create_claim_rule(
                cfg,
                claim_id=claim["claim_id"],
                rule_kind="filing_fact",
                label="SPR <= 250M",
                rule_spec={
                    "op": "<=",
                    "threshold": 250.0,
                    "warn_threshold": 270.0,
                    "cadence_days": 30,
                    "unit": "M bbl",
                    "series_key": "energy.us_spr_stocks",
                },
                clock=FixedClock("2026-12-23T00:00:00Z"),
            )

            # Seed two vintages: safe/approaching in early Dec, breached later in Dec
            db = init_macro_db(cfg, clock=FixedClock("2026-12-23"))
            conn = _open_rw(db)
            try:
                insert_observations(
                    conn,
                    "energy.us_spr_stocks",
                    "eia_v2",
                    "eia_v2:petroleum/sum/sndw:WCSSTUS1",
                    [
                        RawObservation("2026-11-27", 280.0, "2026-12-02", "estimated"),
                        RawObservation("2026-12-11", 263.1, "2026-12-16", "estimated"),
                        RawObservation("2026-12-18", 245.0, "2026-12-28", "estimated"),
                    ],
                    "2026-12-28T00:00:00Z",
                )
                conn.commit()
            finally:
                conn.close()

            # As of 2026-12-05 -> sees 280.0 (safe)
            ev1 = evaluate_claim_rules(cfg, claim["claim_id"], clock=FixedClock("2026-12-05T00:00:00Z"))["evaluations"][0]
            self.assertEqual(ev1["verdict"], "safe")
            self.assertEqual(ev1["data_channel"], "macro_series")
            self.assertEqual(ev1["current_value"], 280.0)

            # Monthly/quarterly series stamped on day 1 remain fresh when vintage_date (release) is recent.
            ev2 = evaluate_claim_rules(cfg, claim["claim_id"], clock=FixedClock("2026-12-23T00:00:00Z"))["evaluations"][0]
            self.assertEqual(ev2["verdict"], "approaching")
            self.assertEqual(ev2["current_value"], 263.1)
            self.assertEqual(ev2["period_label"], "2026-12-11")
            self.assertEqual(ev2["vintage_date"], "2026-12-16")
            self.assertFalse(ev2["observation_stale"])

            # Fresh vintage_date keeps stale=False even when obs_date is > cadence_days earlier
            r_monthly = create_claim_rule(
                cfg,
                claim_id=claim["claim_id"],
                rule_kind="filing_fact",
                label="Monthly PCE freshness",
                rule_spec={
                    "op": "<",
                    "threshold": 0.023,
                    "cadence_days": 60,
                    "unit": "%",
                    "series_key": "macro.us_core_pce_yoy",
                },
                clock=FixedClock("2026-12-23T00:00:00Z"),
            )
            conn = _open_rw(db)
            try:
                insert_observations(
                    conn,
                    "macro.us_core_pce_yoy",
                    "derived",
                    "derived:yoy_pct:macro.us_core_pce_index",
                    [RawObservation("2026-10-01", 0.0326, "2026-11-25", "derived")],
                    "2026-12-23T00:00:00Z",
                )
                conn.commit()
            finally:
                conn.close()
            ev_m = {
                e["rule_id"]: e
                for e in evaluate_claim_rules(cfg, claim["claim_id"], clock=FixedClock("2026-12-23T00:00:00Z"))["evaluations"]
            }[r_monthly["rule_id"]]
            self.assertFalse(ev_m["observation_stale"])
            self.assertEqual(ev_m["verdict"], "safe")

            # As of 2026-12-30 -> sees 245.0 (breached)
            ev3 = evaluate_claim_rules(cfg, claim["claim_id"], clock=FixedClock("2026-12-30T00:00:00Z"))["evaluations"][0]
            self.assertEqual(ev3["verdict"], "breached")
            self.assertEqual(ev3["current_value"], 245.0)
            self.assertEqual(ev3["rule_id"], rule["rule_id"])

    def test_missing_macro_db_falls_back_to_manual_or_unverified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            claim = self._seed_claim(cfg)
            r_manual = create_claim_rule(
                cfg,
                claim_id=claim["claim_id"],
                rule_kind="filing_fact",
                label="SPR manual fallback",
                rule_spec={
                    "op": "<=",
                    "threshold": 250.0,
                    "warn_threshold": 270.0,
                    "cadence_days": 30,
                    "unit": "M bbl",
                    "series_key": "energy.us_spr_stocks",
                },
                last_observed_value=263.1,
                last_observed_period="2026-12-11",
                last_observed_at="2026-12-14T00:00:00Z",
                last_observed_source="MARKET.md baseline",
                clock=FixedClock("2026-12-23T00:00:00Z"),
            )
            r_empty = create_claim_rule(
                cfg,
                claim_id=claim["claim_id"],
                rule_kind="filing_fact",
                label="NDX empty",
                rule_spec={
                    "op": "<=",
                    "threshold": 19500.0,
                    "cadence_days": 30,
                    "series_key": "index.ndx",
                },
                clock=FixedClock("2026-12-23T00:00:00Z"),
            )
            evals = {
                e["rule_id"]: e
                for e in evaluate_claim_rules(cfg, claim["claim_id"], clock=FixedClock("2026-12-23T00:00:00Z"))["evaluations"]
            }
            self.assertEqual(evals[r_manual["rule_id"]]["data_channel"], "manual_fallback")
            self.assertEqual(evals[r_manual["rule_id"]]["verdict"], "approaching")
            self.assertEqual(evals[r_empty["rule_id"]]["verdict"], "unverified")
            self.assertEqual(evals[r_empty["rule_id"]]["data_channel"], "macro_series")

            # PoT strictness: manual_fallback recorded on 2026-12-14 must NOT leak backward to 2026-12-01
            past_evals = {
                e["rule_id"]: e
                for e in evaluate_claim_rules(cfg, claim["claim_id"], clock=FixedClock("2026-12-01T00:00:00Z"))["evaluations"]
            }
            self.assertEqual(past_evals[r_manual["rule_id"]]["verdict"], "unverified")

            # Backward compatibility check for callers like logic_distiller/gate.py calling _eval_filing_fact(rule, as_of=...)
            from modules.logic_vcs.rule_evaluator import _eval_filing_fact

            bc_ev = _eval_filing_fact(r_manual, as_of="2026-12-23")
            self.assertEqual(bc_ev["verdict"], "approaching")

    def test_update_claim_rule_spec_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            claim = self._seed_claim(cfg)
            rule = create_claim_rule(
                cfg,
                claim_id=claim["claim_id"],
                rule_kind="filing_fact",
                label="Core PCE",
                rule_spec={"op": "<", "threshold": 0.023, "unit": "%"},
                clock=FixedClock("2026-12-23T00:00:00Z"),
            )
            with self.assertRaises(LogicVcsError):
                update_claim_rule_spec(
                    cfg,
                    rule_id=rule["rule_id"],
                    rule_spec={"op": "<", "threshold": 0.023, "series_key": "BAD KEY!"},
                    clock=FixedClock("2026-12-23T00:00:00Z"),
                )
            updated = update_claim_rule_spec(
                cfg,
                rule_id=rule["rule_id"],
                rule_spec={
                    "op": "<",
                    "threshold": 0.023,
                    "unit": "%",
                    "series_key": "macro.us_core_pce_yoy",
                },
                clock=FixedClock("2026-12-23T00:00:00Z"),
            )
            self.assertEqual(updated["rule_spec"]["series_key"], "macro.us_core_pce_yoy")


if __name__ == "__main__":
    unittest.main()

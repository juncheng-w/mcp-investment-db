"""Unit tests for RFC-009 Slice 2: macro catalog 3-axis ontology annotations & console exposure."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.macro_ingestor.console_service import get_macro_series_points, list_macro_series_summary
from modules.macro_ingestor.models import MacroIngestError
from modules.macro_ingestor.registry import load_catalog
from modules.macro_ingestor.schema import init_macro_db


class MacroOntologyCatalogTest(unittest.TestCase):
    def test_real_catalog_16_series_pass_ontology_validation(self) -> None:
        cat = load_catalog()
        self.assertEqual(len(cat), 16)

        world_obs = [k for k, v in cat.items() if v.epistemic_domain == "world" and v.derivation_stage == "observed"]
        world_der = [k for k, v in cat.items() if v.epistemic_domain == "world" and v.derivation_stage == "derived"]
        mkt_obs = [k for k, v in cat.items() if v.epistemic_domain == "market" and v.derivation_stage == "observed"]
        mkt_der = [k for k, v in cat.items() if v.epistemic_domain == "market" and v.derivation_stage == "derived"]

        self.assertEqual(len(world_obs), 7)
        self.assertEqual(set(world_der), {"macro.us_core_pce_yoy", "macro.us_long_term_unemp_share"})
        self.assertEqual(set(mkt_obs), {"index.ndx", "commodity.brent_spot"})
        self.assertEqual(
            set(mkt_der),
            {"index.vix", "credit.us_hy_oas", "credit.us_ig_oas", "rates.ust_10y", "rates.ust_real_10y"},
        )

        self.assertTrue(cat["index.ndx"].tradable)
        self.assertFalse(cat["index.vix"].tradable)
        self.assertEqual(cat["index.vix"].computation_site, "external")
        self.assertEqual(cat["index.vix"].methodology_ref, "cboe_vix_30d_implied_vol")
        self.assertEqual(cat["commodity.brent_spot"].instrument_kind, "futures")
        self.assertTrue(bool(cat["commodity.brent_spot"].proxy_note))
        self.assertEqual(cat["macro.us_core_pce_yoy"].computation_site, "local")
        self.assertEqual(cat["macro.us_core_pce_yoy"].formula_version, "yoy_pct_v1")

    def test_cross_domain_derived_falsely_declared_world_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad_catalog.json"
            p.write_text(
                json.dumps({
                    "series": [
                        {
                            "canonical_id": "macro.cpi",
                            "title": "CPI",
                            "category": "macro",
                            "unit": "index",
                            "frequency": "monthly",
                            "freshness_days": 45,
                            "epistemic_domain": "world",
                            "derivation_stage": "observed",
                            "computation_site": "external",
                            "providers": [{"provider": "fred_csv", "ref": {"series_id": "CPI"}, "scale": 1.0}],
                        },
                        {
                            "canonical_id": "index.spx",
                            "title": "SPX",
                            "category": "index",
                            "unit": "points",
                            "frequency": "daily",
                            "freshness_days": 7,
                            "epistemic_domain": "market",
                            "derivation_stage": "observed",
                            "computation_site": "external",
                            "tradable": True,
                            "instrument_kind": "index",
                            "providers": [{"provider": "yahoo_v8", "ref": {"symbol": "^GSPC"}, "scale": 1.0}],
                        },
                        {
                            "canonical_id": "macro.fake_real_spx",
                            "title": "Fake Real SPX",
                            "category": "macro",
                            "unit": "ratio",
                            "frequency": "monthly",
                            "freshness_days": 45,
                            "epistemic_domain": "world",
                            "derivation_stage": "derived",
                            "computation_site": "local",
                            "formula_version": "ratio_v1",
                            "derived": {"kind": "ratio", "numerator": "index.spx", "denominator": "macro.cpi"},
                        },
                    ]
                }),
                encoding="utf-8",
            )
            with self.assertRaises(MacroIngestError):
                load_catalog(p)

    def test_console_service_exposes_ontology_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = load_config(project_root=Path(__file__).resolve().parents[3])
            app = base.__class__(
                **{
                    **base.__dict__,
                    "project_root": root,
                    "data_dir": root / "data",
                    "raw_vault_dir": root / "data/01_raw_vault",
                    "metrics_db_dir": root / "data/02_metrics_db",
                    "metrics_db_path": root / "data/02_metrics_db/metrics.sqlite",
                    "metrics_exports_dir": root / "data/02_metrics_db/exports",
                    "curated_kb_dir": root / "data/03_curated_kb",
                    "owner_notes_dir": root / "data/04_owner_notes",
                    "mandates_dir": root / "data/04_owner_notes/mandates",
                    "runs_dir": root / "runs",
                    "llm_api_key": None,
                }
            )
            init_workspace(app)
            init_macro_db(app)

            s = list_macro_series_summary(app)
            brent = next(x for x in s["series"] if x["canonical_id"] == "commodity.brent_spot")
            self.assertEqual(brent["epistemic_domain"], "market")
            self.assertTrue(brent["tradable"])
            self.assertTrue(bool(brent["proxy_note"]))

            pts = get_macro_series_points(app, "index.vix")
            self.assertEqual(pts["series"]["derivation_stage"], "derived")
            self.assertEqual(pts["series"]["computation_site"], "external")
            self.assertFalse(pts["series"]["tradable"])


if __name__ == "__main__":
    unittest.main()

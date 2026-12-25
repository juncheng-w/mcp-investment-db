"""Unit tests for Slice 1 of RFC-009: causal_ontology 3-axis core & OhlcvBar contract."""

from __future__ import annotations

import unittest

from modules.causal_ontology import (
    OHLCV_DEFAULT_DESCRIPTOR,
    EpistemicDescriptor,
    LineageSpec,
    OhlcvBar,
    OntologyValidationError,
    TemporalPolicy,
    build_bridge_provenance,
    derive_temporal_requirements,
    infer_epistemic_domain,
    validate_epistemic_descriptor,
)


class OntologyCoreTest(unittest.TestCase):
    def test_infer_epistemic_domain_combinations(self) -> None:
        self.assertEqual(infer_epistemic_domain(["world"]), "world")
        self.assertEqual(infer_epistemic_domain(["world", "world"]), "world")
        self.assertEqual(infer_epistemic_domain(["market"]), "market")
        self.assertEqual(infer_epistemic_domain(["world", "market"]), "mixed")
        self.assertEqual(infer_epistemic_domain(["mixed"]), "mixed")
        with self.assertRaises(ValueError):
            infer_epistemic_domain([])
        with self.assertRaises(ValueError):
            infer_epistemic_domain(["unknown"])

    def test_temporal_requirements(self) -> None:
        self.assertEqual(
            derive_temporal_requirements("world"),
            {"requires_vintage": True, "calendar": "macro_release"},
        )
        self.assertEqual(
            derive_temporal_requirements("market"),
            {"requires_vintage": False, "calendar": "market_trading"},
        )
        self.assertEqual(
            derive_temporal_requirements("mixed"),
            {"requires_vintage": True, "calendar": "mixed_release_and_trading"},
        )

    def test_valid_descriptors_across_all_patterns(self) -> None:
        world_obs = EpistemicDescriptor(
            epistemic_domain="world",
            derivation_stage="observed",
            data_shape="scalar_ts",
            computation_site="external",
            tradable=False,
            temporal=TemporalPolicy(requires_vintage=True, calendar="macro_release"),
        )
        self.assertEqual(validate_epistemic_descriptor(world_obs).epistemic_domain, "world")

        world_local_derived = EpistemicDescriptor(
            epistemic_domain="world",
            derivation_stage="derived",
            data_shape="scalar_ts",
            computation_site="local",
            tradable=False,
            temporal=TemporalPolicy(requires_vintage=True, calendar="macro_release"),
            lineage=LineageSpec(inputs=("macro.us_core_pce_index",), formula_version="yoy_pct_v1"),
        )
        validate_epistemic_descriptor(world_local_derived, input_domains=["world"])

        market_obs = EpistemicDescriptor(
            epistemic_domain="market",
            derivation_stage="observed",
            data_shape="scalar_ts",
            computation_site="external",
            tradable=True,
            instrument_kind="index",
            temporal=TemporalPolicy(requires_vintage=False, calendar="market_trading"),
        )
        validate_epistemic_descriptor(market_obs)

        vix_ext_derived = EpistemicDescriptor(
            epistemic_domain="market",
            derivation_stage="derived",
            data_shape="scalar_ts",
            computation_site="external",
            tradable=False,
            temporal=TemporalPolicy(requires_vintage=False, calendar="market_trading"),
            lineage=LineageSpec(methodology_ref="cboe_vix_30d_implied_vol"),
        )
        validate_epistemic_descriptor(vix_ext_derived)

        mixed_pe = EpistemicDescriptor(
            epistemic_domain="mixed",
            derivation_stage="derived",
            data_shape="scalar_ts",
            computation_site="local",
            tradable=False,
            temporal=TemporalPolicy(requires_vintage=True, calendar="mixed_release_and_trading"),
            lineage=LineageSpec(inputs=("price", "eps"), formula_version="pe_v1"),
        )
        validate_epistemic_descriptor(mixed_pe, input_domains=["market", "world"])

        sys_metric = EpistemicDescriptor(
            epistemic_domain="world",
            derivation_stage="system_metric",
            data_shape="scalar_ts",
            computation_site="local",
            tradable=False,
            temporal=TemporalPolicy(requires_vintage=True, calendar="macro_release"),
            lineage=LineageSpec(
                inputs=("supply_idx",),
                formula_version="ewma_v1",
                params_schema={"alpha": "float"},
            ),
        )
        validate_epistemic_descriptor(sys_metric, input_domains=["world"])

    def test_invalid_descriptors_are_blocked(self) -> None:
        # 1. Domain mismatch against inputs
        bad_dom = EpistemicDescriptor(
            epistemic_domain="world",
            derivation_stage="derived",
            data_shape="scalar_ts",
            computation_site="local",
            tradable=False,
            temporal=TemporalPolicy(requires_vintage=True, calendar="macro_release"),
            lineage=LineageSpec(inputs=("price", "cpi"), formula_version="real_v1"),
        )
        with self.assertRaises(OntologyValidationError):
            validate_epistemic_descriptor(bad_dom, input_domains=["market", "world"])

        # 2. derived cannot be tradable=True
        bad_tradable = EpistemicDescriptor(
            epistemic_domain="market",
            derivation_stage="derived",
            data_shape="scalar_ts",
            computation_site="external",
            tradable=True,
            temporal=TemporalPolicy(requires_vintage=False, calendar="market_trading"),
            lineage=LineageSpec(methodology_ref="cboe_vix"),
        )
        with self.assertRaises(OntologyValidationError):
            validate_epistemic_descriptor(bad_tradable)

        # 3. world must require vintage_date
        bad_vintage = EpistemicDescriptor(
            epistemic_domain="world",
            derivation_stage="observed",
            data_shape="scalar_ts",
            computation_site="external",
            tradable=False,
            temporal=TemporalPolicy(requires_vintage=False, calendar="macro_release"),
        )
        with self.assertRaises(OntologyValidationError):
            validate_epistemic_descriptor(bad_vintage)

        # 4. external derived requires methodology_ref
        bad_ext = EpistemicDescriptor(
            epistemic_domain="market",
            derivation_stage="derived",
            data_shape="scalar_ts",
            computation_site="external",
            tradable=False,
            temporal=TemporalPolicy(requires_vintage=False, calendar="market_trading"),
        )
        with self.assertRaises(OntologyValidationError):
            validate_epistemic_descriptor(bad_ext)

        # 5. local derived requires formula_version
        bad_formula = EpistemicDescriptor(
            epistemic_domain="world",
            derivation_stage="derived",
            data_shape="scalar_ts",
            computation_site="local",
            tradable=False,
            temporal=TemporalPolicy(requires_vintage=True, calendar="macro_release"),
            lineage=LineageSpec(inputs=("a",)),
        )
        with self.assertRaises(OntologyValidationError):
            validate_epistemic_descriptor(bad_formula, input_domains=["world"])

        # 6. world cannot be tradable
        bad_world_tr = EpistemicDescriptor(
            epistemic_domain="world",
            derivation_stage="observed",
            data_shape="scalar_ts",
            computation_site="external",
            tradable=True,
            temporal=TemporalPolicy(requires_vintage=True, calendar="macro_release"),
        )
        with self.assertRaises(OntologyValidationError):
            validate_epistemic_descriptor(bad_world_tr)

        # 7. local derived without input_domains is rejected
        with self.assertRaises(OntologyValidationError):
            validate_epistemic_descriptor(bad_dom)

        # 8. calendar mismatch rejected
        bad_cal = EpistemicDescriptor(
            epistemic_domain="world",
            derivation_stage="observed",
            data_shape="scalar_ts",
            computation_site="external",
            tradable=False,
            temporal=TemporalPolicy(requires_vintage=True, calendar="market_trading"),
        )
        with self.assertRaises(OntologyValidationError):
            validate_epistemic_descriptor(bad_cal)

        # 9. observed cannot carry local formula lineage
        bad_obs_lineage = EpistemicDescriptor(
            epistemic_domain="world",
            derivation_stage="observed",
            data_shape="scalar_ts",
            computation_site="external",
            tradable=False,
            temporal=TemporalPolicy(requires_vintage=True, calendar="macro_release"),
            lineage=LineageSpec(inputs=("macro.x",)),
        )
        with self.assertRaises(OntologyValidationError):
            validate_epistemic_descriptor(bad_obs_lineage)

    def test_bridge_provenance_and_ohlcv_contract(self) -> None:
        domains = {"macro.pce": "world", "index.vix": "market"}
        p_w = build_bridge_provenance(domains, ["macro.pce"])
        self.assertEqual(p_w.origin_epistemic_domain, "world")
        p_mix = build_bridge_provenance(domains, ["macro.pce", "index.vix"])
        self.assertEqual(p_mix.origin_epistemic_domain, "mixed")
        with self.assertRaises(OntologyValidationError):
            build_bridge_provenance(domains, ["missing.series"])

        self.assertEqual(OHLCV_DEFAULT_DESCRIPTOR.data_shape, "ohlcv_bar")
        bar = OhlcvBar(
            instrument_id="SMH",
            instrument_kind="etf",
            bar_date="2024-06-14",
            open=250.0,
            high=255.0,
            low=248.5,
            close=253.2,
            volume=1_200_000,
        )
        self.assertEqual(bar.descriptor().epistemic_domain, "market")
        self.assertTrue(bar.to_dict()["tradable"])
        with self.assertRaises(OntologyValidationError):
            OhlcvBar("SMH", "etf", "2024-06-14", 250.0, 240.0, 238.0, 249.0, 100.0)
        with self.assertRaises(OntologyValidationError):
            OhlcvBar("SMH", "spot_benchmark", "2024-06-14", 250.0, 255.0, 248.0, 253.0, 100.0)


if __name__ == "__main__":
    unittest.main()

"""Cross-module contract and SSOT vocabulary synchronization gate."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from .types import CheckResult


def _extract_assigned_string_set(py_path: Path, var_name: str) -> set[str] | None:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    for node in tree.body:
        value = None
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == var_name for t in node.targets):
                value = node.value
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == var_name:
                value = node.value
        if value is None:
            continue

        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id in {"frozenset", "set"}
            and len(value.args) == 1
        ):
            value = value.args[0]

        if isinstance(value, (ast.Set, ast.List, ast.Tuple)):
            return {
                elt.value for elt in value.elts if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            }
        if isinstance(value, ast.Dict):
            return {
                k.value for k in value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)
            }
    return None


def check_contract_sync(root: Path) -> CheckResult:
    errors: list[str] = []

    archetypes_path = root / "contracts/archetypes.json"
    schema_path = root / "contracts/curated_knowledge.schema.json"
    sql_path = root / "contracts/metrics_tables.sql"
    gate_path = root / "modules/qualitative_curator/gate.py"
    locale_path = root / "modules/qualitative_curator/locale.py"
    policy_path = root / "modules/delta_monitor/policy.py"

    try:
        ssot_archetypes = set(json.loads(archetypes_path.read_text(encoding="utf-8"))["archetypes"].keys())
    except Exception as exc:
        return CheckResult(
            "contract_sync",
            False,
            f"FAIL (cannot read SSOT contracts/archetypes.json: {exc})",
            errors=[str(exc)],
        )

    try:
        schema_data = json.loads(schema_path.read_text(encoding="utf-8"))
        schema_enum = set(schema_data["properties"]["archetype"]["enum"])
        if schema_enum != ssot_archetypes:
            errors.append(
                f"contracts/curated_knowledge.schema.json archetype enum mismatch: "
                f"missing={sorted(ssot_archetypes - schema_enum)}, extra={sorted(schema_enum - ssot_archetypes)}"
            )
    except Exception as exc:
        errors.append(f"failed to validate curated_knowledge.schema.json: {exc}")

    try:
        sql_text = sql_path.read_text(encoding="utf-8")
        match = re.search(r"CHECK\s*\(\s*archetype\s+IN\s*\(([^)]+)\)", sql_text, re.IGNORECASE)
        if not match:
            errors.append("contracts/metrics_tables.sql missing CHECK (archetype IN (...)) constraint")
        else:
            sql_enum = set(re.findall(r"'([^']+)'", match.group(1)))
            if sql_enum != ssot_archetypes:
                errors.append(
                    f"contracts/metrics_tables.sql archetype CHECK mismatch: "
                    f"missing={sorted(ssot_archetypes - sql_enum)}, extra={sorted(sql_enum - ssot_archetypes)}"
                )
    except Exception as exc:
        errors.append(f"failed to validate metrics_tables.sql: {exc}")

    if gate_path.is_file():
        gate_set = _extract_assigned_string_set(gate_path, "ALLOWED_ARCHETYPES")
        if gate_set is None:
            errors.append("modules/qualitative_curator/gate.py: cannot parse ALLOWED_ARCHETYPES")
        elif gate_set != ssot_archetypes:
            errors.append(
                f"modules/qualitative_curator/gate.py ALLOWED_ARCHETYPES mismatch: "
                f"missing={sorted(ssot_archetypes - gate_set)}, extra={sorted(gate_set - ssot_archetypes)}"
            )

    if locale_path.is_file():
        locale_keys = _extract_assigned_string_set(locale_path, "ARCHETYPE_GUIDANCE_EN")
        if locale_keys is None:
            errors.append("modules/qualitative_curator/locale.py: cannot parse ARCHETYPE_GUIDANCE_EN")
        elif locale_keys != ssot_archetypes:
            errors.append(
                f"modules/qualitative_curator/locale.py ARCHETYPE_GUIDANCE_EN mismatch: "
                f"missing={sorted(ssot_archetypes - locale_keys)}, extra={sorted(locale_keys - ssot_archetypes)}"
            )

    if policy_path.is_file():
        allowed_tiers = _extract_assigned_string_set(policy_path, "ALLOWED_TRACKING_TIERS")
        inactive_tiers = _extract_assigned_string_set(policy_path, "INACTIVE_TRACKING_TIERS")
        if not allowed_tiers:
            errors.append("modules/delta_monitor/policy.py: cannot parse ALLOWED_TRACKING_TIERS")
        elif not inactive_tiers or not inactive_tiers.issubset(allowed_tiers):
            errors.append(
                f"modules/delta_monitor/policy.py: INACTIVE_TRACKING_TIERS ({inactive_tiers}) "
                f"must be a non-empty subset of ALLOWED_TRACKING_TIERS ({allowed_tiers})"
            )

    vcs_vocab_path = root / "contracts/logic_vcs_vocab.json"
    vcs_sql_path = root / "contracts/logic_vcs_tables.sql"
    vcs_mod_dir = root / "modules/logic_vcs"
    vcs_summary = ""
    if vcs_vocab_path.is_file() or vcs_sql_path.is_file() or vcs_mod_dir.is_dir():
        vcs_col_map = (
            ("scope", "scopes"),
            ("action_type", "action_types"),
            ("driver_category", "driver_categories"),
            ("stance", "stances"),
            ("confidence", "confidence_levels"),
            ("holding_horizon", "holding_horizons"),
            ("source_channel", "source_channels"),
        )
        if not vcs_vocab_path.is_file() or not vcs_sql_path.is_file():
            errors.append(
                "logic_vcs contract incomplete: both contracts/logic_vcs_vocab.json and "
                "contracts/logic_vcs_tables.sql are required"
            )
        else:
            try:
                vcs_vocab = json.loads(vcs_vocab_path.read_text(encoding="utf-8"))
                vcs_sql = vcs_sql_path.read_text(encoding="utf-8")
                for col, vkey in vcs_col_map:
                    expected_vals = set(vcs_vocab.get(vkey) or [])
                    if not expected_vals:
                        errors.append(f"contracts/logic_vcs_vocab.json missing or empty '{vkey}'")
                        continue
                    m = re.search(rf"CHECK\s*\(\s*{col}\s+IN\s*\(([^)]+)\)", vcs_sql, re.IGNORECASE)
                    if not m:
                        errors.append(f"contracts/logic_vcs_tables.sql missing CHECK ({col} IN (...))")
                        continue
                    sql_vals = set(re.findall(r"'([^']+)'", m.group(1)))
                    if sql_vals != expected_vals:
                        errors.append(
                            f"logic_vcs_tables.sql CHECK({col}) drift vs vocab.{vkey}: "
                            f"missing={sorted(expected_vals - sql_vals)}, extra={sorted(sql_vals - expected_vals)}"
                        )
                vcs_summary = " + logic_vcs vocab synced"
            except Exception as exc:
                errors.append(f"failed to validate logic_vcs contracts: {exc}")

        claims_sql_path = root / "contracts/logic_claims_tables.sql"
        if claims_sql_path.is_file() and vcs_vocab_path.is_file():
            claims_col_map = (
                ("scope", "scopes"),
                ("claim_type", "claim_types"),
                ("uncertainty_band", "uncertainty_bands"),
                ("status", "claim_statuses"),
                ("horizon_precision", "horizon_precisions"),
                ("impact_direction", "impact_directions"),
                ("impact_weight", "impact_weights"),
                ("event_source", "event_sources"),
            )
            try:
                vcs_vocab = json.loads(vcs_vocab_path.read_text(encoding="utf-8"))
                claims_sql = claims_sql_path.read_text(encoding="utf-8")
                for col, vkey in claims_col_map:
                    expected_vals = set(vcs_vocab.get(vkey) or [])
                    m = re.search(rf"CHECK\s*\([^)]*\b{col}\s+IN\s*\(([^)]+)\)", claims_sql, re.IGNORECASE)
                    if not expected_vals or not m:
                        errors.append(f"logic_claims_tables.sql CHECK({col}) / vocab.{vkey} missing")
                        continue
                    sql_vals = set(re.findall(r"'([^']+)'", m.group(1)))
                    if sql_vals != expected_vals:
                        errors.append(
                            f"logic_claims_tables.sql CHECK({col}) drift vs vocab.{vkey}: "
                            f"missing={sorted(expected_vals - sql_vals)}, extra={sorted(sql_vals - expected_vals)}"
                        )
                vcs_summary = " + logic_vcs/claims vocab synced"
            except Exception as exc:
                errors.append(f"failed to validate logic_claims contracts: {exc}")

    passed = not errors
    summary = (
        f"PASS ({len(ssot_archetypes)} archetypes synced across 5 definitions + tracking tiers valid{vcs_summary})"
        if passed
        else f"FAIL ({len(errors)} contract drift error(s))"
    )
    return CheckResult(
        "contract_sync", passed, summary, errors=errors, details={"archetypes": sorted(ssot_archetypes)}
    )

"""Offline unit tests for scripts/verify.py governance gates."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts import verify


def _init_minimal_repo(tmp: Path) -> None:
    """Create a minimal synthetic repo passing all static checks."""
    (tmp / "contracts").mkdir(parents=True)
    (tmp / "modules/core_store").mkdir(parents=True)
    (tmp / "modules/metrics_engine").mkdir(parents=True)
    (tmp / "modules/qualitative_curator").mkdir(parents=True)
    (tmp / "modules/delta_monitor").mkdir(parents=True)
    (tmp / "docs/rfcs").mkdir(parents=True)
    (tmp / "docs/adr").mkdir(parents=True)

    (tmp / "contracts/archetypes.json").write_text(
        json.dumps({"archetypes": {"compounder": {}, "cyclical": {}}}),
        encoding="utf-8",
    )
    (tmp / "contracts/curated_knowledge.schema.json").write_text(
        json.dumps({"properties": {"archetype": {"enum": ["compounder", "cyclical"]}}}),
        encoding="utf-8",
    )
    (tmp / "contracts/metrics_tables.sql").write_text(
        "CREATE TABLE companies (archetype TEXT CHECK (archetype IN ('compounder', 'cyclical') OR archetype IS NULL));\n",
        encoding="utf-8",
    )
    (tmp / "modules/qualitative_curator/gate.py").write_text(
        'ALLOWED_ARCHETYPES = frozenset({"compounder", "cyclical"})\n',
        encoding="utf-8",
    )
    (tmp / "modules/qualitative_curator/locale.py").write_text(
        'ARCHETYPE_GUIDANCE_EN = {"compounder": {}, "cyclical": {}}\n',
        encoding="utf-8",
    )
    (tmp / "modules/delta_monitor/policy.py").write_text(
        'ALLOWED_TRACKING_TIERS = frozenset({"core", "watchlist", "excluded"})\n'
        'INACTIVE_TRACKING_TIERS = frozenset({"excluded"})\n',
        encoding="utf-8",
    )
    (tmp / "modules/metrics_engine/calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

    for rel in verify.REQUIRED_GOVERNANCE_FILES:
        p = tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        content = "# ok\n## 4. 核心实体影响面映射表\n" if rel == "ARCHITECTURE.md" else "# ok\n"
        p.write_text(content, encoding="utf-8")


class TestVerifyGates(unittest.TestCase):
    def test_isolation_passes_on_clean_and_wikilink_and_docstring(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            (root / "modules/delta_monitor/render.py").write_text(
                '"""Never reads 04_owner_notes/."""\n'
                'def link(t):\n'
                '    return f"[[04_owner_notes/{t}|{t}]]"\n',
                encoding="utf-8",
            )
            res = verify.check_architecture_isolation(root)
            self.assertTrue(res.passed, res.errors)

    def test_isolation_blocks_l1_owner_notes_access(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            (root / "modules/qualitative_curator/bad.py").write_text(
                "def leak(cfg):\n    return cfg.owner_notes_dir\n",
                encoding="utf-8",
            )
            res = verify.check_architecture_isolation(root)
            self.assertFalse(res.passed)
            self.assertTrue(any("L1-BLIND" in e for e in res.errors))

    def test_isolation_allowlists_delta_cli_notifier_but_blocks_owner_notes_import(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            (root / "modules/delta_monitor/__main__.py").write_text(
                "from modules.mcp_server.notifier import EmailNotifier\n",
                encoding="utf-8",
            )
            res_ok = verify.check_architecture_isolation(root)
            self.assertTrue(res_ok.passed, res_ok.errors)

            (root / "modules/delta_monitor/tracker.py").write_text(
                "from modules.mcp_server.owner_notes import read_owner_notes\n",
                encoding="utf-8",
            )
            res_bad = verify.check_architecture_isolation(root)
            self.assertFalse(res_bad.passed)
            self.assertTrue(any("L1-BLIND" in e for e in res_bad.errors))

    def test_isolation_blocks_l0_llm_import(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            (root / "modules/metrics_engine/bad.py").write_text(
                "from modules.qualitative_curator import llm_client\n",
                encoding="utf-8",
            )
            res = verify.check_architecture_isolation(root)
            self.assertFalse(res.passed)
            self.assertTrue(any("L0-NO-LLM" in e for e in res.errors))

    def test_contract_sync_detects_drift(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            # Introduce drift in gate.py
            (root / "modules/qualitative_curator/gate.py").write_text(
                'ALLOWED_ARCHETYPES = frozenset({"compounder"})\n',
                encoding="utf-8",
            )
            res = verify.check_contract_sync(root)
            self.assertFalse(res.passed)
            self.assertTrue(any("gate.py" in e for e in res.errors))

    def test_locked_zone_guard_requires_approved_rfc(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
            subprocess.run(["git", "add", "."], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=root, check=True, capture_output=True)

            # Modify a locked file
            (root / "modules/metrics_engine/calc.py").write_text("def add(a, b):\n    return a + b + 1\n", encoding="utf-8")

            # Without RFC -> fail
            res_no_rfc = verify.check_locked_zones(root)
            self.assertFalse(res_no_rfc.passed)

            # With Draft RFC -> still fail
            (root / "docs/rfcs/RFC-001-test.md").write_text("# RFC-001\n- **状态**：`Draft`\n", encoding="utf-8")
            res_draft = verify.check_locked_zones(root, allow_locked_rfc="RFC-001")
            self.assertFalse(res_draft.passed)

            # With Approved RFC -> pass
            (root / "docs/rfcs/RFC-001-test.md").write_text("# RFC-001\n- **状态**：`Approved`\n", encoding="utf-8")
            res_approved = verify.check_locked_zones(root, allow_locked_rfc="RFC-001")
            self.assertTrue(res_approved.passed, res_approved.errors)

    def test_governance_docs_blocks_oversized_decisions_md(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            (root / "DECISIONS.md").write_text("x" * (verify.DECISIONS_MAX_BYTES + 100), encoding="utf-8")
            res = verify.check_governance_docs(root)
            self.assertFalse(res.passed)
            self.assertTrue(any("DECISIONS.md" in e for e in res.errors))

    def test_isolation_blocks_l0_and_l1_logic_vcs_import(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            (root / "modules/metrics_engine/bad_vcs.py").write_text(
                "from modules.logic_vcs import get_commit_log\n",
                encoding="utf-8",
            )
            (root / "modules/delta_monitor/bad_vcs.py").write_text(
                "import modules.logic_vcs\n",
                encoding="utf-8",
            )
            res = verify.check_architecture_isolation(root)
            self.assertFalse(res.passed)
            self.assertTrue(any("L0-NO-LLM" in e and "logic_vcs" in e for e in res.errors))
            self.assertTrue(any("L1-BLIND" in e and "logic_vcs" in e for e in res.errors))

    def test_isolation_blocks_l1_owner_notes_and_logic_vcs_relative_submodule_imports(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            (root / "modules/delta_monitor/rel_leak.py").write_text(
                "from ..mcp_server.owner_notes.reader import read_owner_notes\n"
                "from ..logic_vcs.store import record_commit\n"
                "from ..web_console.horizon_api import handle_get_logic_horizon\n",
                encoding="utf-8",
            )
            (root / "modules/qualitative_curator/abs_leak.py").write_text(
                "from modules.mcp_server.owner_notes.common import _resolve_note_target\n"
                "import modules.web_console\n",
                encoding="utf-8",
            )
            res = verify.check_architecture_isolation(root)
            self.assertFalse(res.passed)
            self.assertTrue(any("rel_leak.py" in e and "owner_notes.reader" in e for e in res.errors))
            self.assertTrue(any("rel_leak.py" in e and "logic_vcs.store" in e for e in res.errors))
            self.assertTrue(any("rel_leak.py" in e and "web_console.horizon_api" in e for e in res.errors))
            self.assertTrue(any("abs_leak.py" in e and "owner_notes.common" in e for e in res.errors))
            self.assertTrue(any("abs_leak.py" in e and "web_console" in e for e in res.errors))

    def test_isolation_blocks_forward_ledger_in_l0_l1_and_bare_clock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            (root / "modules/metrics_engine/bad_fl.py").write_text(
                "import modules.forward_ledger\n", encoding="utf-8"
            )
            (root / "modules/cycle_reasoner").mkdir(parents=True, exist_ok=True)
            (root / "modules/cycle_reasoner/bad_fl.py").write_text(
                "from modules.forward_ledger import create_prod_snapshot\n", encoding="utf-8"
            )
            fl_dir = root / "modules/forward_ledger"
            fl_dir.mkdir(parents=True, exist_ok=True)
            (fl_dir / "bad_clock.py").write_text(
                "from datetime import date\n"
                "def f(): return date.today()\n",
                encoding="utf-8",
            )
            res = verify.check_architecture_isolation(root)
            self.assertFalse(res.passed)
            self.assertTrue(any("L0-NO-LLM" in e and "forward_ledger" in e for e in res.errors))
            self.assertTrue(any("L1-BLIND" in e and "forward_ledger" in e for e in res.errors))
            self.assertTrue(any("CLOCK-ISO" in e and "bad_clock.py" in e for e in res.errors))

    def test_contract_sync_detects_logic_vcs_vocab_sql_drift(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            (root / "contracts/logic_vcs_vocab.json").write_text(
                json.dumps(
                    {
                        "scopes": ["macro", "theme", "ticker"],
                        "action_types": ["create", "revise"],
                        "driver_categories": ["other"],
                        "stances": ["constructive", "cautious"],
                        "confidence_levels": ["high"],
                        "holding_horizons": ["long"],
                        "source_channels": ["mcp_commit"],
                    }
                ),
                encoding="utf-8",
            )
            (root / "contracts/logic_vcs_tables.sql").write_text(
                "CREATE TABLE logic_commits (\n"
                "scope TEXT CHECK (scope IN ('macro', 'theme', 'ticker')),\n"
                "action_type TEXT CHECK (action_type IN ('create')),\n"
                "driver_category TEXT CHECK (driver_category IN ('other') OR driver_category IS NULL),\n"
                "stance TEXT CHECK (stance IN ('constructive', 'cautious') OR stance IS NULL),\n"
                "confidence TEXT CHECK (confidence IN ('high') OR confidence IS NULL),\n"
                "holding_horizon TEXT CHECK (holding_horizon IN ('long') OR holding_horizon IS NULL),\n"
                "source_channel TEXT CHECK (source_channel IN ('mcp_commit'))\n);\n",
                encoding="utf-8",
            )
            res = verify.check_contract_sync(root)
            self.assertFalse(res.passed)
            self.assertTrue(any("logic_vcs_tables.sql CHECK(action_type)" in e for e in res.errors))

    def test_virtual_clock_isolation_and_claims_contract_drift(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            vc_dir = root / "modules/virtual_clock"
            vc_dir.mkdir(parents=True, exist_ok=True)
            (vc_dir / "bad_clock.py").write_text(
                "from datetime import datetime\n"
                "def f(): return datetime.now()\n",
                encoding="utf-8",
            )
            (vc_dir / "bad_iso.py").write_text(
                "from pathlib import Path\n"
                "p = 'data/04_owner_notes/A.md'\n",
                encoding="utf-8",
            )
            res = verify.check_architecture_isolation(root)
            self.assertFalse(res.passed)
            self.assertTrue(any("CLOCK-ISO" in e and "bad_clock.py" in e for e in res.errors))
            self.assertTrue(any("L0-ISOLATION" in e and "bad_iso.py" in e for e in res.errors))

            (root / "contracts/logic_vcs_vocab.json").write_text(
                json.dumps(
                    {
                        "scopes": ["macro", "theme", "ticker"],
                        "action_types": ["create"],
                        "driver_categories": ["other"],
                        "stances": ["constructive"],
                        "confidence_levels": ["high"],
                        "holding_horizons": ["long"],
                        "source_channels": ["mcp_commit"],
                        "claim_types": ["catalyst_event", "macro_regime"],
                        "uncertainty_bands": ["low"],
                        "claim_statuses": ["open"],
                        "horizon_precisions": ["day"],
                        "impact_directions": ["reinforces"],
                        "impact_weights": ["medium"],
                        "event_sources": ["manual"],
                    }
                ),
                encoding="utf-8",
            )
            (root / "contracts/logic_vcs_tables.sql").write_text(
                "CREATE TABLE logic_commits (\n"
                "scope TEXT CHECK (scope IN ('macro', 'theme', 'ticker')),\n"
                "action_type TEXT CHECK (action_type IN ('create')),\n"
                "driver_category TEXT CHECK (driver_category IN ('other')),\n"
                "stance TEXT CHECK (stance IN ('constructive')),\n"
                "confidence TEXT CHECK (confidence IN ('high')),\n"
                "holding_horizon TEXT CHECK (holding_horizon IN ('long')),\n"
                "source_channel TEXT CHECK (source_channel IN ('mcp_commit'))\n);\n",
                encoding="utf-8",
            )
            (root / "contracts/logic_claims_tables.sql").write_text(
                "CREATE TABLE logic_claims (\n"
                "scope TEXT CHECK (scope IN ('macro', 'theme', 'ticker')),\n"
                "claim_type TEXT CHECK (claim_type IN ('catalyst_event')),\n"
                "uncertainty_band TEXT CHECK (uncertainty_band IS NULL OR uncertainty_band IN ('low')),\n"
                "status TEXT CHECK (status IN ('open')),\n"
                "horizon_precision TEXT CHECK (horizon_precision IN ('day')),\n"
                "impact_direction TEXT CHECK (impact_direction IN ('reinforces')),\n"
                "impact_weight TEXT CHECK (impact_weight IN ('medium')),\n"
                "event_source TEXT CHECK (event_source IN ('manual'))\n);\n",
                encoding="utf-8",
            )
            cs = verify.check_contract_sync(root)
            self.assertFalse(cs.passed)
            self.assertTrue(any("logic_claims_tables.sql CHECK(claim_type)" in e for e in cs.errors))

    def test_l2_dual_track_isolation_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            (root / "modules/web_console").mkdir(parents=True)
            (root / "modules/mcp_server/tools").mkdir(parents=True)

            # Allowed plumbing imports pass
            (root / "modules/web_console/api.py").write_text(
                "from modules.mcp_server.config import McpServerConfig\n"
                "from modules.mcp_server.jobs import JobManager\n",
                encoding="utf-8",
            )
            (root / "modules/mcp_server/server.py").write_text(
                "from modules.web_console import build_dashboard_payload\n",
                encoding="utf-8",
            )
            res_ok = verify.check_architecture_isolation(root)
            self.assertTrue(res_ok.passed, res_ok.errors)

            # Forbidden cross-track business imports fail
            (root / "modules/web_console/bad_api.py").write_text(
                "from modules.mcp_server.tools import McpToolRegistry\n",
                encoding="utf-8",
            )
            (root / "modules/mcp_server/tools/bad_group.py").write_text(
                "from ...web_console import horizon_api\n",
                encoding="utf-8",
            )
            res_bad = verify.check_architecture_isolation(root)
            self.assertFalse(res_bad.passed)
            self.assertTrue(any("L2-DUAL-TRACK" in e and "bad_api.py" in e for e in res_bad.errors))
            self.assertTrue(any("L2-DUAL-TRACK" in e and "bad_group.py" in e for e in res_bad.errors))

    def test_rfc_approval_blocks_completed_and_draft_mentions_of_approved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            # Completed RFC whose body says "Draft → Approved" MUST fail (RFC-004 bug)
            (root / "docs/rfcs/RFC-004-fake.md").write_text(
                "# RFC-004\n- **状态**：`Completed`（已归档）\n\n> 待批准（`Draft → Approved`）\n",
                encoding="utf-8",
            )
            ok, msg = verify._validate_rfc_approval(root, "RFC-004")
            self.assertFalse(ok)
            self.assertIn("Completed", msg)

            # Draft RFC with TEMPLATE options hint MUST fail
            (root / "docs/rfcs/RFC-006-fake.md").write_text(
                "# RFC-006\n- **状态**：`Draft` <!-- 可选：Draft / Approved / In Progress -->\n",
                encoding="utf-8",
            )
            ok2, _ = verify._validate_rfc_approval(root, "RFC-006")
            self.assertFalse(ok2)

    def test_rfc_unlock_path_binding_and_virtual_clock_locked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            (root / "modules/virtual_clock").mkdir(parents=True)
            (root / "modules/virtual_clock/clock.py").write_text("X = 1\n", encoding="utf-8")
            subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "T"], cwd=root, check=True)
            subprocess.run(["git", "add", "."], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=root, check=True, capture_output=True)

            # virtual_clock MUST be treated as locked
            (root / "modules/virtual_clock/clock.py").write_text("X = 2\n", encoding="utf-8")
            res_vc = verify.check_locked_zones(root)
            self.assertFalse(res_vc.passed)
            self.assertTrue(any("modules/virtual_clock/clock.py" in e for e in res_vc.errors))

            # Approved RFC authorizing only contracts/ MUST reject virtual_clock/
            (root / "docs/rfcs/RFC-007-demo.md").write_text(
                "# RFC-007\n- **状态**：`Approved`\n- **允许解锁路径**：`contracts/`\n",
                encoding="utf-8",
            )
            ok_wrong, detail = verify._validate_rfc_approval(
                root, "RFC-007", locked_hits=["modules/virtual_clock/clock.py"]
            )
            self.assertFalse(ok_wrong)
            self.assertIn("does not authorize", detail)
            ok_right, _ = verify._validate_rfc_approval(
                root, "RFC-007", locked_hits=["contracts/new_schema.sql"]
            )
            self.assertTrue(ok_right)

            # Approved RFC stating 否 / 无 MUST reject any locked path
            (root / "docs/rfcs/RFC-008-no.md").write_text(
                "# RFC-008\n- **状态**：`Approved`\n- **是否涉及 `locked` 锁区或 `contracts/`**：`否`\n",
                encoding="utf-8",
            )
            ok_no, _ = verify._validate_rfc_approval(
                root, "RFC-008", locked_hits=["contracts/new.sql"]
            )
            self.assertFalse(ok_no)

    def test_governance_docs_checks_intent_board_and_arch_lock_sync(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            (root / "INTENT.md").write_text("x" * (verify.INTENT_MAX_BYTES + 10), encoding="utf-8")
            (root / "docs/BOARD.md").write_text(
                "*(待提交)*\n" + "y" * (verify.BOARD_MAX_BYTES + 10), encoding="utf-8"
            )
            (root / "ARCHITECTURE.md").write_text(
                "# Arch\n## 4. 核心实体影响面映射表\n"
                "| 12 | `new_core` | `modules/new_core/` | desc | dep | `locked` |\n",
                encoding="utf-8",
            )
            res = verify.check_governance_docs(root)
            self.assertFalse(res.passed)
            self.assertTrue(any("INTENT.md" in e for e in res.errors))
            self.assertTrue(any("docs/BOARD.md" in e and "bytes" in e for e in res.errors))
            self.assertTrue(any("*(待提交)*" in e for e in res.errors))
            self.assertTrue(any("modules/new_core/" in e for e in res.errors))

    def test_file_bloat_hard_fails_new_oversized_py_and_js(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "T"], cwd=root, check=True)
            subprocess.run(["git", "add", "."], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=root, check=True, capture_output=True)

            big_py = root / "modules/delta_monitor/huge.py"
            big_py.write_text("\n".join(f"x_{i} = {i}" for i in range(805)) + "\n", encoding="utf-8")
            big_js = root / "modules/web_console/static/js/huge.js"
            big_js.parent.mkdir(parents=True)
            big_js.write_text("\n".join(f"const v_{i} = {i};" for i in range(805)) + "\n", encoding="utf-8")

            # strict=False MUST STILL hard-fail for NEW >800L .py and .js files
            res = verify.check_file_bloat(root, strict=False)
            self.assertFalse(res.passed)
            self.assertTrue(any("huge.py" in e for e in res.errors))
            self.assertTrue(any("huge.js" in e for e in res.errors))

    def test_red_team_rfc_unlock_parenthetical_fail_closed_and_glob_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)

            # Backticks inside parenthetical notes MUST NOT authorize paths
            (root / "docs/rfcs/RFC-010-paren.md").write_text(
                "# RFC-010\n- **状态**：`Approved`\n"
                "- **允许解锁路径**：`无`（严禁修改 `modules/metrics_engine/`）\n",
                encoding="utf-8",
            )
            ok_paren, _ = verify._validate_rfc_approval(
                root, "RFC-010", locked_hits=["modules/metrics_engine/calc.py"]
            )
            self.assertFalse(ok_paren)

            # Overly broad `modules/` or `..` MUST be rejected
            (root / "docs/rfcs/RFC-011-broad.md").write_text(
                "# RFC-011\n- **状态**：`Approved`\n"
                "- **允许解锁路径**：`modules/` `../contracts/`\n",
                encoding="utf-8",
            )
            ok_broad, _ = verify._validate_rfc_approval(
                root, "RFC-011", locked_hits=["modules/metrics_engine/calc.py"]
            )
            self.assertFalse(ok_broad)

            # Missing 允许解锁路径 when 是否涉及锁区 is 无 or 是 MUST fail closed
            (root / "docs/rfcs/RFC-012-missing.md").write_text(
                "# RFC-012\n- **状态**：`Approved`\n"
                "- **是否涉及 `locked` 锁区或 `contracts/`**：`无`\n",
                encoding="utf-8",
            )
            ok_wu, _ = verify._validate_rfc_approval(
                root, "RFC-012", locked_hits=["modules/metrics_engine/calc.py"]
            )
            self.assertFalse(ok_wu)
            (root / "docs/rfcs/RFC-013-yes-no-paths.md").write_text(
                "# RFC-013\n- **状态**：`Approved`\n"
                "- **是否涉及 `locked` 锁区或 `contracts/`**：`是`\n",
                encoding="utf-8",
            )
            ok_yes, _ = verify._validate_rfc_approval(
                root, "RFC-013", locked_hits=["modules/metrics_engine/calc.py"]
            )
            self.assertFalse(ok_yes)

            # RFC-001 lookup MUST NOT match RFC-0010-other.md
            (root / "docs/rfcs/RFC-0010-other.md").write_text(
                "# RFC-0010\n- **状态**：`Approved`\n- **允许解锁路径**：`contracts/`\n",
                encoding="utf-8",
            )
            ok_glob, _ = verify._validate_rfc_approval(
                root, "RFC-001", locked_hits=["contracts/a.sql"]
            )
            self.assertFalse(ok_glob)

    def test_red_team_rename_and_delete_caught_by_locked_and_bloat(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            base_py = root / "modules/delta_monitor/base500.py"
            base_py.write_text("\n".join(f"v_{i} = {i}" for i in range(500)) + "\n", encoding="utf-8")
            subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "T"], cwd=root, check=True)
            subprocess.run(["git", "add", "."], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=root, check=True, capture_output=True)

            # Rename locked file out of locked zone -> MUST still fail check_locked_zones
            subprocess.run(
                ["git", "mv", "modules/metrics_engine/calc.py", "modules/delta_monitor/moved.py"],
                cwd=root,
                check=True,
                capture_output=True,
            )
            res_lock = verify.check_locked_zones(root)
            self.assertFalse(res_lock.passed)
            self.assertTrue(any("modules/metrics_engine/calc.py" in e for e in res_lock.errors))

            # Rename 500L -> 850L -> MUST fail check_file_bloat as new >800L file
            moved_big = root / "modules/delta_monitor/renamed850.py"
            subprocess.run(
                ["git", "mv", "modules/delta_monitor/base500.py", "modules/delta_monitor/renamed850.py"],
                cwd=root,
                check=True,
                capture_output=True,
            )
            moved_big.write_text("\n".join(f"v_{i} = {i}" for i in range(850)) + "\n", encoding="utf-8")
            subprocess.run(["git", "add", "modules/delta_monitor/renamed850.py"], cwd=root, check=True)
            res_bloat = verify.check_file_bloat(root, strict=False)
            self.assertFalse(res_bloat.passed)
            self.assertTrue(any("renamed850.py" in e for e in res_bloat.errors))

    def test_governance_docs_catches_dropped_locked_status_in_arch_table(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_minimal_repo(root)
            (root / "ARCHITECTURE.md").write_text(
                "# Arch\n"
                "| 1 | `core_store` | `modules/core_store/` | desc | dep | `verified` |\n"
                "## 4. 核心实体影响面映射表\n",
                encoding="utf-8",
            )
            res = verify.check_governance_docs(root)
            self.assertFalse(res.passed)
            self.assertTrue(any("modules/core_store/" in e for e in res.errors))


if __name__ == "__main__":
    unittest.main()

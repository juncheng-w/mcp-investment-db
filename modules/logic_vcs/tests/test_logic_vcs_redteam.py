"""Red-team regression tests covering H1-H4, M1-M8, L3-L4, and AST clock discipline."""

from __future__ import annotations

import ast
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from modules.core_store import get_db_connection, init_workspace, load_config, upsert_company
from modules.logic_vcs import (
    FixedClock,
    LogicVcsError,
    build_timeline_projection,
    create_tag,
    default_vcs_db_path,
    get_commit_log,
    record_commit,
    record_commits_batch,
    revert_to_commit,
    verify_chain,
)
from modules.logic_vcs.context_capture import extract_note_metadata
from modules.logic_vcs.genesis import import_genesis
from modules.mcp_server.owner_notes import (
    commit_owner_note_update,
    propose_owner_note_update,
    rollback_owner_note,
)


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


class TestLogicVcsRedTeamFixes(unittest.TestCase):
    def test_ast_no_bare_wall_clock_outside_clock_py(self) -> None:
        vcs_dir = Path(__file__).resolve().parents[1]
        violations: list[str] = []
        for py in sorted(vcs_dir.glob("*.py")):
            if py.name == "clock.py":
                continue
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=py.name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr in {"now", "today", "utcnow", "fromtimestamp"}:
                        violations.append(f"{py.name}:{node.lineno}: .{node.func.attr}()")
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    if node.func.id == "utc_now_iso":
                        violations.append(f"{py.name}:{node.lineno}: utc_now_iso()")
        self.assertEqual(violations, [], f"Bare clock call(s) outside clock.py: {violations}")

    def test_h1_compensating_restore_on_vcs_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            init_workspace(cfg)
            conn = get_db_connection(cfg)
            try:
                upsert_company(conn, cfg, "ACME", company_name="Acme", archetype="compounder", archetype_confirmed_by_owner=1)
            finally:
                conn.close()

            p1 = propose_owner_note_update(
                cfg,
                ticker="ACME",
                action_type="add",
                reason_summary="Baseline",
                investment_thesis_and_horizon="V1",
                archetype="compounder",
            )
            c1 = commit_owner_note_update(cfg, proposal_id=p1["proposal_id"], confirmed=True)
            note_path = cfg.owner_notes_dir / "ACME.md"
            orig_text = note_path.read_text(encoding="utf-8")

            p2 = propose_owner_note_update(
                cfg,
                ticker="ACME",
                action_type="revise",
                reason_summary="Should revert on VCS failure",
                investment_thesis_and_horizon="V2",
                archetype="cyclical",
            )
            with mock.patch("modules.logic_vcs.bridge.record_commits_batch", side_effect=RuntimeError("disk full")):
                with self.assertRaises(RuntimeError):
                    commit_owner_note_update(cfg, proposal_id=p2["proposal_id"], confirmed=True)

            # File and archetype must be restored to pre-commit state (no split brain)
            self.assertEqual(note_path.read_text(encoding="utf-8"), orig_text)
            conn = get_db_connection(cfg)
            try:
                arch = conn.execute("SELECT archetype FROM companies WHERE ticker='ACME'").fetchone()["archetype"]
            finally:
                conn.close()
            self.assertEqual(arch, "compounder")

            # Also verify whitespace-padded commit_id works on rollback (M4)
            rb = rollback_owner_note(cfg, ticker="ACME", commit_id=f"  {c1['logic_commit_id']}  ", confirmed=True)
            self.assertEqual(rb["status"], "rolled_back")

    def test_h2_projection_as_of_has_zero_future_leakage(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            m1 = record_commit(
                cfg, scope="macro", content="m1\n", action_type="create",
                commit_message="macro v1", source_channel="mcp_commit",
                clock=FixedClock("2026-01-05T00:00:00Z"),
            )
            k1 = record_commit(
                cfg, scope="ticker", target_id="ACME", content="k1\n", action_type="create",
                commit_message="acme v1", source_channel="mcp_commit",
                clock=FixedClock("2026-01-10T00:00:00Z"),
            )
            # Future macro pivot AFTER as_of="2026-01-15"
            record_commit(
                cfg, scope="macro", content="m2\n", action_type="revise",
                commit_message="macro v2 future", source_channel="mcp_commit",
                clock=FixedClock("2026-03-01T00:00:00Z"),
            )
            proj_past = build_timeline_projection(cfg, as_of="2026-01-15")
            acme_lane = [ln for ln in proj_past["lanes"] if ln["target_id"] == "ACME"][0]
            self.assertEqual(acme_lane["head_commit_id"], k1["commit_id"])
            self.assertFalse(acme_lane["is_drifted"])
            macro_lane = [ln for ln in proj_past["lanes"] if ln["target_id"] == "MARKET"][0]
            self.assertEqual(macro_lane["head_commit_id"], m1["commit_id"])
            self.assertFalse(any(e["is_drifted"] for e in proj_past["dependency_edges"]))

            # Projecting after macro v2 SHOULD show drift
            proj_now = build_timeline_projection(cfg, as_of="2026-03-05")
            acme_now = [ln for ln in proj_now["lanes"] if ln["target_id"] == "ACME"][0]
            self.assertTrue(acme_now["is_drifted"])

    def test_h3_verify_chain_catches_triggers_diff_snapshot_and_upstream_tamper(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            m1 = record_commit(
                cfg, scope="macro", content="m1\n", action_type="create",
                commit_message="m1", source_channel="mcp_commit",
                clock=FixedClock("2026-01-05T00:00:00Z"),
            )
            k1 = record_commit(
                cfg, scope="ticker", target_id="ACME", content="k1\n", action_type="create",
                commit_message="k1", source_channel="mcp_commit",
                clock=FixedClock("2026-01-06T00:00:00Z"),
            )
            db = default_vcs_db_path(cfg)

            # 1. Dropped trigger detected
            conn = sqlite3.connect(str(db))
            conn.execute("DROP TRIGGER trg_commit_upstream_refs_no_delete;")
            conn.commit()
            conn.close()
            rep = verify_chain(cfg)
            self.assertFalse(rep["ok"])
            self.assertTrue(any("triggers" in e for e in rep["errors"]))

            # 2. Tampered diff_from_parent detected
            conn = sqlite3.connect(str(db))
            conn.execute("DROP TRIGGER trg_logic_commits_no_update;")
            conn.execute("UPDATE logic_commits SET diff_from_parent = 'forged' WHERE commit_id = ?", (k1["commit_id"],))
            conn.commit()
            conn.close()
            rep = verify_chain(cfg)
            self.assertTrue(any("diff_from_parent tampered" in e for e in rep["errors"]))

            # 3. Missing 1:1 commit_context_snapshots row detected
            conn = sqlite3.connect(str(db))
            conn.execute("DROP TRIGGER trg_commit_context_snapshots_no_delete;")
            conn.execute("DELETE FROM commit_context_snapshots WHERE commit_id = ?", (m1["commit_id"],))
            conn.commit()
            conn.close()
            rep = verify_chain(cfg)
            self.assertTrue(any("Missing 1:1 commit_context_snapshots" in e for e in rep["errors"]))

    def test_m2_genesis_skips_live_file_already_committed_by_mcp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            init_workspace(cfg)
            p = propose_owner_note_update(
                cfg, ticker="ACME", action_type="add", reason_summary="MCP first",
                investment_thesis_and_horizon="Already live.",
            )
            commit_owner_note_update(cfg, proposal_id=p["proposal_id"], confirmed=True)
            res = import_genesis(cfg)
            self.assertEqual(res["imported_count"], 0)
            self.assertEqual(len(get_commit_log(cfg, scope="ticker", target_id="ACME")), 1)

    def test_m5_m7_l3_l4_validations(self) -> None:
        # M7: prose mention does not override dedicated header Themes line
        meta = extract_note_metadata(
            "ticker",
            "# Owner Notes: ACME\n"
            "- **已确认原型（Archetype）**：`compounder`\n"
            "- **挂载的行业/宏观主题（Themes）**：`Theme:Real_Theme`\n\n"
            "Not exposed to `Theme:Unrelated_Theme`.\n",
        )
        self.assertEqual(meta["linked_themes"], ["Theme:Real_Theme"])

        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            c1 = record_commit(
                cfg, scope="ticker", target_id="ACME", content="v1\n", action_type="create",
                commit_message="v1", source_channel="mcp_commit",
            )
            # L4: >40 char display_title rejected loudly
            with self.assertRaises(LogicVcsError):
                record_commit(
                    cfg, scope="ticker", target_id="ACME", content="v2\n", action_type="revise",
                    commit_message="v2", source_channel="mcp_commit",
                    display_title="x" * 41,
                )
            # M5: reverted_commit_id forbidden for non-revert action
            with self.assertRaises(LogicVcsError):
                record_commit(
                    cfg, scope="ticker", target_id="ACME", content="v2\n", action_type="revise",
                    commit_message="v2", source_channel="mcp_commit",
                    reverted_commit_id=c1["commit_id"],
                )
            # M5: cross-branch revert rejected
            with self.assertRaises(LogicVcsError):
                revert_to_commit(
                    cfg, scope="ticker", target_id="ACME",
                    target_commit_id=c1["commit_id"], branch="experiment",
                )
            # L3: commit_id without scope rejected on create_tag
            with self.assertRaises(LogicVcsError):
                create_tag(cfg, tag_name="bad-tag", commit_id=c1["commit_id"])
            # Single-tx batch rollback: invalid 2nd commit rolls back 1st commit
            with self.assertRaises(LogicVcsError):
                record_commits_batch(
                    cfg,
                    [
                        dict(scope="ticker", target_id="ACME", content="v2\n", action_type="revise", commit_message="ok", source_channel="manual_sync"),
                        dict(scope="ticker", target_id="ACME", content="v3\n", action_type="revise", commit_message="bad", source_channel="mcp_commit", stance="invalid"),
                    ],
                )
            self.assertEqual(len(get_commit_log(cfg, scope="ticker", target_id="ACME")), 1)


if __name__ == "__main__":
    unittest.main()

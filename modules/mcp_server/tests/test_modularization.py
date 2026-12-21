"""Structural, line-ceiling, and backward-compatibility tests for RFC-005 modularization."""

from __future__ import annotations

import importlib
import unittest
from pathlib import Path


class TestRfc005Modularization(unittest.TestCase):
    def test_owner_notes_package_exports_and_line_limits(self) -> None:
        pkg_dir = Path(__file__).resolve().parents[1] / "owner_notes"
        self.assertTrue(pkg_dir.is_dir())
        self.assertFalse((pkg_dir.parent / "owner_notes.py").exists())

        for py_file in sorted(pkg_dir.glob("*.py")):
            lines = len(py_file.read_text(encoding="utf-8").splitlines())
            self.assertLess(lines, 450, f"{py_file.name} exceeds 450-line RFC-005 limit ({lines}L)")

        mod = importlib.import_module("modules.mcp_server.owner_notes")
        for sym in (
            "OwnerNotesError",
            "ALLOWED_SCOPES",
            "ALLOWED_ACTION_TYPES",
            "ALLOWED_PATCH_MODES",
            "read_owner_notes",
            "propose_owner_note_update",
            "commit_owner_note_update",
            "rollback_owner_note",
            "find_affected_tickers_for_scope",
            "build_theme_notes_summary",
            "_extract_section_body",
            "_extract_existing_risk_traits",
        ):
            self.assertTrue(hasattr(mod, sym), f"Missing backward-compat symbol: {sym}")


if __name__ == "__main__":
    unittest.main()

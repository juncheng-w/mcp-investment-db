"""Offline unit tests for scripts/git_guard.py and scripts/auto_commit.py."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts import auto_commit, git_guard
from scripts.tests.test_verify import _init_minimal_repo


def _init_git_repo(root: Path) -> None:
    _init_minimal_repo(root)
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=root, check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "chore(init): seed repo"], cwd=root, check=True, capture_output=True)


class TestGitGuard(unittest.TestCase):
    def test_valid_conventional_commit_messages(self) -> None:
        cases = [
            "feat(logic_vcs): add immutable blob and commit store",
            "fix(metrics_engine): prevent double counting convertible debt",
            "docs: update BOARD handoff notes",
            "chore(governance): enable automated git hooks\n\nExplain why.\n\nRFC: RFC-001",
            "feat(contracts)!: expand archetype enum to six types",
            "Merge branch 'feat/rfc-001-logic-vcs' into main",
        ]
        for msg in cases:
            ok, errs = git_guard.validate_commit_message_text(msg)
            self.assertTrue(ok, f"Expected valid for {msg!r}, got {errs}")

    def test_invalid_commit_messages_blocked(self) -> None:
        bad_cases = [
            "",
            "1.0.2",
            "v1.0.1",
            "update",
            "wip",
            "feat(mcp): bad trailing period.",
            "feat(mcp): hi",
            "feat(mcp): missing blank line\nsecond line",
            "unknown(scope): invalid commit type",
            "feat(scope): " + "a" * 90,
        ]
        for msg in bad_cases:
            ok, errs = git_guard.validate_commit_message_text(msg)
            self.assertFalse(ok, f"Expected invalid for {msg!r}")
            self.assertTrue(errs)

    def test_forbidden_paths_blocked_and_env_example_allowed(self) -> None:
        self.assertTrue(git_guard.check_forbidden_paths([".env"]))
        self.assertTrue(git_guard.check_forbidden_paths([".env.local"]))
        self.assertTrue(git_guard.check_forbidden_paths(["data/02_metrics_db/metrics.sqlite"]))
        self.assertTrue(git_guard.check_forbidden_paths(["runs/out.md"]))
        self.assertTrue(git_guard.check_forbidden_paths([".backups/snap.sql"]))
        self.assertTrue(git_guard.check_forbidden_paths(["AGENTS.local.md"]))
        self.assertTrue(git_guard.check_forbidden_paths(["keys/prod.pem"]))

        self.assertEqual(git_guard.check_forbidden_paths([".env.example"]), [])
        self.assertEqual(git_guard.check_forbidden_paths(["modules/logic_vcs/store.py"]), [])

    def test_secret_scan_catches_real_key_and_ignores_placeholder(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_git_repo(root)

            # Real-looking API key -> blocked
            secret_file = root / "leak.py"
            fake_key = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
            secret_file.write_text(f'TOKEN = "{fake_key}"\n', encoding="utf-8")
            subprocess.run(["git", "add", "leak.py"], cwd=root, check=True)
            errs = git_guard.check_staged_secrets(root, ["leak.py"])
            self.assertTrue(errs, "Expected secret scan to flag sk-* token")

            # Placeholder line -> allowed
            subprocess.run(["git", "reset", "HEAD", "leak.py"], cwd=root, check=True, capture_output=True)
            secret_file.write_text('TOKEN = "your_placeholder_sk-A1b2C3d4E5f6G7h8I9j0K1l2"\n', encoding="utf-8")
            subprocess.run(["git", "add", "leak.py"], cwd=root, check=True)
            self.assertEqual(git_guard.check_staged_secrets(root, ["leak.py"]), [])

    def test_locked_zone_requires_approved_rfc_in_commit_msg(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_git_repo(root)
            locked = ["modules/metrics_engine/calc.py"]

            # No RFC -> blocked
            ok, _ = git_guard.validate_commit_message_text(
                "fix(metrics_engine): tweak rounding",
                root=root,
                locked_files=locked,
            )
            self.assertFalse(ok)

            # Draft RFC -> blocked
            (root / "docs/rfcs/RFC-009-demo.md").write_text("# RFC-009\n- **状态**：`Draft`\n", encoding="utf-8")
            ok, _ = git_guard.validate_commit_message_text(
                "fix(metrics_engine): tweak rounding\n\nRFC: RFC-009",
                root=root,
                locked_files=locked,
            )
            self.assertFalse(ok)

            # Approved RFC -> allowed
            (root / "docs/rfcs/RFC-009-demo.md").write_text("# RFC-009\n- **状态**：`Approved`\n", encoding="utf-8")
            ok, errs = git_guard.validate_commit_message_text(
                "fix(metrics_engine): tweak rounding\n\nRFC: RFC-009",
                root=root,
                locked_files=locked,
            )
            self.assertTrue(ok, errs)

    def test_auto_commit_dry_run_and_real_commit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_git_repo(root)

            (root / "README_NEW.md").write_text("# hello\n", encoding="utf-8")
            # Forbidden explicit path rejected
            rc_bad = auto_commit.execute_auto_commit(
                root,
                commit_type="chore",
                scope="test",
                summary="should reject env",
                files=[".env"],
            )
            self.assertEqual(rc_bad, 1)

            # Dry run leaves HEAD untouched
            rc_dry = auto_commit.execute_auto_commit(
                root,
                commit_type="docs",
                scope="governance",
                summary="add sample readme",
                rfc="RFC-001",
                slice_id="S1",
                dry_run=True,
            )
            self.assertEqual(rc_dry, 0)
            log_before = subprocess.check_output(["git", "rev-list", "--count", "HEAD"], cwd=root, text=True).strip()
            self.assertEqual(log_before, "1")

            # Real commit creates formatted Conventional Commit with trailers
            rc_ok = auto_commit.execute_auto_commit(
                root,
                commit_type="docs",
                scope="governance",
                summary="add sample readme",
                rfc="RFC-001",
                slice_id="S1",
                agent="Antigravity",
                files=["README_NEW.md"],
            )
            self.assertEqual(rc_ok, 0)
            log_msg = subprocess.check_output(["git", "log", "-n", "1", "--pretty=%B"], cwd=root, text=True)
            self.assertIn("docs(governance): add sample readme", log_msg)
            self.assertIn("RFC: RFC-001", log_msg)
            self.assertIn("Slice: S1", log_msg)
            self.assertIn("Agent: Antigravity", log_msg)

    def test_standards_md_protected_unless_explicitly_allowed(self) -> None:
        self.assertTrue(git_guard.check_protected_owner_files(["STANDARDS.md"], allow_standards_edit=False))
        self.assertEqual(git_guard.check_protected_owner_files(["STANDARDS.md"], allow_standards_edit=True), [])
        self.assertEqual(git_guard.check_protected_owner_files(["README.md"], allow_standards_edit=False), [])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_git_repo(root)
            (root / "STANDARDS.md").write_text("# amended by owner\n", encoding="utf-8")
            subprocess.run(["git", "add", "STANDARDS.md"], cwd=root, check=True)
            # Blocked without ALLOW_STANDARDS_EDIT=1
            rc_blocked = git_guard.cmd_pre_commit(root)
            self.assertEqual(rc_blocked, 1)

            # Delete or rename MUST still be detected by get_staged_files and blocked
            subprocess.run(["git", "reset", "HEAD", "STANDARDS.md"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "checkout", "--", "STANDARDS.md"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "mv", "STANDARDS.md", "STANDARDS_OLD.md"], cwd=root, check=True, capture_output=True)
            staged_mv = git_guard.get_staged_files(root)
            self.assertIn("STANDARDS.md", staged_mv)
            self.assertEqual(git_guard.cmd_pre_commit(root), 1)

            subprocess.run(["git", "reset", "--hard", "HEAD"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "rm", "STANDARDS.md"], cwd=root, check=True, capture_output=True)
            staged_rm = git_guard.get_staged_files(root)
            self.assertIn("STANDARDS.md", staged_rm)
            self.assertEqual(git_guard.cmd_pre_commit(root), 1)


if __name__ == "__main__":
    unittest.main()

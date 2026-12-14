"""Verify scripts/install.sh for user-level agent instructions."""

import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from helpers import ROOT

SCRIPT = Path(ROOT) / "scripts" / "install.sh"
USER_DIR = Path(ROOT) / "user"


class TestUserInstall(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)

    def run_script(self, *args, env=None, status=0):
        base_env = {
            "HOME": str(self.home),
            "PATH": "/usr/bin:/bin",
        }
        if env:
            base_env.update(env)
        result = subprocess.run([str(SCRIPT), *args], env=base_env, text=True, capture_output=True)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result

    def test_auto_detects_only_present_harnesses(self):
        (self.home / ".claude").mkdir()
        (self.home / ".gemini" / "config").mkdir(parents=True)
        out = self.run_script().stdout
        self.assertIn("Linked", out)
        self.assertEqual(os.readlink(self.home / ".claude" / "CLAUDE.md"), str(USER_DIR / "CLAUDE.md"))
        self.assertEqual(os.readlink(self.home / ".gemini" / "config" / "AGENTS.md"), str(USER_DIR / "AGENTS.md"))
        self.assertFalse((self.home / ".codex").exists())
        # Second run is idempotent.
        again = self.run_script().stdout
        self.assertIn("Already linked", again)

    def test_all_links_three_harnesses_and_respects_custom_homes(self):
        custom_codex = self.home / "custom-codex"
        custom_claude = self.home / "custom-claude"
        self.run_script("--all", env={"CODEX_HOME": str(custom_codex), "CLAUDE_CONFIG_DIR": str(custom_claude)})
        self.assertEqual(os.readlink(custom_claude / "CLAUDE.md"), str(USER_DIR / "CLAUDE.md"))
        self.assertEqual(os.readlink(custom_codex / "AGENTS.md"), str(USER_DIR / "AGENTS.md"))
        self.assertEqual(os.readlink(self.home / ".gemini" / "config" / "AGENTS.md"), str(USER_DIR / "AGENTS.md"))
        self.assertEqual((custom_claude / "CLAUDE.md").read_text(), (USER_DIR / "AGENTS.md").read_text())

    def test_migrates_legacy_global_symlink_without_backup(self):
        (self.home / ".claude").mkdir()
        target = self.home / ".claude" / "CLAUDE.md"
        target.symlink_to(Path(ROOT) / "global" / "CLAUDE.md")
        out = self.run_script("--harness", "claude").stdout
        self.assertIn("Updated", out)
        self.assertEqual(os.readlink(target), str(USER_DIR / "CLAUDE.md"))
        self.assertFalse((self.home / ".claude" / "CLAUDE.md.bak").exists())

    def test_backs_up_unmanaged_file_and_refuses_unsafe_backup(self):
        (self.home / ".claude").mkdir()
        target = self.home / ".claude" / "CLAUDE.md"
        target.write_text("existing rules\n")
        out = self.run_script("--harness", "claude").stdout
        self.assertIn("Backed up", out)
        backups = list((self.home / ".claude").glob("CLAUDE.md.bak.[0-9]*-[0-9]*"))
        self.assertEqual(len(backups), 1)
        self.assertRegex(backups[0].name, r"^CLAUDE\.md\.bak\.\d{8}-\d{6}$")
        self.assertEqual(backups[0].read_text(), "existing rules\n")
        self.assertEqual(os.readlink(target), str(USER_DIR / "CLAUDE.md"))

        # A real directory at the target path must fail safely.
        target.unlink()
        target.mkdir()
        err = self.run_script("--harness", "claude", status=1).stderr
        self.assertIn("Cannot safely back up", err)
        self.assertTrue(target.is_dir() and not target.is_symlink())

    def test_help_and_unknown_harness(self):
        self.assertIn("Usage: scripts/install.sh", self.run_script("--help").stdout)
        self.assertIn("Unknown harness", self.run_script("--harness", "nope", status=2).stderr)
        self.assertIn("No supported harness detected", self.run_script(status=1).stderr)

    def test_remote_stdin_install_downloads_and_links(self):
        data_home = self.home / "data"
        env = {
            "HOME": str(self.home),
            "PATH": "/usr/bin:/bin",
            "XDG_DATA_HOME": str(data_home),
            "AGENT_SKILLS_RAW_URL": Path(ROOT).as_uri(),
        }
        result = subprocess.run(
            ["/bin/sh", "-s", "--", "--all"],
            input=SCRIPT.read_text(encoding="utf-8"),
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        installed_user = data_home / "agent-skills" / "user"
        self.assertEqual((installed_user / "AGENTS.md").read_text(), (USER_DIR / "AGENTS.md").read_text())
        self.assertEqual(os.readlink(installed_user / "CLAUDE.md"), "AGENTS.md")
        self.assertEqual(os.readlink(self.home / ".claude" / "CLAUDE.md"), str(installed_user / "CLAUDE.md"))
        self.assertEqual(os.readlink(self.home / ".codex" / "AGENTS.md"), str(installed_user / "AGENTS.md"))
        self.assertEqual(os.readlink(self.home / ".gemini" / "config" / "AGENTS.md"), str(installed_user / "AGENTS.md"))


if __name__ == "__main__":
    unittest.main()

"""Verify scripts/install.sh for ~/.agents/AGENTS.md and ~/.claude/CLAUDE.md."""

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
        base_env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}
        if env:
            base_env.update(env)
        result = subprocess.run([str(SCRIPT), *args], env=base_env, text=True, capture_output=True)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result

    def test_local_install_links_only_agents_and_claude(self):
        out = self.run_script().stdout
        self.assertIn("Linked", out)
        self.assertEqual(os.readlink(self.home / ".agents" / "AGENTS.md"), str(USER_DIR / "AGENTS.md"))
        self.assertEqual(os.readlink(self.home / ".claude" / "CLAUDE.md"), str(USER_DIR / "CLAUDE.md"))
        self.assertFalse((self.home / ".codex").exists())
        self.assertFalse((self.home / ".gemini").exists())
        self.assertFalse((self.home / ".local").exists())
        # Second run is idempotent.
        again = self.run_script().stdout
        self.assertIn("Already linked", again)

    def test_respects_custom_claude_config_dir(self):
        custom_claude = self.home / "custom-claude"
        self.run_script(env={"CLAUDE_CONFIG_DIR": str(custom_claude)})
        self.assertEqual(os.readlink(custom_claude / "CLAUDE.md"), str(USER_DIR / "CLAUDE.md"))
        self.assertEqual((custom_claude / "CLAUDE.md").read_text(), (USER_DIR / "AGENTS.md").read_text())

    def test_backs_up_existing_file_with_timestamp_and_refuses_directory(self):
        (self.home / ".claude").mkdir()
        target = self.home / ".claude" / "CLAUDE.md"
        target.write_text("existing rules\n")
        out = self.run_script().stdout
        self.assertIn("Backed up", out)
        backups = list((self.home / ".claude").glob("CLAUDE.md.bak.[0-9]*-[0-9]*"))
        self.assertEqual(len(backups), 1)
        self.assertRegex(backups[0].name, r"^CLAUDE\.md\.bak\.\d{8}-\d{6}$")
        self.assertEqual(backups[0].read_text(), "existing rules\n")
        self.assertEqual(os.readlink(target), str(USER_DIR / "CLAUDE.md"))

        # A real directory at the target path must fail safely.
        target.unlink()
        target.mkdir()
        err = self.run_script(status=1).stderr
        self.assertIn("Cannot safely back up", err)
        self.assertTrue(target.is_dir() and not target.is_symlink())

    def test_remote_stdin_install_writes_agents_and_links_claude(self):
        env = {
            "HOME": str(self.home),
            "PATH": "/usr/bin:/bin",
            "AGENT_SKILLS_RAW_URL": Path(ROOT).as_uri(),
        }
        result = subprocess.run(
            ["/bin/sh"],
            input=SCRIPT.read_text(encoding="utf-8"),
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        agents_file = self.home / ".agents" / "AGENTS.md"
        self.assertTrue(agents_file.is_file() and not agents_file.is_symlink())
        self.assertEqual(agents_file.read_text(), (USER_DIR / "AGENTS.md").read_text())
        self.assertEqual(os.readlink(self.home / ".claude" / "CLAUDE.md"), str(agents_file))
        self.assertFalse((self.home / ".local").exists())
        self.assertFalse((self.home / ".codex").exists())
        self.assertFalse((self.home / ".gemini").exists())
        # Second remote run is idempotent with no backup created.
        second = subprocess.run(
            ["/bin/sh"],
            input=SCRIPT.read_text(encoding="utf-8"),
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn("Already up to date", second.stdout)
        self.assertIn("Already linked", second.stdout)
        self.assertEqual(list((self.home / ".agents").glob("AGENTS.md.bak.*")), [])

    def test_help_and_unknown_option(self):
        self.assertIn("Usage: scripts/install.sh", self.run_script("--help").stdout)
        self.assertIn("Unknown option", self.run_script("--bad", status=2).stderr)


if __name__ == "__main__":
    unittest.main()

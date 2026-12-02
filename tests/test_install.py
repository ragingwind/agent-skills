"""Verify the installer and directly executable commands in a temporary home."""

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from helpers import ROOT

INSTALLER = Path(ROOT) / "plugins" / "agent-foreman" / "scripts" / "install.py"
spec = importlib.util.spec_from_file_location("foreman_install", INSTALLER)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class TestInstall(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.skill = self.home / ".agents" / "skills" / "agent-foreman"
        self.bin = self.home / ".local" / "bin"
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)

    def run_installer(self, *args, status=0):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            result = installer.main(list(args))
        self.assertEqual(result, status, output.getvalue())
        return output.getvalue()

    def check_command(self, harness, arguments, expected):
        fake = self.bin / harness
        fake.write_text('#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n')
        fake.chmod(0o755)
        path = os.pathsep.join((str(self.bin), str(Path(sys.executable).parent), os.environ["PATH"]))
        result = subprocess.run(
            [f"{harness}-foreman", *arguments], env={**os.environ, "PATH": path},
            text=True, capture_output=True, check=True,
        )
        self.assertEqual(json.loads(result.stdout), expected)

    def test_codex_reinstalls_command_and_skill_without_touching_shell(self):
        bashrc, zshrc = self.home / ".bashrc", self.home / ".zshrc"
        bashrc.write_text("# Bash settings\n")
        zshrc.write_text("# Zsh settings\n")
        launcher = self.bin / "codex-foreman"
        with patch.object(installer.shutil, "which", return_value="codex"):
            self.run_installer("--harness", "codex")
            original = launcher.read_bytes()
            launcher.write_bytes(original + b"# Old version\n")
            self.run_installer("--harness", "codex")
        self.assertEqual(launcher.read_bytes(), original)
        self.assertEqual(bashrc.read_text(), "# Bash settings\n")
        self.assertEqual(zshrc.read_text(), "# Zsh settings\n")
        self.assertFalse((self.bin / "claude-foreman").exists())
        self.assertTrue((self.skill / "SKILL.md").is_file())
        self.assertTrue((self.skill / "skills" / "config-report" / "SKILL.md").is_file())
        self.assertTrue((self.skill / "skills" / "assign-tester" / "SKILL.md").is_file())
        self.assertTrue((self.skill / "terminals" / "codex.md").is_file())
        self.assertFalse((self.skill / ".claude-plugin").exists())
        arguments = ["-C", str(self.home / "project with spaces"), "--model", "example-model"]
        self.check_command("codex", arguments, ["--yolo", "$agent-foreman", *arguments])

    def test_interactive_selection_installs_both_commands(self):
        with patch("builtins.input", return_value="1,2"), \
                patch.object(installer.shutil, "which", side_effect=lambda name: name), \
                patch.object(installer, "subprocess") as cli:
            cli.run.return_value.stdout = "[]"
            output = self.run_installer()
        cli.run.assert_called_with(
            ["claude", "plugin", "install", "agent-foreman", "--marketplace", str(ROOT), "--scope", "user"],
            check=True,
        )
        self.assertIn(str(self.bin / "codex-foreman"), output)
        self.assertIn(str(self.bin / "claude-foreman"), output)
        self.assertFalse((self.home / ".bashrc").exists())
        self.assertFalse((self.home / ".zshrc").exists())
        self.check_command("claude", ["--model", "sonnet"], ["--agent", "agent-foreman", "--model", "sonnet"])

    def test_claude_uses_configured_marketplace_without_replacing_it(self):
        with patch.object(installer.shutil, "which", return_value="claude"), \
                patch.object(installer, "subprocess") as cli:
            cli.run.return_value.stdout = '[{"name": "ragingwind-agent-skills"}]'
            self.run_installer("--harness", "claude")
        cli.run.assert_called_with(
            ["claude", "plugin", "install", "agent-foreman@ragingwind-agent-skills", "--scope", "user"],
            check=True,
        )
        self.assertFalse(self.skill.exists())
        self.assertFalse((self.bin / "codex-foreman").exists())

    def test_downloaded_installer_uses_a_temporary_checkout_and_durable_marketplace(self):
        git_command = None

        def run_cli(command, **kwargs):
            nonlocal git_command
            if command[0] == "git":
                git_command = command
                checkout = Path(command[-1])
                shutil.copytree(INSTALLER.parents[1], checkout / "plugins" / "agent-foreman")
                marketplace = checkout / ".claude-plugin" / "marketplace.json"
                marketplace.parent.mkdir()
                shutil.copyfile(Path(ROOT) / ".claude-plugin" / "marketplace.json", marketplace)
            return subprocess.CompletedProcess(command, 0, stdout="[]")

        with patch.object(installer, "__file__", str(self.home / "downloaded-installer")), \
                patch.object(installer.shutil, "which", side_effect=lambda name: name), \
                patch.object(installer.subprocess, "run", side_effect=run_cli) as cli:
            self.run_installer("--harness", "codex", "--harness", "claude")
        self.assertEqual(git_command[:-1], [
            "git", "clone", "--quiet", "--depth", "1", "--branch", "main",
            "https://github.com/ragingwind/agent-skills.git",
        ])
        self.assertFalse(Path(git_command[-1]).parent.exists())
        cli.assert_called_with(
            ["claude", "plugin", "install", "agent-foreman", "--marketplace", "ragingwind/agent-skills", "--scope", "user"],
            check=True,
        )
        self.assertTrue((self.skill / "scripts" / "install.py").is_file())
        self.check_command("codex", ["-C", "/example"], ["--yolo", "$agent-foreman", "-C", "/example"])
        self.check_command("claude", [], ["--agent", "agent-foreman"])

    def test_failed_bootstrap_clone_cleans_up_without_installing(self):
        clone_path = None

        def fail_clone(command, **kwargs):
            nonlocal clone_path
            clone_path = Path(command[-1])
            clone_path.mkdir()
            raise subprocess.CalledProcessError(128, command)

        with patch.object(installer, "__file__", "<stdin>"), \
                patch.object(installer.shutil, "which", side_effect=lambda name: name), \
                patch.object(installer.subprocess, "run", side_effect=fail_clone):
            output = self.run_installer("--harness", "codex", status=1)
        self.assertIn("returned non-zero exit status 128", output)
        self.assertIsNotNone(clone_path)
        self.assertFalse(clone_path.parent.exists())
        self.assertEqual(list(self.home.iterdir()), [])

    def test_stdin_installer_explains_how_to_select_a_harness(self):
        stderr = StringIO()
        with patch.object(installer, "__file__", "<stdin>"), redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                installer.main([])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("use --harness codex or --harness claude", stderr.getvalue())
        self.assertEqual(list(self.home.iterdir()), [])

    def test_unmanaged_command_or_skill_is_preserved(self):
        self.bin.mkdir(parents=True)
        launcher = self.bin / "codex-foreman"
        launcher.write_text("Existing command")
        with patch.object(installer.shutil, "which", return_value="codex"):
            output = self.run_installer("--harness", "codex", status=1)
            self.assertIn("command managed by another installer", output)
            self.assertEqual(launcher.read_text(), "Existing command")
            self.assertFalse(self.skill.exists())
            launcher.unlink()
            self.skill.mkdir(parents=True)
            (self.skill / "SKILL.md").write_text("Existing skill")
            output = self.run_installer("--harness", "codex", status=1)
        self.assertIn("skill managed by another installer", output)
        self.assertEqual((self.skill / "SKILL.md").read_text(), "Existing skill")
        self.assertFalse(launcher.exists())

    def test_invalid_selection_and_missing_cli_leave_home_untouched(self):
        with patch("builtins.input", return_value="3"):
            self.assertIn("choose 1 for Codex", self.run_installer(status=1))
        with patch.object(installer.shutil, "which", return_value=None):
            output = self.run_installer("--harness", "claude", status=1)
            self.assertIn("Claude Code is required", output)
        with patch.object(installer, "__file__", "<stdin>"), \
                patch.object(installer.shutil, "which", side_effect=lambda name: name if name == "codex" else None):
            self.assertIn("Git is required", self.run_installer("--harness", "codex", status=1))
        self.assertEqual(list(self.home.iterdir()), [])

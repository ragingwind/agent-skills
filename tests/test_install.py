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
        self.agy_plugin = self.home / ".gemini" / "config" / "plugins" / "agent-foreman"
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

    def check_command(self, launcher, executable, arguments, expected):
        fake = self.bin / executable
        fake.write_text('#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n')
        fake.chmod(0o755)
        path = os.pathsep.join((str(self.bin), str(Path(sys.executable).parent), os.environ["PATH"]))
        result = subprocess.run(
            [launcher, *arguments], env={**os.environ, "PATH": path},
            text=True, capture_output=True, check=True,
        )
        self.assertEqual(json.loads(result.stdout), expected)

    def test_codex_reinstalls_command_and_skill_without_touching_shell(self):
        bashrc, zshrc = self.home / ".bashrc", self.home / ".zshrc"
        bashrc.write_text("# Bash settings\n")
        zshrc.write_text("# Zsh settings\n")
        launcher = self.bin / "foreman-codex"
        with patch.object(installer.shutil, "which", return_value="codex"):
            self.run_installer("--harness", "codex")
            original = launcher.read_bytes()
            launcher.write_bytes(original + b"# Old version\n")
            self.run_installer("--harness", "codex")
        self.assertEqual(launcher.read_bytes(), original)
        self.assertEqual(bashrc.read_text(), "# Bash settings\n")
        self.assertEqual(zshrc.read_text(), "# Zsh settings\n")
        self.assertFalse((self.bin / "foreman-claude").exists())
        self.assertTrue((self.skill / "SKILL.md").is_file())
        for name in ("agent-foreman", "foreman-setup", "foreman-config", "foreman-tester", "foreman-retro", "foreman-error", "foreman-assay"):
            self.assertTrue((self.skill / "skills" / name / "SKILL.md").is_file(), name)
        self.assertTrue((self.skill / "terminals" / "codex.md").is_file())
        self.assertFalse((self.skill / ".claude-plugin").exists())
        self.assertFalse((self.skill / "antigravity").exists())
        arguments = ["-C", str(self.home / "project with spaces"), "--model", "example-model"]
        self.check_command("foreman-codex", "codex", arguments, ["--yolo", "$agent-foreman", *arguments])
        self.check_command("foreman-codex-auto", "codex", arguments, ["--approve-for-me", "$agent-foreman", *arguments])

    def test_interactive_selection_installs_both_modes_for_each_harness(self):
        with patch("builtins.input", return_value="1,2"), \
                patch.object(installer.shutil, "which", side_effect=lambda name: name), \
                patch.object(installer, "subprocess") as cli:
            cli.run.return_value.stdout = "[]"
            output = self.run_installer()
        cli.run.assert_called_with(
            ["claude", "plugin", "install", "agent-foreman", "--marketplace", str(ROOT), "--scope", "user"],
            check=True,
        )
        commands = ("foreman-codex", "foreman-codex-auto", "foreman-claude", "foreman-claude-auto")
        self.assertEqual({line for line in output.splitlines() if line.startswith(f"  {self.bin}/")},
                         {f"  {self.bin / name}" for name in commands})
        self.assertFalse((self.home / ".bashrc").exists())
        self.assertFalse((self.home / ".zshrc").exists())
        arguments = ["--model", "sonnet"]
        self.check_command("foreman-claude", "claude", arguments,
                           ["--dangerously-skip-permissions", "--agent", "agent-foreman", *arguments])
        self.check_command("foreman-claude-auto", "claude", arguments,
                           ["--permission-mode", "auto", "--agent", "agent-foreman", *arguments])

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
        self.assertFalse((self.bin / "foreman-codex").exists())

    def test_antigravity_installs_plugin_and_launcher(self):
        staged = None

        def run_agy(command, *, check):
            nonlocal staged
            self.assertTrue(check)
            if command[:3] == ["agy", "plugin", "install"]:
                staged = Path(command[3])
                self.assertEqual(json.loads((staged / "plugin.json").read_text())["name"], "agent-foreman")
                self.assertTrue((staged / installer.MARKER).is_file())
                self.assertTrue((staged / "agents" / "agent-foreman.md").is_file())
                for name in ("agent-foreman", "foreman-setup", "foreman-config", "foreman-tester", "foreman-retro", "foreman-error", "foreman-assay"):
                    skill_file = staged / "skills" / name / "SKILL.md"
                    self.assertTrue(skill_file.is_file(), name)
                    self.assertLess(skill_file.stat().st_size, 24_000, name)
                self.assertEqual((staged / "skills" / "agent-foreman" / "SKILL.md").read_bytes(),
                                 (INSTALLER.parents[1] / "skills" / "agent-foreman" / "SKILL.md").read_bytes())
                self.assertTrue((staged / "scripts" / "config.py").is_file())
                self.assertFalse((staged / "antigravity").exists())
                self.assertFalse((staged / ".claude-plugin").exists())
            else:
                self.assertIsNotNone(staged)
                self.assertEqual(command, ["agy", "plugin", "enable", "agent-foreman"])

        with patch("builtins.input", return_value="3"), \
                patch.object(installer.shutil, "which", return_value="agy") as which, \
                patch.object(installer.subprocess, "run", side_effect=run_agy) as cli:
            self.run_installer()
        which.assert_called_once_with("agy")
        self.assertEqual(cli.call_count, 2)
        self.assertFalse(staged.parent.exists())
        self.assertFalse(self.skill.exists())
        self.assertEqual(sorted(path.name for path in self.bin.glob("foreman-*")),
                         ["foreman-antigravity", "foreman-antigravity-auto"])
        arguments = ["--model", "example-model", "Read these instructions"]
        self.check_command("foreman-antigravity", "agy", arguments,
                           ["--dangerously-skip-permissions", "--agent", "agent-foreman", *arguments])
        self.check_command("foreman-antigravity-auto", "agy", arguments,
                           ["--mode", "auto", "--agent", "agent-foreman", *arguments])

    def test_antigravity_missing_cli_leaves_home_untouched(self):
        with patch.object(installer.shutil, "which", return_value=None), \
                patch.object(installer.subprocess, "run") as cli:
            result = self.run_installer("--harness", "antigravity", status=1)
        self.assertIn("Install the agy command first", result)
        cli.assert_not_called()
        self.assertEqual(list(self.home.iterdir()), [])

    def test_antigravity_failed_install_does_not_write_launcher(self):
        launcher = self.bin / "foreman-antigravity"
        original = installer.LAUNCHER_HEADER + b"# Previously installed wrapper\n"
        for installed in (False, True):
            with self.subTest(installed=installed):
                if installed:
                    self.bin.mkdir(exist_ok=True, parents=True)
                    launcher.write_bytes(original)
                with patch.object(installer.shutil, "which", return_value="agy"), \
                        patch.object(installer.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "agy")) as cli:
                    output = self.run_installer("--harness", "antigravity", status=1)
                self.assertIn("non-zero exit status 1", output)
                self.assertEqual(cli.call_count, 1)
                self.assertEqual(cli.call_args.args[0][:3], ["agy", "plugin", "install"])
                self.assertFalse(Path(cli.call_args.args[0][3]).exists())
                if installed:
                    self.assertEqual(launcher.read_bytes(), original)
                else:
                    self.assertFalse(launcher.exists())
                self.assertFalse((self.bin / "foreman-antigravity-auto").exists())

    def test_antigravity_preserves_unmanaged_plugin_or_launcher(self):
        launcher = self.bin / "foreman-antigravity"
        self.bin.mkdir(parents=True)
        launcher.write_text("An existing command")
        with patch.object(installer.shutil, "which", return_value="agy"), \
                patch.object(installer.subprocess, "run") as cli:
            output = self.run_installer("--harness", "antigravity", status=1)
            self.assertIn("command managed by another installer", output)
            self.assertEqual(launcher.read_text(), "An existing command")
            launcher.unlink()
            self.agy_plugin.mkdir(parents=True)
            manifest = self.agy_plugin / "plugin.json"
            manifest.write_text('{"name":"agent-foreman"}')
            output = self.run_installer("--harness", "antigravity", status=1)
            self.assertIn("plugin managed by another installer", output)
            self.assertEqual(manifest.read_text(), '{"name":"agent-foreman"}')
        cli.assert_not_called()
        self.assertFalse(launcher.exists())

    @unittest.skipUnless(os.environ.get("FOREMAN_LIVE_AGY") == "1", "set FOREMAN_LIVE_AGY=1 to use agy")
    def test_antigravity_live_plugin_discovery(self):
        real_run = subprocess.run
        env = {**os.environ, "HOME": str(self.home)}

        def run_agy(command, *, check):
            if command[:3] == ["agy", "plugin", "install"]:
                real_run(["agy", "plugin", "validate", "--strict", command[3]], env=env, cwd=self.home, check=True)
            return real_run(command, env=env, cwd=self.home, check=check)

        with patch.object(installer.subprocess, "run", side_effect=run_agy):
            self.run_installer("--harness", "antigravity")
            run_agy(["agy", "plugin", "disable", "agent-foreman"], check=True)
            self.run_installer("--harness", "antigravity")

        self.assertTrue((self.agy_plugin / installer.MARKER).is_file())
        agents = real_run(["agy", "agents"], env=env, cwd=self.home, text=True, capture_output=True, check=True)
        self.assertIn("agent-foreman", agents.stdout.splitlines())
        plugins = real_run(["agy", "plugin", "list", "--json"], env=env, cwd=self.home,
                           text=True, capture_output=True, check=True)
        plugin, = [entry for entry in json.loads(plugins.stdout) if entry["name"] == "agent-foreman"]
        self.assertTrue(plugin["enabled"])
        self.assertIn("agent-foreman", plugin["agents"])
        for name in ("agent-foreman", "foreman-setup", "foreman-config", "foreman-tester", "foreman-retro", "foreman-error", "foreman-assay"):
            self.assertIn(name, plugin["skills"])
        self.assertTrue(os.access(self.bin / "foreman-antigravity", os.X_OK))
        self.assertTrue(os.access(self.bin / "foreman-antigravity-auto", os.X_OK))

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
        self.check_command("foreman-codex", "codex", ["-C", "/example"], ["--yolo", "$agent-foreman", "-C", "/example"])
        self.check_command("foreman-claude", "claude", [], ["--dangerously-skip-permissions", "--agent", "agent-foreman"])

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
        launcher = self.bin / "foreman-codex"
        with patch.object(installer.shutil, "which", return_value="codex"):
            for name in ("foreman-codex", "foreman-codex-auto"):
                with self.subTest(name=name):
                    existing = self.bin / name
                    existing.write_text("Existing command")
                    output = self.run_installer("--harness", "codex", status=1)
                    self.assertIn("command managed by another installer", output)
                    self.assertEqual(existing.read_text(), "Existing command")
                    self.assertFalse(self.skill.exists())
                    existing.unlink()
            self.skill.mkdir(parents=True)
            (self.skill / "SKILL.md").write_text("Existing skill")
            output = self.run_installer("--harness", "codex", status=1)
        self.assertIn("skill managed by another installer", output)
        self.assertEqual((self.skill / "SKILL.md").read_text(), "Existing skill")
        self.assertFalse(launcher.exists())

    def test_invalid_selection_and_missing_cli_leave_home_untouched(self):
        with patch("builtins.input", return_value="4"):
            self.assertIn("choose 1 for Codex", self.run_installer(status=1))
        with patch.object(installer.shutil, "which", return_value=None):
            output = self.run_installer("--harness", "claude", status=1)
            self.assertIn("Claude Code is required", output)
        with patch.object(installer, "__file__", "<stdin>"), \
                patch.object(installer.shutil, "which", side_effect=lambda name: name if name == "codex" else None):
            self.assertIn("Git is required", self.run_installer("--harness", "codex", status=1))
        self.assertEqual(list(self.home.iterdir()), [])

    def test_plugin_manifest_versions_match(self):
        plugin = Path(ROOT) / "plugins" / "agent-foreman"
        claude_manifest = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text())
        antigravity_manifest = json.loads((plugin / "antigravity" / "plugin.json").read_text())
        self.assertEqual(antigravity_manifest["version"], claude_manifest["version"])

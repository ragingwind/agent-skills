#!/usr/bin/env python3
"""Install Agent Foreman commands for the current user."""

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

GITHUB_REPO = "ragingwind/agent-skills"
PLUGIN = Path("plugins/agent-foreman")
MARKETPLACE = Path(".claude-plugin/marketplace.json")
HARNESSES = {"codex": ("Codex", "codex"), "claude": ("Claude Code", "claude"),
             "antigravity": ("Antigravity", "agy")}
MARKER = ".foreman-user-install"
LAUNCHER_HEADER = b"#!/usr/bin/env python3\n# Installed by Agent Foreman.\n"
CODEX_ENTRY = """---
name: agent-foreman
description: Coordinate local or remote coding agents and inspect or set up a project's Foreman workflow.
---

# Agent Foreman

Read [the Foreman skill](skills/agent-foreman/SKILL.md) in this directory.
Companion skills live under `skills/<name>/SKILL.md` (`foreman-setup`,
`foreman-config`, `foreman-tester`, `foreman-retro`, `foreman-error`,
`foreman-assay`). Resolve scripts and guides relative
to this directory (the plugin root).
"""


@contextmanager
def source_checkout():
    script = Path(__file__).resolve()
    skill = script.parent.parent
    repository = skill.parent.parent
    if script == repository / PLUGIN / "scripts/install.py" and (repository / MARKETPLACE).is_file():
        yield repository, str(repository)
        return

    if not shutil.which("git"):
        raise ValueError("Git is required to download Agent Foreman")
    with tempfile.TemporaryDirectory(prefix="agent-foreman-source-") as directory:
        repository = Path(directory) / "agent-skills"
        subprocess.run(
            ["git", "clone", "--quiet", "--depth", "1", "--branch", "main",
             f"https://github.com/{GITHUB_REPO}.git", str(repository)],
            check=True,
        )
        yield repository, GITHUB_REPO


def select_harnesses():
    choices = dict(enumerate(HARNESSES, start=1))
    print("Select the harnesses to install for your user.")
    for number, harness in choices.items():
        print(f"  {number}. {HARNESSES[harness][0]}")
    answer = input("Enter numbers separated by commas (for example, 1,2): ").strip()
    try:
        selected = [choices[int(part)] for part in answer.split(",")]
        return list(dict.fromkeys(selected))
    except (KeyError, ValueError):
        raise ValueError("choose 1 for Codex, 2 for Claude Code, or 3 for Antigravity (comma-separated for multiple)") from None


def check_launcher_destination(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"{path} already exists")
    if path.exists():
        with path.open("rb") as existing:
            header = existing.read(len(LAUNCHER_HEADER))
        if header != LAUNCHER_HEADER:
            raise ValueError(f"{path} already contains a command managed by another installer")


def install_launchers(skill, bin_dir, launchers):
    bin_dir.mkdir(parents=True, exist_ok=True)
    with (bin_dir / ".agent-foreman-install.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        for path in launchers:
            check_launcher_destination(path)
        with tempfile.TemporaryDirectory(prefix=".agent-foreman-", dir=bin_dir) as directory:
            staging = Path(directory)
            for path in launchers:
                staged = staging / path.name
                shutil.copyfile(skill / "lib" / "bin" / path.name, staged)
                staged.chmod(0o755)
            for path in launchers:
                (staging / path.name).replace(path)


def check_managed_destination(path, component):
    if path.is_symlink() or (path.exists() and not (path / MARKER).is_file()):
        raise ValueError(f"{path} already contains a {component} managed by another installer")


def install_codex(skill, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with (path.parent / ".agent-foreman-install.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        check_managed_destination(path, "skill")
        with tempfile.TemporaryDirectory(prefix=".agent-foreman-", dir=path.parent) as directory:
            staged, previous = Path(directory) / "skill", Path(directory) / "previous"
            shutil.copytree(skill, staged, ignore=shutil.ignore_patterns(".claude-plugin", "antigravity",
                                                                         "__pycache__", "*.pyc"))
            (staged / "SKILL.md").write_text(CODEX_ENTRY, encoding="utf-8")
            (staged / MARKER).touch()
            if path.exists():
                path.rename(previous)
            try:
                staged.rename(path)
            except OSError:
                if previous.exists():
                    previous.rename(path)
                raise
    print(f"Installed Codex skill at {path}")


def install_claude(repository, marketplace_source):
    marketplace = json.loads((repository / MARKETPLACE).read_text())["name"]
    configured = subprocess.run(["claude", "plugin", "marketplace", "list", "--json"],
                                capture_output=True, text=True, check=True)
    if any(entry["name"] == marketplace for entry in json.loads(configured.stdout)):
        plugin_args = [f"agent-foreman@{marketplace}"]
    else:
        plugin_args = ["agent-foreman", "--marketplace", marketplace_source]
    subprocess.run(["claude", "plugin", "install", *plugin_args, "--scope", "user"], check=True)


def install_antigravity(skill, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with (path.parent / ".agent-foreman-install.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        check_managed_destination(path, "plugin")
        with tempfile.TemporaryDirectory(prefix="agent-foreman-agy-") as directory:
            staged = Path(directory) / PLUGIN.name
            native = skill / "antigravity"
            shutil.copytree(skill, staged,
                            ignore=shutil.ignore_patterns(".claude-plugin", "antigravity", "agents", "hooks",
                                                          "__pycache__", "*.pyc"))
            shutil.copyfile(native / "plugin.json", staged / "plugin.json")
            shutil.copytree(native / "agents", staged / "agents")
            (staged / MARKER).touch()
            subprocess.run(["agy", "plugin", "install", str(staged)], check=True)
        subprocess.run(["agy", "plugin", "enable", PLUGIN.name], check=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", choices=HARNESSES, action="append", help="choose a harness, repeat for multiple")
    args = parser.parse_args(argv)
    if not args.harness and __file__ == "<stdin>":
        options = " or ".join(f"--harness {harness}" for harness in HARNESSES)
        parser.error(f"use {options} when reading the installer from stdin")
    try:
        selected = list(dict.fromkeys(args.harness or select_harnesses()))
        for harness in selected:
            label, executable = HARNESSES[harness]
            if not shutil.which(executable):
                raise ValueError(f"{label} is required. Install the {executable} command first")
        home = Path.home()
        bin_dir = home / ".local" / "bin"
        launchers = [bin_dir / f"foreman-{harness}{suffix}" for harness in selected
                     for suffix in ("", "-auto")]
        for path in launchers:
            check_launcher_destination(path)
        codex_skill = home / ".agents" / "skills" / PLUGIN.name
        antigravity_plugin = home / ".gemini" / "config" / "plugins" / PLUGIN.name
        if "codex" in selected:
            check_managed_destination(codex_skill, "skill")
        if "antigravity" in selected:
            check_managed_destination(antigravity_plugin, "plugin")
        with source_checkout() as (repository, marketplace_source):
            skill = repository / PLUGIN
            if "codex" in selected:
                install_codex(skill, codex_skill)
            if "claude" in selected:
                install_claude(repository, marketplace_source)
            if "antigravity" in selected:
                install_antigravity(skill, antigravity_plugin)
            install_launchers(skill, bin_dir, launchers)
        print("Installed commands for your user.")
        for path in launchers:
            print(f"  {path}")
        if str(bin_dir) not in os.get_exec_path():
            print("Run a command by its full path shown above, or add the directory to PATH.")
        return 0
    except (EOFError, OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"install.py: {error or 'no selection received'}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

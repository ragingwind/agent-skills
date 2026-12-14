#!/usr/bin/env python3
"""Start or resume an interactive Agent Foreman in Codex."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

from adapters import codex
from config import cache_dir, read_json, state_dir, user_path
from session import codex_record_path

SKILL = Path(__file__).resolve().parents[1]
SKILL_ENTRY = SKILL if (SKILL / "SKILL.md").is_file() else SKILL / "skills" / "agent-foreman"
BOOT = (
    f"Load $agent-foreman. You are the Foreman (plugin root: {SKILL}). Follow the Codex controller "
    "instructions in terminals/codex.md before handling the user's request. "
    "Reconcile any saved tasks, then wait for the user's request."
)


def checkout(path):
    result = subprocess.run(["git", "-C", path, "rev-parse", "--show-toplevel"],
                            capture_output=True, text=True)
    if result.returncode:
        raise ValueError(f"{path} is not a Git checkout")
    return Path(result.stdout.strip()).resolve()


def install_skill(root):
    link = root / ".agents" / "skills" / "agent-foreman"
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(SKILL_ENTRY, target_is_directory=True)
    except FileExistsError:
        if not link.is_symlink() or link.resolve() != SKILL_ENTRY:
            raise ValueError(f"{link} is already in use; choose a checkout without that skill link")
    codex._exclude(root, ["/.agents/skills/agent-foreman"])


def command(root, session=None, model=None):
    writable = json.dumps([state_dir(), cache_dir(), str(Path(user_path()).parent)])
    argv = ["codex", *(["resume"] if session else []), "-C", str(root), "-s", "workspace-write", "-a", "on-request",
            "-c", 'approvals_reviewer="auto_review"', "-c", "allow_login_shell=false",
            "-c", f"sandbox_workspace_write.writable_roots={writable}"]
    if model:
        argv.extend(["--model", model])
    for event, mode in (("SessionStart", "codex"), ("Stop", "codex"), ("PreToolUse", "codex-guard")):
        hook = shlex.join([sys.executable, str(SKILL / "scripts" / "session.py"), mode])
        body = f'{{type="command",command={json.dumps(hook)}}}'
        argv.extend(["-c", f"hooks.{event}=[{{hooks=[{body}]}}]"])
    if session:
        argv.append(session)
    return [*argv, BOOT]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cwd", default=".", help="project checkout")
    parser.add_argument("--resume", action="store_true", help="resume this checkout's Codex Foreman")
    parser.add_argument("--model", help="model for the Foreman conversation")
    args = parser.parse_args(argv)
    try:
        if not shutil.which("codex"):
            raise ValueError("codex is not on PATH")
        root = checkout(args.cwd)
        record = Path(codex_record_path(root))
        record.parent.mkdir(parents=True, exist_ok=True)
        with record.with_suffix(".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError(f"a Codex Foreman is already open for {root}") from None
            session = None
            if args.resume:
                saved = read_json(record)
                session = codex.native_id(saved.get("session")) if saved.get("cwd") == str(root) else None
                if not session:
                    raise ValueError(f"no recorded Codex Foreman to resume for {root}")
                if not Path(saved.get("transcript") or "/").is_file():
                    raise ValueError(f"cannot find the Codex transcript for {session}")
            for directory in (cache_dir(), Path(user_path()).parent):
                Path(directory).mkdir(parents=True, exist_ok=True)
            install_skill(root)
            env = dict(os.environ, AF_FOREMAN_CHECKOUT=str(root),
                       AF_FOREMAN_CODEX_MODELS=json.dumps(codex.model_catalog()))
            for key in ("AF_SESSION_ALIAS", "AF_TASK_DIR", "AF_STATUS_FILE", "AF_LAUNCH_ID"):
                env.pop(key, None)
            return subprocess.run(command(root, session, args.model), env=env).returncode
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError) as error:
        print(f"codex_foreman.py: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Start or resume an interactive Agent Foreman in Codex.

While the Foreman runs, its check timer queues the periodic check into the
same conversation every `ops.check_minutes` (`codex queue`), the way a
Claude Foreman's CronCreate does. A queued check waits until the Foreman
takes it: the next one is queued only after its tag shows in the
transcript. The timer's last state is in <record>.timer.json.
"""

import argparse
import datetime
import fcntl
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import threading

from adapters import codex
import config
from config import cache_dir, read_json, state_dir, user_path, write_json
from session import codex_record_path, project

SKILL = Path(__file__).resolve().parents[1]
BOOT = (
    "Load $agent-foreman. You are the Foreman. Follow the Codex controller "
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
        link.symlink_to(SKILL, target_is_directory=True)
    except FileExistsError:
        if not link.is_symlink() or link.resolve() != SKILL:
            raise ValueError(f"{link} is already in use; choose a checkout without that skill link")
    codex._exclude(root, ["/.agents/skills/agent-foreman"])


def command(root, session=None, model=None):
    writable = json.dumps([state_dir(), cache_dir(), str(Path(user_path()).parent)])
    argv = ["codex", *(["resume"] if session else []), "-C", str(root), "-s", "workspace-write",
            "-a", "on-request", "-c", "allow_login_shell=false", "-c", f"sandbox_workspace_write.writable_roots={writable}"]
    if model:
        argv.extend(["--model", model])
    for event, mode in (("SessionStart", "codex"), ("Stop", "codex"), ("PreToolUse", "codex-guard")):
        hook = shlex.join([sys.executable, str(SKILL / "scripts" / "session.py"), mode])
        body = f'{{type="command",command={json.dumps(hook)}}}'
        argv.extend(["-c", f"hooks.{event}=[{{hooks=[{body}]}}]"])
    if session:
        argv.append(session)
    return [*argv, BOOT]


CHECK = ("Check timer: run the periodic check in the agent-foreman skill's **Watch** for each project with "
         "active work, act on what it shows, and report only what changed or waits on the person.")


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class CheckTimer(threading.Thread):
    """Queue one check per interval into the recorded Foreman session; skip
    while the last one is untaken. `stale` is the session recorded before
    this launch, which is not this Foreman."""

    def __init__(self, root, seconds, stale=None, env=None):
        super().__init__(daemon=True)
        self.root, self.seconds, self.stale, self.env = str(root), seconds, stale, env
        self.record = Path(codex_record_path(root))
        self.state_path = self.record.with_suffix(".timer.json")
        self.stop = threading.Event()
        self.pending = self.taken = self.error = None
        self.offset = self.count = 0

    def run(self):
        while not self.stop.wait(self.seconds):
            self.tick()

    def save(self):
        write_json(str(self.state_path), {"pending": self.pending, "taken": self.taken, "error": self.error,
                                          "at": now()})

    def seen(self, transcript, tag):
        with open(transcript, "rb") as f:
            f.seek(self.offset)
            data = f.read()
        found = tag.encode() in data
        self.offset = max(self.offset, self.offset + len(data) - len(tag.encode()))
        return found

    def tick(self):
        saved = read_json(str(self.record))
        thread = codex.native_id(saved.get("session")) if saved.get("cwd") == self.root else None
        transcript = saved.get("transcript")
        if not thread or thread == self.stale or not isinstance(transcript, str):
            self.error = "no session of this Foreman is recorded yet"
            return self.save()
        try:
            if self.pending and not self.seen(transcript, self.pending):
                return self.save()
        except OSError as error:
            self.error = f"cannot read the transcript: {error}"
            return self.save()
        if self.pending:
            self.pending, self.taken = None, now()
        self.count += 1
        tag = f"[check {self.count} {now()}]"
        try:
            result = subprocess.run(["codex", "queue", "--thread", thread, "--message", f"{CHECK} {tag}"],
                                    capture_output=True, text=True, env=self.env, timeout=60)
            failed = result.returncode and (result.stderr or result.stdout).strip() or None
        except (OSError, subprocess.TimeoutExpired) as error:
            failed = str(error)
        self.error = f"codex queue failed: {failed}" if failed else None
        self.pending = None if failed else tag
        self.save()


def check_seconds(root):
    try:
        cfg = config.load(project(str(root)))
    except (OSError, ValueError):
        cfg = config.load()
    return 60 * cfg.get("ops", {}).get("check_minutes", 10)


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
            timer = CheckTimer(root, check_seconds(root), stale=None if session else read_json(record).get("session"),
                               env=env)
            timer.start()
            try:
                return subprocess.run(command(root, session, args.model), env=env).returncode
            finally:
                timer.stop.set()
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError) as error:
        print(f"codex_foreman.py: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())

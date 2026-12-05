#!/usr/bin/env python3
"""Run the project's full test command one at a time on a machine, and only
with enough free disk.

Usage: fulltest.py [--min-free-gb N] [--lock FILE] [--record-qa | --head SHA] -- COMMAND

The gate (the `command` check for `tests.full`) and QA (the `<full test
command>` that `loop.py prompt` fills in) run the full tests through this
file. Full builds of several tasks at once can fill a machine's disk, so a
run first takes a lock on this machine (--lock, default
`~/.cache/agent-foreman/locks/full-test.lock`, under $XDG_CACHE_HOME when it
is set). While another run holds it, this prints who holds it and waits.
The lock goes with the process, also when the process is killed.

With the lock held, it checks the free space on the disk of the working
directory. Under --min-free-gb (the settings' ops.disk_min_free_gb), it does
not run the command. Otherwise it runs COMMAND in the shell, in the working
directory, and exits with the command's code. One COMMAND argument is the
whole command; several are joined with spaces.

With --record-qa, validate the draft gate's test request, then save the
QA launch's result and combined output in the task folder's full-tests/.
A valid prior result can be reused while another suite owns the machine lock.
With --head, require HEAD to be the given revision with no uncommitted or
untracked files before the command, and the tracked files unchanged after it.

Exit codes: the command's (128 + N when signal N ended it), 75 = not run:
the disk is under the floor, 2 = bad arguments.
"""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time

from clone import INSTRUCTIONS
from config import cache_dir, write_json

EXIT_LOW_DISK = 75
QA_RESULTS = "full-tests"
GIT_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
LAUNCH_ID = re.compile(r"[0-9a-f]{32}\Z")
COMMAND_CONTEXT = {"repo": "AF_REPO", "task": "AF_TASK", "pr": "AF_PR", "base": "AF_BASE",
                   "base_sha": "AF_BASE_SHA", "head": "AF_HEAD"}


def free_gb(path):
    return round(shutil.disk_usage(path).free / 1024 ** 3, 1)


def command_digest(command):
    return hashlib.sha256(command.strip().encode("utf-8")).hexdigest()


def log_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as log:
        for block in iter(lambda: log.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def json_object(path):
    try:
        if not path.is_symlink():
            value = json.loads(path.read_bytes())
            if isinstance(value, dict):
                return value
    except (OSError, ValueError):
        pass
    return {}


def qa_runs(task_dir, request):
    runs = {}
    for path in sorted((Path(task_dir) / "reviews").glob("*.meta.json")):
        meta = json_object(path)
        launch = meta.get("launch_id")
        if (isinstance(launch, str) and LAUNCH_ID.fullmatch(launch) and meta.get("role") == "qa"
                and meta.get("ok") is True and meta.get("head") == request["head"]):
            runs[launch] = meta
    return runs


def qa_proof(task_dir, request, launch=None, active=None):
    """Match a QA attempt to the retained suite log. The lead can write this
    task folder too. The linkage supports reuse and is not an attestation.
    """
    if not task_dir or not GIT_SHA.fullmatch(str(request.get("head", ""))):
        return None
    if launch is not None and (not isinstance(launch, str) or not LAUNCH_ID.fullmatch(launch)):
        return None
    folder = Path(task_dir) / QA_RESULTS
    runs = qa_runs(task_dir, request)
    if active:
        runs[active["launch_id"]] = active

    def matching(run_id):
        meta = runs.get(run_id)
        if not meta:
            return {}
        row = json_object(folder / f"{run_id}.json")
        if (row.get("scope") != request or type(row.get("exit_code")) is not int or row["exit_code"] != 0
                or any(row.get(key) != meta.get(key) for key in ("role", "agent", "launch_id", "host"))
                or not all(isinstance(row.get(key), str) and row[key] for key in ("started", "ended", "host", "agent"))
                or row["started"] > row["ended"]):
            return {}
        if meta is not active and not (str(meta.get("started", "")) <= row["started"] <= row["ended"]
                                       <= str(meta.get("ended", "")) and meta.get("started")):
            return {}
        return row

    for run in [launch] if launch is not None else runs:
        row = matching(run)
        if not row:
            continue
        source_id = row.get("source", run)
        if not isinstance(source_id, str) or not LAUNCH_ID.fullmatch(source_id):
            continue
        source = matching(source_id)
        if not source or "source" in source or source.get("log") != f"{source_id}.log":
            continue
        if row.get("log") != source["log"] or row.get("log_sha256") != source.get("log_sha256"):
            continue
        path = folder / source["log"]
        try:
            if path.is_file() and not path.is_symlink() and log_digest(path) == source.get("log_sha256"):
                return {"source": source_id, "log": path, "log_sha256": source["log_sha256"]}
        except OSError:
            continue
    return None


def current_head():
    result = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else ""


def check_worktree(scope):
    # QA restores agent instructions from the base and tests the other tracked files at the head.
    exclusions = [path.replace(":(glob)", ":(top,exclude,glob)", 1) for path in INSTRUCTIONS]
    for ref, paths in ((scope["head"], [":(top)", *exclusions]), (scope["base_sha"], INSTRUCTIONS)):
        result = subprocess.run(["git", "diff", "--quiet", "--no-ext-diff", "--ignore-submodules=none",
                                 ref, "--", *paths], capture_output=True, text=True)
        if result.returncode:
            raise ValueError("QA full tests need the PR head's tracked files and the base's agent instructions; "
                             "use a fresh QA clone"
                             + (f" ({result.stderr.strip()})" if result.stderr.strip() else ""))


def utc_now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def run_qa(command, min_free_gb, *, reuse_only=False):
    task_dir = os.environ.get("AF_TASK_DIR")
    launch = os.environ.get("AF_LAUNCH_ID", "")
    agent = os.environ.get("AF_AGENT", "")
    if os.environ.get("AF_ROLE") != "qa" or not task_dir or not agent or not LAUNCH_ID.fullmatch(launch):
        raise ValueError("--record-qa needs a QA run started by launch.py and its task folder")
    folder = Path(task_dir) / QA_RESULTS
    scope = json_object(folder / "request.json")
    head = current_head()
    if (not GIT_SHA.fullmatch(head) or head != os.environ.get("AF_ROLE_HEAD") or head != scope.get("head")
            or not GIT_SHA.fullmatch(str(scope.get("base_sha", "")))
            or command_digest(command) != scope.get("command_sha256") or any(not scope.get(key) for key in COMMAND_CONTEXT)):
        raise ValueError("QA full tests need a passing --before-qa request for this command and exact checked-out head")
    identity = {"role": "qa", "agent": agent, "launch_id": launch, "host": socket.gethostname()}
    started = utc_now()
    receipt = folder / f"{launch}.json"
    prior = qa_proof(task_dir, scope, launch, active=identity)
    own_receipt = bool(prior)
    if not own_receipt:
        prior = qa_proof(task_dir, scope)
    if reuse_only and not prior:
        return None
    check_worktree(scope)
    if prior:
        if current_head() != head or json_object(folder / "request.json") != scope:
            raise ValueError("QA full-test head or request changed while checking the saved result")
        if not own_receipt:
            write_json(receipt, {**identity, "scope": scope, "started": started, "ended": utc_now(), "exit_code": 0,
                                 "source": prior["source"], "log": prior["log"].name, "log_sha256": prior["log_sha256"]})
        print(f"fulltest.py: reused QA full tests at {head} (log: {prior['log']})", flush=True)
        return 0
    if not enough_disk((os.getcwd(), folder), min_free_gb):
        return EXIT_LOW_DISK
    log = folder / f"{launch}.log"
    env = {**os.environ, **{variable: str(scope[key]) for key, variable in COMMAND_CONTEXT.items()}}
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as output:
        print(f"fulltest.py: running QA full tests at {head} (log: {log})", flush=True)
        # The lock stays with this process. Handing its descriptor to the command would keep it
        # open in every test process, and a test that runs a program at a four-descriptor limit
        # then cannot load a shared library.
        code = subprocess.run(command, shell=True, env=env, stdout=output,
                              stderr=subprocess.STDOUT).returncode
    if current_head() != head or json_object(folder / "request.json") != scope:
        raise ValueError("QA full-test head or request changed during the test; retest the current head")
    check_worktree(scope)
    code = 128 - code if code < 0 else code
    write_json(receipt, {**identity, "scope": scope, "started": started, "ended": utc_now(), "exit_code": code,
                         "log": log.name, "log_sha256": log_digest(log)})
    print(f"fulltest.py: QA full test exit {code} (log: {log})", flush=True)
    return code


def enough_disk(paths, minimum):
    for path in paths:
        free = free_gb(path)
        if free < minimum:
            print(f"fulltest.py: not run: {free} GB free on the disk of {path}, under the floor of "
                  f"{minimum:g} GB", file=sys.stderr)
            return False
    return True


@contextmanager
def machine_lock(path):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.seek(0)
            holder = lock.read().strip() or "another run"
            print(f"fulltest.py: waiting for the full-test lock on this machine, held by {holder}",
                  file=sys.stderr, flush=True)
            fcntl.flock(lock, fcntl.LOCK_EX)
        lock.seek(0)
        lock.truncate()
        lock.write(json.dumps({"pid": os.getpid(), "cwd": os.getcwd(),
                               "task": os.environ.get("AF_TASK") or os.environ.get("AF_TASK_DIR") or "",
                               "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}))
        lock.flush()
        yield


def require_checkout(head, untracked=False):
    from gate import committed_head
    found, problem = committed_head(os.getcwd(), untracked)
    if problem:
        raise ValueError(f"full source tests need PR head {head}: {problem}")
    if not GIT_SHA.fullmatch(head) or found != head:
        raise ValueError(f"check out PR head {head} before running the full source tests")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the full test command under a per-machine lock.")
    parser.add_argument("--min-free-gb", type=float, default=0, help="do not run under this much free disk")
    parser.add_argument("--lock", default=os.path.join(cache_dir(), "locks", "full-test.lock"),
                        help="the lock file")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--record-qa", action="store_true", help="save or reuse the QA result for the exact PR head")
    scope.add_argument("--head", help="run source tests in a clean checkout of this PR head")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    words = args.command[1:] if args.command[:1] == ["--"] else args.command
    command = " ".join(words).strip()
    if not command:
        print("fulltest.py: no command; usage: fulltest.py [--min-free-gb N] -- COMMAND", file=sys.stderr)
        return 2
    if args.min_free_gb < 0:
        print("fulltest.py: --min-free-gb must be 0 or more", file=sys.stderr)
        return 2
    try:
        if args.record_qa:
            reused = run_qa(command, args.min_free_gb, reuse_only=True)
            if reused is not None:
                return reused
        with machine_lock(args.lock):
            if args.record_qa:
                return run_qa(command, args.min_free_gb)
            if args.head is not None:
                require_checkout(args.head, untracked=True)
            if not enough_disk((os.getcwd(),), args.min_free_gb):
                return EXIT_LOW_DISK
            code = subprocess.run(command, shell=True).returncode
            if code == 0 and args.head is not None:
                require_checkout(args.head)
    except (OSError, ValueError) as error:
        print(f"fulltest.py: {error}", file=sys.stderr)
        return 2
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    sys.exit(main())

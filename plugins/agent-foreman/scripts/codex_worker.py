#!/usr/bin/env python3
"""Submit and observe local Codex lead turns through a task's event journal."""

import argparse
from contextlib import closing
import fcntl
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

from adapters.codex import alias_path, native_id, record_session, resume_id
from clone import check as check_clone
from config import LOCAL, REPO, read_json, write_json
from events import append, watch
from status import dir_for, now_iso

TERMINAL = {"completed", "decision", "blocked", "failed", "interrupted"}
REPORT = re.compile(r"^REPORT:\s*(decision|blocked)\b", re.MULTILINE | re.IGNORECASE)


def publish(task, request, state, **details):
    row = {"time": now_iso(), "event": "codex-worker", "request_id": request, "state": state, **details}
    append(task / "status.jsonl", row)
    return row


def observed(task, request=None):
    path = task / "status.jsonl"
    if not path.is_file():
        return None
    last = None
    with path.open("rb") as journal:
        for line in journal:
            try:
                row = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if (isinstance(row, dict) and row.get("event") == "codex-worker"
                    and (request is None or row.get("request_id") == request)):
                last = row
    return last


def inspect(task, request):
    row = observed(task, request)
    if row and row["state"] in TERMINAL:
        return row
    with (task / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return row or {"request_id": request, "state": "queued"}
        row = observed(task, request)
        if row and row["state"] in TERMINAL:
            return row
        return publish(task, request, "interrupted", error="worker exited without a result")


def wait(task, request, timeout):
    row = inspect(task, request)
    if row["state"] in TERMINAL:
        return row
    with closing(watch(task / "status.jsonl", after=0, timeout=timeout)) as stream:
        for event in stream:
            if event["event"] == "record":
                row = event["entry"]
                if (row.get("event") == "codex-worker" and row.get("request_id") == request
                        and row.get("state") in TERMINAL):
                    return row
    row = inspect(task, request)
    return row if row["state"] in TERMINAL else {"request_id": request, "state": "timeout"}


def turn_dir(task, request):
    return task / "worker" / request


def submit(task, request, prompt, worker=None):
    old = turn_dir(task, request)
    with (task / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if old.is_dir():
                return observed(task, request) or {"request_id": request, "state": "queued"}
            raise ValueError("a Codex turn is already running for this task") from None
        if old.is_dir():
            row = observed(task, request)
            if row and row["state"] in TERMINAL:
                return row
            return publish(task, request, "interrupted", error="worker exited without a result")
        path = task / "worker.json"
        settings = read_json(path)
        if worker is not None:
            if settings and any(settings.get(k) != v for k, v in worker.items()):
                raise ValueError("this task already has a different worker checkout, launcher or profile")
            if not settings:
                settings = {**worker, "alias": str(uuid.uuid4())}
                write_json(path, settings)
        if not settings:
            raise ValueError("this task has no Codex worker; run start first")
        if not prompt.strip():
            raise ValueError("the prompt is empty")
        previous = observed(task)
        if previous and previous["state"] not in TERMINAL:
            publish(task, previous["request_id"], "interrupted", error="worker exited without a result")
        old.mkdir(parents=True)
        (old / "prompt.md").write_text(prompt, encoding="utf-8")
        queued = publish(task, request, "queued")
        try:
            with (old / "stderr.log").open("ab") as log:
                subprocess.Popen([sys.executable, __file__, "_run", "--task-dir", str(task), "--turn", request,
                                  "--lock-fd", str(lock.fileno())], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=log, start_new_session=True,
                                 pass_fds=(lock.fileno(),))
        except OSError as error:
            return publish(task, request, "failed", error=str(error))
        return queued


def verify_clone(task, cwd):
    loop = read_json(task / "loop.json")
    repo = loop.get("repo")
    marker = check_clone(str(cwd))
    if (not isinstance(repo, str) or not REPO.fullmatch(repo)
            or Path(dir_for(repo, task.name, LOCAL)).expanduser().resolve() != task
            or not marker["ours"] or marker.get("project") != repo.replace("/", "-")
            or marker.get("task") != task.name or marker.get("agent") != "lead"):
        raise ValueError(f"{cwd} is not the lead clone for {task}; use clone.py make")


def existing_thread(task, alias, cwd):
    established = read_json(task / "worker.thread.json").get("session_id")
    try:
        prior = resume_id(alias, cwd)
    except ValueError:
        if established or os.path.exists(alias_path(alias)):
            raise
        return None
    if established and prior != established:
        raise ValueError(f"Codex alias for {alias} does not identify this task's established conversation")
    return prior

def run_turn(task, request, lock_fd):
    settings = read_json(task / "worker.json")
    folder = turn_dir(task, request)
    alias = settings["alias"]
    cwd = settings["cwd"]
    command = [sys.executable, settings["launcher"], settings["profile"], "--managed-turn", "--print",
               "--name", "lead", "--task-dir", str(task), "--prompt-file", str(folder / "prompt.md"),
               "--out", str(folder / "result.json"), "--lock-fd", str(lock_fd)]
    publish(task, request, "running", pid=os.getpid())
    try:
        verify_clone(task, cwd)
        prior = existing_thread(task, alias, cwd)
        command.extend(["--resume" if prior else "--session-id", alias])
        launch = subprocess.run(command, cwd=cwd, capture_output=True, text=True, pass_fds=(lock_fd,))
        if launch.stderr:
            sys.stderr.write(launch.stderr)
        result = read_json(folder / "result.json")
        session = native_id(result.get("session_id"))
        if prior and session and session != prior:
            return publish(task, request, "failed", error="Codex returned an unexpected session ID")
        if session:
            write_json(task / "worker.thread.json", {"session_id": session})
            if not os.path.exists(alias_path(alias)):
                record_session(alias, {"session_id": session, "cwd": cwd})
        reply = result.get("result") or ""
        if launch.returncode or not session:
            meta = read_json(folder / "result.meta.json")
            error = (launch.stderr.strip() or reply or meta.get("stderr", "").strip()
                     or "Codex returned no native session ID")
            return publish(task, request, "failed", session_id=session, error=error[-1200:])
        reports = REPORT.findall(reply)
        state = reports[-1].lower() if reports else "completed"
        return publish(task, request, state, session_id=session, result=str(folder / "result.json"))
    except (OSError, ValueError) as error:
        return publish(task, request, "failed", error=str(error))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["start", "send", "inspect", "wait", "_run"])
    parser.add_argument("--task-dir", type=Path, required=True)
    parser.add_argument("--turn", required=True, help="caller-generated turn UUID")
    parser.add_argument("--profile")
    parser.add_argument("--cwd", type=Path)
    parser.add_argument("--launcher", type=Path, help="the task bundle's launch.py")
    parser.add_argument("--prompt-file", type=Path)
    parser.add_argument("--timeout", type=float, default=3600, help="event wait limit in seconds")
    parser.add_argument("--lock-fd", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    task = args.task_dir.expanduser().resolve()
    request = native_id(args.turn)
    try:
        if not request:
            raise ValueError("--turn must name a UUID")
        if not task.is_dir() or not (task / "brief.md").is_file():
            raise ValueError(f"no saved Foreman brief in {task}")
        if args.operation in ("start", "send"):
            if not args.prompt_file:
                raise ValueError("start and send need --prompt-file")
            worker = None
            if args.operation == "start":
                if not (args.cwd and args.launcher and args.profile):
                    raise ValueError("start needs --cwd, --launcher and --profile")
                cwd = args.cwd.expanduser().resolve()
                launcher = args.launcher.expanduser().resolve()
                verify_clone(task, cwd)
                if not launcher.is_file():
                    raise ValueError(f"no launch.py at {launcher}")
                worker = {"cwd": str(cwd), "launcher": str(launcher), "profile": args.profile}
            row = submit(task, request, args.prompt_file.read_text(encoding="utf-8"), worker)
        elif not turn_dir(task, request).is_dir():
            raise ValueError(f"no submitted turn {request} for {task.name}")
        elif args.operation == "wait":
            if not math.isfinite(args.timeout) or args.timeout < 0:
                raise ValueError("--timeout must be finite and non-negative")
            row = wait(task, request, args.timeout)
        elif args.operation == "inspect":
            row = inspect(task, request)
        else:
            if args.lock_fd is None:
                raise ValueError("the supervisor must inherit a task lock")
            row = run_turn(task, request, args.lock_fd)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        return {"failed": 5, "interrupted": 6, "timeout": 124}.get(row["state"], 0)
    except (ValueError, OSError) as error:
        print(f"codex_worker.py: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

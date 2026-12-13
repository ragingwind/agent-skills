#!/usr/bin/env python3
"""The Codex Foreman's check timer, in place of Claude's CronCreate.

Usage:
  codex_timer.py start --project OWNER/REPO [--thread ID]
  codex_timer.py alert [--thread ID] -- COMMAND...

`start`, run from the Foreman's own shell, starts a background process that
queues a "Check timer:" message into the Foreman's conversation every
`ops.check_minutes` (`codex queue`). The conversation is CODEX_THREAD_ID,
which Codex sets in its shells, or --thread. A queued message starts a turn
when the current one ends, or at once when the Foreman is idle. Each message
carries a tag, and Codex writes it into the transcript only when the turn
that takes it starts; the next check is queued only after that, so at most
one waits. When a check stays untaken and the transcript has not changed for
two intervals, the conversation is gone and the timer stops.

One timer runs per conversation: `start` when one runs prints its state and
starts nothing. The state is <state>/foreman/codex/timer-<thread>.json:
`pid`, `pending` (the untaken tag), `taken`, `error`, `stopped`. Stop a timer
early with `kill <pid>`.

`alert` starts COMMAND in the background, such as a project's `status.py
watch`, and when it exits queues its output into the conversation as a
"Watch alert:" message, so an alert starts a turn at once rather than at the
next check. It prints the background process's pid.

Exit codes: 2 = bad arguments, 3 = no conversation or transcript found.
"""
import argparse
import datetime
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from adapters import codex
import config
from config import state_dir, write_json

CHECK = ("Check timer: run the periodic check in the agent-foreman skill's **Watch** for each project with "
         "active work, act on what it shows, and report only what changed or waits on the person.")


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def paths(thread):
    base = Path(state_dir()) / "foreman" / "codex" / f"timer-{thread}"
    return base.with_suffix(".json"), base.with_suffix(".lock")


def transcript_of(thread):
    """The conversation's file: Codex files it under the local date its UUIDv7 id was made."""
    made = datetime.datetime.fromtimestamp(int(thread.replace("-", "")[:12], 16) / 1000)
    root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    for day in (made, made - datetime.timedelta(days=1), made + datetime.timedelta(days=1)):
        found = sorted((root / day.strftime("%Y/%m/%d")).glob(f"rollout-*-{thread}.jsonl"))
        if found:
            return found[0]
    return None


class Timer:
    def __init__(self, thread, transcript, seconds, env=None):
        self.thread, self.transcript, self.seconds, self.env = thread, Path(transcript), seconds, env
        self.state_path = paths(thread)[0]
        self.pending = self.taken = self.error = self.stopped = None
        self.offset = self.count = self.idle = 0
        self.size = self.transcript.stat().st_size

    def save(self):
        write_json(str(self.state_path), {"pid": os.getpid(), "thread": self.thread, "pending": self.pending,
                                          "taken": self.taken, "error": self.error, "stopped": self.stopped,
                                          "at": now()})

    def seen(self, tag):
        with self.transcript.open("rb") as f:
            f.seek(self.offset)
            data = f.read()
        self.offset = max(self.offset, self.offset + len(data) - len(tag.encode()))
        return tag.encode() in data

    def tick(self):
        """One interval. Returns False when the timer should stop."""
        try:
            size = self.transcript.stat().st_size
            if self.pending and not self.seen(self.pending):
                self.idle = self.idle + 1 if size == self.size else 0
                self.size = size
                if self.idle >= 2:
                    self.error = f"check {self.pending} untaken and the conversation unchanged for two intervals"
                    self.stopped = now()
                    self.save()
                    return False
                self.save()
                return True
        except OSError as error:
            self.error, self.stopped = f"cannot read the transcript: {error}", now()
            self.save()
            return False
        self.size, self.idle = size, 0
        if self.pending:
            self.pending, self.taken = None, now()
        self.count += 1
        tag = f"[check {self.count} {now()}]"
        try:
            result = subprocess.run(["codex", "queue", "--thread", self.thread, "--message", f"{CHECK} {tag}"],
                                    capture_output=True, text=True, env=self.env, timeout=60)
            failed = result.returncode and ((result.stderr or result.stdout).strip() or f"exit {result.returncode}")
        except (OSError, subprocess.TimeoutExpired) as error:
            failed = str(error)
        self.error = f"codex queue failed: {failed}" if failed else None
        self.pending = None if failed else tag
        self.save()
        return True

    def run(self):
        self.save()
        while True:
            time.sleep(self.seconds)
            if not self.tick():
                return


ALERT = "Watch alert: act on it as the agent-foreman skill's **Watch** says, then arm the watch again."


def watch_output(output):
    """Keep ACK coordinates intact when the watch exceeds the queue message budget."""
    if len(output) <= 4000:
        return output
    lines = []
    try:
        for line in output.splitlines():
            alert = json.loads(line)
            if not isinstance(alert, dict) or "reason" not in alert:
                return output[-4000:]
            keys = ("project", "task", "machine", "alert_id", "reason", "step", "actor")
            brief = json.dumps({k: alert[k] for k in keys if k in alert}, ensure_ascii=False)
            if len(brief) + sum(len(s) + 1 for s in lines) > 3890:
                break
            lines.append(brief)
    except ValueError:
        return output[-4000:]
    return "\n".join(lines + ["Inspect the journal before ACK. Rearm for remaining alerts."])


def relay(thread, command, env=None):
    """Run `command`; when it exits, queue what it printed. Returns the queue's exit code."""
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env)
        output = watch_output(done.stdout.strip() or done.stderr.strip())
        text = output if done.returncode == 0 else f"{command[0]} exited {done.returncode}: {output}"
    except OSError as error:
        text = f"cannot run {command[0]}: {error}"
    queued = subprocess.run(["codex", "queue", "--thread", thread, "--message", f"{ALERT}\n\n{text}"],
                            capture_output=True, text=True, env=env, timeout=60)
    return queued.returncode


def check_seconds(repo):
    return 60 * config.load(repo).get("ops", {}).get("check_minutes", 10)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["start", "run", "alert", "relay"])
    parser.add_argument("--project")
    parser.add_argument("--thread", default=os.environ.get("CODEX_THREAD_ID"))
    parser.add_argument("--seconds", type=float, help=argparse.SUPPRESS)  # tests
    argv = list(sys.argv[1:] if argv is None else argv)
    cut = argv.index("--") if "--" in argv else len(argv)
    args, watched = parser.parse_args(argv[:cut]), argv[cut + 1:]
    if args.command in ("start", "run") and (not args.project or watched):
        parser.error(f"{args.command} needs --project and no command")
    if args.command in ("alert", "relay") and not watched:
        parser.error(f"{args.command} needs a command after --")
    thread = codex.native_id(args.thread)
    if not thread:
        print("codex_timer.py: no conversation: run it from the Foreman's Codex shell or pass --thread",
              file=sys.stderr)
        return 3
    if args.command == "relay":
        return relay(thread, watched, env=dict(os.environ))
    if args.command == "alert":
        proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "relay", "--thread", thread, "--",
                                 *watched], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
        print(json.dumps({"alert": True, "pid": proc.pid, "command": watched}))
        return 0
    transcript = transcript_of(thread)
    if not transcript:
        print(f"codex_timer.py: no transcript for {thread} under the Codex sessions folder", file=sys.stderr)
        return 3
    state, lock_path = paths(thread)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    seconds = args.seconds or check_seconds(args.project)
    if args.command == "run":
        with lock_path.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
            Timer(thread, transcript, seconds, env=dict(os.environ)).run()
        return 0
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(lock, fcntl.LOCK_UN)
        except BlockingIOError:
            print(json.dumps({"running": True, "state": str(state), **config.read_json(str(state))}))
            return 0
    argv = [sys.executable, os.path.abspath(__file__), "run", "--project", args.project, "--thread", thread,
            *(["--seconds", str(args.seconds)] if args.seconds else [])]
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    print(json.dumps({"running": True, "started": True, "pid": proc.pid, "state": str(state),
                      "every_seconds": seconds}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

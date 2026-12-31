#!/usr/bin/env python3
"""Status files: what each lead reports, and what the foreman reads.

A task's records live in one task folder on its machine,
`~/.local/state/agent-foreman/tasks/<owner>-<repo>/<task>/`; its status file is
`status.jsonl` there. launch.py --task-dir hands the folder to an agent as
AF_TASK_DIR and the status file as AF_STATUS_FILE. The bundle's hooks append
`heartbeat` and `turn-end` lines; the lead appends a `start` and an `end` line
for each step it runs, `progress` lines during a long one, and a `stop` line
at a stop point that no step leads to (a decision, blocked). The foreman
writes the verification session's lines with --file.

Every `end` line carries its evidence in --done: the skills the step ran and
where their record is (`plan.md 4 rows; scenario.md 6 steps`, the commits).
`note` validates the evidence before recording the transition. From the
working clone, correct the records named in an exit 6 and retry.

When the task folder holds `loop.json` (loop.py render --json), `note` refuses
a stage or step that is not in the task's loop, and an `end` line without an
--outcome that the step has. When the next step is the foreman's, it says to
stop there and wait. It refuses an `end` line for a step of the foreman's
without --file. A lead never passes --file, so this stops a lead that would
end the foreman's step itself by mistake. It does not stop one that passes
--file on purpose; the foreman's log catches that (SKILL.md, Merge gate). It prints what to do next: at `start`, the step
itself; at `end`, the step the outcome leads to, which it also records as
`to`. An `end` line whose outcome leads to `stop` is a stop point. At a
`start` line written to AF_STATUS_FILE, it uses the task's terminal reference
to apply the stage's tab label. Older Herdr tasks use HERDR_TAB_ID.

Usage:
  status.py dir --project OWNER/REPO --task TASK
  status.py path --project OWNER/REPO --task TASK
  status.py note --stage ID [--step ID] --event start|end|progress|stop [--outcome NAME] [--round N]
                 [--done TEXT] [--blocked TEXT] [--file FILE]
  status.py read --project OWNER/REPO [--machine MACHINE] [--stall MINUTES] [--start-timeout MINUTES]
  status.py watch --file FILE --stall MINUTES [--start-timeout MINUTES] [--step-alert MINUTES]
                  [--task-budget MINUTES] [--turn-idle MINUTES] [--pair-round-limit N] [--ignore-alert ID ...]
  status.py ack --file FILE --alert ID [--alert ID ...]
  status.py hold --file FILE --reason TEXT | --project OWNER/REPO --task TASK [--machine MACHINE] --reason TEXT [--release]
  status.py watch --project OWNER/REPO [--stall MINUTES] [--start-timeout MINUTES]
  status.py ack --project OWNER/REPO --machine MACHINE --task TASK --alert ID [--alert ID ...]

`dir` prints the task folder and `path` its status file, with `~`, for the
machine to expand. `note` writes to
--file, or to AF_STATUS_FILE. `read` reads every task's status file on the
project's machines (one SSH call per remote machine) and prints, per task:
the last stage line with its step, the last heartbeat and its agent, and
the minutes since the last update. `stalled` tracks inactivity of active
steps. For legacy records without role attribution it uses the task's last
update and stop state. The default threshold is the settings'
ops.stall_minutes. Per machine it also prints the free disk space of the home
directory's disk, `low` under the settings' ops.disk_min_free_gb. It also
reports measured step and stage times and each actionable wait. `watch`
waits on the task journal until an alert (a block, an input request, a stop
report or a stall) is actionable, then prints every
actionable alert, one JSON line each. After handling a watch alert, pass its
alert_id to ack on the same task machine. The next watch skips acknowledged
IDs. --ignore-alert skips an ID for one invocation only.

Exit codes: 2 = bad arguments, 1 = a machine could not be read, 6 = missing step evidence.
"""
import argparse
from contextlib import closing
import fcntl
import json
import math
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

from common import LOCAL, NAME, REPO, read_json, utc_now, write_json
from events import append, cleanup_on_signal, entries, listeners, private, watch
from timing import Timing, parse_time, workflow_steps

TASKS = "~/.local/state/agent-foreman/tasks"
EVENTS = ["start", "end", "progress", "stop"]
STOP = "stop"
BEATS = ["heartbeat", "turn-end"]
MAX_RECHECKS = 3
MAX_ROUNDS = 3
DEFAULT_START_MINUTES = 5

# Runs on the task machine, where both the journals and their clock live.
READER = """
import glob, json, os, shutil, sys, time
root = os.path.expanduser(sys.argv[1])
tasks = {}
folders = set()
for pattern in ("status.jsonl", "terminal.json"):
    for path in glob.glob(os.path.join(root, "*", pattern)):
        folders.add(os.path.dirname(path))
for folder in sorted(folders):
    try:
        with open(os.path.join(folder, "loop.json"), encoding="utf-8") as f:
            loop = json.load(f)
    except (OSError, ValueError):
        loop = {}
    steps = {phase: [{k: step.get(k) for k in ("id", "stage", "actor")} for step in loop.get(phase, [])
                     if isinstance(step, dict)] for phase in ("work", "check")
             if isinstance(loop, dict) and isinstance(loop.get(phase, []), list)}
    status_path = os.path.join(folder, "status.jsonl")
    try:
        with open(status_path, encoding="utf-8", errors="replace") as f:
            lines = f.read().split("\\n")
    except OSError:
        lines = []
    launched = None
    term_path = os.path.join(folder, "terminal.json")
    try:
        with open(term_path, encoding="utf-8") as f:
            ref = json.load(f)
        if isinstance(ref, dict) and isinstance(ref.get("launched_at"), str):
            launched = ref["launched_at"]
        else:
            launched = os.path.getmtime(term_path)
    except (OSError, ValueError):
        try:
            st = os.stat(status_path)
            if st.st_size == 0:
                launched = st.st_mtime
        except OSError:
            pass
    tasks[os.path.basename(folder)] = {"lines": lines, "loop": steps, "launched_at": launched}
free = shutil.disk_usage(os.path.expanduser("~")).free
print(json.dumps({"tasks": tasks, "free_gb": round(free / 1024 ** 3, 1), "now": time.time()}))
"""


def project_root(repo, machine=None):
    state = os.environ.get("XDG_STATE_HOME") if machine == LOCAL and os.environ.get("AF_FOREMAN_CHECKOUT") else None
    root = os.path.join(state, "agent-foreman", "tasks") if state else TASKS
    return f"{root}/{repo.replace('/', '-')}"


def dir_for(repo, task, machine=None):
    return f"{project_root(repo, machine)}/{task}"


def path_for(repo, task, machine=None):
    return f"{dir_for(repo, task, machine)}/status.jsonl"


def load_loop(status_file):
    """The task's loop.json next to the status file, or None."""
    path = os.path.join(os.path.dirname(os.path.abspath(status_file)), "loop.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def check_note(task_loop, stage, step):
    """(the step's entry, problem): a stage line must name a stage of the
    task's loop, and a step in that stage; with no step, the stage's first."""
    steps = [s for w in ("work", "check") for s in task_loop.get(w, [])]
    stages = []
    for s in steps:
        if s["stage"] not in stages:
            stages.append(s["stage"])
    if stage not in stages:
        return None, f"stage {stage!r} is not in this task's loop; its stages are {', '.join(stages)}"
    in_stage = [s for s in steps if s["stage"] == stage]
    if not step:
        return in_stage[0], ""
    found = next((s for s in in_stage if s["id"] == step), None)
    if found is None:
        return None, f"step {step!r} is not in stage {stage}; its steps are {', '.join(s['id'] for s in in_stage)}"
    return found, ""


def step_of(task_loop, step_id):
    return next((s for s in task_loop.get("work", []) + task_loop.get("check", []) if s["id"] == step_id), None)


def describe(task_loop, step_id):
    s = step_of(task_loop, step_id)
    if s is None:
        return step_id
    skills = f" Skills: {', '.join(s['skills'])}." if s.get("skills") else ""
    return f"{s['id']} ({s['stage']}, {s['actor']}): {s['does']}{skills}"


def stage_rows(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as journal:
            for line in journal:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get("event") in EVENTS:
                    yield row
    except FileNotFoundError:
        pass


def check_steps(task_loop):
    """The ids of the verification session's steps."""
    return {s["id"] for s in (task_loop or {}).get("check", []) if isinstance(s, dict) and "id" in s}


def cap_reason(task_loop, rows, step, outcome, target, round_number):
    """Return a cap key when a retry or verification cycle must stop for the person."""
    if not target or target == STOP:
        return None
    current_round = round_number or 1
    if step == "recheck" and outcome == "changes":
        prior = sum(1 for r in rows if r.get("event") == "end" and r.get("step") == "recheck"
                    and r.get("outcome") == "changes" and (r.get("round") or 1) == current_round)
        if prior + 1 >= MAX_RECHECKS:
            return "recheck"
    if step in check_steps(task_loop) and current_round >= MAX_ROUNDS:
        return "rounds"
    return None


def active_round(rows, step, checks=()):
    """Find the most recent start or handoff that established this step's round.
    A check step (in `checks`) verifies the build session's pass, so a work
    step's `end` to stop hands it that round, as status.py watch counts it."""
    check = step in checks
    for row in reversed(rows):
        if type(row.get("round")) is not int:
            continue
        if ((row.get("event") == "end" and row.get("to") == step)
                or (row.get("event") == "start" and row.get("step") == step)
                or (check and row.get("event") == "end" and row.get("to") == "stop"
                    and row.get("step") not in checks)):
            return row["round"]
    return None

def show_stage(label, stage, round_number, status_path):
    """Name the task tab `label` (unless empty) and set the lead's pane label
    to the current stage, `build` or from round 2 `build 2`: a viewer reads it
    as the Herdr pane's or the Rex block's own label."""
    pane_label = stage if round_number <= 1 else f"{stage} {round_number}"
    path = os.path.join(os.path.dirname(status_path), "terminal.json")
    try:
        with open(path, encoding="utf-8") as f:
            ref = json.load(f)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        print(f"status.py: cannot read the task's terminal reference: {e}", file=sys.stderr)
        return
    else:
        try:
            from terminal import backend
            if not isinstance(ref, dict) or not ref.get("tab"):
                raise ValueError("terminal.json needs a tab")
            if not ref.get("launch_id") or ref["launch_id"] != os.environ.get("AF_LAUNCH_ID"):
                raise ValueError("this status update is outside the saved launch")
            if ref["backend"] == "rex":
                backend(ref).show_on_host(ref, label, pane_label)
            elif ref["backend"] == "herdr" and os.environ.get("HERDR_TAB_ID") == ref["tab"]:
                # Use the lead's native connection on the task machine.
                local = {**ref, "machine": "local", "session": os.environ.get("HERDR_SESSION"),
                         "socket": os.environ.get("HERDR_SOCKET_PATH")}
                herdr = backend(local)
                if label:
                    herdr.rename(local, label)
                herdr.label_pane(local, pane_label)
            else:
                raise ValueError("this process is outside the saved terminal")
        except (OSError, ValueError, RuntimeError, KeyError) as e:
            print(f"status.py: cannot update the task tab: {e}", file=sys.stderr)
        return
    tab = os.environ.get("HERDR_TAB_ID")
    if tab and label:
        subprocess.run(["herdr", "tab", "rename", tab, label], capture_output=True)


def now_iso():
    return utc_now()


def launch_time(status_file):
    """When the task's lead was launched: terminal.json's launched_at or mtime,
    else an empty status.jsonl's mtime, or None."""
    folder = os.path.dirname(os.path.abspath(status_file))
    term_path = os.path.join(folder, "terminal.json")
    try:
        with open(term_path, encoding="utf-8") as f:
            ref = json.load(f)
    except (OSError, ValueError):
        ref = None
    if isinstance(ref, dict):
        at = parse_time(ref.get("launched_at"))
        if at is not None:
            return at
        try:
            return os.path.getmtime(term_path)
        except OSError:
            pass
    try:
        st = os.stat(status_file)
        if st.st_size == 0:
            return st.st_mtime
    except OSError:
        pass
    return None


def summarize(lines, stall_minutes, now=None, task_loop=None, task="", launched_at=None, start_minutes=None):
    """One task's state from its status lines."""
    now = time.time() if now is None else now
    rows = []
    timing = Timing(workflow_steps(task_loop), task, launched_at=launched_at)
    for raw in lines:
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
            timing.add(row)
    stage = next((r for r in reversed(rows) if r.get("event") in EVENTS), {})
    beat = next((r for r in reversed(rows) if r.get("event") in BEATS), {})
    start_seconds = None if start_minutes is None else start_minutes * 60
    measured = timing.report(now, stall_minutes * 60, start_seconds=start_seconds)
    since = measured["seconds_since_update"]
    if since is None and launched_at is not None:
        since = max(0, now - launched_at)
    since = None if since is None else round(since / 60, 1)
    stopped = stage.get("event") == "stop" or (stage.get("event") == "end" and stage.get("to") == STOP)
    stopped = stopped and not any(step.state == "running" for step in timing.live.values())
    latest_step = stage.get("step")
    if stopped and isinstance(latest_step, str) and timing.steps.get(latest_step, {}).get("phase") == "check":
        stopped = not any(timing.steps.get(step, {}).get("phase") == "check" for step in timing.live)
    if measured.get("lead_turn") or (timing.live and all(step.actor for step in timing.live.values())):
        stalled = any(alert["reason"] == "stalled" for alert in measured["attention"])
    elif not timing.history and start_seconds is not None and (timing.updated is not None or launched_at is not None):
        stalled = any(alert["reason"] == "silent-start" for alert in measured["attention"])
    else:
        stalled = not stopped and (since is None or since > stall_minutes)
    if timing.cancelled:
        stopped, stalled = True, False
    if timing.held:
        stalled = False
    return {"stage": stage.get("stage"), "step": stage.get("step"), "stage_event": stage.get("event"),
            "round": stage.get("round"), "outcome": stage.get("outcome"), "to": stage.get("to"),
            "done": stage.get("done"), "blocked": stage.get("blocked") or "",
            "last_beat": beat.get("event"), "last_beat_agent": beat.get("agent"), "minutes_since": since,
            "stopped": stopped, "stalled": stalled, **measured}


def ack_path(path):
    """Store acknowledgements beside the private listeners, outside the task archive."""
    directory, key = listeners(Path(path).resolve())
    directory.mkdir(mode=0o700, exist_ok=True)
    if not private(directory):
        raise OSError("event directory must be private and owned by this user")
    return directory / f"ack-{key}.json"


def acknowledged(path):
    saved = read_json(ack_path(path), [])
    if not isinstance(saved, list) or not all(isinstance(i, str) for i in saved):
        raise ValueError(f"invalid alert acknowledgements for {path}")
    return set(saved)


def diff_lines(cwd, base):
    """Total added + deleted lines in `cwd` against origin/<base> (or <base>), or None."""
    if not (cwd and os.path.isdir(cwd)):
        return None
    for ref in (f"origin/{base}", base):
        r = subprocess.run(["git", "-C", cwd, "diff", "--numstat", ref], capture_output=True, text=True)
        if r.returncode == 0:
            total = 0
            for line in r.stdout.splitlines():
                parts = line.split("\t")
                if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                    total += int(parts[0]) + int(parts[1])
            return total
    return None


def _task_clone(status_file):
    term_path = os.path.join(os.path.dirname(os.path.abspath(status_file)), "terminal.json")
    try:
        with open(term_path, encoding="utf-8") as f:
            ref = json.load(f)
        cwd = ref.get("cwd") if isinstance(ref, dict) else None
        return cwd if isinstance(cwd, str) and os.path.isdir(cwd) else None
    except (OSError, ValueError):
        return None


def ack_task(path, alerts):
    """Verify the requested revisions even if a newer event has resolved the alert."""
    with open(path, "rb") as journal:
        fcntl.flock(journal, fcntl.LOCK_EX)
        stat = os.fstat(journal.fileno())
        prefix = f"{stat.st_dev}:{stat.st_ino}:"
        saved = {i for i in acknowledged(path) if i.startswith(prefix)}
        pending = set(alerts) - saved
        if not pending:
            return
        if any(not i.startswith(prefix) for i in pending):
            raise ValueError("alert ID does not belong to this journal generation")
        revisions = {i[len(prefix):].partition(":")[0] for i in pending}
        launched_at = launch_time(path)
        timing = Timing(workflow_steps(load_loop(path)), os.path.basename(os.path.dirname(path)),
                        launched_at=launched_at)

        def collect():
            now = time.time()
            limit = len(timing.pair_runs) - 1 if len(timing.pair_runs) >= 2 else None
            return (prefix + a["alert_id"] for _, a in timing.attention(
                0, now, start_seconds=0, step_seconds=0, budget_seconds=0,
                turn_idle_seconds=0, pair_round_limit=limit))

        if "0" in revisions:
            # An empty journal may have acquired entries since the startup alert.
            # Its new mtime must never exclude those entries during replay.
            timing.launched_at = launched_at or stat.st_mtime
            pending.difference_update(collect())
            timing.launched_at = launched_at
        for record in entries(journal):
            if not pending:
                break
            timing.add(record["entry"])
            if str(timing.revision) in revisions:
                pending.difference_update(collect())
                if not pending:
                    break
        if pending:
            raise ValueError(f"unknown alert ID: {min(pending)}")
        write_json(ack_path(path), sorted(saved.union(alerts)))


def watch_task(path, stall_seconds, ignored, start_seconds=None, step_seconds=None,
               budget_seconds=None, turn_idle_seconds=None, pair_round_limit=None):
    task_loop = load_loop(path)
    if pair_round_limit is None and isinstance(task_loop, dict) and isinstance(task_loop.get("pair_round_limit"), int):
        pair_round_limit = task_loop["pair_round_limit"]
    timing = Timing(workflow_steps(task_loop), os.path.basename(os.path.dirname(path)),
                    launched_at=launch_time(path))
    generation = ""
    last_diff_check = 0.0

    def check_growth():
        nonlocal last_diff_check
        if timing.replan_seen or timing.held or not isinstance(task_loop, dict):
            return
        active = next((s for s in timing.live.values()
                       if s.stage in ("build", "review") and s.state == "running"), None)
        if active is None:
            return
        now_m = time.monotonic()
        if last_diff_check and now_m - last_diff_check < 15:
            return
        last_diff_check = now_m
        limit = task_loop.get("max_lines")
        base = task_loop.get("base")
        if not (isinstance(limit, int) and limit > 0 and isinstance(base, str) and base):
            return
        from gate import size_approved
        if size_approved(os.path.dirname(os.path.abspath(path))):
            return
        changed = diff_lines(_task_clone(path), base)
        if changed is not None and changed > limit:
            append(path, {"time": now_iso(), "event": "replan", "stage": active.stage, "step": active.step,
                          "changed_lines": changed, "max_lines": limit, "evidence": "git diff"})

    def alerts(now):
        """(due, alert) for each alert not yet handled, earliest first."""
        if not timing.history:
            launched = launch_time(path)
            if launched is not None:
                timing.launched_at = launched
        out = []
        for due, alert in timing.attention(stall_seconds, now, start_seconds=start_seconds,
                                           step_seconds=step_seconds, budget_seconds=budget_seconds,
                                           turn_idle_seconds=turn_idle_seconds,
                                           pair_round_limit=pair_round_limit):
            alert["alert_id"] = f"{generation}:{alert['alert_id']}"
            if alert["alert_id"] not in ignored:
                out.append((due, alert))
        return out

    def wake_after():
        now = time.time()
        pending = alerts(now)
        # A writer can exit between appending and notifying the FIFO.
        return min(30, max(0, pending[0][0] - now)) if pending else 30

    cleanup_on_signal()
    with closing(watch(path, after=0, disconnect_fd=sys.stdout.fileno(), wake_after=wake_after)) as stream:
        for event in stream:
            if event["event"] == "subscribed":
                generation = event["generation"]
                ignored.update(acknowledged(path))
            elif event["event"] == "record":
                timing.add(event["entry"])
            elif event["event"] == "checkpoint":
                check_growth()
                now = time.time()
                due = [alert for deadline, alert in alerts(now) if deadline <= now]
                for alert in due:  # one JSON line each
                    print(json.dumps(alert, ensure_ascii=False), flush=True)
                if due:
                    return 0
    return 0


def read_machine(label, repo, saved):
    """Read each task's journal lines and loop steps, the machine clock, and free disk."""
    root = project_root(repo, label)
    if label == LOCAL:
        argv = [sys.executable, "-c", READER, root]
    else:
        from config import machine_target
        argv = ["ssh", "-o", "BatchMode=yes", machine_target(saved, label),
                "python3 -c " + shlex.quote(READER) + " " + shlex.quote(root)]
    out = subprocess.run(argv, capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"{label}: {out.stderr.strip()[:300]}")
    return json.loads(out.stdout or "{}")


def main(argv):
    ap = argparse.ArgumentParser(prog="status.py", description="agent-foreman status files")
    ap.add_argument("command", choices=["dir", "path", "note", "read", "watch", "ack", "hold"])
    ap.add_argument("--project", metavar="OWNER/REPO")
    ap.add_argument("--task")
    ap.add_argument("--machine")
    ap.add_argument("--stall", type=float)
    ap.add_argument("--start-timeout", type=float,
                    help="minutes without a status line after launch before alerting")
    ap.add_argument("--step-alert", type=float,
                    help="minutes a single running step may last before raising step-age")
    ap.add_argument("--task-budget", type=float,
                    help="minutes from launch before raising over-budget")
    ap.add_argument("--turn-idle", type=float,
                    help="minutes after turn-end mid-step before raising idle-after-turn")
    ap.add_argument("--pair-round-limit", type=int,
                    help="maximum pair review rounds before raising round-limit")
    ap.add_argument("--file")
    ap.add_argument("--reason", default="")
    ap.add_argument("--release", action="store_true")
    ap.add_argument("--alert", action="append", default=[], metavar="ID")
    ap.add_argument("--ignore-alert", action="append", default=[], metavar="ID")
    ap.add_argument("--stage")
    ap.add_argument("--step", default="")
    ap.add_argument("--event", choices=EVENTS)
    ap.add_argument("--outcome", help="with --event end: the outcome of the step, one of its next keys")
    ap.add_argument("--round", type=int)
    ap.add_argument("--done", default="")
    ap.add_argument("--blocked", default="")
    args = ap.parse_args(argv)
    if args.command == "ack" and not args.alert:
        ap.error("ack needs --alert ID")
    if args.command != "ack" and args.alert:
        ap.error("--alert requires ack")
    if args.project and not REPO.match(args.project):
        print(f"status.py: --project must look like owner/name, not {args.project!r}", file=sys.stderr)
        return 2

    if args.command in ("dir", "path"):
        if not (args.project and args.task):
            print(f"status.py: {args.command} needs --project and --task", file=sys.stderr)
            return 2
        if not NAME.match(args.task):
            print(f"status.py: --task may hold letters, digits, '.', '_' and '-' only, not {args.task!r}",
                  file=sys.stderr)
            return 2
        locator = dir_for if args.command == "dir" else path_for
        print(locator(args.project, args.task, args.machine))
        return 0

    if args.command == "note":
        path = args.file or os.environ.get("AF_STATUS_FILE")
        if not (path and args.stage and args.event):
            print("status.py: note needs --stage, --event and a status file (--file or AF_STATUS_FILE)",
                  file=sys.stderr)
            return 2
        if args.outcome and args.event != "end":
            print("status.py: --outcome goes with --event end", file=sys.stderr)
            return 2
        if args.event == "end" and not args.done.strip():
            print("status.py: --event end needs --done, the step's evidence: the skills it ran and where their "
                  "record is, such as \"work-breakdown: plan.md 4 rows; cross-check: scenario.md 6 steps\" "
                  "(loop.md, Evidence)", file=sys.stderr)
            return 2
        path = os.path.expanduser(path)
        task_loop = load_loop(path)
        entry, target = None, None
        if task_loop is not None:
            entry, problem = check_note(task_loop, args.stage, args.step)
            if not problem and args.event == "end":
                outcomes = list(entry["next"])
                if entry["actor"] == "foreman" and not args.file:
                    problem = (f"step {entry['id']} is the foreman's, and the foreman writes its end line: write "
                               f"a stop line and report waiting (loop.md, Stop points)")
                elif args.outcome not in outcomes:
                    problem = (f"--event end needs --outcome, one of {', '.join(outcomes)} "
                               f"(step {entry['id']}), not {args.outcome!r}")
                else:
                    target = entry["next"][args.outcome]
            if problem:
                print(f"status.py: {problem}", file=sys.stderr)
                return 2
        step = args.step or (entry or {}).get("id", "")
        prior_rows = list(stage_rows(path))
        round_number = args.round
        if round_number is None and entry is not None:
            round_number = active_round(prior_rows, step, check_steps(task_loop)) or 1
        cap = None
        if task_loop is not None and args.event == "end" and args.outcome:
            cap = cap_reason(task_loop, prior_rows, step, args.outcome, target, round_number)
            if cap:
                target = STOP
        if (entry and args.event == "start" and entry["actor"] == "lead"
                and (args.stage != "plan" or step in ("build", "finalize"))):
            from gate import finding_problems, planning_problems
            problems = finding_problems(os.path.dirname(path))
            if task_loop.get("triage"):
                problems += planning_problems({"task_dir": os.path.dirname(path)}, task_loop["triage"],
                                              prior_rows, max_lines=task_loop.get("max_lines"))
            if problems:
                print(f"status.py: {'; '.join(problems)}", file=sys.stderr)
                return 2
        row = {"time": now_iso(), "stage": args.stage, "step": step,
               "event": args.event, "round": round_number, "done": args.done, "blocked": args.blocked}
        if entry is not None:
            row["actor"] = entry["actor"]
            if entry["actor"] == "lead" and not args.file:
                for key, env in (("agent", "AF_AGENT"), ("launch_id", "AF_LAUNCH_ID")):
                    if os.environ.get(env):
                        row[key] = os.environ[env]
                if args.event == "end":  # the lead runs in its task checkout; the checks judge this commit
                    from launch import head_commit
                    row["head"] = head_commit()
        if args.outcome:
            row.update(outcome=args.outcome, to=target)
            if cap:
                row["cap_reached"] = cap
            if entry and entry["actor"] == "qa" and args.outcome == "script" and target == "verify":
                from gate import sha256_file
                try:
                    row["scenario_sha256"] = sha256_file(os.path.join(os.path.dirname(path), "scenario.md"))
                except FileNotFoundError:
                    row["scenario_sha256"] = None
                except OSError as error:
                    print(f"status.py: cannot record the scenario returned by QA: {error}", file=sys.stderr)
                    return 6
        if entry is not None and args.event in ("start", "end"):
            from gate import record_checks, rejected_evidence
            work_order = {s["id"]: index for index, s in enumerate(task_loop.get("work", []))}
            for previous in rejected_evidence(stage_rows(path)).values():
                source = previous["step"]
                if source == step:
                    continue
                if source in work_order and step in work_order:
                    blocked = work_order[step] > work_order[source]
                else:
                    blocked = previous["retry_target"] == step
                if blocked:
                    print(f"status.py: complete {previous['step']}'s evidence before {step}", file=sys.stderr)
                    return 6
            if args.event == "end":
                if step == "plan-check" and args.outcome == "go":
                    from gate import plan_size_problem
                    size_issue = plan_size_problem(os.path.dirname(os.path.abspath(path)), task_loop)
                    if size_issue:
                        print(f"status.py: plan-check: {size_issue}", file=sys.stderr)
                        return 6
                report = record_checks(task_loop, step, os.path.dirname(os.path.abspath(path)),
                                       os.getcwd(), pending=row)
                if not report["ok"]:
                    missing = "; ".join(item["evidence"] for item in report["checks"] if not item["ok"])
                    append(path, {"event": "progress", "time": row["time"], "stage": args.stage, "step": step,
                                  "actor": entry["actor"], "round": round_number, "retry_target": target,
                                  "refused": missing, "done": f"Evidence needed for {step}: {missing}"})
                    print(f"status.py: {step}: {missing}", file=sys.stderr)
                    return 6
        append(path, row)
        if entry is not None:
            if args.event == "start":
                if not args.file:
                    show_stage(entry.get("label", "").replace("<N>", str(round_number or 1)), args.stage,
                               round_number or 1, path)
                print("now: " + describe(task_loop, entry["id"]))
            elif args.event == "end":
                target_step = step_of(task_loop, target)
                if cap == "recheck":
                    print(f"next: stop: recheck reached the {MAX_RECHECKS}-attempt cap in round {round_number or 1}; "
                          "write a stop line and escalate to the person.")
                elif cap == "rounds":
                    print(f"next: stop: verification reached the {MAX_ROUNDS}-round cap; escalate to the person.")
                elif target == STOP:
                    print("next: stop: no step follows; this is a stop point.")
                elif target_step is not None and target_step["actor"] == "foreman" and not args.file:
                    print("next: " + describe(task_loop, target) + " This step is the foreman's: write a stop "
                          "line and report waiting (loop.md, Stop points); the foreman tells you where to go on.")
                else:
                    print("next: " + describe(task_loop, target))
        return 0

    for flag, value in (("--stall", args.stall), ("--start-timeout", args.start_timeout),
                        ("--step-alert", args.step_alert), ("--task-budget", args.task_budget),
                        ("--turn-idle", args.turn_idle)):
        if value is not None and (not math.isfinite(value) or value <= 0):
            ap.error(f"{flag} must be a finite number of minutes greater than zero")
    if args.pair_round_limit is not None and args.pair_round_limit <= 0:
        ap.error("--pair-round-limit must be a positive whole number")
    if args.command == "hold":
        if not args.release and not args.reason.strip():
            ap.error("hold needs --reason TEXT (or --release)")
        if args.file:
            target_path = os.path.expanduser(args.file)
            entry = {"time": now_iso(), "event": "unhold" if args.release else "hold"}
            if not args.release:
                entry["reason"] = args.reason.strip()
            append(target_path, entry)
            print(json.dumps(entry, ensure_ascii=False))
            return 0
        if not (args.project and args.task):
            ap.error("hold needs --file or (--project and --task)")
        import project_watch
        return project_watch.main(args)
    if args.command in ("watch", "ack"):
        if args.project and not args.file:
            if (Path(__file__).resolve().parents[1] / "bundle.json").is_file():
                ap.error("use the foreman installation for --project, or --file in a task bundle")
            import project_watch
            return project_watch.main(args)
        if not args.file or args.project:
            ap.error(f"{args.command} needs either --file or --project")
        if args.command == "watch" and args.stall is None:
            ap.error("watch --file needs --stall")
        path = os.path.realpath(os.path.expanduser(args.file))
        try:
            if args.command == "ack":
                ack_task(path, args.alert)
                return 0
            start_minutes = args.start_timeout if args.start_timeout is not None else DEFAULT_START_MINUTES
            return watch_task(
                path, args.stall * 60, set(args.ignore_alert),
                start_seconds=start_minutes * 60,
                step_seconds=None if args.step_alert is None else args.step_alert * 60,
                budget_seconds=None if args.task_budget is None else args.task_budget * 60,
                turn_idle_seconds=None if args.turn_idle is None else args.turn_idle * 60,
                pair_round_limit=args.pair_round_limit,
            )
        except (OSError, ValueError) as error:
            print(f"status.py: {error}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            return 130

    if not args.project:
        print("status.py: read needs --project", file=sys.stderr)
        return 2
    from config import project_machines, load
    cfg = load(args.project)
    stall = args.stall if args.stall is not None else cfg["ops"]["stall_minutes"]
    start_minutes = args.start_timeout if args.start_timeout is not None else cfg["ops"]["start_minutes"]
    machines = [args.machine] if args.machine else list(cfg.get("machines", {}))
    saved = project_machines(cfg=cfg, machine=args.machine) if any(m != LOCAL for m in machines) else {}
    floor = cfg["ops"]["disk_min_free_gb"]
    report, disk, failed = {}, {}, []
    for label in machines:
        try:
            found = read_machine(label, args.project, saved)
        except (ValueError, RuntimeError) as e:
            failed.append(str(e))
            continue
        disk[label] = {"free_gb": found["free_gb"], "low": found["free_gb"] < floor}
        for task, records in found["tasks"].items():
            launched = records.get("launched_at")
            if isinstance(launched, str):
                launched = parse_time(launched)
            elif not isinstance(launched, (int, float)) or isinstance(launched, bool):
                launched = None
            report[task] = {"machine": label, **summarize(records["lines"], stall, found["now"], records["loop"],
                                                          task, launched_at=launched, start_minutes=start_minutes)}
    print(json.dumps({"stall_minutes": stall, "start_minutes": start_minutes, "tasks": report, "disk": disk,
                      "unreadable": failed}, indent=2, ensure_ascii=False))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

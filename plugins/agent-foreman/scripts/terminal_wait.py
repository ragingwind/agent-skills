#!/usr/bin/env python3
"""Task-machine side of terminal.py. Replay one launch's journal, then wait on its FIFO."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys

import events


def update(state, row, previous_turn=None):
    """Apply a record for this launch. True means the waiter saw a new event."""
    event = row.get("event")
    turn = row.get("turn_id")
    phase = state["state"]
    active = phase in ("working", "blocked")
    matches = not turn or not state.get("turn_id") or turn == state["turn_id"]
    if phase == "exited" or (turn and turn == previous_turn):
        return False
    if event == "process-exit":
        state.pop("reply", None)
        state.update(state="exited", exit_code=row.get("exit_code"))
    elif event == "session-start":
        state["session_started"] = True
        if phase == "starting":
            state["state"] = "ready"
    elif event == "turn-start":
        if (turn and turn == state.get("turn_id")) or (active and not turn):
            return False
        state.pop("reply", None)
        state.update(state="working", turn_id=turn)
    elif event in ("input-needed", "permission-requested", "blocked-command") and active and matches:
        state["state"] = "blocked"
        if event == "blocked-command":
            if row.get("blocked"):
                state["blocked"] = row["blocked"]
            if row.get("pattern"):
                state["pattern"] = row["pattern"]
    elif event == "turn-end" and active and matches:
        message = row.get("reply")
        state.update(state="reply", reply=message if isinstance(message, str) else None)
    else:
        return False
    if row.get("session_id"):
        state["conversation_id"] = row["session_id"]
    return event != "session-start" or phase == "starting"


def observe(path, launch, cursor, generation, until, timeout, initial, after=0, previous_turn=None):
    state = {"state": initial}
    last_change = cursor
    done = False
    with closing(events.watch(path, cursor, timeout, sys.stdout.fileno(),
                              generation, wake_after=lambda: None)) as stream:
        for item in stream:
            event = item["event"]
            if event == "subscribed":
                state["generation"] = item["generation"]
            # A wait ends at the first record that finishes it: a later turn in
            # the same read belongs to another sender. A snapshot reads to the end.
            if event == "record" and not done and item["entry"].get("launch_id") == launch:
                if update(state, item["entry"], previous_turn):
                    last_change = item["offset"]
                    finished = state["state"] in (until, "blocked", "exited") or (until == "ready" and state["state"] == "reply")
                    if until != "snapshot" and finished and last_change > after:
                        done = True
                        state["offset"] = last_change
            if event == "checkpoint":
                if done:
                    return state
                state["offset"] = item["offset"]
                if until == "snapshot":
                    return state
            if event == "timeout":
                return {**state, "state": "timeout"}
    raise ConnectionError("journal subscription ended")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("snapshot", "ready", "reply", "run", "save-ref"))
    parser.add_argument("folder")
    parser.add_argument("launch")
    parser.add_argument("--cursor", type=int, default=0)
    parser.add_argument("--generation")
    parser.add_argument("--previous-turn")
    parser.add_argument("--after", type=int, default=0)
    parser.add_argument("--timeout", type=float, default=3600)
    parser.add_argument("--initial", choices=("starting", "submitted"), default="starting")
    argv = sys.argv[1:]
    sep = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:sep])
    folder = Path(args.folder).expanduser()
    journal = folder / "status.jsonl"
    if args.operation == "save-ref":
        from launch import write_atomic
        ref = json.load(sys.stdin)
        write_atomic(str(folder / "terminal.json"), json.dumps(ref) + "\n")
        return 0
    if args.operation == "run":
        code = 1
        try:
            code = subprocess.call(argv[sep + 1:])
        finally:
            events.append(journal, {"event": "process-exit", "launch_id": args.launch, "exit_code": code})
        return code
    result = observe(journal, args.launch, args.cursor, args.generation, args.operation,
                     args.timeout, args.initial, args.after, args.previous_turn)
    print(json.dumps(result), flush=True)
    return 0


if __name__ == "__main__":
    events.cleanup_on_signal()
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(str(error))

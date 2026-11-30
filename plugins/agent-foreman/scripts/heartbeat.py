#!/usr/bin/env python3
"""Record agent lifecycle events in the task's status journal.

The bundle's hooks write when launch.py supplied AF_STATUS_FILE. Tool
heartbeats are limited to one per minute. Session, turn, and input events
are recorded as the agent reports them. The hook returns without stdout
and logging errors never stop the agent's turn.
"""
import json
import os
import sys
import time

from events import append

QUIET_SECONDS = 60
EVENTS = {"post": "heartbeat", "stop": "turn-end", "start": "session-start",
          "prompt": "turn-start", "permission": "permission-requested", "input": "input-needed"}


def line(event, data):
    entry = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": event,
             "agent": os.environ.get("AF_AGENT", ""), "tool": data.get("tool_name")}
    for key in ("session_id", "turn_id"):
        if isinstance(data.get(key), str):
            entry[key] = data[key]
    if launch_id := os.environ.get("AF_LAUNCH_ID"):
        entry["launch_id"] = launch_id
    return entry


def main(argv):
    if not os.environ.get("AF_STATUS_FILE"):
        return 0
    path = os.path.expanduser(os.environ["AF_STATUS_FILE"])
    try:
        data = json.load(sys.stdin)
    except ValueError:
        data = {}
    kind = argv[0] if argv else "post"
    if kind == "post" and os.path.exists(path) and time.time() - os.path.getmtime(path) < QUIET_SECONDS:
        return 0
    if kind in EVENTS:
        append(path, line(EVENTS[kind], data))
    return 0


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception:  # a heartbeat must never break the agent
        pass
    sys.exit(0)

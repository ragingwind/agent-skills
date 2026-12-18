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

from common import utc_now
from events import append
from timing import parse_time

QUIET_SECONDS = 60
HEARTBEAT_LOOKBACK_BYTES = 64 * 1024
EVENTS = {"post": "heartbeat", "stop": "turn-end", "start": "session-start",
          "prompt": "turn-start", "permission": "permission-requested", "input": "input-needed"}


def line(event, data):
    entry = {"time": utc_now(), "event": event,
             "agent": os.environ.get("AF_AGENT", ""), "tool": data.get("tool_name")}
    for key in ("session_id", "turn_id"):
        if isinstance(data.get(key), str):
            entry[key] = data[key]
    if launch_id := os.environ.get("AF_LAUNCH_ID"):
        entry["launch_id"] = launch_id
    if event == "permission-requested" and os.environ.get("AF_HEADLESS") == "1":
        entry["headless"] = True
    if event == "turn-end" and os.environ.get("AF_TERMINAL_REPLIES") == "1":
        message = data.get("last_assistant_message")
        if isinstance(message, str):
            entry["reply"] = message
    return entry


def recent_heartbeat(path, entry):
    now = time.time()
    try:
        if now - os.path.getmtime(path) >= QUIET_SECONDS:
            return False
        with open(path, "rb") as journal:
            size = journal.seek(0, os.SEEK_END)
            journal.seek(max(0, size - HEARTBEAT_LOOKBACK_BYTES))
            recent = journal.read().splitlines()
    except FileNotFoundError:
        return False
    identity = "launch_id" if entry.get("launch_id") else "agent"
    for raw in reversed(recent):
        try:
            row = json.loads(raw)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(row, dict) or row.get("event") != "heartbeat" or row.get(identity) != entry[identity]:
            continue
        at = parse_time(row.get("time"))
        if at is not None:
            return 0 <= now - at < QUIET_SECONDS
    return False


def main(argv):
    if not os.environ.get("AF_STATUS_FILE"):
        return 0
    path = os.path.expanduser(os.environ["AF_STATUS_FILE"])
    try:
        data = json.load(sys.stdin)
    except ValueError:
        data = {}
    kind = argv[0] if argv else "post"
    if kind in EVENTS:
        entry = line(EVENTS[kind], data)
        if kind != "post" or not recent_heartbeat(path, entry):
            append(path, entry)
    return 0


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception:  # a heartbeat must never break the agent
        pass
    sys.exit(0)

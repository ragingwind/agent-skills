#!/usr/bin/env python3
"""The foreman's place across sessions, kept by the plugin's hooks
(hooks/hooks.json), so a foreman started again picks up where the last one
of the project stopped.

  stop   (Stop hook, at the end of each turn) records where the foreman's
         conversation is: its session id, transcript, folder and time, in
         <state>/foreman/<owner>-<repo>.json. The project is the folder the
         session started in (CLAUDE_PROJECT_DIR), not where the turn ended. A session that never finishes a
         turn records nothing, so it does not hide the one before it. The
         first turn's end of each session also adds it to the project's
         registry, <owner>-<repo>.sessions.jsonl beside it, which usage.py
         reads to collect every foreman session's token use.
  start  (SessionStart hook, a new session only) adds the earlier foreman
         session's last exchanges to the new one, oldest first, and the path
         of its whole conversation; it names the session `foreman <project>`
         when it has no name.

Both read the hook's JSON on stdin and act only in a session started with
`claude --agent agent-foreman`, never in a subagent inside it. The project is
the `owner/repo` of the folder's git origin; outside a checkout, the folder.

Usage:
  guard  (PreToolUse hook) refuses a tool call that touches the project's
         work record (work.json), or the ledger.md and issue-graph.json it
         replaced, outside work.py. Exit 2 with the reason on stderr.
  stop   also runs the local part of `work.py check` for each project with a
         work record and blocks the turn's end once with what is off the
         DAG; with `stop_hook_active` set it lets the turn end.
  codex-guard is guard for the Codex Foreman (AF_FOREMAN_CHECKOUT).
  codex  (the Codex Foreman's SessionStart and Stop hooks) records its
         session in <state>/foreman/codex/ and adds it to the registry.

Usage:
  session.py stop|start|guard|codex|codex-guard < hook-input.json
"""
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from adapters.codex import native_id
from config import state_dir, write_json

RECORDS = re.compile(r"(?:work\.json|ledger\.md|issue-graph\.json)(?!\.migrated)")

AGENT = {"agent-foreman", "agent-foreman:agent-foreman"}  # as a plugin agent, with the plugin's name first
CONTEXT_MAX = 9000  # Claude Code moves a hook's added context over 10,000 characters to a file
MESSAGE_MAX = 1500
SKIP = ("<task-notification", "<command-", "<local-command", "<system-reminder", "[Request interrupted",
        "This session is being continued from a previous conversation")  # notices, not the person


def project(cwd):
    r = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"], capture_output=True, text=True)
    m = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?/?$", r.stdout.strip()) if r.returncode == 0 else None
    return m.group(1) if m else os.path.abspath(cwd)


def record_path(name):
    return os.path.join(state_dir(), "foreman", name.strip("/").replace("/", "-") + ".json")


def registry_path(name):
    """Every foreman session of the project, one JSON line each; usage.py reads it."""
    return os.path.join(state_dir(), "foreman", name.strip("/").replace("/", "-") + ".sessions.jsonl")


def register(name, entry):
    """Add a session to the project's registry unless it is there. The hook
    only appends a line; usage.py reads the transcripts later."""
    path = registry_path(name)
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    known = json.loads(line)
                except ValueError:
                    continue
                if isinstance(known, dict) and known.get("session") == entry["session"] \
                        and known.get("harness") == entry["harness"]:
                    return
    except FileNotFoundError:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def codex_record_path(cwd):
    key = hashlib.sha256(os.fsencode(os.path.realpath(cwd))).hexdigest()
    return os.path.join(state_dir(), "foreman", "codex", f"{key}.json")


def record_codex(data):
    root = os.environ.get("AF_FOREMAN_CHECKOUT")
    cwd = data.get("cwd")
    session = native_id(data.get("session_id"))
    transcript = data.get("transcript_path")
    if (root and isinstance(cwd, str) and os.path.realpath(cwd) == root
            and session and isinstance(transcript, str) and os.path.isabs(transcript)):
        write_json(codex_record_path(root), {"session": session, "transcript": transcript, "cwd": root})
        register(project(root), {"session": session, "transcript": transcript, "harness": "codex", "cwd": root,
                                 "at": now()})
    return 0


def person_text(entry):
    """What the person typed, or None for tool results, notices and meta lines."""
    if entry.get("isMeta"):
        return None
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, list):
        content = "\n".join(b.get("text", "") for b in content if b.get("type") == "text")
    text = (content or "").strip()
    return None if not text or text.startswith(SKIP) else text


def exchanges(transcript):
    """[(person, foreman's last answer)] per turn, from a transcript file."""
    turns = []
    with open(transcript, encoding="utf-8") as f:
        for line in f:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:  # a line cut off by the session's end
                continue
            if entry.get("isSidechain") or entry.get("type") not in ("user", "assistant"):
                continue
            if entry["type"] == "user":
                text = person_text(entry)
                if text:
                    turns.append([text, ""])
            elif turns:
                text = "\n".join(b.get("text", "") for b in (entry.get("message") or {}).get("content") or []
                                 if b.get("type") == "text").strip()
                if text:
                    turns[-1][1] = text
    return turns


def cut(text):
    return text if len(text) <= MESSAGE_MAX else text[:MESSAGE_MAX] + " [...]"


def context(saved, name):
    head = (f"agent-foreman: the earlier foreman session of {name} (session {saved['session']}, last turn "
            f"{saved['at']}, in {saved['cwd']}) has ended. Its last exchanges follow, oldest first; the whole "
            f"conversation is {saved['transcript']}. Follow the skill's \"Resume\" before the person's request.")
    lines, size = [], len(head)
    for person, foreman in reversed(exchanges(saved["transcript"])):
        part = f"\n\n[person] {cut(person)}" + (f"\n\n[foreman] {cut(foreman)}" if foreman else "")
        if size + len(part) > CONTEXT_MAX:
            break
        lines.insert(0, part)
        size += len(part)
    return head + "".join(lines)


def guarded(tool_input):
    """Why a tool call that writes or reads the work record by hand is refused, or None."""
    text = json.dumps(tool_input)
    projects = os.path.join(state_dir(), "projects")
    roots = {projects, projects.replace(os.path.expanduser("~"), "~", 1)}
    if any(root in text for root in roots) and RECORDS.search(text) and "work.py" not in text:
        return ("the work record changes only through work.py (show, read, update, record, link, claim, "
                "adopt); ledger.md and issue-graph.json are replaced by it (work.py migrate)")
    return None


def off_the_dag():
    """[(repo, violation)] from the local work.py check of every project with a work record."""
    import config
    import work
    found = []
    for path in sorted(Path(state_dir(), "projects").glob("*/work.json")):
        try:
            doc = config.read_json(str(path))
            batch = config.load(doc["repo"]).get("ops", {}).get("batch")
            found += [(doc["repo"], v) for v in work.violations(doc, batch, False)]
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("stop", "start", "codex", "guard", "codex-guard"):
        print(__doc__, file=sys.stderr)
        return 2
    data = json.load(sys.stdin)
    if sys.argv[1] == "codex":
        return record_codex(data)
    if sys.argv[1] == "codex-guard":
        reason = guarded(data.get("tool_input")) if os.environ.get("AF_FOREMAN_CHECKOUT") else None
        if reason:
            print(reason, file=sys.stderr)
            return 2
        return 0
    if data.get("agent_type") not in AGENT or data.get("agent_id"):
        return 0
    if sys.argv[1] == "guard":
        reason = guarded(data.get("tool_input"))
        if reason:
            print(reason, file=sys.stderr)
            return 2
        return 0
    # The folder the session started in: the foreman may end a turn after a `cd` elsewhere.
    cwd = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
    name = project(cwd)
    path = record_path(name)
    if sys.argv[1] == "stop":
        entry = {"session": data["session_id"], "transcript": data["transcript_path"], "cwd": cwd, "at": now()}
        write_json(path, entry)
        register(name, {"session": entry["session"], "transcript": entry["transcript"], "harness": "claude",
                        "cwd": cwd, "at": entry["at"]})
        if data.get("stop_hook_active"):
            return 0
        found = off_the_dag()
        if found:
            lines = [f"{repo} {v['id']}: {v['problem']} — {v['fix']}" for repo, v in found]
            print(json.dumps({"decision": "block",
                              "reason": "Work is off the DAG (work.py check). Fix these, or tell the person why "
                                        "they stay:\n" + "\n".join(lines)}, ensure_ascii=False))
        return 0
    if data.get("source") != "startup":
        return 0
    out = {"hookEventName": "SessionStart"}
    if not data.get("session_title"):
        out["sessionTitle"] = f"foreman {name}"
    try:
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
    except FileNotFoundError:
        saved = None
    if saved and saved["session"] != data["session_id"] and os.path.isfile(saved["transcript"]):
        out["additionalContext"] = context(saved, name)
    if len(out) > 1:
        print(json.dumps({"hookSpecificOutput": out}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

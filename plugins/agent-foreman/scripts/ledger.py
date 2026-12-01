#!/usr/bin/env python3
"""Read and update the task table in a project's Markdown ledger."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

from config import REPO, ledger_path


COLUMNS = (
    ("task", "Task"), ("difficulty", "Difficulty"), ("pr", "PR"),
    ("machine", "Machine"), ("tab", "Tab"), ("pane", "Pane"),
    ("profile", "Profile"), ("model", "Model shown"), ("session", "Session"),
    ("clone", "Clone"), ("task_folder", "Task folder"), ("gate_hash", "Gate hash"),
    ("stage_step", "Stage · step"), ("round", "Round"), ("state", "State"),
    ("waits_on", "Waits on"), ("next_action", "Next action"),
)
FIELDS = tuple(key for key, _ in COLUMNS)
HEADERS = [label for _, label in COLUMNS]
TASK_ID = re.compile(r"[A-Za-z0-9_.-]+")
TASKS_HEADING = "## Tasks"


def table_line(values):
    return "| " + " | ".join(value.replace("|", r"\|") for value in values) + " |"


def cells(line):
    line = line.strip()
    if not (line.startswith("|") and line.endswith("|")):
        return []
    return [cell.strip().replace(r"\|", "|") for cell in re.split(r"(?<!\\)\|", line[1:-1])]


def task_table(lines):
    headings = [i for i, line in enumerate(lines) if line.rstrip() == TASKS_HEADING]
    if len(headings) != 1:
        raise ValueError("expected exactly one ## Tasks section")
    start = headings[0] + 1
    while start < len(lines) and not lines[start].strip():
        start += 1
    if start + 1 >= len(lines) or cells(lines[start]) != HEADERS:
        raise ValueError(f"line {start + 1}: expected task columns {table_line(HEADERS)}")
    separator = cells(lines[start + 1])
    if len(separator) != len(FIELDS) or not all(re.fullmatch(r":?-{3,}:?", cell) for cell in separator):
        raise ValueError(f"line {start + 2}: invalid task table separator")

    rows = {}
    end = start + 2
    while end < len(lines) and lines[end].lstrip().startswith("|"):
        values = cells(lines[end])
        if len(values) != len(FIELDS) or not TASK_ID.fullmatch(values[0]):
            raise ValueError(f"line {end + 1}: expected a task ID and {len(FIELDS)} columns")
        if values[0] in rows:
            raise ValueError(f"line {end + 1}: duplicate task {values[0]!r}")
        rows[values[0]] = (end, dict(zip(FIELDS, values)))
        end += 1
    return end, rows


def read_ledger(path):
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None


def initialize(text, repo, newline):
    if text is None:
        text = newline.join((f"# Ledger: {repo}", "", "## Waiting on the person", "")) + newline
    if any(line.rstrip() == TASKS_HEADING for line in text.splitlines()):
        task_table(text.splitlines())
        return text
    if text and not text.endswith(newline):
        text += newline
    if text and not text.endswith(newline * 2):
        text += newline
    return text + newline.join((TASKS_HEADING, "", table_line(HEADERS), table_line(["---"] * len(FIELDS)), ""))


def replace_ledger(path, original, text):
    if original == text:
        return
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".ledger-", suffix=".md")
    try:
        with os.fdopen(fd, "wb") as output:
            if original is not None:
                os.fchmod(output.fileno(), stat.S_IMODE(path.stat().st_mode))
            output.write(text.encode("utf-8"))
        if read_ledger(path) != original:
            raise ValueError("ledger changed during the update; retry")
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def parse_patch(raw):
    patch = json.loads(raw)
    if not isinstance(patch, dict) or not patch:
        raise ValueError("--data must be a nonempty JSON object")
    unknown = patch.keys() - set(FIELDS[1:])
    if unknown:
        raise ValueError(f"unknown task fields: {', '.join(sorted(unknown))}")
    for key, value in patch.items():
        if value is None:
            patch[key] = ""
        elif key == "round" and type(value) is int:
            patch[key] = str(value)
        elif not isinstance(value, str) or any(ord(c) < 32 or c in "\x7f\x85\u2028\u2029" for c in value):
            raise ValueError(f"{key}: expected single-line text or null")
        else:
            patch[key] = value.strip()
    return patch


def update(path, repo, command, task, patch):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        original = read_ledger(path)
        newline = "\r\n" if original and "\r\n" in original else "\n"
        if command == "init":
            replace_ledger(path, original, initialize(original, repo, newline))
            return {"path": str(path)}
        if original is None:
            raise ValueError("ledger is missing; run init first")
        lines = original.splitlines(keepends=True)
        end, rows = task_table(lines)
        previous = rows.get(task)
        if command == "remove":
            if previous is None:
                return None
            index, row = previous
            del lines[index]
        else:
            index, row = previous if previous is not None else (end, dict.fromkeys(FIELDS, ""))
            row.update(task=task, **patch)
            if not lines[index - 1].endswith(("\n", "\r")):
                lines[index - 1] += newline
            rendered = table_line(row[key] for key in FIELDS) + newline
            lines[index:index + (1 if previous is not None else 0)] = [rendered]
        replace_ledger(path, original, "".join(lines))
        return row


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, epilog="Task fields: " + ", ".join(FIELDS[1:]))
    ap.add_argument("command", choices=("init", "read", "upsert", "remove"))
    ap.add_argument("--project", required=True, metavar="OWNER/REPO")
    ap.add_argument("--task", help="task ID")
    ap.add_argument("--data", help="JSON object containing the fields to update")
    args = ap.parse_args(argv)
    if not REPO.fullmatch(args.project):
        ap.error("--project must look like owner/name")
    if args.command in ("upsert", "remove") and args.task is None:
        ap.error(f"{args.command} needs --task")
    if args.task is not None and (args.command == "init" or not TASK_ID.fullmatch(args.task)):
        ap.error("--task must be a task ID and is accepted by read, upsert, and remove")
    if (args.command == "upsert") != (args.data is not None):
        ap.error("--data is required for upsert and only accepted by upsert")

    path = Path(ledger_path(args.project))
    try:
        if args.command == "read":
            text = read_ledger(path)
            if text is None:
                raise ValueError("ledger is missing; run init first")
            _, rows = task_table(text.splitlines())
            result = rows.get(args.task, (None, None))[1] if args.task else [row for _, row in rows.values()]
        else:
            patch = parse_patch(args.data) if args.command == "upsert" else None
            result = update(path, args.project, args.command, args.task, patch)
    except (ValueError, OSError) as error:
        print(f"ledger.py: {path}: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

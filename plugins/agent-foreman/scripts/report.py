#!/usr/bin/env python3
"""The project's status as data: what is open now, what changed since the last
report, and which pull requests need work from a lead.

Usage:
  report.py --project OWNER/REPO [--save]
  report.py --project OWNER/REPO --problems

Prints {"at", "previous_at", "pulls", "tasks", "changes", "problems"}.
`pulls` are your open pull requests on GitHub and those that were open in the
last saved report. `tasks` are the active and verifying items of the work
record, with the state of a local lead. `changes` lists {"kind", "id",
"field", "before", "after"} against the last saved report; it is null when
none is saved. `problems` are open pull requests with a conflict or a failed
check, each with the task that owns it (null: nobody does).

--save makes this the report the next one is compared with, and logs one
`status-report` event. Use it only for a report you send. --problems prints
only that list. Exit code 1 = GitHub or a record could not be read; nothing
is saved then.
"""
import argparse
import json
import os
import subprocess
import sys

import log
import work
from common import REPO, project_dir, read_json, utc_now, write_json

FIELDS = "number,title,url,state,isDraft,headRefOid,baseRefName,mergeable,statusCheckRollup"
FAILED = {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}
GH_SECONDS = 60


def report_path(repo):
    return os.path.join(project_dir(repo), "report.json")


def gh(*args):
    out = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=GH_SECONDS)
    if out.returncode:
        raise RuntimeError(out.stderr.strip()[-300:] or f"gh exit {out.returncode}")
    return json.loads(out.stdout)


def checks_of(rollup):
    count = {"passed": 0, "failed": 0, "running": 0}
    for check in rollup or []:
        # A check run has status and conclusion; a commit status has only state.
        result = check.get("conclusion") or check.get("state") or ""
        if result in FAILED:
            count["failed"] += 1
        elif result in ("SUCCESS", "NEUTRAL", "SKIPPED"):
            count["passed"] += 1
        else:
            count["running"] += 1
    return count


def pull_of(row):
    # GitHub works out `mergeable` after a push or a merge and says UNKNOWN until then.
    conflict = {"CONFLICTING": True, "MERGEABLE": False}.get(row.get("mergeable"))
    return {"title": row["title"], "url": row["url"], "state": row["state"], "draft": row["isDraft"],
            "head": row["headRefOid"], "base": row["baseRefName"], "conflict": conflict,
            "checks": checks_of(row.get("statusCheckRollup"))}


def pulls(repo, before=()):
    rows = gh("pr", "list", "--repo", repo, "--author", "@me", "--state", "open", "--limit", "200", "--json", FIELDS)
    found = {str(row["number"]): pull_of(row) for row in rows}
    for number in before:
        if number not in found:  # merged or closed since the last report
            found[number] = pull_of(gh("pr", "view", number, "--repo", repo, "--json", FIELDS))
    return found


def lead_of(item):
    """`working`, `idle` or `held: <reason>` from a local lead's journal; None when it is not here."""
    run = item.get("run") or {}
    if run.get("machine") != "local" or not run.get("task_folder"):
        return None
    turn, held = None, None
    try:
        with open(os.path.join(os.path.expanduser(run["task_folder"]), "status.jsonl"), encoding="utf-8") as f:
            for raw in f:
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                event = row.get("event")
                if event in ("hold", "unhold"):
                    held = f"held: {row.get('reason') or ''}".rstrip(": ") if event == "hold" else None
                elif event in ("turn-start", "turn-end") and row.get("agent") == item["id"]:
                    turn = "working" if event == "turn-start" else "idle"
    except OSError:
        return None
    return "working" if turn == "working" else held or turn


def owners(doc):
    """The task of each pull request: `run.pr`, or `run.prs` when a task has several."""
    found = {}
    for item in doc["items"]:
        run = item.get("run") or {}
        for number in [run.get("pr"), *(run.get("prs") or [])]:
            if number and (str(number) not in found or item["state"] != "done"):
                found[str(number)] = item["id"]
    return found


def problems_of(found, owner):
    result = []
    for number, pull in found.items():
        if pull["state"] != "OPEN":
            continue
        reasons = [reason for reason, true in (("conflict", pull["conflict"]), ("checks-failed", pull["checks"]["failed"])) if true]
        result += [{"pr": int(number), "reason": reason, "task": owner.get(number), "head": pull["head"],
                    "base": pull["base"], "url": pull["url"]} for reason in reasons]
    return result


def changes_of(before, now):
    result = []
    for kind in ("pulls", "tasks"):
        old, new = before.get(kind, {}), now[kind]
        for key in [*new, *(k for k in old if k not in new)]:
            if key not in old or key not in new:
                result.append({"kind": kind, "id": key, "field": None,
                               "before": "listed" if key in old else None, "after": "listed" if key in new else None})
                continue
            for field, value in new[key].items():
                last = old[key].get(field)
                if value != last and not (field == "conflict" and value is None):
                    result.append({"kind": kind, "id": key, "field": field, "before": last, "after": value})
    return result


def build(repo):
    before = read_json(report_path(repo), None) or {}
    doc = work.load(repo)
    still_open = [n for n, p in before.get("pulls", {}).items() if p["state"] == "OPEN"]
    found = pulls(repo, still_open)
    for number, pull in found.items():
        last = before.get("pulls", {}).get(number)
        if pull["conflict"] is None and last and last["head"] == pull["head"]:
            pull["conflict"] = last["conflict"]
    owner = owners(doc)
    for number, pull in found.items():
        pull["task"] = owner.get(number)
    tasks = {item["id"]: {"state": item["state"], "lead": lead_of(item), "waits_on": item.get("waits_on"),
                          "next_action": item.get("next_action")}
             for item in doc["items"] if item["state"] in ("active", "verifying")}
    now = {"at": utc_now(), "previous_at": before.get("at"), "pulls": found, "tasks": tasks}
    now["changes"] = changes_of(before, now) if before else None
    now["problems"] = problems_of(found, owner)
    return now


def main(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project", required=True, metavar="OWNER/REPO")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--save", action="store_true")
    mode.add_argument("--problems", action="store_true")
    args = p.parse_args(argv)
    if not REPO.fullmatch(args.project):
        p.error("--project must be OWNER/REPO")
    try:
        if args.problems:
            result = problems_of(pulls(args.project), owners(work.load(args.project)))
        else:
            result = build(args.project)
            if args.save:
                write_json(report_path(args.project), {k: result[k] for k in ("at", "pulls", "tasks")})
                log.add(args.project, "status-report", data={"changes": len(result["changes"] or [])})
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"report.py: {exc or type(exc).__name__}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

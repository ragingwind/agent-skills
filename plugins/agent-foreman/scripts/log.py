#!/usr/bin/env python3
"""The project's log: every event, instruction, report and decision, one
JSON line each, appended and never rewritten.

Usage:
  log.py add --project OWNER/REPO --event EVENT [--task TASK] [--text TEXT] [--data JSON]
  log.py tail --project OWNER/REPO [-n N] [--event EVENT] [--task TASK]
  log.py usage --project OWNER/REPO [--by hour|turn]
  log.py pending-testers --project OWNER/REPO [--task TASK]
  log.py deferred --project OWNER/REPO --task TASK
  log.py compare plan-check --project OWNER/REPO --task TASK --file STATUS.jsonl|-
  log.py compare merge-gate --project OWNER/REPO --task TASK --head SHA
  log.py compare deferral --project OWNER/REPO --task TASK --file DEFERRED.md|-

`deferred` prints the task's approved should-fix deferrals from its
`deferral` events ({"answer", "finding", "reason"}) as `reviews/deferred.md`
holds them; the log is their record and the file is written from it.

`compare` checks a record the lead can write against this log, which it
cannot. It prints {"check", "ok", "reason"} and exits 1 on a mismatch:
  plan-check  the last plan-check `end` line in the task's status.jsonl and
              the last plan-check event both say `go` for the same round
  merge-gate  a passing merge-gate event names the merged head
  deferral    reviews/deferred.md is what `deferred` prints

Events are free words such as `brief`, `launch`, `prompt`, `report`,
`decision`, `difficulty`, `gate`, `merge`, `cleanup`, `stall`. Put no secret
value in --text or --data. Exit code 2 = bad arguments
or an unreadable file.
"""
import argparse
import fcntl
import json
import os
import sys
import time

from common import REPO, log_path, project_dir, utc_now
from timing import delta, parse_time


def add(repo, event, task="", text="", data=None):
    row = {"time": utc_now(), "event": event, "task": task,
           "text": text, "data": data or {}}
    path = log_path(repo)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        if event == "status-report":
            fcntl.flock(f, fcntl.LOCK_EX)
            row["time"] = utc_now()
            previous = tail(repo, 1, event="status-report")
            last = previous[-1].get("time") if previous else None
            row["data"] = {**(data if isinstance(data, dict) else {}), "previous_at": last,
                           "seconds_since_previous": delta(parse_time(row["time"]), parse_time(last))}
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def project_events(repo, event=None, task=None):
    path = log_path(repo)
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for raw in f:
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict) and (event is None or row.get("event") == event) and (task is None or row.get("task") == task):
                yield row


def tail(repo, n=30, event=None, task=None):
    rows = list(project_events(repo, event, task))
    return rows[-n:]


def pending_testers(repo, task=None):
    """Fold staging handoffs over the entire journal, including archived Builder tasks."""
    handoffs = {}
    seen_heads = {}
    seen_starts = set()
    task_pr = {}
    for row in project_events(repo, task=task):
        event, data = row.get("event"), row.get("data")
        if event not in ("tester-handoff", "tester-start", "tester-result") or not isinstance(data, dict):
            continue
        # A start or result without `pr` belongs to the PR its task handed off.
        pr = str(data.get("pr") or (event != "tester-handoff" and task_pr.get(row.get("task")))
                 or row.get("task") or "")
        if event == "tester-handoff" and row.get("task"):
            task_pr[row["task"]] = pr
        environment = data.get("environment") or ""
        head = data.get("pr_head") or data.get("head")
        if not pr or not isinstance(environment, str) or (head is not None and not isinstance(head, str)):
            continue
        key = (pr, environment)
        entry = handoffs.get(key)
        if event == "tester-handoff":
            revisions = seen_heads.setdefault(key, set())
            if head in revisions:
                continue
            revisions.add(head)
            entry = {"state": "pending", "pr_head": head, "handoff": row}
            handoffs[key] = entry
            continue
        if entry is None or entry["state"] == "complete":
            continue
        # Older starts/results sometimes omit pr_head. Only infer it for a single handoff revision.
        if head != entry["pr_head"] and (head is not None or len(seen_heads[key]) != 1):
            continue
        deployed = data.get("deployed_sha")
        attempt = data.get("result_path")
        if event == "tester-start":
            if not isinstance(deployed, str) or not deployed or (attempt is not None and not isinstance(attempt, str)):
                continue
            run = (*key, entry["pr_head"], deployed, attempt)
            if run not in seen_starts:
                seen_starts.add(run)
                entry.update(state="running", start=row, latest=row)
            continue
        verdict = data.get("verdict") or data.get("result")
        start = entry.get("start", {}).get("data", {})
        if start and (deployed != start["deployed_sha"] or attempt != start.get("result_path")):
            continue
        if not start and verdict != "blocked":
            continue
        if verdict == "pass" or (verdict == "fail" and data.get("issue_url")):
            entry["state"] = "complete"
        elif verdict in ("blocked", "fail"):
            entry.update(state=verdict, latest=row)
    return [entry for entry in handoffs.values() if entry["state"] != "complete"]


def deferred(repo, task):
    entries = []
    for row in project_events(repo, "deferral", task):
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        entries.append(f"## {data.get('finding', '')}\n\n- Answer: {data.get('answer', '')}\n"
                       f"- Approved: {row.get('time', '')}\n- Reason: {data.get('reason', '')}\n")
    return "# Approved should-fix deferrals\n" + "".join("\n" + e for e in entries)


def compare(repo, task, check, text=None, head=None):
    """(ok, reason) for one record the lead can write, against this log."""
    if check == "merge-gate":
        passed = [r for r in project_events(repo, "merge-gate", task)
                  if isinstance(r.get("data"), dict) and r["data"].get("pass") is True and r["data"].get("head") == head]
        return (True, f"merge-gate passed at {head}") if passed else (
            False, f"no passing merge-gate event at {head}: the merge did not pass your gate")
    if check == "deferral":
        expected = deferred(repo, task)
        return (True, "reviews/deferred.md matches the deferral events") if text.strip() == expected.strip() else (
            False, "reviews/deferred.md differs from your deferral events (log.py deferred)")
    lines = []
    for raw in text.splitlines():
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("step") == "plan-check" and row.get("event") == "end":
            lines.append(row)
    logged = [r.get("data") for r in project_events(repo, "plan-check", task) if isinstance(r.get("data"), dict)]
    if not lines or not logged:
        return False, ("status.jsonl has no plan-check end line" if not lines
                       else "your log has no plan-check event: the lead went on without your plan-check")
    status, mine = lines[-1], logged[-1]
    if (status.get("outcome"), status.get("round")) != ("go", mine.get("round")) or mine.get("outcome") != "go":
        return False, (f"status.jsonl says {status.get('outcome')} for round {status.get('round')}, your log says "
                       f"{mine.get('outcome')} for round {mine.get('round')}")
    return True, f"plan-check go for round {mine.get('round')} in both"


def turn_usage_rows(repo):
    """Per-turn foreman token usage rows from `<project>/turn-usage.jsonl`."""
    path = os.path.join(project_dir(repo), "turn-usage.jsonl")
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding="utf-8") as f:
        for raw in f:
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    return rows


def _sum_usage(rows):
    totals = {"turns": len(rows), "calls": 0, "input": 0, "cache_read": 0, "cache_write": 0, "output": 0,
              "max_context": None, "last_context": None}
    for row in rows:
        for key in ("calls", "input", "cache_read", "cache_write", "output"):
            val = row.get(key)
            if isinstance(val, int) and not isinstance(val, bool):
                totals[key] += val
        ctx = row.get("context")
        if isinstance(ctx, int) and not isinstance(ctx, bool):
            totals["max_context"] = ctx if totals["max_context"] is None else max(totals["max_context"], ctx)
            totals["last_context"] = ctx
    return totals


def usage_report(repo, by="turn"):
    """Summarize per-turn foreman token use and context size, by turn or by hour."""
    rows = turn_usage_rows(repo)
    totals = _sum_usage(rows)
    if by == "hour":
        buckets = {}
        for row in rows:
            t = row.get("time")
            key = f"{t[:13]}:00Z" if isinstance(t, str) and len(t) >= 13 else "unknown"
            buckets.setdefault(key, []).append(row)
        hours = [{"hour": key, **_sum_usage(buckets[key])} for key in sorted(buckets)]
        return {"project": repo, "by": "hour", "hours": hours, "totals": totals}
    return {"project": repo, "by": "turn", "turns": rows, "totals": totals}


def main(argv):
    ap = argparse.ArgumentParser(prog="log.py", description="agent-foreman project log")
    ap.add_argument("command", choices=["add", "tail", "usage", "pending-testers", "deferred", "compare"])
    ap.add_argument("check", nargs="?", choices=["plan-check", "merge-gate", "deferral"], help="compare: what to check")
    ap.add_argument("--project", required=True, metavar="OWNER/REPO")
    ap.add_argument("--event")
    ap.add_argument("--task", default=None)
    ap.add_argument("--text", default="")
    ap.add_argument("--data", default="{}")
    ap.add_argument("-n", type=int, default=30)
    ap.add_argument("--by", choices=["hour", "turn"], default="turn", help="usage: group by hour or show each turn")
    ap.add_argument("--file", help="compare: the task's status.jsonl or reviews/deferred.md; - reads stdin")
    ap.add_argument("--head", help="compare merge-gate: the merged head SHA")
    args = ap.parse_args(argv)
    if (args.check is not None) != (args.command == "compare"):
        ap.error("compare takes plan-check, merge-gate or deferral; no other command takes one")
    if not REPO.match(args.project):
        print(f"log.py: --project must look like owner/name, not {args.project!r}", file=sys.stderr)
        return 2
    if args.command == "add":
        if not args.event:
            print("log.py: add needs --event", file=sys.stderr)
            return 2
        try:
            data = json.loads(args.data)
        except ValueError:
            print("log.py: --data must be JSON", file=sys.stderr)
            return 2
        print(json.dumps(add(args.project, args.event, args.task or "", args.text, data), ensure_ascii=False))
        return 0
    if args.command in ("deferred", "compare") and not args.task:
        ap.error(f"{args.command} needs --task")
    if args.command == "deferred":
        print(deferred(args.project, args.task), end="")
        return 0
    if args.command == "compare":
        if args.check == "merge-gate" and not args.head:
            ap.error("compare merge-gate needs --head")
        if args.check != "merge-gate" and not args.file:
            ap.error(f"compare {args.check} needs --file")
        text = None
        if args.file:
            try:
                if args.file == "-":
                    text = sys.stdin.read()
                else:
                    with open(args.file, encoding="utf-8") as f:
                        text = f.read()
            except OSError as e:
                print(f"log.py: cannot read {args.file}: {e}", file=sys.stderr)
                return 2
        ok, reason = compare(args.project, args.task, args.check, text, args.head)
        print(json.dumps({"check": args.check, "ok": ok, "reason": reason}, ensure_ascii=False))
        return 0 if ok else 1
    if args.command == "usage":
        print(json.dumps(usage_report(args.project, args.by), ensure_ascii=False, indent=2))
        return 0
    if args.command == "pending-testers":
        print(json.dumps(pending_testers(args.project, args.task), ensure_ascii=False))
        return 0
    for row in tail(args.project, args.n, args.event, args.task):
        print(json.dumps(row, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

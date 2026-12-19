#!/usr/bin/env python3
"""Facts for the foreman's retro: what happened in a project's finished
tasks, read from their archived task folders and the project's log. Facts
only: the foreman reads them against the loop and proposes changes to the
person, who decides.

Usage:
  retro.py facts --project OWNER/REPO [--task TASK ...] [--since TIME] [--escapes]
  retro.py replay --project OWNER/REPO --settings FILE [--since TIME]

It reads each `<project folder>/tasks/<task>/` (clone.py archive puts a
finished task's folder there): loop.json, status.jsonl, reviews/ and
gates.jsonl; and the project's log.jsonl. --task picks tasks (repeat it);
--since keeps the tasks whose last status line is at or after TIME
(`YYYY-MM-DD` or `YYYY-MM-DDTHH:MM:SSZ`, such as the last retro's): the tasks
that finished since. The lead could write in these folders, so a line or
file of the wrong shape is skipped and named under `unreadable`, never
trusted or fatal.

Prints one JSON object:
  tasks       per task: difficulty, trivial, the last round, the steps that
              ran, minutes per step, each time it went back (from a step to
              an earlier one), its stop lines, its review findings by role
              and by step (`step_findings`: a run counts for the step its
              meta names, else its role's first step), its gate runs and
              what blocked, its log events, its idle time (below), and with
              --escapes its `outcome` (below)
  steps       per step over the tasks: how many ran it, total and median
              minutes, how often a task went back to it and from where, and
              the skills it used
  roles       per role: its verdicts, and its findings by severity with
              their lines and tasks
  gate        per check: how many runs it blocked and warned in
  idle        the tasks' idle time, summed
  handoffs    the foreman's handoff waits over the tasks: `to_verify`, minutes
              from the work loop's end to the next check step's start, and
              `to_merge`, from a passing check's end that closes the checks
              to the next `merge-gate` or `merged` log event; each with its
              count, median and 90th percentile (per task under `handoffs`)
  events      the log events of those tasks, counted (stall, exited, ...)
  open        the open items the last setup left (the `setup` log event)
  previous    the last retro (the `retro` log event): what it changed and
              the facts it expected to change
  unreadable  files or lines that could not be read

Idle time is the time when none of the task's steps was running, between
its first step line and its last. A step runs from its `start` (or a
`progress` line) to its `end` or `stop`; a work-loop step that starts ends
any other work-loop step left open, since the lead runs one at a time.
Each gap goes to the line before it: `end <step> (<outcome>)`, or `stop
<step> (<kind>)` with the kind its REPORT names (ready, decision, blocked,
waiting). `idle` holds `minutes`, `span_minutes` and `by_event`.

--escapes adds each task's outcome after merge: its pull request (`pr`,
from gate.json's `pr`, else a log event's `data.pr`, else the merged pull
request that closes the task's issue; `pr_from` says which), when it
merged, its files and changed lines, and its escapes: the pull requests
merged within 14 days after it that touch one of its files and are a fix
(a title starting `fix`, or a bug label) or a revert (a title starting
`Revert`). One gh call lists the merges since the earliest task's first
line. An outcome is settled 14 days after the merge (or after the task's
last line, when nothing merged); settled outcomes are kept in the project
folder's outcomes.json, which holds numbers, task ids, pull request
numbers and file paths only, and are not asked for again. `gh_calls` says
how many calls the run made.

`replay` scores each archived task that has a triage.json and a loop.json
again, from the saved metrics, labels, kind and given approval reasons,
under the current settings (`baseline`) and under FILE (`candidate`: a
project settings file, laid over the standard and personal settings the way
project.json is), and plans its work and check steps. A difficulty the
foreman raised above its estimate stays; the task's trivial mark and base
stay. Each side reports its rules version (score.py rules_version), the
tasks whose steps differ from the ones they ran, the steps dropped and
added, the misses (a dropped step that found a must-fix or a QA
mismatch, with the task and counts), the minutes the dropped steps took,
the minutes the added ones would take (that step's median over the tasks),
and the escapes of the tasks whose steps change. A task with a loop.json
but no triage.json is rebuilt from its merged pull request (files, changed
lines, fix title) and reported apart under `hindsight`. A task whose files
cannot be read is named under `skipped`.

Exit codes: 1 = gh failed, 2 = bad arguments or a candidate that adds
settings problems.
"""
import argparse
import calendar
import glob
import json
import os
import re
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict

from config import REPO, log_path, project_dir
from status import parse_time

SEVERITIES = ("must-fix", "should-fix", "could", "mismatch")
BLOCKING = ("must-fix", "mismatch")  # a reviewer's must-fix, a QA scenario mismatch
LEVELS = ("low", "mid", "high")
STEP_EVENTS = ("start", "end", "progress", "stop")
LINE_MAX = 200
FINDING = re.compile(r"^(?:[-*+]|\d+[.)])?\s*[*_]*(must-fix|should-fix|could)[*_]*\s*(?:\[F\d+\]\s*)?:\s*(.*)$|"
                     r"^(?:[-*+]|\d+[.)])?\s*[*_]*(mismatch)[*_]*\s*\(", re.I)
NO_FINDING = {"", "none", "none.", "n/a", "-"}
SETTLE_DAYS = 14  # a fix or revert this long after a merge counts as that task's escape
OUTCOMES = "outcomes.json"
PR_LIMIT = 1000  # GitHub's search returns at most this many
FIX_TITLE = re.compile(r"fix(?:e[sd])?\b", re.I)
BUG_LABEL = re.compile(r"(?:.*[:/]\s*)?bugs?")
STOP_KIND = re.compile(r"^(?:REPORT:\s*)?(ready|decision|blocked|waiting)\b", re.I)


def since_time(text):
    """Seconds since the epoch of `YYYY-MM-DD` or `YYYY-MM-DDTHH:MM:SSZ`, or None."""
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d"):
        try:
            return calendar.timegm(time.strptime(text, fmt))
        except (TypeError, ValueError):
            continue
    return None


def stamp(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds)) if seconds is not None else None


def read_jsonl(path, unreadable):
    rows = []
    try:
        with open(path, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    unreadable.append(f"{path}:{n}")
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        pass
    return rows


def read_json(path, unreadable):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        unreadable.append(path)
        return None


def findings(text):
    """(severity, line) for each finding line of a review answer."""
    out = []
    for line in str(text or "").splitlines():
        line = line.strip()
        m = FINDING.match(line)
        if not m or (m.group(1) and m.group(2).strip().strip("*_").lower() in NO_FINDING):
            continue
        sev = (m.group(1) or m.group(3)).lower()
        finding = f"{sev}: {m.group(2).strip()}" if m.group(1) else line[line.lower().index("mismatch"):]
        out.append((sev, finding[:LINE_MAX]))
    return out


def is_name_list(value):
    return isinstance(value, list) and all(isinstance(x, str) for x in value)


def _step(row):
    return row.get("step") or row.get("stage")


def _status_rows(path, unreadable):
    rows = []
    for r in read_jsonl(path, unreadable):
        if r.get("event") not in STEP_EVENTS:
            continue
        well_formed = (isinstance(_step(r), str) and isinstance(r.get("round", 0) or 0, int)
                       and isinstance(r.get("time", ""), str))
        if not well_formed:
            unreadable.append(f"{path}: a {r.get('event')} line of the wrong shape")
            continue
        rows.append(r)
    return rows


def _timeline(rows, order):
    minutes, opened, back, stops, last_round = defaultdict(float), {}, [], [], 0
    for r in rows:
        step, at = _step(r), parse_time(r.get("time"))
        last_round = max(last_round, r.get("round") or 0)
        if r["event"] == "start" and at is not None:
            opened[step] = at
        elif r["event"] == "end":
            if step in opened and at is not None:
                minutes[step] += (at - opened.pop(step)) / 60
            to = r.get("to")
            if to in order and step in order and order.index(to) < order.index(step):
                back.append({"from": step, "to": to, "outcome": r.get("outcome"), "round": r.get("round")})
        elif r["event"] == "stop":
            stops.append({"step": step, "done": r.get("done"), "blocked": r.get("blocked")})
    return minutes, back, stops, last_round


def _gap_label(row):
    """What a gap after this end or stop line waited on."""
    step = _step(row)
    if row["event"] == "end":
        return f"end {step} ({row['outcome']})" if isinstance(row.get("outcome"), str) else f"end {step}"
    m = STOP_KIND.match(str(row.get("done") or "").strip())
    kind = m.group(1).lower() if m else ("blocked" if row.get("blocked") else "other")
    return f"stop {step} ({kind})"


def _idle(rows, work):
    """The task's idle time (module docstring), from its step lines in order."""
    timed = [(at, r) for at, r in ((parse_time(r.get("time")), r) for r in rows) if at is not None]
    by_event, running, before = defaultdict(float), set(), None
    for at, r in timed:
        if before is not None and not running and at > before[0]:
            by_event[before[1]] += (at - before[0]) / 60
        step = _step(r)
        if r["event"] in ("start", "progress"):
            if r["event"] == "start" and step in work:
                running -= work
            running.add(step)
        else:
            running.discard(step)
            before = (at, _gap_label(r))
        if running:
            before = None
    times = [at for at, _ in timed]
    return {"minutes": round(sum(by_event.values()), 1),
            "span_minutes": round((max(times) - min(times)) / 60, 1) if times else 0,
            "by_event": {k: round(v, 1) for k, v in sorted(by_event.items(), key=lambda kv: -kv[1])}}


def _reviews(folder, unreadable, role_steps):
    """Per role: runs, verdicts and findings; and per step, findings by
    severity. A run counts for the step its meta names, else for the role's
    first step in the task's loop, else for `role:<role>`."""
    reviews = defaultdict(lambda: {"runs": 0, "verdicts": Counter(), "findings": []})
    by_step = defaultdict(Counter)
    for meta_file in sorted(glob.glob(os.path.join(folder, "reviews", "*.meta.json"))):
        meta = read_json(meta_file, unreadable)
        if not isinstance(meta, dict) or not isinstance(meta.get("role"), str) or not meta["role"]:
            continue
        stats = reviews[meta["role"]]
        stats["runs"] += 1
        stats["verdicts"][meta.get("verdict") or ("failed run" if meta.get("ok") is not True else "no verdict")] += 1
        answer = read_json(meta_file[:-len(".meta.json")] + ".json", unreadable)
        text = answer.get("result") if isinstance(answer, dict) else ""
        found = findings(text if isinstance(text, str) else "")
        stats["findings"] += found
        step = meta.get("step") if isinstance(meta.get("step"), str) else role_steps.get(meta["role"])
        by_step[step or f"role:{meta['role']}"].update(sev for sev, _ in found)
    return reviews, by_step


def _gate_runs(folder, unreadable):
    path = os.path.join(folder, "gates.jsonl")
    gates = []
    for g in read_jsonl(path, unreadable):
        if not is_name_list(g.get("blocked", [])) or not is_name_list(g.get("warned", [])):
            unreadable.append(f"{path}: a run of the wrong shape")
            continue
        gates.append(g)
    return gates


def _handoffs(rows, work, checks, events):
    """A task's handoff waits in minutes (module docstring)."""
    timed = [(at, r) for at, r in ((parse_time(r.get("time")), r) for r in rows) if at is not None]
    merges = sorted(t for t in (parse_time(e.get("time")) for e in events
                                if e.get("event") in ("merge-gate", "merged")) if t is not None)
    to_verify, to_merge, live = [], [], set()
    for i, (at, r) in enumerate(timed):
        step = _step(r)
        if r["event"] == "start" and step in checks:
            live.add(step)
        if r["event"] != "end" or r.get("to") != "stop":
            continue
        if step in work:
            start = next((t for t, n in timed[i + 1:] if n["event"] == "start" and _step(n) in checks), None)
            if start is not None:
                to_verify.append(round((start - at) / 60, 1))
        elif step in checks:
            live.discard(step)
            merge = next((t for t in merges if t >= at), None)
            if not live and merge is not None:
                to_merge.append(round((merge - at) / 60, 1))
    return {"to_verify": to_verify, "to_merge": to_merge}


def _spread(values):
    values = sorted(values)
    return {"count": len(values), "median": round(statistics.median(values), 1) if values else None,
            "p90": values[min(len(values) - 1, int(len(values) * 0.9))] if values else None}


def task_facts(folder, events, unreadable):
    task = os.path.basename(folder)
    loop = read_json(os.path.join(folder, "loop.json"), unreadable)
    if loop is not None and not isinstance(loop, dict):
        unreadable.append(os.path.join(folder, "loop.json"))
    loop = loop if isinstance(loop, dict) else {}
    loop_steps = [s for w in ("work", "check") for s in (loop.get(w) if isinstance(loop.get(w), list) else [])
                  if isinstance(s, dict) and isinstance(s.get("id"), str)]
    order = [s["id"] for s in loop_steps]
    rows = _status_rows(os.path.join(folder, "status.jsonl"), unreadable)
    minutes, back, stops, last_round = _timeline(rows, order)
    role_steps = {}
    for s in loop_steps:
        role_steps.setdefault(s.get("actor"), s["id"])
    reviews, step_findings = _reviews(folder, unreadable, role_steps)
    gates = _gate_runs(folder, unreadable)
    times = [t for t in (parse_time(r.get("time")) for r in rows) if t is not None]
    work = {s["id"] for s in (loop.get("work") if isinstance(loop.get("work"), list) else [])
            if isinstance(s, dict) and isinstance(s.get("id"), str)}
    return {"task": task, "folder": folder,
            "first": min(times) if times else None, "last": max(times) if times else None,
            "difficulty": loop.get("difficulty"), "trivial": loop.get("trivial"),
            "round": last_round, "order": order,
            "skills": {s["id"]: [x for x in s.get("skills", []) if isinstance(x, str)]
                       if isinstance(s.get("skills", []), list) else [] for s in loop_steps},
            "ran": sorted({_step(r) for r in rows if r["event"] == "start"}),
            "minutes": {k: round(v, 1) for k, v in minutes.items()}, "back": back, "stops": stops,
            "step_findings": {k: dict(v) for k, v in step_findings.items()},
            "reviews": {k: {"runs": v["runs"], "verdicts": dict(v["verdicts"]),
                            "findings": Counter(s for s, _ in v["findings"]),
                            "lines": [line for _, line in v["findings"]]} for k, v in reviews.items()},
            "gate_runs": [{"before_ready": g.get("before_ready"), "pass": g.get("pass"),
                           "blocked": g.get("blocked", []), "warned": g.get("warned", [])} for g in gates],
            "events": dict(Counter(e.get("event") for e in events if e.get("task") == task)),
            "idle": _idle(rows, work),
            "handoffs": _handoffs(rows, work, set(order) - work,
                                  [e for e in events if e.get("task") == task])}


def pr_kind(title, labels):
    """"revert", "fix" (a title starting fix, or a bug label) or None."""
    title = title if isinstance(title, str) else ""
    if title.startswith("Revert"):
        return "revert"
    names = [x.get("name") for x in labels if isinstance(x, dict) and isinstance(x.get("name"), str)]
    if FIX_TITLE.match(title) or any(BUG_LABEL.fullmatch(n.strip().casefold()) for n in names):
        return "fix"
    return None


def merged_prs(repo, since):
    """The pull requests merged since `since` (seconds), with no text kept:
    number, merge time, files, changed lines, kind (pr_kind) and the issues
    each closes. One gh call."""
    day = time.strftime("%Y-%m-%d", time.gmtime(since))
    out = subprocess.run(["gh", "pr", "list", "--repo", repo, "--state", "merged", "--search", f"merged:>={day}",
                          "--limit", str(PR_LIMIT), "--json", "number,title,labels,files,mergedAt,"
                          "closingIssuesReferences,additions,deletions,changedFiles"], capture_output=True, text=True)
    try:
        data = json.loads(out.stdout) if out.returncode == 0 else None
    except ValueError:
        data = None
    if data is None:
        print(f"retro.py: gh pr list --repo {repo} failed: {out.stderr.strip()[:300]}", file=sys.stderr)
        raise SystemExit(1)
    prs = []
    for p in data if isinstance(data, list) else []:
        merged = parse_time(p.get("mergedAt")) if isinstance(p, dict) else None
        if merged is None or type(p.get("number")) is not int:
            continue
        files = [f["path"] for f in p.get("files") or [] if isinstance(f, dict) and isinstance(f.get("path"), str)]
        prs.append({"number": p["number"], "merged": merged, "files": files,
                    "lines": (p.get("additions") or 0) + (p.get("deletions") or 0),
                    "changed_files": p.get("changedFiles") or len(files),
                    "kind": pr_kind(p.get("title"), p.get("labels") or []),
                    "closes": [i["number"] for i in p.get("closingIssuesReferences") or []
                               if isinstance(i, dict) and type(i.get("number")) is int]})
    return prs


def recorded_pr(folder, task, log, unreadable):
    """(pr, where) from the task's records: gate.json's `pr`, else the last
    log event of the task whose data names a `pr`."""
    gate = read_json(os.path.join(folder, "gate.json"), unreadable)
    if isinstance(gate, dict) and type(gate.get("pr")) is int:
        return gate["pr"], "gate.json"
    for e in reversed(log):
        data = e.get("data")
        if e.get("task") == task and isinstance(data, dict) and type(data.get("pr")) is int:
            return data["pr"], "log"
    return None, None


def task_outcome(t, pr, where, prs, now):
    """A task's pull request, merge time and escapes: the fix and revert pull
    requests merged within SETTLE_DAYS after it that touch a file it touched."""
    if pr is None and t["task"].isdigit():
        closing = sorted((p for p in prs if int(t["task"]) in p["closes"]), key=lambda p: p["merged"])
        if closing:
            pr, where = closing[0]["number"], "closes"
    mine = next((p for p in prs if p["number"] == pr), None)
    if mine is None:
        return {"pr": pr, "pr_from": where, "merged": None, "escapes": [],
                "settled": t["last"] is not None and now >= t["last"] + SETTLE_DAYS * 86400}
    end, files = mine["merged"] + SETTLE_DAYS * 86400, set(mine["files"])
    escapes = [{"pr": p["number"], "kind": p["kind"], "merged": stamp(p["merged"]),
                "files": sorted(files & set(p["files"]))}
               for p in sorted(prs, key=lambda p: p["merged"])
               if p["number"] != pr and p["kind"] and mine["merged"] < p["merged"] <= end and files & set(p["files"])]
    return {"pr": pr, "pr_from": where, "merged": stamp(mine["merged"]), "escapes": escapes,
            "pr_files": mine["files"], "pr_lines": mine["lines"], "pr_changed_files": mine["changed_files"],
            "pr_kind": mine["kind"],
            "settled": now >= end}


def outcomes(repo, per_task, log, now, unreadable):
    """({task: outcome}, gh calls). A settled outcome (SETTLE_DAYS after the
    merge, or after the task's last line when nothing merged) is kept in the
    project folder's outcomes.json and read from there next time; the rest
    come from one gh call over the merges since the earliest of those tasks'
    first lines."""
    now = time.time() if now is None else now
    path = os.path.join(project_dir(repo), OUTCOMES)
    cache = read_json(path, unreadable)
    saved = cache.get("tasks") if isinstance(cache, dict) else None
    if cache is not None and not isinstance(saved, dict):
        unreadable.append(f"{path}: not an outcomes file; read again from GitHub")
    saved = saved if isinstance(saved, dict) else {}
    out = {t["task"]: saved[t["task"]] for t in per_task
           if isinstance(saved.get(t["task"]), dict) and saved[t["task"]].get("settled") is True}
    todo = [t for t in per_task if t["task"] not in out and t["first"] is not None]
    if not todo:
        return out, 0
    prs = merged_prs(repo, min(t["first"] for t in todo))
    if len(prs) >= PR_LIMIT:
        unreadable.append(f"gh: {PR_LIMIT} merged pull requests, the most one search returns; some merges are missing")
    for t in todo:
        pr, where = recorded_pr(t["folder"], t["task"], log, unreadable)
        out[t["task"]] = task_outcome(t, pr, where, prs, now)
    settled = {k: v for k, v in out.items() if v.get("settled")}
    if any(k not in saved for k in settled):
        from config import write_json
        write_json(path, {"settle_days": SETTLE_DAYS, "tasks": {**saved, **settled}})
    return out, 1


def read_tasks(repo, tasks, since, log, unreadable):
    """task_facts of the archived tasks picked by name and `since`."""
    root = os.path.join(project_dir(repo), "tasks")
    task_names = tasks or sorted(e for e in (os.listdir(root) if os.path.isdir(root) else [])
                                 if os.path.isdir(os.path.join(root, e)))
    per_task = []
    for task_name in task_names:
        folder = os.path.join(root, task_name)
        if not os.path.isdir(folder):
            unreadable.append(f"{folder} (no archived task folder)")
            continue
        t = task_facts(folder, log, unreadable)
        if since is not None and (t["last"] is None or t["last"] < since):
            continue
        per_task.append(t)
    return per_task


def facts(repo, tasks=None, since=None, escapes=False, now=None):
    """The retro's facts; `since` is seconds since the epoch, or None. With
    `escapes`, each task's outcome after merge (outcomes())."""
    unreadable = []
    log = read_jsonl(log_path(repo), unreadable)
    per_task = read_tasks(repo, tasks, since, log, unreadable)
    if escapes:
        outcome, calls = outcomes(repo, per_task, log, now, unreadable)
        for t in per_task:
            t["outcome"] = outcome.get(t["task"])

    steps = defaultdict(lambda: {"ran": 0, "minutes": [], "back_from": Counter(), "skills": set()})
    roles = defaultdict(lambda: {"verdicts": Counter(), "findings": Counter(), "lines": []})
    gate = defaultdict(lambda: {"blocked": 0, "warned": 0})
    events = Counter()
    idle = {"minutes": 0.0, "span_minutes": 0.0, "by_event": Counter()}
    for t in per_task:
        for key in ("minutes", "span_minutes"):
            idle[key] += t["idle"][key]
        idle["by_event"].update(t["idle"]["by_event"])
        for step in t["order"]:
            s = steps[step]
            s["skills"].update(t["skills"].get(step, []))
            if step in t["ran"]:
                s["ran"] += 1
            if step in t["minutes"]:
                s["minutes"].append(t["minutes"][step])
        for b in t["back"]:
            steps[b["to"]]["back_from"][f"from {b['from']} ({b['outcome']})"] += 1
        for role, r in t["reviews"].items():
            roles[role]["verdicts"].update(r["verdicts"])
            roles[role]["findings"].update(r["findings"])
            roles[role]["lines"] += [f"{t['task']}: {line}" for line in r["lines"]]
        for g in t["gate_runs"]:
            for name in g["blocked"]:
                gate[name]["blocked"] += 1
            for name in g["warned"]:
                gate[name]["warned"] += 1
        events.update(t["events"])
    last_setup = next((e for e in reversed(log) if e.get("event") == "setup" and isinstance(e.get("data"), dict)
                       and isinstance(e["data"].get("open"), list)), None)
    last_retro = next((e for e in reversed(log) if e.get("event") == "retro"), None)
    out = {
        "project": repo,
        "tasks": [{**{k: v for k, v in t.items() if k not in ("folder", "order", "skills", "first", "last")},
                   "first": stamp(t["first"]), "last": stamp(t["last"])} for t in per_task],
        "steps": {k: {"ran": v["ran"], "minutes": round(sum(v["minutes"]), 1),
                      "median_minutes": round(statistics.median(v["minutes"]), 1) if v["minutes"] else None,
                      "back_to": sum(v["back_from"].values()), "back_from": dict(v["back_from"]),
                      "skills": sorted(v["skills"])} for k, v in steps.items()},
        "roles": {k: {"verdicts": dict(v["verdicts"]), "findings": dict(v["findings"]), "lines": v["lines"]}
                  for k, v in roles.items()},
        "gate": dict(gate),
        "idle": {"minutes": round(idle["minutes"], 1), "span_minutes": round(idle["span_minutes"], 1),
                 "by_event": {k: round(v, 1) for k, v in idle["by_event"].most_common()}},
        "events": dict(events),
        "handoffs": {key: _spread([m for t in per_task for m in t["handoffs"][key]])
                     for key in ("to_verify", "to_merge")},
        "open": last_setup["data"]["open"] if last_setup else [],
        "previous": {k: last_retro.get(k) for k in ("time", "text", "data")} if last_retro else None,
        "unreadable": unreadable,
    }
    if escapes:
        out["gh_calls"] = calls
    return out


def replay_steps(saved, task_loop, active):
    """(difficulty, step ids) a task would get under the settings `active`,
    from its saved estimate and its loop.json: the difficulty scored again
    (kept at the task's own when the foreman raised it above its estimate),
    the triage and QA route, then the work and check steps."""
    import loop as loops
    import score
    scored = score.rescore(saved, active)
    difficulty, ran_at = scored["difficulty"], task_loop["difficulty"]
    if (saved.get("difficulty") in loops.LEVELS and loops.LEVELS.index(ran_at) > loops.LEVELS.index(saved["difficulty"])
            and loops.LEVELS.index(ran_at) > loops.LEVELS.index(difficulty)):
        difficulty = ran_at
    route = loops.triage_route(scored, None, difficulty)
    qa = loops.task_qa_route(active["ops"].get("qa"), route, None, task_loop["base"], difficulty)
    from work import promoted_defer
    spec = {"triage": route, "loop": active["loop"], "qa_route": qa, "base": task_loop["base"],
            "promoted_defer": promoted_defer(task_loop["repo"], task_loop["base"])}
    return difficulty, [s["id"] for which in ("work", "check")
                        for s in loops.task_steps(spec, difficulty, task_loop["trivial"], which)]


def hindsight_estimate(task_loop, outcome):
    """An estimate rebuilt from the task's merged pull request (its files,
    changed lines and kind) and the labels its loop.json kept: hindsight,
    since the real estimate came before any code."""
    files = outcome["pr_files"]
    route = task_loop.get("triage") if isinstance(task_loop.get("triage"), dict) else {}
    return {"metrics": {"paths": files, "lines": outcome["pr_lines"], "files": outcome["pr_changed_files"],
                        "dirs": len({f.split("/", 1)[0] if "/" in f else "." for f in files}) or None,
                        "bug": outcome.get("pr_kind") == "fix"},
            "triage": {"labels": route.get("labels", []), "approval_reasons": [], "dag_reasons": [],
                       "kind": route.get("kind"), **({"qa": route["qa"]} if "qa" in route else {})}}


def _summary(rows, which, medians):
    out = {"tasks": len(rows), "changed": 0, "difficulty": Counter(), "dropped": Counter(), "added": Counter(),
           "misses": [], "minutes_saved": 0.0, "minutes_added": 0.0, "no_minutes": Counter(),
           "escapes": {"tasks": [], "prs": 0}}
    for r in rows:
        side = r[which]
        out["difficulty"][side["difficulty"]] += 1
        if not side["dropped"] and not side["added"]:
            continue
        out["changed"] += 1
        out["dropped"].update(side["dropped"])
        out["added"].update(side["added"])
        for step in side["dropped"]:
            out["minutes_saved"] += r["minutes"].get(step, 0)
            found = {sev: n for sev, n in r["findings"].get(step, {}).items() if sev in BLOCKING}
            if found:
                out["misses"].append({"task": r["task"], "step": step, **found})
        for step in side["added"]:
            if medians.get(step) is None:
                out["no_minutes"][step] += 1
            else:
                out["minutes_added"] += medians[step]
        if r["escapes"]:
            out["escapes"]["tasks"].append(r["task"])
            out["escapes"]["prs"] += len(r["escapes"])
    for key in ("difficulty", "dropped", "added", "no_minutes"):
        out[key] = dict(out[key])
    out["minutes_saved"], out["minutes_added"] = round(out["minutes_saved"], 1), round(out["minutes_added"], 1)
    return out


def replay(repo, settings_file, since=None, now=None):
    """The steps each archived task with an estimate would run under the
    current settings (baseline) and under `settings_file` (a project
    settings file: the candidate), against what it ran."""
    import config
    import score
    unreadable, skipped = [], []
    log = read_jsonl(log_path(repo), unreadable)
    per_task = read_tasks(repo, None, since, log, unreadable)
    outcome, calls = outcomes(repo, per_task, log, now, unreadable)
    sides = {"baseline": config.load(repo), "candidate": config.load(repo, project_file=settings_file)}
    minutes = defaultdict(list)
    for t in per_task:
        for step, m in t["minutes"].items():
            minutes[step].append(m)
    medians = {step: round(statistics.median(ms), 1) for step, ms in minutes.items()}
    rows = {"estimate": [], "hindsight": []}
    for t in per_task:
        if not os.path.exists(os.path.join(t["folder"], "loop.json")):
            continue
        task_loop = read_json(os.path.join(t["folder"], "loop.json"), unreadable)
        kind = "estimate" if os.path.exists(os.path.join(t["folder"], "triage.json")) else "hindsight"
        saved = read_json(os.path.join(t["folder"], "triage.json"), unreadable) if kind == "estimate" else None
        task_out = outcome.get(t["task"]) or {}
        try:
            if not (isinstance(task_loop, dict) and task_loop.get("difficulty") in LEVELS
                    and isinstance(task_loop.get("trivial"), bool) and isinstance(task_loop.get("base"), str)):
                raise ValueError("loop.json of the wrong shape")
            if kind == "hindsight":
                if not task_out.get("pr_files"):
                    continue
                saved = hindsight_estimate(task_loop, task_out)
            elif not isinstance(saved, dict):
                raise ValueError("triage.json of the wrong shape")
            actual = [s["id"] for which in ("work", "check") for s in task_loop.get(which) or []]
            row = {"task": t["task"], "pr": task_out.get("pr"), "rules": saved.get("rules"),
                   "actual": {"difficulty": task_loop["difficulty"], "steps": actual},
                   "minutes": t["minutes"], "findings": t["step_findings"],
                   "escapes": [e["pr"] for e in task_out.get("escapes", [])]}
            for side, active in sides.items():
                difficulty, steps = replay_steps(saved, task_loop, active)
                row[side] = {"difficulty": difficulty, "dropped": [s for s in actual if s not in steps],
                             "added": [s for s in steps if s not in actual]}
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            skipped.append(f"{t['task']}: {e.__class__.__name__}: {e}" if not isinstance(e, ValueError)
                           else f"{t['task']}: {e}")
            continue
        rows[kind].append(row)
    report = {"project": repo, "since": stamp(since)}
    for side, active in sides.items():
        report[side] = {"rules": score.rules_version(active), **_summary(rows["estimate"], side, medians)}
    report["candidate"]["file"] = settings_file
    report["tasks"] = [{k: v for k, v in r.items() if k not in ("minutes", "findings")} for r in rows["estimate"]]
    report["hindsight"] = {side: _summary(rows["hindsight"], side, medians) for side in sides}
    report["hindsight"]["tasks"] = [r["task"] for r in rows["hindsight"]]
    # Offline replay checks deterministic routing/cost diffs only; candidate escapes are UNKNOWN (F16).
    report["candidate_escape_outcome"] = "UNKNOWN"
    report["requires_prospective_evaluation"] = bool(report["candidate"].get("dropped"))
    report.update(median_minutes=medians, skipped=skipped, unreadable=unreadable, gh_calls=calls)
    return report


def main(argv):
    ap = argparse.ArgumentParser(prog="retro.py", description="facts for the foreman's retro")
    ap.add_argument("command", choices=["facts", "replay"])
    ap.add_argument("--project", required=True, metavar="OWNER/REPO")
    ap.add_argument("--task", action="append", default=[], help="facts: a task to read (repeat it); default: every one")
    ap.add_argument("--since", metavar="TIME", help="only tasks whose last status line is at or after TIME")
    ap.add_argument("--escapes", action="store_true", help="facts: each task's pull request and escapes (gh)")
    ap.add_argument("--settings", metavar="FILE", help="replay: the candidate project settings file")
    args = ap.parse_args(argv)
    if not REPO.match(args.project):
        print(f"retro.py: --project must look like owner/name, not {args.project!r}", file=sys.stderr)
        return 2
    if any(not t or "/" in t or t.startswith(".") for t in args.task):
        print("retro.py: --task names a task folder, such as 12", file=sys.stderr)
        return 2
    since = since_time(args.since) if args.since else None
    if args.since and since is None:
        print(f"retro.py: --since takes YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ, not {args.since!r}", file=sys.stderr)
        return 2
    if args.command == "facts":
        if args.settings:
            ap.error("--settings is for replay")
        print(json.dumps(facts(args.project, args.task or None, since, args.escapes), indent=2, ensure_ascii=False))
        return 0
    if args.task or args.escapes or not args.settings:
        ap.error("replay takes --settings FILE and no --task or --escapes")
    import config
    try:
        with open(args.settings, encoding="utf-8") as f:
            candidate = json.load(f)
    except (OSError, ValueError) as e:
        print(f"retro.py: --settings {args.settings}: {e}", file=sys.stderr)
        return 2
    if not isinstance(candidate, dict):
        print(f"retro.py: --settings {args.settings} must hold a settings object", file=sys.stderr)
        return 2
    known = config.validate(config.load(args.project), project=True)
    problems = [p for p in config.validate(config.load(args.project, project_file=args.settings), project=True)
                if p not in known]
    if problems:
        print("retro.py: the candidate adds settings problems:\n" + "\n".join(f"  {p}" for p in problems),
              file=sys.stderr)
        return 2
    print(json.dumps(replay(args.project, args.settings, since), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

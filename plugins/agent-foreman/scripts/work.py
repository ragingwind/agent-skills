#!/usr/bin/env python3
"""The project's work record: every piece of work the Foreman runs, its
order, its state and where it runs, in one file with one writer.

  work.py read     --project R [--batch N|none]
  work.py show     --project R
  work.py digest   --project R [--gh]
  work.py add      --project R --id ID --kind issue|chore [--issue N ...] [--milestone M]
                   [--depends-on ID ... --evidence TEXT] [--from-issue] [--guide G] [--priority M ...]
                   [--promotes BRANCH [--defer STAGE ...|none]]
  work.py defer    --project R --id ID --defer STAGE ...|none
  work.py link     --project R --id ID --depends-on ID --evidence TEXT
  work.py claim    --project R --owner SESSION [--batch N|none] [--id ID] [--reclaim CLAIM_ID]
  work.py adopt    --project R --id ID --owner SESSION --evidence TEXT
  work.py update   --project R --id ID --claim-id C --data JSON
  work.py record   --project R --id ID --state pending|blocked|verifying|done --evidence TEXT
                   [--claim-id C] [--depends-on ID]
  work.py check    --project R [--batch N|none] [--gh]
  work.py followups --project R --id ID --file HANDOFF.md|- [--gh]
  work.py migrate  --project R [--resolve ID=graph|ledger|keep|drop ...] [--write]

An item is delivery work keyed by its GitHub issue (`issue`, its id the
issue number unless one issue is split into several items) or operational
work with no issue of its own (`chore`). `depends_on` names item ids.
States: pending (not started; ready when its dependencies are done),
active (claimed; `run` says where it runs), verifying (merged, waiting on
after-merge QA), blocked (stood down, with what must change), done.

`add --from-issue` reads each of the item's issues on GitHub and links the
items its "Depends on" lines name (`- **Depends on**: #12, #14 (why).`),
with the line as evidence. It skips `PR #N`, reports `owner/repo#N` as
`external`, a number with no item as `missing`, and a line with no number
that says more than "nothing" as `unread`, for the foreman to settle.

`followups` reads a task's handoff or pull request body before it is
marked ready: each issue named under `## Follow-ups`, or after `until`,
that has an item must depend on the task, so no claim takes deferred
scope early. With --gh it also checks that each such issue's body names
the task's issue or pull request. A named issue with no item is listed as
`outside`. Exit 1 when something must be fixed.

Order: an item of an earlier priority milestone first, a prerequisite
taking the priority of the work it unblocks; within a priority, the item
that heads the longest chain of remaining work; then the record's order.

An item with `promotes` (add --promotes BRANCH) merges an epic branch into
main. It depends on every item that goes into that branch, so it starts
after them, and it runs the check stages they left to it (loop.epic.defer).
Which stages its tasks leave to it is decided per epic, before they start:
`--defer` on the promotion item (`none` defers nothing; `work.py defer`
changes it, for tasks launched after the change). With no `--defer`, the
settings' loop.epic default applies to a base that matches its pattern.
`read` lists each promotion's `children`, the `deferred` stages and the
`kinds` of change from their archived task folders (to pass as --kind when
the promotion is triaged), and `unread` children whose folder holds no
loop.json. `check` reports an active item going into the branch that the
promotion does not depend on, and with --gh a branch merged into main
before its promotion is done.

Facts kept elsewhere are not stored: step, round and stops (the task's
status.jsonl), profile, pane and session (the terminal record), difficulty
and mode (loop.json, triage.json), free disk (status.py read).

Exit 0 on success, 1 when `check` finds violations, 2 on a refused change
or bad arguments. A refused change leaves the file as it was.
"""
import argparse
import fcntl
from graphlib import CycleError, TopologicalSorter
import heapq
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

from common import NAME, REPO, project_dir, read_json, work_path, write_json
from score import DEFERRABLE

KINDS = ("issue", "chore")
STATES = ("pending", "active", "verifying", "blocked", "done")
RUN_FIELDS = ("machine", "clone", "task_folder", "base", "pr", "prs", "gate_hash")
LOCATION_FIELDS = ("machine", "clone", "task_folder")
NOTE_FIELDS = ("waits_on", "next_action")
FINISHED_ROWS = ("done", "merged")  # ledger states of a row that runs nothing


def text(value):
    return isinstance(value, str) and bool(value.strip())


# ---- the record ----

def empty(repo):
    return {"repo": repo, "priority_milestones": [], "items": []}


def validate(doc):
    if not isinstance(doc, dict) or not text(doc.get("repo")) or not REPO.fullmatch(doc["repo"]):
        raise ValueError("the record needs repo (owner/name)")
    if "guide" in doc and not text(doc["guide"]):
        raise ValueError("guide must be a path or URL when present")
    priorities = doc.get("priority_milestones", [])
    if not isinstance(priorities, list) or not all(text(m) for m in priorities) or len(set(priorities)) != len(priorities):
        raise ValueError("priority_milestones must be an ordered list of distinct milestone names")
    if not isinstance(doc.get("items"), list):
        raise ValueError("items must be a list")
    items = {}
    for item in doc["items"]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not NAME.fullmatch(item["id"]):
            raise ValueError("each item needs an id of letters, digits, '.', '_' and '-'")
        key = item["id"]
        if key in items:
            raise ValueError(f"duplicate item {key}")
        issues = item.get("issues", [])
        if item.get("kind") not in KINDS:
            raise ValueError(f"{key}: kind must be issue or chore")
        if (not isinstance(issues, list) or not all(type(n) is int and n > 0 for n in issues)
                or len(set(issues)) != len(issues) or (item["kind"] == "issue" and not issues)):
            raise ValueError(f"{key}: issues must list distinct issue numbers, at least one for an issue item")
        if item.get("milestone") is not None and not text(item["milestone"]):
            raise ValueError(f"{key}: milestone must be a name or null")
        needs = item.get("depends_on", [])
        if not isinstance(needs, list) or not all(isinstance(n, str) for n in needs) or len(set(needs)) != len(needs):
            raise ValueError(f"{key}: depends_on must list distinct item ids")
        links = item.get("link_evidence", {})
        if not isinstance(links, dict) or not all(text(v) for v in links.values()) or not set(links) <= set(needs):
            raise ValueError(f"{key}: link_evidence must map its dependencies to evidence")
        state = item.get("state")
        if state not in STATES:
            raise ValueError(f"{key}: state must be one of {', '.join(STATES)}")
        if state != "pending" and not text(item.get("evidence")):
            raise ValueError(f"{key}: the {state} state needs evidence")
        claim = item.get("claim")
        if (claim is None) != (state not in ("active", "verifying")):
            raise ValueError(f"{key}: an active or verifying item holds a claim, and no other item does")
        if claim is not None and not (isinstance(claim, dict) and text(claim.get("id")) and text(claim.get("owner"))):
            raise ValueError(f"{key}: a claim needs an id and an owner")
        run = item.get("run")
        if run is not None and (state != "active" or not isinstance(run, dict) or not set(run) <= set(RUN_FIELDS)
                                or not all(v is None or isinstance(v, (str, int)) for k, v in run.items() if k != "prs")
                                or not (isinstance(run.get("prs", []), list) and all(type(n) is int for n in run.get("prs", [])))):
            raise ValueError(f"{key}: run holds {', '.join(RUN_FIELDS)} of an active item only")
        if "promotes" in item and not text(item["promotes"]):
            raise ValueError(f"{key}: promotes must name an epic branch")
        defer = item.get("defer", [])
        if ("defer" in item and "promotes" not in item) or not isinstance(defer, list) \
                or not set(defer) <= set(DEFERRABLE) or len(set(defer)) != len(defer):
            raise ValueError(f"{key}: defer lists distinct stages from {', '.join(DEFERRABLE)}, "
                             "on a promotion item only")
        for field in NOTE_FIELDS:
            if item.get(field) is not None and (not text(item[field]) or state == "done"):
                raise ValueError(f"{key}: {field} must be text, and a done item has none")
        items[key] = item
    branches = [item["promotes"] for item in items.values() if "promotes" in item]
    if len(set(branches)) != len(branches):
        raise ValueError("two items promote the same branch")
    for key, item in items.items():
        if unknown := set(item.get("depends_on", [])) - items.keys():
            raise ValueError(f"{key}: unknown dependencies {', '.join(sorted(unknown))}")
    return items


def order(dependencies, rank):
    graph = TopologicalSorter(dependencies)
    try:
        graph.prepare()
    except CycleError as error:
        raise ValueError(f"dependency cycle: {' → '.join(error.args[1])}") from None
    ready = [(rank[key], key) for key in graph.get_ready()]
    heapq.heapify(ready)
    while ready:
        _, key = heapq.heappop(ready)
        yield key
        graph.done(key)
        for successor in graph.get_ready():
            heapq.heappush(ready, (rank[successor], successor))


def schedule(doc, batch=1):
    items = validate(doc)
    priorities = {name: i for i, name in enumerate(doc.get("priority_milestones", []))}
    rank = {key: (priorities.get(item.get("milestone"), len(priorities)), i)
            for i, (key, item) in enumerate(items.items())}
    dependencies = {key: item.get("depends_on", []) for key, item in items.items()}
    full = list(order(dependencies, rank))
    state = {key: item["state"] for key, item in items.items()}
    done = {key for key, s in state.items() if s == "done"}
    remaining = {key: [n for n in needs if n not in done] for key, needs in dependencies.items() if key not in done}
    blocked = {key for key, s in state.items() if s == "blocked"}
    for key in full:
        if any(n in blocked for n in remaining.get(key, ())):
            blocked.add(key)
    for key in reversed(full):  # a prerequisite takes the priority of the work it unblocks
        if key not in blocked:
            for n in remaining.get(key, ()):
                rank[n] = (min(rank[n][0], rank[key][0]), rank[n][1])
    # Within a priority, the item at the head of the longest chain of remaining work first.
    chain = {}
    for key in reversed(full):
        if key in remaining:
            chain.setdefault(key, 1)
            for n in remaining[key]:
                chain[n] = max(chain.get(n, 1), chain[key] + 1)
    rank = {key: (r[0], -chain.get(key, 1), r[1]) for key, r in rank.items()}
    active = [key for key, s in state.items() if s == "active"]
    ready = sorted((key for key, needs in remaining.items() if state[key] == "pending" and not needs), key=rank.get)
    waiting = [{"id": key, "depends_on": needs, "evidence": items[key].get("evidence")}
               for key, needs in remaining.items() if state[key] in ("pending", "blocked") and key not in ready]
    room = batch is None or len(active) < batch
    return {"repo": doc["repo"], "guide": doc.get("guide"), "remaining_order": list(order(remaining, rank)),
            "active": active, "verifying": [k for k, s in state.items() if s == "verifying"],
            "claims": {key: items[key]["claim"] for key in active + [k for k, s in state.items() if s == "verifying"]},
            "ready": ready, "waiting": waiting, "complete": not remaining,
            "next": items[ready[0]] if ready and room else None}


def load(repo):
    if not os.path.exists(work_path(repo)):
        return empty(repo)
    return read_json(work_path(repo))


class Locked:
    """The record under its lock; `save` writes only a record that validates."""

    def __init__(self, repo):
        self.repo, self.path = repo, Path(work_path(repo))

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = self.path.with_suffix(".lock").open("a")
        fcntl.flock(self.lock, fcntl.LOCK_EX)
        self.doc = load(self.repo)
        if isinstance(self.doc, dict) and self.doc.get("repo") != self.repo:
            raise ValueError(f"the record belongs to {self.doc['repo']}")
        schedule(self.doc)
        return self

    def save(self, batch=1):
        result = schedule(self.doc, batch)  # refuses an invalid record or a cycle before writing
        write_json(str(self.path), self.doc)
        return result

    def __exit__(self, *exc):
        self.lock.close()


def item_of(doc, key):
    found = next((item for item in doc["items"] if item["id"] == key), None)
    if found is None:
        raise ValueError(f"{key} is not in the work record")
    return found


def holds(item, claim_id):
    if item.get("claim") and item["claim"]["id"] != claim_id:
        raise ValueError(f"{item['id']}: provide its current --claim-id")


def add_edge(doc, key, prerequisite, evidence):
    item, _ = item_of(doc, key), item_of(doc, prerequisite)
    needs = item.setdefault("depends_on", [])
    if prerequisite in needs:
        return False
    needs.append(prerequisite)
    item.setdefault("link_evidence", {})[prerequisite] = evidence
    return True


def clear(item, *fields):
    for field in fields:
        item.pop(field, None)


# ---- commands ----

DEPENDS = re.compile(r"depends\s+on\b[\s*:_-]*(.*)", re.IGNORECASE)
EXTERNAL = re.compile(r"\b([\w.-]+/[\w.-]+#\d+)")
PULL = re.compile(r"\b(?:PR|pull request)\s*#\d+", re.IGNORECASE)


def depends_on(body):
    """[(line, [issue numbers], [external refs])] from an issue body's "Depends on" lines."""
    found = []
    for line in (body or "").splitlines():
        m = DEPENDS.search(line)
        if not m:
            continue
        rest = m.group(1)
        external = EXTERNAL.findall(rest)
        rest = PULL.sub("", EXTERNAL.sub("", rest))
        found.append((line.strip(), [int(n) for n in re.findall(r"(?<![\w/])#(\d+)", rest)], external))
    return found


def issue_body(repo, number):
    out = subprocess.run(["gh", "issue", "view", str(number), "--repo", repo, "--json", "body", "--jq", ".body"],
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise ValueError(f"cannot read issue #{number}: {out.stderr.strip() or 'gh failed'}")
    return out.stdout


def cmd_add(args):
    issues = args.issue or ([int(args.id)] if args.kind == "issue" and args.id.isdigit() else [])
    bodies = {n: issue_body(args.project, n) for n in issues} if args.from_issue else {}
    with Locked(args.project) as rec:
        doc = rec.doc
        if args.guide:
            doc["guide"] = args.guide
        if args.priority:
            doc["priority_milestones"] = args.priority
        if any(item["id"] == args.id for item in doc["items"]):
            raise ValueError(f"{args.id} is already in the work record")
        item = {"id": args.id, "kind": args.kind, "issues": issues, "milestone": args.milestone,
                "depends_on": [], "state": "pending", **({"promotes": args.promotes} if args.promotes else {}),
                **({"defer": stages(args.defer)} if args.defer else {})}
        doc["items"].append(item)
        for prerequisite in args.depends_on or ():
            add_edge(doc, args.id, prerequisite, args.evidence)
        found = {"edges": [], "missing": [], "external": [], "unread": []}
        for number, body in bodies.items():
            for line, refs, external in depends_on(body):
                found["external"] += external
                said = DEPENDS.search(line).group(1).strip()
                if not refs and not external and not re.fullmatch(r"nothing\W*", said, re.IGNORECASE):
                    found["unread"].append(line)
                for ref in refs:
                    targets = [i["id"] for i in doc["items"] if i["id"] != args.id
                               and (i["id"] == str(ref) or ref in i.get("issues", []))]
                    if not targets and ref not in found["missing"]:
                        found["missing"].append(ref)
                    for target in targets:
                        if add_edge(doc, args.id, target, f"#{number}: {line}"):
                            found["edges"].append(target)
        result = rec.save()
        return {**result, "from_issue": found} if args.from_issue else result


def cmd_link(args):
    with Locked(args.project) as rec:
        if not add_edge(rec.doc, args.id, args.depends_on[0], args.evidence):
            return schedule(rec.doc)
        return rec.save()


def take(item, owner, evidence):
    item.update(state="active", evidence=evidence, claim={"id": uuid4().hex, "owner": owner})
    clear(item, "run")


def cmd_claim(args):
    with Locked(args.project) as rec:
        doc = rec.doc
        if args.reclaim:
            item = next((i for i in doc["items"] if (i.get("claim") or {}).get("id") == args.reclaim), None)
            if item is None:
                raise ValueError("no item holds that claim; read the record and reconcile before retrying")
            item["claim"] = {"id": uuid4().hex, "owner": args.owner}
            return {**rec.save(args.batch), "claimed": item}
        plan = schedule(doc, args.batch)
        if args.id:
            item = item_of(doc, args.id)
            if args.id not in plan["ready"]:
                raise ValueError(f"{args.id} is not ready: its state is {item['state']} or a dependency is not done")
            if plan["next"] is None:
                return {**plan, "claimed": None}
        elif plan["next"] is None:
            return {**plan, "claimed": None}
        else:
            item = item_of(doc, plan["next"]["id"])
        take(item, args.owner, "claimed for dispatch")
        return {**rec.save(args.batch), "claimed": item}


def cmd_adopt(args):
    with Locked(args.project) as rec:
        item = item_of(rec.doc, args.id)
        if item["state"] not in ("pending", "blocked"):
            raise ValueError(f"{args.id} is {item['state']}; only pending or blocked work is adopted")
        take(item, args.owner, args.evidence)
        return {**rec.save(), "claimed": item}


def cmd_update(args):
    try:
        patch = json.loads(args.data)
    except ValueError:
        raise ValueError("--data must be a JSON object") from None
    if not isinstance(patch, dict) or not set(patch) <= set(RUN_FIELDS + NOTE_FIELDS):
        raise ValueError(f"--data may set {', '.join(RUN_FIELDS + NOTE_FIELDS)}")
    with Locked(args.project) as rec:
        item = item_of(rec.doc, args.id)
        holds(item, args.claim_id)
        for field, value in patch.items():
            where = item.setdefault("run", {}) if field in RUN_FIELDS else item
            if value is None:
                where.pop(field, None)
            else:
                where[field] = value
        if item.get("run") == {}:
            del item["run"]
        if item["state"] != "active" and "run" in item:
            raise ValueError(f"{args.id}: only an active item has a run")
        return rec.save()


def cmd_record(args):
    with Locked(args.project) as rec:
        item = item_of(rec.doc, args.id)
        holds(item, args.claim_id)
        if args.depends_on:
            add_edge(rec.doc, args.id, args.depends_on[0], args.evidence)
        item.update(state=args.state, evidence=args.evidence)
        if args.state == "verifying":
            if not item.get("claim"):
                raise ValueError(f"{args.id}: only claimed work waits on after-merge QA")
            clear(item, "run")
        else:
            clear(item, "claim", "run")
        if args.state == "done":
            clear(item, *NOTE_FIELDS)
        return rec.save()


def open_terminals(repo):
    directory = Path(project_dir(repo)) / "terminals"
    found = []
    for path in sorted(directory.glob("*.json")):
        ref = read_json(str(path)) or {}
        if ref.get("state") in ("opening", "open"):
            found.append(path.stem)
    return found


def merged(repo, pr):
    out = subprocess.run(["gh", "api", f"repos/{repo}/pulls/{pr}", "--jq", ".merged"], capture_output=True, text=True)
    return None if out.returncode != 0 else out.stdout.strip() == "true"


def stages(values):
    return [] if values == ["none"] else values


def cmd_defer(args):
    with Locked(args.project) as rec:
        item = item_of(rec.doc, args.id)
        item["defer"] = stages(args.defer)
        return rec.save()


def promoted_defer(repo, base):
    """The stages the promotion item of branch `base` defers, or None when no
    item promotes it or the item leaves the choice to the settings."""
    if not os.path.exists(work_path(repo)):
        return None
    for item in load(repo).get("items", []):
        if item.get("promotes") == base:
            return item.get("defer")
    return None


def promotions(doc):
    """Each promotion item's children and what they left to it (module docstring)."""
    out = {}
    for item in doc["items"]:
        if "promotes" not in item:
            continue
        deferred, kinds, unread = set(), set(), []
        for child in item.get("depends_on", []):
            path = os.path.join(project_dir(doc["repo"]), "tasks", child, "loop.json")
            try:
                with open(path, encoding="utf-8") as f:
                    saved = json.load(f)
                deferred.update(saved.get("deferred", []))
                kinds.update((saved.get("triage") or {}).get("kinds", []))
            except (OSError, ValueError, AttributeError, TypeError):
                unread.append(child)
        out[item["id"]] = {"branch": item["promotes"], "children": item.get("depends_on", []),
                           "deferred": sorted(deferred), "kinds": sorted(kinds), "unread": unread}
    return out


def branch_merged(repo, branch):
    out = subprocess.run(["gh", "pr", "list", "--repo", repo, "--head", branch, "--base", "main", "--state",
                          "merged", "--json", "number", "--jq", "length"], capture_output=True, text=True)
    return None if out.returncode != 0 else out.stdout.strip() not in ("", "0")


def violations(doc, batch, use_gh):
    plan = schedule(doc, batch)
    items = {item["id"]: item for item in doc["items"]}
    found = []
    for key in plan["active"]:
        unmet = [n for n in items[key].get("depends_on", []) if items[n]["state"] != "done"]
        if unmet:
            found.append({"id": key, "problem": f"runs before {', '.join(unmet)} is done",
                          "fix": f"work.py record --id {key} --state pending, or confirm the order with the person"})
        run = items[key].get("run") or {}
        missing = [f for f in LOCATION_FIELDS if not text(run.get(f))]
        if missing:
            found.append({"id": key, "problem": f"active with no {', '.join(missing)} in its run record",
                          "fix": f"work.py update --id {key} --claim-id {items[key]['claim']['id']} "
                                 f"--data '{{\"machine\": \"...\", \"clone\": \"...\", \"task_folder\": \"...\"}}'"})
    for task in open_terminals(doc["repo"]):
        if task not in items or items[task]["state"] != "active":
            found.append({"id": task, "problem": "a lead runs outside the work record",
                          "fix": f"work.py add/adopt --id {task}, or close its terminal"})
    from log import project_events
    launched, cleaned = set(), set()
    for row in project_events(doc["repo"]):
        (launched if row.get("event") == "launch" else cleaned if row.get("event") == "cleanup" else set()).add(
            row.get("task"))
    for item in doc["items"]:
        if item["state"] in ("done", "verifying") and item["id"] in launched - cleaned:
            found.append({"id": item["id"], "problem": f"{item['state']} after a lead ran, but the log has no cleanup",
                          "fix": "run Cleanup (ops.after_merge), which logs the cleanup event"})
    promoted = {item["promotes"]: item for item in doc["items"] if "promotes" in item}
    for key in plan["active"]:
        target = promoted.get((items[key].get("run") or {}).get("base"))
        if target is not None and key not in target.get("depends_on", []):
            found.append({"id": key, "problem": f"goes into {target['promotes']}, but its promotion "
                                                f"{target['id']} does not depend on it",
                          "fix": f"work.py link --id {target['id']} --depends-on {key} --evidence <its base>"})
    if plan["next"] is not None:
        found.append({"id": plan["next"]["id"], "problem": "ready with room in the batch, and nobody claimed it",
                      "fix": "work.py claim, or tell the person why it waits"})
    if use_gh:
        for key in plan["active"]:
            pr = (items[key].get("run") or {}).get("pr")
            if pr is not None and merged(doc["repo"], pr):
                found.append({"id": key, "problem": f"pull request #{pr} merged but the item is still active",
                              "fix": "run Cleanup, which records it done"})
        for branch, item in promoted.items():
            if item["state"] != "done" and branch_merged(doc["repo"], branch):
                found.append({"id": item["id"], "problem": f"{branch} merged into main before its promotion ran "
                                                          "the deferred checks",
                              "fix": "tell the person, and run the promotion's checks on main"})
    return found


def cmd_check(args):
    doc = load(args.project)
    found = violations(doc, args.batch, args.gh)
    return {"violations": found}, (1 if found else 0)


def followup_refs(text, repo):
    """[(line, [issue numbers])] named under `## Follow-ups` or after `until`."""
    found, inside = [], False
    url = re.compile(rf"https://github\.com/{re.escape(repo)}/issues/(\d+)")
    for line in text.splitlines():
        if re.match(r"#{1,6}\s", line):
            inside = re.match(r"#{1,6}\s+follow-ups\b", line, re.IGNORECASE) is not None
            continue
        part = line if inside else " ".join(re.findall(r"\buntil\s+#\d+", line, re.IGNORECASE))
        numbers = [int(n) for n in url.findall(part)]
        part = PULL.sub("", EXTERNAL.sub("", url.sub("", part)))
        numbers += [int(n) for n in re.findall(r"(?<![\w/])#(\d+)", part)]
        if numbers:
            found.append((line.strip(), list(dict.fromkeys(numbers))))
    return found


def cmd_followups(args):
    doc = load(args.project)
    validate(doc)
    task = item_of(doc, args.id)
    if args.file == "-":
        text = sys.stdin.read()
    else:
        with open(args.file, encoding="utf-8") as f:
            text = f.read()
    pr = (task.get("run") or {}).get("pr")
    names = [f"#{n}" for n in task.get("issues", [])] + ([f"#{pr}"] if pr else [])
    found, outside, bodies = [], [], {}
    for line, numbers in followup_refs(text, doc["repo"]):
        for number in numbers:
            targets = [i for i in doc["items"] if i["id"] != args.id
                       and (i["id"] == str(number) or number in i.get("issues", []))]
            if not targets and number not in task.get("issues", []) and number != pr and number not in outside:
                outside.append(number)
            for item in targets:
                if args.id not in item.get("depends_on", []) and item["state"] != "done":
                    found.append({"id": item["id"], "problem": f"deferred work from {args.id}, but it does not depend on it",
                                  "fix": f"work.py link --id {item['id']} --depends-on {args.id} --evidence {json.dumps(line)}"})
                if args.gh and number not in bodies:
                    bodies[number] = issue_body(args.project, number)
                    if names and not any(re.search(rf"(?<![\w/]){re.escape(n)}\b", bodies[number]) for n in names):
                        found.append({"id": item["id"], "problem": f"issue #{number}'s body does not name the work "
                                                                   f"deferred from {', '.join(names)}",
                                      "fix": f"add the deferred item, with {names[0]}, to issue #{number}'s body"})
    return {"violations": found, "outside": outside}, (1 if found else 0)


def _item_local_info(repo, item):
    """Best-effort local metadata for an item from its task folder (title, base, machine, step)."""
    run = item.get("run") or {}
    folders = []
    if text(run.get("task_folder")) and run.get("machine") in (None, "local"):
        folders.append(os.path.expanduser(run["task_folder"]))
    folders.append(os.path.join(project_dir(repo), "tasks", item["id"]))
    info = {"title": "", "base": run.get("base") or "", "machine": run.get("machine") or "", "step": "", "stage": ""}
    for folder in folders:
        if not os.path.isdir(folder):
            continue
        loop_file = os.path.join(folder, "loop.json")
        if os.path.isfile(loop_file):
            try:
                saved = read_json(loop_file)
            except ValueError:
                saved = {}
            if isinstance(saved, dict):
                triage = saved.get("triage") if isinstance(saved.get("triage"), dict) else {}
                if not info["title"] and text(triage.get("title")):
                    info["title"] = triage["title"].strip()
                if not info["base"] and text(saved.get("base")):
                    info["base"] = saved["base"].strip()
                if not info["machine"] and text(saved.get("machine")):
                    info["machine"] = saved["machine"].strip()
        status_file = os.path.join(folder, "status.jsonl")
        if os.path.isfile(status_file) and not info["step"]:
            try:
                with open(status_file, encoding="utf-8") as f:
                    for raw in f:
                        try:
                            row = json.loads(raw)
                        except ValueError:
                            continue
                        if isinstance(row, dict) and row.get("event") in ("start", "progress", "end", "stop"):
                            if text(row.get("step")):
                                info["step"] = row["step"]
                            if text(row.get("stage")):
                                info["stage"] = row["stage"]
            except OSError:
                pass
        break
    return info


def _log_item_info(repo):
    """Best-effort per-task PR, title, base, and recent actions from the project's log.jsonl."""
    from log import project_events
    per_task = {}
    recent = []
    for row in project_events(repo):
        event = row.get("event")
        task = row.get("task") or ""
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        if event == "status-report":
            recent = []
            continue
        if text(row.get("text")) and event in ("merge", "decision", "launch", "brief", "cleanup", "stall", "report"):
            recent.append(f"[{event}] {task + ': ' if task else ''}{row['text'].strip()}")
        if not task:
            continue
        rec = per_task.setdefault(task, {})
        pr = data.get("pr")
        if isinstance(pr, int) and pr > 0:
            rec["pr"] = pr
        if text(data.get("title")):
            rec["title"] = data["title"].strip()
        if text(data.get("base")):
            rec["base"] = data["base"].strip()
    return per_task, recent[-10:]


def _extract_pr(item, log_rec):
    run = item.get("run") or {}
    if isinstance(run.get("pr"), int) and run["pr"] > 0:
        return run["pr"]
    if isinstance(log_rec.get("pr"), int) and log_rec["pr"] > 0:
        return log_rec["pr"]
    sources = []
    if isinstance(item.get("evidence"), str):
        sources.append(item["evidence"])
    for h in reversed(item.get("history", [])):
        if isinstance(h, dict) and isinstance(h.get("evidence"), str):
            sources.append(h["evidence"])
    for ev in sources:
        m = re.search(r"(?:\bPR\s*#?|/pull/)(\d+)\b", ev, re.I)
        if m:
            return int(m.group(1))
    return None


def _gh_issue_title(repo, number):
    out = subprocess.run(["gh", "issue", "view", str(number), "--repo", repo, "--json", "title", "--jq", ".title"],
                         capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else ""


def _gh_pr_info(repo, pr):
    out = subprocess.run(["gh", "pr", "view", str(pr), "--repo", repo, "--json", "state,mergedAt,baseRefName"],
                         capture_output=True, text=True)
    if out.returncode != 0:
        return {}
    try:
        data = json.loads(out.stdout)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _digest_locale(repo):
    import config
    try:
        lang = config.report_settings(config.load(repo)["report"])["language"]
    except (OSError, ValueError, KeyError, TypeError):
        lang = "en"
    code = lang.casefold().replace("_", "-").split("-", 1)[0]
    return "ko" if code in ("ko", "korean", "한국어", "한글") else "en"


def cmd_digest(args):
    """Print the person's status report directly from work.json, log.jsonl and local task records."""
    doc = load(args.project)
    repo = doc["repo"]
    plan = schedule(doc)
    locale = _digest_locale(repo)
    ko = locale == "ko"
    by_id = {item["id"]: item for item in doc["items"]}
    log_info, recent = _log_item_info(repo)

    # Map promotion items (epics) and their child tasks.
    promos = [item for item in doc["items"] if "promotes" in item]
    promo_on_main = {}
    child_promo = {}
    for p in promos:
        on_main = p["state"] == "done"
        if not on_main and args.gh and branch_merged(repo, p["promotes"]):
            on_main = True
        promo_on_main[p["id"]] = on_main
        for cid in p.get("depends_on", []):
            child_promo[cid] = p

    lines = [f"# {repo}"]

    # One line per epic.
    if promos:
        lines += ["", "## 에픽" if ko else "## Epics"]
        for p in promos:
            children = [by_id[c] for c in p.get("depends_on", []) if c in by_id]
            done_n = sum(1 for c in children if c["state"] == "done")
            total_n = len(children)
            label = p.get("milestone") or p["id"]
            branch = p["promotes"]
            pr = _extract_pr(p, log_info.get(p["id"], {}))
            pr_part = f" · PR #{pr} (https://github.com/{repo}/pull/{pr})" if pr else ""
            if promo_on_main[p["id"]]:
                where = "main 반영됨" if ko else "on main"
            else:
                where = f"{p['state']}"
            progress = f"{done_n}/{total_n} 완료" if ko else f"{done_n}/{total_n} done"
            lines.append(f"- **{label}** (`{branch}`): {progress} · {where}{pr_part}")
    else:
        milestones = list(dict.fromkeys(item["milestone"] for item in doc["items"] if item.get("milestone")))
        if milestones:
            lines += ["", "## 에픽" if ko else "## Epics"]
            for ms in milestones:
                ms_items = [i for i in doc["items"] if i.get("milestone") == ms]
                done_n = sum(1 for i in ms_items if i["state"] == "done")
                progress = f"{done_n}/{len(ms_items)} 완료" if ko else f"{done_n}/{len(ms_items)} done"
                lines.append(f"- **{ms}**: {progress}")

    # Classify items into done / built / building / waiting.
    buckets = {"done": [], "built": [], "building": [], "waiting": []}
    for item in doc["items"]:
        iid = item["id"]
        local = _item_local_info(repo, item)
        lrec = log_info.get(iid, {})
        pr = _extract_pr(item, lrec)
        title = local["title"] or lrec.get("title") or ""
        if args.gh and not title and item.get("issues"):
            title = _gh_issue_title(repo, item["issues"][0])
        gh_pr = _gh_pr_info(repo, pr) if (args.gh and pr) else {}
        base = gh_pr.get("baseRefName") or local["base"] or lrec.get("base") or ""
        promo = child_promo.get(iid)
        if not base and promo:
            base = promo["promotes"]

        state = item["state"]
        step = local["step"]
        stage = local["stage"]
        if state == "done":
            group = "done"
        elif state == "verifying" or (state == "active" and pr and (stage in ("test", "merge") or step in ("redteam", "qa", "merge"))):
            group = "built"
        elif state == "active":
            group = "building"
        else:
            group = "waiting"

        # Determine branch / main placement.
        if promo:
            epic_branch = promo["promotes"]
            if promo_on_main[promo["id"]]:
                placement = "main 반영됨" if ko else "on main"
            elif state == "done" or gh_pr.get("mergedAt"):
                placement = f"`{epic_branch}`에만 반영" if ko else f"on `{epic_branch}` only"
            else:
                placement = f"대상 `{epic_branch}`" if ko else f"target `{epic_branch}`"
        elif "promotes" in item:
            if promo_on_main[iid]:
                placement = "main 반영됨" if ko else "on main"
            else:
                placement = f"`{item['promotes']}` → `main`"
        else:
            if state == "done" or (gh_pr.get("mergedAt") and (base in ("", "main"))):
                placement = "main 반영됨" if ko else "on main"
            elif base and base != "main":
                placement = f"대상 `{base}`" if ko else f"target `{base}`"
            else:
                placement = ""

        parts = [f"**{iid}**" + (f" {title}" if title else "")]
        if item.get("issues"):
            urls = ", ".join(f"#{n} (https://github.com/{repo}/issues/{n})" for n in item["issues"])
            parts.append(urls)
        if pr:
            parts.append(f"PR #{pr} (https://github.com/{repo}/pull/{pr})")
        if placement:
            parts.append(placement)
        if group in ("building", "built"):
            if local["machine"]:
                parts.append((f"머신: {local['machine']}" if ko else f"machine: {local['machine']}"))
            if step:
                parts.append((f"단계: {step}" if ko else f"step: {step}"))
            elif state == "verifying":
                parts.append("검증 중" if ko else "verifying")
        elif group == "waiting":
            if state == "blocked":
                why = item.get("waits_on") or item.get("next_action") or item.get("evidence") or ""
                parts.append((f"차단됨: {why}" if why else "차단됨") if ko else (f"blocked: {why}" if why else "blocked"))
            elif iid in plan["ready"]:
                parts.append("시작 가능" if ko else "ready")
            else:
                open_deps = [d for d in item.get("depends_on", []) if by_id.get(d, {}).get("state") != "done"]
                if open_deps:
                    deps_str = ", ".join(open_deps)
                    parts.append((f"선행 대기: {deps_str}" if ko else f"waits on: {deps_str}"))
        buckets[group].append("- " + " · ".join(parts))

    headings = {
        "done": "완료" if ko else "Done",
        "built": "빌드 완료" if ko else "Built",
        "building": "진행 중" if ko else "Building",
        "waiting": "대기 중" if ko else "Waiting",
    }
    for key in ("done", "built", "building", "waiting"):
        entries = buckets[key]
        lines += ["", f"## {headings[key]} ({len(entries)})"]
        if entries:
            lines += entries
        else:
            lines.append("- 없음" if ko else "- none")

    if recent:
        lines += ["", "## Foreman이 한 일" if ko else "## Foreman did"]
        lines += [f"- {entry}" for entry in recent]

    return "\n".join(lines)


def cmd_show(args):
    doc = load(args.project)
    plan = schedule(doc)
    rows = ["| Item | Kind | Issues | State | Machine | PR | Waits on | Next action |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    done = 0
    for item in doc["items"]:
        if item["state"] == "done":
            done += 1
            continue
        state = "ready" if item["id"] in plan["ready"] else item["state"]
        run = item.get("run") or {}
        cells = [item["id"], item["kind"], ", ".join(f"#{n}" for n in item.get("issues", [])), state,
                 str(run.get("machine") or ""), f"#{run['pr']}" if run.get("pr") else "",
                 item.get("waits_on") or "", item.get("next_action") or ""]
        rows.append("| " + " | ".join(c.replace("|", r"\|") for c in cells) + " |")
    return "\n".join(rows + ["", f"{done} done."])


# ---- migration from issue-graph.json and ledger.md ----

def ledger_rows(path):
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return {}
    cells = lambda line: [c.strip().replace(r"\|", "|") for c in re.split(r"(?<!\\)\|", line.strip()[1:-1])]
    try:
        start = lines.index("## Tasks") + 1
    except ValueError:
        return {}
    while start < len(lines) and not lines[start].strip():
        start += 1
    if start >= len(lines) or not lines[start].startswith("|"):
        return {}
    header = [h.lower() for h in cells(lines[start])]
    rows = {}
    for line in lines[start + 2:]:
        if not line.lstrip().startswith("|"):
            break
        row = dict(zip(header, cells(line)))
        if row.get("task"):
            rows[row["task"]] = row
    return rows


def migrate(repo, resolve):
    """(the proposed record, notes, conflicts)."""
    base = Path(project_dir(repo))
    graph = read_json(str(base / "issue-graph.json")) or {}
    rows = ledger_rows(base / "ledger.md")
    doc = empty(repo)
    if graph.get("guide"):
        doc["guide"] = graph["guide"]
    doc["priority_milestones"] = graph.get("priority_milestones", [])
    states = graph.get("states", {})
    notes, conflicts = [], []
    for node in graph.get("issues", []):
        key = str(node["issue"])
        item = {"id": key, "kind": "issue", "issues": [node["issue"]], "milestone": node.get("milestone"),
                "depends_on": [str(n) for n in node.get("depends_on", [])], "state": "pending"}
        if node.get("link_evidence"):
            item["link_evidence"] = dict(node["link_evidence"])
        saved = states.get(key)
        row = rows.pop(key, None)
        running = row is not None and row.get("state", "").strip().lower() not in FINISHED_ROWS
        if saved:
            item.update(state=saved["state"], evidence=saved["evidence"])
            if saved["state"] == "active":
                item["claim"] = {"id": saved.get("claim_id") or uuid4().hex, "owner": saved.get("owner") or "migrated"}
                if not saved.get("claim_id"):
                    notes.append(f"{key}: active without a claim; claimed for owner 'migrated', reclaim it")
        if running and item["state"] != "active":
            choice = resolve.get(key)
            if choice == "ledger":
                item.update(state="active", evidence=f"ledger row {key} is {row.get('state')}",
                            claim={"id": uuid4().hex, "owner": "migrated"})
            elif choice != "graph":
                conflicts.append({"id": key, "graph": item["state"], "ledger": row.get("state"),
                                  "resolve": f"--resolve {key}=graph or {key}=ledger"})
        if row is not None and item["state"] == "active":
            run = {f: row.get(f.replace("_", " ")) or None for f in ("machine", "clone", "task_folder", "gate_hash")}
            pr = re.match(r"#?(\d+)", row.get("pr") or "")
            run["pr"] = int(pr.group(1)) if pr else None
            run = {k: v for k, v in run.items() if v is not None}
            if run:
                item["run"] = run
            for src, dst in (("waits on", "waits_on"), ("next action", "next_action")):
                if row.get(src):
                    item[dst] = row[src]
        doc["items"].append(item)
    for task, row in rows.items():
        if row.get("state", "").strip().lower() in FINISHED_ROWS or not NAME.fullmatch(task):
            notes.append(f"{task}: finished ledger row dropped")
            continue
        kind = "issue" if task.isdigit() else "chore"
        choice = resolve.get(task)
        if choice == "drop":
            notes.append(f"{task}: ledger row dropped as resolved")
        elif choice == "keep":
            item = {"id": task, "kind": kind, "issues": [int(task)] if task.isdigit() else [],
                    "milestone": None, "depends_on": [], "state": "active",
                    "evidence": f"ledger row {task} is {row.get('state') or 'unset'}"}
            if row.get("state", "").strip().lower() == "blocked":
                item["state"] = "blocked"
            else:
                item["claim"] = {"id": uuid4().hex, "owner": "migrated"}
            doc["items"].append(item)
        else:
            conflicts.append({"id": task, "graph": None, "ledger": row.get("state"),
                              "resolve": f"--resolve {task}=keep (it still runs, as an active {kind}) or {task}=drop"})
    schedule(doc)
    return doc, notes, conflicts


def cmd_migrate(args):
    resolve = {}
    for entry in args.resolve or ():
        key, _, choice = entry.partition("=")
        if choice not in ("graph", "ledger", "keep", "drop"):
            raise ValueError("--resolve takes ID=graph, ID=ledger, ID=keep or ID=drop")
        resolve[key] = choice
    if os.path.exists(work_path(args.project)):
        raise ValueError("the work record already exists")
    doc, notes, conflicts = migrate(args.project, resolve)
    result = {"notes": notes, "conflicts": conflicts, "written": False, "record": doc}
    if args.write:
        if conflicts:
            return result, 2
        write_json(work_path(args.project), doc)
        base = Path(project_dir(args.project))
        for name in ("issue-graph.json", "ledger.md"):
            if (base / name).exists():
                (base / name).rename(base / (name + ".migrated"))
        result["written"] = True
    return result, 0


# ---- arguments ----

def batch_limit(value):
    if value == "none":
        return None
    if not value.isdigit() or int(value) <= 0:
        raise argparse.ArgumentTypeError("use a positive number or none")
    return int(value)


NEEDS = {
    "read": (), "show": (), "digest": (), "check": (), "migrate": (), "followups": ("id", "file"),
    "add": ("id", "kind"), "link": ("id", "depends_on", "evidence"), "claim": ("owner",),
    "adopt": ("id", "owner", "evidence"), "update": ("id", "data"), "record": ("id", "state", "evidence"),
    "defer": ("id", "defer"),
}
ALLOWED = {
    "read": {"batch"}, "show": set(), "digest": {"gh"}, "check": {"batch", "gh"}, "migrate": {"resolve", "write"},
    "followups": {"id", "file", "gh"},
    "add": {"id", "kind", "issue", "milestone", "depends_on", "evidence", "guide", "priority", "from_issue",
            "promotes", "defer"}, "defer": {"id", "defer"},
    "link": {"id", "depends_on", "evidence"}, "claim": {"owner", "batch", "id", "reclaim"},
    "adopt": {"id", "owner", "evidence"}, "update": {"id", "claim_id", "data"},
    "record": {"id", "state", "evidence", "claim_id", "depends_on"},
}
OPTIONS = ("id", "kind", "issue", "milestone", "depends_on", "evidence", "guide", "priority", "owner", "batch",
           "reclaim", "claim_id", "data", "state", "gh", "resolve", "write", "from_issue", "file", "promotes", "defer")
DEFAULTS = {"batch": 1, "gh": False, "write": False, "from_issue": False}


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=sorted(NEEDS))
    ap.add_argument("--project", required=True, metavar="OWNER/REPO")
    ap.add_argument("--id")
    ap.add_argument("--kind", choices=KINDS)
    ap.add_argument("--issue", type=int, action="append")
    ap.add_argument("--milestone")
    ap.add_argument("--depends-on", action="append")
    ap.add_argument("--evidence")
    ap.add_argument("--file", help="followups: the handoff or pull request body; - reads stdin")
    ap.add_argument("--from-issue", action="store_true", help="add: link what the issues' Depends on lines name")
    ap.add_argument("--guide")
    ap.add_argument("--promotes", metavar="BRANCH", help="add: the epic branch this item merges into main")
    ap.add_argument("--defer", action="append", metavar="STAGE",
                    help="add, defer: a stage the epic's tasks leave to the promotion, or none")
    ap.add_argument("--priority", action="append", help="add: a priority milestone, in order")
    ap.add_argument("--owner", help="the Foreman session")
    ap.add_argument("--batch", type=batch_limit, default=1, help="most items active at once, or none (default 1)")
    ap.add_argument("--reclaim", metavar="CLAIM_ID")
    ap.add_argument("--claim-id")
    ap.add_argument("--data")
    ap.add_argument("--state", choices=("pending", "blocked", "verifying", "done"))
    ap.add_argument("--gh", action="store_true", help="check: also ask GitHub whether active pull requests merged; "
                                                       "followups: also read the named issues' bodies")
    ap.add_argument("--resolve", action="append", metavar="ID=graph|ledger|keep|drop")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args(argv)
    if not REPO.fullmatch(args.project):
        ap.error("--project must look like owner/name")
    for name in NEEDS[args.command]:
        value = getattr(args, name)
        if value is None or (isinstance(value, str) and not value.strip()):
            ap.error(f"{args.command} needs --{name.replace('_', '-')}")
    for name in OPTIONS:
        if name not in ALLOWED[args.command] and getattr(args, name) not in (None, DEFAULTS.get(name)):
            ap.error(f"{args.command} does not take --{name.replace('_', '-')}")
    if args.id is not None and not NAME.fullmatch(args.id):
        ap.error("--id may hold letters, digits, '.', '_' and '-' only")
    if args.depends_on and (args.command in ("link", "record") and len(args.depends_on) != 1):
        ap.error(f"{args.command} takes one --depends-on")
    if args.depends_on and not text(args.evidence):
        ap.error("--depends-on needs --evidence")
    if args.command == "record" and args.depends_on and args.state != "pending":
        ap.error("record takes --depends-on only with --state pending")
    if args.command == "add" and args.kind == "issue" and not args.issue and not args.id.isdigit():
        ap.error("an issue item whose id is not its issue number needs --issue")
    if args.defer and (not set(args.defer) <= set(DEFERRABLE) | {"none"}
                       or ("none" in args.defer and len(args.defer) > 1)):
        ap.error(f"--defer takes stages from {', '.join(DEFERRABLE)}, or none alone")
    if args.command == "add" and args.defer and not args.promotes:
        ap.error("--defer goes on a promotion item (--promotes)")
    if args.from_issue and args.kind != "issue":
        ap.error("--from-issue reads an issue; a chore has none")
    path = work_path(args.project)
    code = 0
    try:
        if args.command == "read":
            doc = load(args.project)
            result = {**schedule(doc, args.batch), "promotions": promotions(doc)}
            result["runs"] = {item["id"]: item["run"] for item in doc["items"] if item.get("run")}
        elif args.command == "show":
            print(cmd_show(args))
            return 0
        elif args.command == "digest":
            print(cmd_digest(args))
            return 0
        elif args.command in ("check", "migrate", "followups"):
            result, code = globals()[f"cmd_{args.command}"](args)
        else:
            result = globals()[f"cmd_{args.command}"](args)
    except (OSError, ValueError) as error:
        print(f"work.py: {path}: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

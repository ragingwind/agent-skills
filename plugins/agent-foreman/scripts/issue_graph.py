#!/usr/bin/env python3
"""Select one issue at a time from a guide's remaining-work dependency graph."""

import argparse
import fcntl
from graphlib import CycleError, TopologicalSorter
import heapq
import json
from pathlib import Path
import sys
from uuid import uuid4

from config import REPO, read_json, write_json


STATES = ("active", "blocked", "done")


def text(value):
    return isinstance(value, str) and bool(value.strip())


def issue_order(dependencies, rank):
    graph = TopologicalSorter(dependencies)
    try:
        graph.prepare()
    except CycleError as error:
        raise ValueError(f"issue dependency cycle: {' → '.join(map(str, error.args[1]))}") from None
    ready = [(rank[issue], issue) for issue in graph.get_ready()]
    heapq.heapify(ready)
    while ready:
        _, issue = heapq.heappop(ready)
        yield issue
        graph.done(issue)
        for successor in graph.get_ready():
            heapq.heappush(ready, (rank[successor], successor))


def schedule(document):
    if (not isinstance(document, dict) or not text(document.get("repo")) or not REPO.fullmatch(document["repo"])
            or not text(document.get("guide")) or not isinstance(document.get("issues"), list)):
        raise ValueError("provide repo (owner/name), the work guide, and a list of issues")
    priorities = document.get("priority_milestones", [])
    if not isinstance(priorities, list) or not all(text(name) for name in priorities) or len(set(priorities)) != len(priorities):
        raise ValueError("priority_milestones must be an ordered list of distinct milestone names")
    by_milestone = {name: i for i, name in enumerate(priorities)}
    issues, dependencies, rank = {}, {}, {}
    for i, row in enumerate(document["issues"]):
        if not isinstance(row, dict) or type(row.get("issue")) is not int or row["issue"] <= 0:
            raise ValueError("each node needs a positive GitHub issue number")
        issue, milestone, needs = row["issue"], row.get("milestone"), row.get("depends_on")
        if issue in issues:
            raise ValueError(f"duplicate issue #{issue}")
        if milestone is not None and not text(milestone):
            raise ValueError(f"#{issue}: milestone must be a name or null")
        if (not isinstance(needs, list) or not all(type(n) is int and n > 0 for n in needs)
                or len(set(needs)) != len(needs)):
            raise ValueError(f"#{issue}: depends_on must contain distinct issue numbers")
        links = row.get("link_evidence", {})
        if (not isinstance(links, dict) or not all(text(note) for note in links.values())
                or not set(links) <= {str(n) for n in needs}):
            raise ValueError(f"#{issue}: link_evidence must map its dependencies to evidence")
        issues[issue], dependencies[issue] = row, needs
        rank[issue] = (by_milestone.get(milestone, len(priorities)), i)
    for issue, needs in dependencies.items():
        if unknown := set(needs) - issues.keys():
            raise ValueError(f"#{issue}: unknown dependencies {', '.join(map(str, sorted(unknown)))}")

    states = document.get("states", {})
    if not isinstance(states, dict):
        raise ValueError("states must map issue numbers to state and evidence")
    known = {str(issue): issue for issue in issues}
    for key, record in states.items():
        if (key not in known or not isinstance(record, dict) or record.get("state") not in STATES
                or not text(record.get("evidence"))):
            raise ValueError(f"#{key}: expected a graph issue with an active, blocked or done state and evidence")
        if ("claim_id" in record or "owner" in record) and (
            record["state"] != "active" or not text(record.get("claim_id")) or not text(record.get("owner"))
        ):
            raise ValueError(f"#{key}: a claim needs an active issue, owner and claim ID")
    full_order = list(issue_order(dependencies, rank))
    done = {known[key] for key, record in states.items() if record["state"] == "done"}
    remaining = {issue: [n for n in needs if n not in done] for issue, needs in dependencies.items() if issue not in done}
    blocked = {known[key] for key, record in states.items() if record["state"] == "blocked"}
    for issue in full_order:
        if any(prerequisite in blocked for prerequisite in remaining.get(issue, ())):
            blocked.add(issue)
    for issue in reversed(full_order):
        if issue in blocked:
            continue
        for prerequisite in remaining.get(issue, ()):
            priority, position = rank[prerequisite]
            rank[prerequisite] = (min(priority, rank[issue][0]), position)
    active = [known[key] for key, record in states.items() if record["state"] == "active"]
    claims = {str(issue): states[str(issue)] for issue in active if states[str(issue)].get("claim_id")}
    ready = sorted((issue for issue, needs in remaining.items() if not needs and str(issue) not in states), key=rank.get)
    waiting = [{"issue": issue, "depends_on": needs, "evidence": states.get(str(issue), {}).get("evidence")}
               for issue, needs in remaining.items() if issue not in active and issue not in ready]
    return {"repo": document["repo"], "guide": document["guide"], "remaining_order": list(issue_order(remaining, rank)),
            "active": active, "claims": claims, "ready": ready, "waiting": waiting, "complete": not remaining,
            "next": issues[ready[0]] if ready and not active else None}


def update(path, args):
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        document = read_json(path)
        before = schedule(document)
        states = document.setdefault("states", {})
        if args.command == "claim":
            claimed = before["next"]
            if args.reclaim:
                active = before["active"]
                if len(active) != 1 or states[str(active[0])].get("claim_id") != args.reclaim:
                    raise ValueError("the active claim changed; read the graph and reconcile before retrying")
                claimed = next(row for row in document["issues"] if row["issue"] == active[0])
            if claimed is not None:
                issue = str(claimed["issue"])
                states[issue] = {"state": "active", "evidence": "claimed for dispatch", "owner": args.owner,
                                 "claim_id": uuid4().hex}
            result = {**schedule(document), "claimed": claimed}
            if claimed is not None:
                write_json(path, document)
            return result
        issue = str(args.issue)
        rows = {row["issue"]: row for row in document["issues"]}
        if args.command == "link":
            if unknown := sorted({args.issue, args.depends_on} - rows.keys()):
                raise ValueError(f"{', '.join(f'#{n}' for n in unknown)} not in the issue graph")
            row = rows[args.issue]
            if args.depends_on in row["depends_on"]:
                return before
            row["depends_on"].append(args.depends_on)
            row.setdefault("link_evidence", {})[str(args.depends_on)] = args.evidence
            result = schedule(document)  # refuses a cycle before anything is written
            write_json(path, document)
            return result
        if args.issue not in rows:
            raise ValueError(f"#{issue} is not in the issue graph")
        if states.get(issue, {}).get("claim_id") != args.claim_id:
            raise ValueError(f"#{issue}: provide the current --claim-id before changing the issue state")
        if args.state == "pending":
            states.pop(issue, None)
        else:
            states[issue] = {"state": args.state, "evidence": args.evidence}
        result = schedule(document)
        write_json(path, document)
        return result


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("read", "claim", "record", "link"))
    parser.add_argument("--file", type=Path, required=True)
    parser.add_argument("--issue", type=int)
    parser.add_argument("--depends-on", type=int, help="link: the issue that --issue must wait for")
    parser.add_argument("--state", choices=("pending", "blocked", "done"))
    parser.add_argument("--evidence")
    parser.add_argument("--owner", help="claim: Foreman session identifier")
    parser.add_argument("--reclaim", metavar="CLAIM_ID", help="claim: take over the verified inactive owner's claim")
    parser.add_argument("--claim-id", help="record: the current claim ID for an active issue")
    args = parser.parse_args(argv)
    if args.command == "record":
        if not (args.issue and args.state and text(args.evidence)):
            parser.error("record needs --issue, --state and --evidence")
        if args.depends_on is not None:
            parser.error("--depends-on is only for link")
    elif args.command == "link":
        if not (args.issue and args.depends_on and text(args.evidence)):
            parser.error("link needs --issue, --depends-on and --evidence")
        if args.state is not None or args.claim_id is not None:
            parser.error("--state and --claim-id are only for record")
    elif any(value is not None for value in (args.issue, args.state, args.evidence, args.claim_id, args.depends_on)):
        parser.error("--issue, --state, --evidence, --claim-id and --depends-on are only for record and link")
    if args.command == "claim":
        if not text(args.owner):
            parser.error("claim needs --owner")
        if args.reclaim is not None and not text(args.reclaim):
            parser.error("--reclaim needs a claim ID")
    elif args.owner is not None or args.reclaim is not None:
        parser.error("--owner and --reclaim are only for claim")
    path = args.file.expanduser().resolve()
    try:
        result = schedule(read_json(path)) if args.command == "read" else update(path, args)
    except (OSError, ValueError) as error:
        print(f"issue_graph.py: {path}: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

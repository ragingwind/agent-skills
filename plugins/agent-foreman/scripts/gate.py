#!/usr/bin/env python3
"""A task's pass conditions, as code: the foreman writes the gate file, the
lead runs it before it reports ready, and the foreman runs it again before
it merges.

Usage:
  gate.py template --loop LOOP.json [--pr N]
  gate.py hash GATE.json
  gate.py run GATE.json [--pr N] [--cwd CLONE] [--task-dir DIR] [--skip CHECK,...] [--before-ready | --before-qa] [--sha HEX]
  gate.py record --step ID --task-dir DIR [--cwd CLONE]

`record` checks one step's evidence when it ends, before the task goes on:
the evidence its end line gives (--done), and the checks listed by the step:
  work-breakdown  plan.md's work breakdown with test, status and commit columns
  scenario-plan   scenario.md's steps, each with commands and Expect lines a machine can run
  commits         every done row has a commit in the clone and in HEAD's history
  focused-tests   a "Tests near the change" entry under plan.md's Checks
  smoke           a "Smoke" entry under plan.md's Checks
  scenario-run    scenario.md's Agent outputs, closing verdict and Ran at line (scenario.py run --write)
  handoff         handoff.md with its required sections
  a role's step   the role's latest completed answer in reviews/ and its verdict
It prints one JSON object. Exit 0 means every record is present. Exit 6
reports missing evidence.

A gate file:
  {"repo": "owner/name", "pr": 12, "checks": [{"check": "<name>", ...}, ...]}

`template` builds the standard gate from the task's `loop.json` (`loop.py
render --json`), so the gate and the loop come from one place. The foreman
writes it with the brief, before the pull request exists, so "pr" may be
null; `run --pr N` names the pull request then. A file that names one and a
different --pr is refused.

The lead can write in its task folder, so the foreman records the gate
file's `hash` with the brief and passes it to every run it makes with --sha:
a changed gate file blocks. The `loop-file` check does the same for
`loop.json`, whose hash the template writes into the gate file.

Checks (each may say "severity": "warn" to report without blocking):
  pr-open         the pull request exists and is open
  target          the pull request targets "base", the branch the task was
                  triaged and briefed for; a retargeted pull request needs
                  triage and a rebrief, which writes a new gate
  loop-file       the task folder's loop.json has the "sha256" in the check
  steps           the task folder's status.jsonl has an `end` line for each
                  step in "ids" (status.py note)
  docs            the task folder's records: every row of plan.md's work
                  breakdown is done, handoff.md has its sections, and
                  scenario.md's closing verdict is pass with every Agent block
                  filled (not for a trivial task)
  ci              every status check finished and passed
  base-fresh      the head contains the base branch's head
  verdict         an agent of "role" whose latest answer in the
                  task folder's reviews/ (launch.py --role) ends with a
                  `Verdict:` in "accept", given at the head SHA (with --cwd,
                  also at an earlier SHA whose change is the same), on a
                  profile outside the optional "not_profiles" list. With "posted":
                  true, that answer also counts only when a comment on the
                  pull request holds it whole, as `loop.py post` writes it
  tests-weakened  no removed test file, added skip marker, edited CI file,
                  changed coverage threshold or edited agent instructions
                  (`.claude/`, `CLAUDE.md`, `.agents/`, `.codex/`,
                  `AGENTS.md`), except the kinds in
                  "allow" (removed-test, skip-marker, ci-edit, coverage,
                  agent-files)
  size            additions + deletions at most "max_lines"
  ready           the pull request is no longer a draft
  command         "run" exits 0 in the clone (--cwd), which must be at the
                  pull request head with no uncommitted changes to tracked
                  files, or the check blocks unrun; it gets AF_REPO, AF_PR,
                  AF_TASK, AF_TASK_DIR, AF_BASE, AF_BASE_SHA (the base
                  branch's head on GitHub) and AF_HEAD in its environment.
                  The log captures stdout and stderr in order. The evidence
                  gives the last three lines and the log path. Logs go to
                  gate-logs/ in the task folder or to the temporary directory.
                  With "from_base": PATH instead of "run", the gate takes the
                  script at PATH from AF_BASE_SHA itself (fetched from origin
                  when the clone lacks it) and runs that: the lead's own
                  copy, and its refs, do not count; a script it cannot get
                  blocks

A project's own checks (`gate` in its settings, carried in loop.json) are
command checks with a "name", appended by `template`; the name stands for the
check in the report and in --skip. An unnamed command check is the project's
full tests (`tests.full`), named `command`. It has "full": true and runs
through fulltest.py: one full test run at a time on the machine, and none
when the disk has less than "min_free_gb" free (exit 75, `fulltest.py: not
run`).

--before-ready skips `ready` and every check marked "at": "merge": the lead
runs the gate before the verification session. For QA-owned full tests,
--before-qa defers the QA verdict and full-test record, then saves the test
request on a passing draft. --before-ready then requires both at the exact
head, or at an earlier head after a clean rebase (with --cwd: the same change
by git patch-id, with or without context lines, and the base commits gained
since QA touch none of the pull request's files). --skip names checks to leave
out; a verdict check is named with its role, `verdict:qa`, and only when the
person said so.

`run` prints one JSON object and exits 0 when nothing blocks, 6 when a check
blocks, 2 on bad arguments, 1 when gh or git fails. With --task-dir it also
appends the result's summary to the task folder's gates.jsonl, for the retro;
the lead can write there too, so nothing trusts it as proof of a pass.
"""
import argparse
from graphlib import CycleError, TopologicalSorter
import fnmatch
from collections import defaultdict
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

from common import utc_now, write_json

EXIT_GATE_FAILED = 6
TEST_PATHS = ["**/tests/**", "**/test/**", "**/__tests__/**", "**/*_test.*", "**/test_*.*", "**/*.test.*",
              "**/*.spec.*", "**/spec/**"]
CI_PATHS = ["**/.github/workflows/**", "**/.gitlab-ci.yml", "**/Jenkinsfile", "**/.circleci/**",
            "**/azure-pipelines.yml"]
AGENT_PATHS = ["**/.claude/**", "**/CLAUDE.md", "**/CLAUDE.local.md", "**/.agents/**", "**/.codex/**",
               "**/AGENTS.md"]
SKIP_MARKERS = re.compile(r"@pytest\.mark\.(skip|xfail)|\b(it|test|describe)\.skip\(|\bx(it|describe)\(|"
                          r"\bt\.Skip(Now|f)?\(|@Ignore\b|@Disabled\b|#\[ignore\]|unittest\.skip|\.only\(")
COVERAGE = re.compile(r"fail_under|fail-under|cov-fail-under|coverageThreshold|min(imum)?_coverage", re.I)
PASSED = {"SUCCESS", "NEUTRAL", "SKIPPED"}
HANDOFF_SECTIONS = ("Purpose", "Decisions", "Tests", "Not touched", "Follow-ups")
VERDICT = re.compile(r"^Verdict:\s*([A-Za-z][\w-]*)\W*$", re.I)
CHECK_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")
PROJECT_CHECK_KEYS = {"check", "name", "run", "from_base", "severity", "at"}
FULLTEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fulltest.py")


def matches(path, pattern):
    pat = pattern[3:] if pattern.startswith("**/") else pattern
    return fnmatch.fnmatch("/" + path, "*/" + pat) or fnmatch.fnmatch(path, pat)


def sha256_file(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def last_verdict(text):
    """The word on the answer's last `Verdict:` line, lower case, or "". Bold,
    backticks or a period around the line do not count against it."""
    found = ""
    for line in str(text or "").splitlines():
        m = VERDICT.match(line.strip().strip("*_`> ").strip())
        if m:
            found = m.group(1).lower()
    return found


def answer_comment(role, agent, number, meta, text):
    """The pull request comment that holds a saved answer whole: `loop.py post` writes it, and a verdict check
    with "posted" looks for it."""
    head = meta.get("head") or ""
    return (f"## {role} answer by {agent} on #{number} at {head[:7]}\n\n{str(text).strip()}\n\n---\n"
            f"{agent} ran on {meta.get('profile')} ({meta.get('model')}) at {head}, and ended at "
            f"{meta.get('ended')}. The answer is saved in the task folder's reviews/, session "
            f"{meta.get('session_id')}.\n")


def same_body(a, b):
    """Two comment bodies are the same text, line endings and trailing spaces aside."""
    def norm(t):
        return "\n".join(line.rstrip() for line in str(t).replace("\r\n", "\n").strip().splitlines())
    return norm(a) == norm(b)


def gh_pages(*args):
    """Every item of a `gh api --paginate` list: gh prints one JSON array per page. RuntimeError when gh fails."""
    out = subprocess.run(["gh", *args], capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {out.stderr.strip()[:300]}")
    items, i, decoder, text = [], 0, json.JSONDecoder(), out.stdout
    while True:
        while i < len(text) and text[i].isspace():
            i += 1
        if i == len(text):
            return items
        page, i = decoder.raw_decode(text, i)
        items += page if isinstance(page, list) else [page]


def gh_json(*args):
    out = subprocess.run(["gh", *args], capture_output=True, text=True)
    if out.returncode != 0:
        print(f"gate.py: gh {' '.join(args[:3])} failed: {out.stderr.strip()[:300]}", file=sys.stderr)
        sys.exit(1)
    return json.loads(out.stdout or "null")


def fetch(repo, pr, comments=False):
    """Everything the checks read about one pull request; its comments too when a check needs them."""
    view = gh_json("pr", "view", str(pr), "--repo", repo, "--json",
                   "number,state,isDraft,baseRefName,baseRefOid,headRefOid,additions,deletions,statusCheckRollup,body")
    files = gh_json("api", "--paginate", f"repos/{repo}/pulls/{pr}/files?per_page=100")
    compare = gh_json("api", f"repos/{repo}/compare/{view['baseRefName']}...{view['headRefOid']}")
    view["files"] = files
    view["behind_by"] = compare.get("behind_by")
    if comments:
        try:
            view["comments"] = gh_pages("api", "--paginate", f"repos/{repo}/issues/{pr}/comments?per_page=100")
        except RuntimeError as e:
            print(f"gate.py: {e}", file=sys.stderr)
            sys.exit(1)
    return view


def same_sha(a, b):
    a, b = a.lower(), b.lower()
    return len(min(a, b, key=len)) >= 7 and (a.startswith(b) or b.startswith(a))


def same_change(cwd, base, a, b):
    """How two commits carry the same change against the base, as after a
    clean rebase, or False: the `git patch-id` of each one's squashed diff from
    its merge base with the base branch, then the same diff without context
    lines (a rebase that moved only neighbouring lines), or else the ordered
    verbatim patch-ids of each one's own commits. On a stacked rebase, the old lower-layer commits
    must form a prefix that matches the current base's first-parent tip
    commits in order. Both lower layers must start from the default branch
    advertised by origin. The fallback also rejects merges outside the base
    because a merge can introduce its own edits."""
    base_ref = f"refs/remotes/origin/{base}"

    def run(*args, stdin=None, timeout=None):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, input=stdin, timeout=timeout)

    def patch_id(diff, mode):
        pid = run("patch-id", mode, stdin=diff.stdout)
        if diff.returncode != 0 or pid.returncode != 0 or not pid.stdout.strip():
            return None
        return pid.stdout.split()[0]

    def patch_ids(revisions):
        ids = []
        for revision in revisions:
            current = patch_id(run("show", "--pretty=format:", "--patch", revision), "--verbatim")
            if current is None:
                return None
            ids.append(current)
        return ids

    def squashed(sha, *options):
        mb = run("merge-base", base_commit, sha)
        return patch_id(run("diff", *options, mb.stdout.strip(), sha), "--stable") if mb.returncode == 0 else None

    def own_commits(sha):
        comparison = f"{base_commit}...{sha}"
        merges = run("rev-list", "--right-only", "--merges", comparison)
        if merges.returncode != 0 or merges.stdout.strip():
            return None
        history = run("rev-list", "--right-only", "--reverse", comparison)
        revs = run("rev-list", "--cherry-pick", "--right-only", "--no-merges", "--reverse", comparison)
        if history.returncode != 0 or revs.returncode != 0:
            return None
        commits, layer = history.stdout.split(), revs.stdout.split()
        if not layer or commits[-len(layer):] != layer:
            return None
        lower_layer = commits[:-len(layer)]
        if lower_layer:
            base_tip = run("rev-list", "--first-parent", "--parents", "--max-count", str(len(lower_layer)),
                           base_commit)
            rebased_history = [line.split() for line in reversed(base_tip.stdout.splitlines())]
            if base_tip.returncode != 0 or len(rebased_history) != len(lower_layer):
                return None
            if any(len(commit_and_parents) != 2 for commit_and_parents in rebased_history):
                return None
            for parent in (f"{lower_layer[0]}^1", rebased_history[0][1]):
                if run("merge-base", "--is-ancestor", parent, default_commit).returncode != 0:
                    return None
            old_lower_ids = patch_ids(lower_layer)
            if old_lower_ids is None or old_lower_ids != patch_ids(commit for commit, _ in rebased_history):
                return None
        return patch_ids(layer)

    for sha in (a, b):
        if run("cat-file", "-e", f"{sha}^{{commit}}").returncode != 0:
            run("fetch", "--quiet", "origin", sha)
    resolved_base = run("rev-parse", "--verify", f"{base_ref}^{{commit}}")
    if resolved_base.returncode != 0:
        return False
    base_commit = resolved_base.stdout.strip()
    for options, how in (((), "the same patch"), (("--unified=0",), "the same patch without context lines")):
        first = squashed(a, *options)
        if first is not None and first == squashed(b, *options):
            return how

    try:
        advertised = run("ls-remote", "--symref", "origin", "HEAD", timeout=10)
    except (subprocess.TimeoutExpired, UnicodeError):
        return False
    default = re.fullmatch(r"ref: (refs/heads/[^\t\n]+)\tHEAD\n([0-9a-f]{40}|[0-9a-f]{64})\tHEAD\n?",
                           advertised.stdout)
    if advertised.returncode != 0 or default is None:
        return False
    default_ref, default_commit = default.groups()
    if default_ref == f"refs/heads/{base}" or default_commit == base_commit:
        return False
    if run("check-ref-format", default_ref).returncode != 0:
        return False
    default_object = run("cat-file", "-t", default_commit)
    if default_object.returncode != 0 or default_object.stdout.strip() != "commit":
        return False

    mine = own_commits(a)
    return mine is not None and mine == own_commits(b) and "the same commits"


def rebase_keeps_qa(cwd, base, old, new):
    """None when QA's full tests at `old` still hold at `new`: the two heads carry the same change, and the
    base commits gained between their merge bases touch none of the pull request's files. Otherwise why not."""
    if not same_change(cwd, base, old, new):
        return "not the change QA tested (patch-id), or that head is missing"

    def git(*args):
        out = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True)
        return out.stdout.split("\n") if out.returncode == 0 else None

    bases = [git("merge-base", f"refs/remotes/origin/{base}", sha) for sha in (old, new)]
    if None in bases:
        return f"no merge base with {base}"
    old_base, new_base = (lines[0] for lines in bases)
    gained = git("diff", "--name-only", "--no-renames", old_base, new_base)
    changed = git("diff", "--name-only", "--no-renames", new_base, new)
    if gained is None or changed is None:
        return "git diff failed"
    touched = sorted((set(gained) & set(changed)) - {""})
    if touched:
        return f"base commits gained since QA touch {', '.join(touched[:5])}"
    return None


def qa_evidence(ctx, scope, launch):
    """(QA full-test proof or None, evidence note or None) for one QA launch: its run at the current head, or
    its run at an earlier head carried across a clean rebase (rebase_keeps_qa)."""
    from pathlib import Path
    from fulltest import LAUNCH_ID, QA_RESULTS, json_object, qa_proof
    if not isinstance(launch, str) or not LAUNCH_ID.fullmatch(launch):
        return None, None
    proof = qa_proof(ctx["task_dir"], scope, launch=launch)
    if proof:
        return proof, None
    tested = json_object(Path(ctx["task_dir"]) / QA_RESULTS / f"{launch}.json").get("scope")
    same = ("head", "base_sha")
    if (not isinstance(tested, dict) or not isinstance(tested.get("head"), str) or tested["head"] == scope["head"]
            or {k: v for k, v in tested.items() if k not in same} != {k: v for k, v in scope.items() if k not in same}):
        return None, None
    moved = f"QA at {tested['head'][:7]}, head {scope['head'][:7]}"
    if not ctx.get("cwd"):
        return None, f"{moved}: not carried, needs --cwd"
    why_not = rebase_keeps_qa(ctx["cwd"], scope["base"], tested["head"], scope["head"])
    if why_not:
        return None, f"{moved}: not carried, {why_not}"
    proof = qa_proof(ctx["task_dir"], tested, launch=launch)
    if not proof:
        return None, None
    return proof, f"{moved}: carried, same change and the gained base commits touch none of its files"


def section(body, name):
    """The text under `## name` up to the next `## ` heading, or None."""
    m = re.search(rf"^##\s+{re.escape(name)}\b[^\n]*\n(.*?)(?=^##\s|\Z)", body or "", re.M | re.S | re.I)
    return m.group(1) if m else None


def read_task_file(ctx, name):
    try:
        with open(os.path.join(ctx["task_dir"], name), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def check_pr_open(pr, spec, ctx):
    return pr["state"] == "OPEN", f"state {pr['state']}"


def check_loop_file(pr, spec, ctx):
    if not ctx.get("task_dir"):
        return False, "needs --task-dir"
    path = os.path.join(ctx["task_dir"], "loop.json")
    if not os.path.isfile(path):
        return False, "no loop.json in the task folder"
    found = sha256_file(path)
    return found == spec.get("sha256"), ("loop.json is the one in the brief" if found == spec.get("sha256")
                                         else "loop.json changed after the brief")


def plan_round_problem(rows, step):
    from status import active_round
    ends = [index for index, row in enumerate(rows) if row.get("event") == "end" and row.get("step") == step]
    if not ends:
        return None
    end = ends[-1]
    for row in rows[end + 1:]:
        same_step = row.get("step") == step
        if ((same_step and row.get("event") == "start")
                or (step == "plan-check" and ((same_step and row.get("event") == "stop")
                    or (row.get("event") == "end" and row.get("to") == step)))):
            return "the latest attempt has no end record"
    expected = active_round(rows[:end], step)
    actual = rows[end].get("round")
    if type(actual) is int and expected is not None and expected != actual:
        return f"expected round {expected}, recorded {actual}"
    return None


def rejected_evidence(rows):
    pending = {}
    for row in rows:
        if "retry_target" in row:
            pending[row["step"]] = row
        elif row.get("event") == "end":
            pending.pop(row.get("step"), None)
    return pending


def check_steps(pr, spec, ctx):
    if not ctx.get("task_dir"):
        return False, "needs --task-dir"
    rows = _jsonl_rows(os.path.join(ctx["task_dir"], "status.jsonl"))
    for step, rejected in rejected_evidence(rows).items():
        if step in spec.get("ids", []):
            return False, f"{step}: {rejected.get('refused') or rejected.get('blocked', '')}"
    if "verify" in spec.get("ids", []):
        verify = next((row for row in reversed(rows) if row.get("step") == "verify"
                       and row.get("event") in ("start", "end")), {})
        if verify.get("event") == "start":
            return False, "verify: the current attempt has no end record"
        if (verify.get("outcome"), verify.get("to")) == ("fail", "build"):
            return False, "verify: rebuild and complete verification after the failed check"
    ended = {row.get("step") for row in rows if row.get("event") == "end"}
    missing = [step for step in spec.get("ids", []) if step not in ended]
    if missing and spec.get("approved_review"):
        review = next((row for row in reversed(rows) if row.get("step") == "review"
                       and row.get("event") in ("start", "end")), {})
        if (review.get("outcome") == "approved" and review.get("to") == "finalize"
                and approved_pair(ctx["task_dir"], pr["headRefOid"], review=review,
                                  excluded=spec.get("not_profiles", []),
                                  rebased=lambda sha: bool(ctx.get("cwd")) and same_change(
                                      ctx["cwd"], pr["baseRefName"], sha, pr["headRefOid"]))):
            missing = [step for step in missing if step not in ("simplify", "fix", "recheck")]
    if missing:
        return False, f"no end line for: {', '.join(missing)}"
    for step in spec.get("ids", []):
        problem = plan_round_problem(rows, step) if step in ("plan", "plan-check") else None
        if problem:
            return False, f"{step}: {problem}"
    if route := spec.get("triage"):
        problems = planning_problems(ctx, route, rows)
        if problems:
            return False, "; ".join(problems)
    return True, f"an end line for each of {', '.join(spec.get('ids', []))}"


def table(text, heading):
    """(header, rows) of the first table under `## heading`, each a list of
    cells, or None when there is no such heading."""
    body = section(text, heading)
    if body is None:
        return None
    lines = [l.strip() for l in body.splitlines() if l.strip().startswith("|")]
    cells = [[c.strip() for c in l.strip("|").split("|")] for l in lines]
    return (cells[0], cells[2:]) if len(cells) >= 2 else ([], [])


def graph_problems(ctx):
    text = read_task_file(ctx, "implementation-graph.json")
    if text is None:
        return ["no implementation-graph.json"]
    try:
        graph = json.loads(text)
    except ValueError:
        return ["implementation-graph.json is not valid JSON"]
    if not isinstance(graph, list) or not graph:
        return ["implementation graph must be a nonempty list of work items"]
    deps = {}
    for item in graph:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"].strip():
            return ["each implementation graph item needs a work item id"]
        name, needs = item["id"], item.get("depends_on")
        if name in deps:
            return [f"duplicate implementation graph item {name}"]
        if not isinstance(needs, list) or not all(isinstance(n, str) and n.strip() for n in needs):
            return [f"{name}: depends_on must be a list of work item ids"]
        if len(needs) != len(set(needs)):
            return [f"{name}: duplicate dependency"]
        deps[name] = needs
    _, rows = table(read_task_file(ctx, "plan.md") or "", "Work breakdown") or ([], [])
    planned = [row[0] for row in rows if row]
    if len(planned) != len(set(planned)) or set(planned) != deps.keys():
        return ["implementation graph must contain exactly the work item ids in plan.md"]
    unknown = {n for needs in deps.values() for n in needs} - deps.keys()
    if unknown:
        return [f"unknown graph dependencies: {', '.join(sorted(unknown))}"]
    try:
        TopologicalSorter(deps).prepare()
    except CycleError as error:
        return [f"implementation graph has a cycle: {' → '.join(error.args[1])}"]
    return []


FINDING_ID = re.compile(r"^\s*(?:[-*+]|\d+[.)])?\s*[*_]*must-fix[*_]*\s*\[(F\d+)\]", re.I | re.M)
ROOT_CAUSE = ("Cause", "Correction", "Regression test")


def repeated_findings(task_dir):
    """{(role, finding id): heads} for each must-fix a pair or red team answer
    named at more than one reviewed head: a fix that did not hold."""
    seen = defaultdict(set)
    for meta_file in glob.glob(os.path.join(task_dir, "reviews", "*.meta.json")):
        try:
            with open(meta_file, encoding="utf-8") as f:
                meta = json.load(f)
            with open(meta_file[:-len(".meta.json")] + ".json", encoding="utf-8") as f:
                text = str(json.load(f).get("result") or "")
        except (OSError, ValueError, AttributeError):
            continue
        if not isinstance(meta, dict) or meta.get("role") not in ("pair", "redteam") or not meta.get("head"):
            continue
        for found in set(FINDING_ID.findall(text)):
            seen[meta["role"], found.upper()].add(meta["head"])
    return {key: heads for key, heads in seen.items() if len(heads) > 1}


def finding_problems(task_dir):
    """What the lead must record before more work, when a must-fix outlived a fix:
    reviews/rootcause-<role>-<id>.md with Cause, Correction and Regression test
    lines, and the person's decision (a Person: line) once it outlived two."""
    problems = []
    for (role, found), heads in sorted(repeated_findings(task_dir).items()):
        record = f"reviews/rootcause-{role}-{found}.md"
        try:
            with open(os.path.join(task_dir, record), encoding="utf-8") as f:
                text = f.read()
        except (OSError, UnicodeError):
            text = ""
        labels = ROOT_CAUSE + (("Person",) if len(heads) > 2 else ())
        if not all(re.search(rf"^{label}: *\S", text, re.M) for label in labels):
            who = " and ask the foreman for the person's decision (Person:)" if len(heads) > 2 else ""
            problems.append(f"{role} {found} stood at {len(heads)} heads: write {record} with "
                            f"{', '.join(l + ':' for l in ROOT_CAUSE)} lines{who}")
    return problems


def plan_estimated_lines(plan_text):
    """Estimated changed lines from plan.md: explicit Estimated lines line or sum of Lines/Size column."""
    if not plan_text:
        return None
    m = re.search(r"^\s*(?:[-*]\s*)?(?:\*\*)?Estimated(?: changed)? lines(?:\*\*)?:\s*~?(\d+)\b",
                  plan_text, re.I | re.M)
    if m:
        return int(m.group(1))
    found = table(plan_text, "Work breakdown")
    if found is None:
        return None
    header, rows = found
    names = [h.lower().strip() for h in header]
    col = next((i for i, h in enumerate(names)
                if h in ("lines", "est. lines", "estimated lines", "changed lines", "size")), None)
    if col is None:
        return None
    nums = [int(n) for r in rows if col < len(r) for n in re.findall(r"\d+", r[col])]
    return sum(nums) if nums else None


def size_approved(task_dir, allow_split=False):
    """True when reviews/size-approved.md records Person: approval (or Split: at plan-check)."""
    if not task_dir:
        return False
    try:
        with open(os.path.join(task_dir, "reviews", "size-approved.md"), encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeError):
        return False
    labels = ("Person", "Split") if allow_split else ("Person",)
    return any(re.search(rf"^{label}:\s*\S", text, re.M) for label in labels)


def plan_size_problem(task_dir, task_loop):
    """Return a problem string when plan.md estimates more than max_lines without split/approval."""
    limit = (task_loop or {}).get("max_lines")
    if not (isinstance(limit, int) and limit > 0 and task_dir):
        return None
    try:
        with open(os.path.join(task_dir, "plan.md"), encoding="utf-8") as f:
            plan_text = f.read()
    except (OSError, UnicodeError):
        return None
    estimated = plan_estimated_lines(plan_text)
    if estimated is None or estimated <= limit:
        return None
    if size_approved(task_dir, allow_split=True):
        return None
    return (f"plan estimates {estimated} changed lines (limit {limit}): split into tasks of at most {limit} lines "
            "or record split/approval in reviews/size-approved.md (Person: ... or Split: ...)")


def planning_problems(ctx, route, rows, max_lines=None):
    ended = {row.get("step"): index for index, row in enumerate(rows) if row.get("event") == "end"}
    plan_end = ended.get("plan", -1)
    if plan_end < 0:
        return ["complete plan before implementation"]
    problem = plan_round_problem(rows, "plan")
    if problem:
        return [f"plan: {problem}"]
    expected_round = rows[plan_end].get("round")
    needed = ["implementation-graph"] if route["dag_required"] else []
    if route["mode"] == "pane":
        needed.append("plan-check")
    previous = plan_end
    for step in needed:
        end = ended.get(step, -1)
        if (end <= previous or rows[end].get("round") != expected_round
                or plan_round_problem(rows, step) or (step == "plan-check" and rows[end].get("outcome") != "go")):
            return [f"complete {step} for the current plan before implementation"]
        previous = end
    size_issue = plan_size_problem(ctx.get("task_dir"), {"max_lines": max_lines}) if max_lines else None
    if size_issue:
        return [size_issue]
    return graph_problems(ctx) if route["dag_required"] else []


def plan_problems(plan_text):
    if plan_text is None:
        return ["no plan.md"]
    found = table(plan_text, "Work breakdown")
    if found is None:
        return ["plan.md has no work breakdown"]
    header, rows = found
    names = [h.lower() for h in header]
    if "status" not in names:
        return ["plan.md's work breakdown has no status column"]
    if not rows:
        return ["plan.md's work breakdown is empty"]
    at = names.index("status")
    open_rows, broken = [], []
    for r in rows:
        if len(r) != len(header):
            broken.append(f"{r[0] or '?'} ({len(r)} cells, not {len(header)})")
        elif r[at].lower() != "done":
            open_rows.append(r[0])
    return ([f"work items not done: {', '.join(open_rows)}"] if open_rows else []) + (
        [f"rows that do not fit the header: {', '.join(broken)}"] if broken else [])


def empty_agent_blocks(scenario):
    """How many `**Agent**` blocks hold no output: no fence after the label,
    an empty fence, or a fence that holds only `<...>` placeholders."""
    empty = 0
    for after in scenario.split("**Agent**")[1:]:
        m = re.match(r"\s*```[^\n]*\n(.*?)```", after, re.S)
        if not m or not m.group(1).strip() or re.fullmatch(r"(\s*<[^>\n]*>\s*)+", m.group(1)):
            empty += 1
    return empty


def check_docs(pr, spec, ctx):
    if not ctx.get("task_dir"):
        return False, "needs --task-dir"
    problems = plan_problems(read_task_file(ctx, "plan.md"))
    handoff = read_task_file(ctx, "handoff.md")
    if handoff is None:
        problems.append("no handoff.md")
    else:
        missing = [n for n in HANDOFF_SECTIONS if section(handoff, n) is None]
        if missing:
            problems.append(f"handoff.md lacks {', '.join(missing)}")
    if not spec.get("trivial"):
        scenario = read_task_file(ctx, "scenario.md")
        closing = (section(scenario or "", "Closing") or "").strip()
        if scenario is None:
            problems.append("no scenario.md")
        elif not re.fullmatch(r"Verdict:\s*pass", closing.splitlines()[0].strip() if closing else "", re.I):
            problems.append("scenario.md's closing verdict is not pass")
        elif empty_agent_blocks(scenario):
            problems.append(f"scenario.md has {empty_agent_blocks(scenario)} Agent block(s) with no output")
    return not problems, "; ".join(problems) if problems else "plan, handoff and scenario in order"


def check_ci(pr, spec, ctx):
    bad = []
    for c in pr.get("statusCheckRollup") or []:
        done = c.get("status", "COMPLETED") == "COMPLETED"
        result = c.get("conclusion") or c.get("state")
        if not done or result not in PASSED:
            bad.append(f"{c.get('name') or c.get('context')}: {result or c.get('status')}")
    total = len(pr.get("statusCheckRollup") or [])
    if not total and spec.get("required"):
        return False, "waiting for pull request CI checks"
    return not bad, "; ".join(bad) if bad else f"{total} check(s) passed"


def check_qa_handoff(pr, spec, ctx):
    body = section(pr.get("body"), "How to test")
    if not body:
        return False, "add a How to test section to the pull request"
    fields = dict(re.findall(r"(?im)^[ \t]*(?:-[ \t]+)?(Head|Steps|Expected|Evidence):[ \t]*([^\n]+)", body))
    fields = {key.lower(): value.strip() for key, value in fields.items()}
    missing = [key for key in ("head", "steps", "expected", "evidence")
               if not fields.get(key) or re.fullmatch(r"<[^>]+>|TBD|TODO|-", fields[key], re.I)]
    if missing:
        return False, f"How to test needs {', '.join(missing)}"
    if fields["head"].strip("`") != pr["headRefOid"]:
        return False, "How to test must name the current pull request head"
    if not spec.get("trivial") and not re.search(r"https?://[^\s<>]+", fields["evidence"]):
        return False, "How to test needs a URL for the test evidence"
    return True, "How to test records the current head, steps, expected result and evidence"


def check_target(pr, spec, ctx):
    base = pr.get("baseRefName")
    if base == spec["base"]:
        return True, f"targets {base}"
    return False, (f"targets {base}, but the task was triaged and briefed for {spec['base']}; "
                   "triage it again and rebrief, which writes a new gate")


def check_base_fresh(pr, spec, ctx):
    behind = pr.get("behind_by")
    return behind == 0, f"{behind} commit(s) behind {pr['baseRefName']}"


def latest_answers(task_dir, role):
    """(agent, meta, answer text) of each agent of a role: its latest run in the
    task folder's reviews/ (launch.py --print --role writes `<out>.meta.json`)."""
    by_agent = {}
    for meta_file in glob.glob(os.path.join(task_dir, "reviews", "*.meta.json")):
        try:
            with open(meta_file, encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict) or meta.get("role") != role:
            continue
        agent = meta.get("agent") or meta_file
        if agent not in by_agent or str(meta.get("ended", "")) > str(by_agent[agent][0].get("ended", "")):
            by_agent[agent] = (meta, meta_file[:-len(".meta.json")] + ".json")
    out = []
    for agent, (meta, answer_file) in sorted(by_agent.items()):
        text = ""
        try:
            with open(answer_file, encoding="utf-8") as f:
                text = str(json.load(f).get("result") or "")
        except (OSError, ValueError, AttributeError):
            pass
        out.append((agent, {**meta, "answer_file": answer_file}, text))
    return out


def latest_role_answer(task_dir, role):
    return max(latest_answers(task_dir, role), key=lambda answer: str(answer[1].get("ended") or ""),
               default=(None, {}, ""))


def excluded_profiles(task_loop):
    """Profiles whose judging answers do not count: the lead's, unless the loop lets roles share it."""
    lead = task_loop.get("lead_profile")
    return [lead] if lead and task_loop.get("roles_may_share_lead_profile") is not True else []


def approved_pair(task_dir, head, review=None, excluded=(), verdict="approved", rebased=None):
    """The latest Pair answer, if it gives `verdict` at `head` from an allowed profile.
    `rebased(sha)` also accepts an answer at a commit carrying the same change."""
    _, meta, text = latest_role_answer(task_dir, "pair")
    judged = str(meta.get("head") or "")
    if not (bool(head) and judged and (judged == head or (rebased is not None and rebased(judged)))
            and meta.get("ok") is True
            and meta.get("step") in ("review", "recheck") and meta.get("profile")
            and meta["profile"] not in excluded and last_verdict(text) == verdict and (review is None or
                (meta.get("step") == "review" and type(review.get("round")) is int
                 and meta.get("round") == review["round"]))):
        return None
    return meta


SHORTCUTS = {"review": "approved", "verify": "scenario-fixed"}


def shortcut_outcome(step):
    """The review fast-path outcome a rendered step offers, or None."""
    outcome = SHORTCUTS.get(step["id"])
    return outcome if outcome in step.get("next", {}) else None


def committed_head(cwd, untracked=False):
    """(HEAD, problem): problem names tracked changes that differ from HEAD.
    Untracked files are not part of a commit, so they count only with
    `untracked`, for a run whose result they could change."""
    if not cwd:
        return "", "needs --cwd, the lead's clone"
    head = subprocess.run(["git", "-C", cwd, "rev-parse", "HEAD"], capture_output=True, text=True)
    status = subprocess.run(["git", "-C", cwd, "status", "--porcelain",
                             "--untracked-files=normal" if untracked else "--untracked-files=no"],
                            capture_output=True, text=True)
    if head.returncode or status.returncode:
        return "", f"cannot read the git checkout at {cwd}"
    if status.stdout.strip():
        kind = "uncommitted or untracked files" if untracked else "uncommitted changes to tracked files"
        return "", f"the checkout at {cwd} has {kind}"
    return head.stdout.strip(), None


def shortcut_problem(task_loop, task_dir, cwd, rows, end):
    sha, problem = committed_head(cwd)
    if problem:
        return problem
    review = end if end["step"] == "review" else None
    if not approved_pair(task_dir, sha, review, excluded_profiles(task_loop)):
        return "need the latest approved Pair answer at the exact product head"
    if review is None:
        # A script correction starts from QA's recorded return to verify.
        # A later build or review invalidates that return.
        last = next((row for row in reversed(rows) if row.get("event") == "end"
                     and row.get("step") != "verify" and row.get("to") != "stop"), {})
        _, qa, answer = latest_role_answer(task_dir, "qa")
        if (last.get("actor") != "qa" or last.get("outcome") != "script" or last.get("to") != "verify"
                or qa.get("step") != last.get("step") or type(last.get("round")) is not int
                or qa.get("round") != last["round"] or qa.get("head") != sha or qa.get("ok") is not True
                or last_verdict(answer) != "fail"):
            return "need QA's scenario-script return and failed answer at this head"
        try:
            with open(os.path.join(task_dir, "scenario.md"), "rb") as script:
                corrected = script.read()
            scenario = corrected.decode("utf-8")
        except (OSError, UnicodeError):
            return "record the corrected scenario and its result in scenario.md"
        if "scenario_sha256" not in last or hashlib.sha256(corrected).hexdigest() == last["scenario_sha256"]:
            return "correct the scenario that QA returned, then replay it"
        closing = (section(scenario, "Closing") or "").strip().splitlines()
        if not closing or not re.fullmatch(r"Verdict:\s*pass", closing[0].strip(), re.I):
            return "record the corrected scenario's passing result under Closing"
    return None


def recheck_problem(task_loop, task_dir, cwd, end):
    head, problem = committed_head(cwd)
    if problem:
        return problem
    meta = approved_pair(task_dir, head, excluded=excluded_profiles(task_loop), verdict=end.get("outcome"))
    if meta is None:
        return f"need the latest Pair answer to give {end.get('outcome')} at the current head {head[:12]}"
    if meta["step"] == "recheck" and type(end.get("round")) is int and meta.get("round") == end["round"]:
        return None
    reference = f"reviews/{os.path.basename(meta['answer_file'])}"
    reuse = any(shortcut_outcome(s) == "approved" for s in task_loop["work"])
    if reuse and end["outcome"] == "approved" and reference in end.get("done", ""):
        return None
    if reuse and end["outcome"] == "approved":
        return f"run this round's Pair recheck, or cite {reference} in --done to reuse its same-head approval"
    return "run this round's Pair recheck"


def check_verdict(pr, spec, ctx):
    if not ctx.get("task_dir"):
        return False, "needs --task-dir"
    accept = [a.lower() for a in spec.get("accept", ["approved"])]
    banned = set(spec.get("not_profiles", []))
    comments = [c.get("body") or "" for c in pr.get("comments") or [] if isinstance(c, dict)]
    qa_scope = ctx.get("qa_scope") if spec["role"] == "qa" else None
    good, seen = 0, []
    for agent, meta, text in latest_answers(ctx["task_dir"], spec["role"]):
        verdict = last_verdict(text)
        head = str(meta.get("head") or "")
        note = None
        if qa_scope:
            proof, note = qa_evidence(ctx, qa_scope, meta.get("launch_id"))
            at_head = proof is not None
        elif head and not same_sha(head, pr["headRefOid"]):
            carried = ctx.get("cwd") and same_change(ctx["cwd"], pr["baseRefName"], head, pr["headRefOid"])
            at_head = bool(carried)
            note = f"carried to {pr['headRefOid'][:7]} by {carried}" if carried else None
        else:
            at_head = bool(head)
        posted = not spec.get("posted") or any(
            same_body(c, answer_comment(spec["role"], agent, pr.get("number"), meta, text)) for c in comments)
        scenario = scenario_problem(ctx["task_dir"], meta, text, spec["scenario"]) if spec.get("scenario") else None
        ok = (verdict in accept and at_head and meta.get("profile") not in banned and meta.get("ok") is True
              and posted and not scenario)
        good += ok
        seen.append(f"{agent} {meta.get('profile')} {head[:7] or '?'} {verdict or 'no verdict'}"
                    + ("" if meta.get("ok") is True else " (the run failed)")
                    + ("" if meta.get("profile") not in banned else " (the lead's profile)")
                    + (" (no matching QA full-test evidence at this head)" if qa_scope and not at_head else "")
                    + (f" ({note})" if note else "")
                    + ("" if posted else " (not on the pull request as saved)")
                    + (f" ({scenario})" if scenario else ""))
    return good > 0, f"{good} accepted {spec['role']} answer(s) at the head; seen: {', '.join(seen) or 'none'}"


SCENARIO_STEP = re.compile(r"^###\s+(\d+)\s*·", re.M)
STEP_RESULT = re.compile(r"^\s*[-*]\s*step\s+(\d+)\s*:\s*(pass|fail)\b", re.I | re.M)
SCREENSHOT = (".png", ".jpg", ".jpeg", ".webp")


def scenario_problem(task_dir, meta, text, required):
    """Why a QA answer does not show every step of scenario.md passing with the evidence the
    task's triage requires (loop.py prompt asks for it), or None."""
    try:
        with open(os.path.join(task_dir, "scenario.md"), encoding="utf-8") as f:
            steps = list(dict.fromkeys(int(n) for n in SCENARIO_STEP.findall(f.read())))
    except OSError:
        return "no scenario.md to check the steps against"
    if not steps:
        return "scenario.md has no numbered steps"
    results = {}
    for number, result in STEP_RESULT.findall(text):
        results.setdefault(int(number), result.lower())
    for step in steps:
        if results.get(step) != "pass":
            return f"no passing line for scenario step {step}"
    if "screenshots" in required:
        # One prompt run, whichever profile answered it: `<agent>-<n>.json` or `<agent>-<n>-<k>.json`.
        stem = meta["answer_file"][:-len(".json")]
        if not os.path.exists(stem + ".prompt.md"):
            stem = re.sub(r"-\d+$", "", stem)
        for step in steps:
            if not any(os.path.isfile(p) and os.path.getsize(p) > 0
                       for p in (os.path.join(stem, f"step-{step}{ext}") for ext in SCREENSHOT)):
                return f"no screenshot for scenario step {step} in {stem}"
    return None


def check_tests_weakened(pr, spec, ctx):
    allow = set(spec.get("allow", []))
    found = []
    for f in pr.get("files") or []:
        path, status, patch = f.get("filename", ""), f.get("status", ""), f.get("patch") or ""
        if status == "removed" and any(matches(path, p) for p in TEST_PATHS) and "removed-test" not in allow:
            found.append(f"removed test file {path}")
        if any(matches(path, p) for p in CI_PATHS) and "ci-edit" not in allow:
            found.append(f"edited CI file {path}")
        if any(matches(path, p) for p in AGENT_PATHS) and "agent-files" not in allow:
            found.append(f"edited agent instructions {path}")
        added = [l[1:] for l in patch.splitlines() if l.startswith("+") and not l.startswith("+++")]
        changed = added + [l[1:] for l in patch.splitlines() if l.startswith("-") and not l.startswith("---")]
        if "skip-marker" not in allow and any(SKIP_MARKERS.search(l) for l in added):
            found.append(f"added a skip or focus marker in {path}")
        if "coverage" not in allow and any(COVERAGE.search(l) for l in changed):
            found.append(f"changed a coverage threshold in {path}")
    return not found, "; ".join(found) if found else "none found"


def check_size(pr, spec, ctx):
    lines = pr.get("additions", 0) + pr.get("deletions", 0)
    limit = spec.get("max_lines", 400)
    if lines <= limit:
        return True, f"{lines} changed lines (limit {limit})"
    if ctx.get("task_dir") and size_approved(ctx["task_dir"]):
        return True, f"{lines} changed lines (limit {limit}, approved in reviews/size-approved.md)"
    return False, f"{lines} changed lines (limit {limit}); split or record approval in reviews/size-approved.md"


def check_ready(pr, spec, ctx):
    return not pr.get("isDraft"), "draft" if pr.get("isDraft") else "ready"


def base_script(cwd, sha, path):
    """(script text, None), or (None, why not): PATH as commit SHA has it,
    fetched from origin when the clone lacks the commit."""
    def git(*args):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True)
    if not re.fullmatch(r"[0-9a-f]{7,64}", sha or ""):
        return None, "no base commit from GitHub"
    if git("cat-file", "-e", f"{sha}^{{commit}}").returncode != 0:
        git("fetch", "--quiet", "origin", sha)
    shown = git("show", f"{sha}:{path}")
    if shown.returncode != 0:
        return None, f"no {path} at the base {sha[:7]}: {shown.stderr.strip()[:200]}"
    return shown.stdout, None


def _legacy_step_records(skills):
    """Resolve the record requirements in a task saved before explicit checks."""
    in_build = "tdd" in skills or "commit" in skills
    checks = {
        "work-breakdown": "work-breakdown",
        "cross-check": "scenario-plan" if "work-breakdown" in skills else "scenario-run",
        "tdd": "commits",
        "commit": "commits",
        "smoke": "smoke",
        "handoff": "handoff",
    }
    if not in_build:
        checks["unit"] = "focused-tests"
    return [(checks[skill], skill) for skill in skills if skill in checks], [
        skill for skill in skills if skill not in checks and skill != "unit"
    ]


def record_checks(task_loop, step_id, task_dir, cwd=None, *, pending=None):
    """Check a step's completion evidence and required records."""
    import loop as loops
    steps = [s for w in ("work", "check") for s in task_loop.get(w, [])]
    step = next((s for s in steps if s["id"] == step_id), None)
    if step is None:
        raise ValueError(f"step {step_id!r} is not in this task's loop; its steps are "
                         f"{', '.join(s['id'] for s in steps)}")
    defaults = []
    unchecked = []
    records = step.get("records", [])
    valid_records = isinstance(records, list) and all(record in loops.RECORDS for record in records)
    if "records" not in step:
        defaults = loops.recorded_defaults(step.get("skills", []))
        requirements, unchecked = _legacy_step_records(defaults)
    else:
        requirements = [(record, record) for record in records] if valid_records else []
    ctx = {"task_dir": task_dir, "cwd": cwd}
    rows = _jsonl_rows(os.path.join(task_dir, "status.jsonl"))
    if pending is not None:
        rows.append(pending)
    ended = [i for i, r in enumerate(rows) if r.get("event") == "end" and r.get("step") == step_id]
    evidence = str(rows[ended[-1]].get("done") or "") if ended else ""
    checks = [{"check": "evidence", "ok": bool(evidence.strip()),
               "evidence": evidence or f"no end line with evidence for {step_id}"}]
    if rejected := rejected_evidence(rows).get(step_id):
        checks.append({"check": "last-attempt", "ok": False,
                       "evidence": rejected.get("refused") or rejected.get("blocked", "")})
    if step_id in ("plan", "plan-check"):
        problem = plan_round_problem(rows, step_id)
        if problem:
            checks.append({"check": "round", "ok": False, "evidence": problem})
    roles = task_loop.get("roles", {})
    if ended:
        end = rows[ended[-1]]
        # A failed verify or conflicted rebase returns to build before all success artifacts exist.
        if (step_id, end.get("outcome"), end.get("to")) in (
                ("verify", "fail", "build"), ("finalize", "conflict", "build")):
            unfinished = {"focused-tests", "smoke", "scenario-run"} if step_id == "verify" else {"handoff"}
            requirements = [(record, name) for record, name in requirements if record not in unfinished]
        if shortcut_outcome(step) and end.get("outcome") == shortcut_outcome(step):
            problem = shortcut_problem(task_loop, task_dir, cwd, rows[:ended[-1]], end)
            checks.append({"check": "unchanged-review", "ok": problem is None,
                           "evidence": problem or "the Pair approved the unchanged product head"})
        if step_id == "recheck" and step["actor"] == "pair" and end.get("outcome") in ("approved", "changes"):
            problem = recheck_problem(task_loop, task_dir, cwd, end)
            checks.append({"check": "recheck", "ok": problem is None,
                           "evidence": problem or "the Pair verdict matches the recheck"})
    if not valid_records:
        checks.append({"check": "records", "ok": False, "evidence": "unknown or invalid record checks"})
    if step["actor"] in roles:
        answers = latest_answers(task_dir, step["actor"])
        good = [(agent, meta) for agent, meta, text in answers if meta.get("ok") is True and last_verdict(text)]
        checks.append({"check": f"answer:{step['actor']}", "ok": bool(good),
                       "evidence": ", ".join(
                           f"{agent} {str(meta.get('head') or '?')[:7]} {meta.get('verdict') or ''}".strip()
                           for agent, meta in good) or f"no finished answer of {step['actor']} with a verdict"})
        if "records" not in step:
            requirements, unchecked = [], []
    plan_text = read_task_file(ctx, "plan.md")
    for record, name in requirements:
        if record == "work-breakdown":
            problems = _breakdown_problems(plan_text)
        elif record == "implementation-graph":
            problems = graph_problems(ctx)
        elif record == "scenario-plan":
            scenario = read_task_file(ctx, "scenario.md")
            problems = [] if task_loop.get("trivial") else _scenario_plan_problems(scenario)
        elif record == "scenario-run":
            problems = [] if task_loop.get("trivial") else _scenario_run_problems(read_task_file(ctx, "scenario.md"))
        elif record == "commits":
            problems = _commit_problems(plan_text, cwd)
        elif record == "focused-tests":
            problems = _checks_entry_problems(plan_text, "Tests near the change")
        elif record == "smoke":
            problems = [] if task_loop.get("trivial") else _checks_entry_problems(plan_text, "Smoke")
        else:
            problems = _handoff_problems(read_task_file(ctx, "handoff.md"))
        checks.append({"check": f"record:{name}", "ok": not problems,
                       "evidence": "; ".join(problems) or "in order"})
    return {"step": step_id, "skills": defaults, "checks": checks, "unchecked": unchecked,
            "ok": all(c["ok"] for c in checks)}


def _jsonl_rows(path):
    rows = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        pass
    return rows


def _commit_problems(plan_text, cwd):
    header, rows = table(plan_text or "", "Work breakdown") or ([], [])
    if not rows:
        return ["plan.md has no work breakdown rows"]
    header = [h.lower() for h in header]
    if "status" not in header or "commit" not in header:
        return ["the work breakdown has no status or commit column"]
    if not cwd:
        return ["needs --cwd, the lead's clone, to find the commits"]
    problems = []
    for row in rows:
        if len(row) != len(header):
            problems.append(f"{row[0] or '?'}: {len(row)} cells, not {len(header)}")
            continue
        status, sha = row[header.index("status")].lower(), row[header.index("commit")].strip("` ")
        if status != "done":
            problems.append(f"{row[0]} is {status or 'empty'}, not done")
        elif not re.fullmatch(r"[0-9a-f]{7,40}", sha):
            problems.append(f"{row[0]} is done with no commit")
        elif subprocess.run(["git", "-C", cwd, "merge-base", "--is-ancestor", sha, "HEAD"],
                            capture_output=True).returncode != 0:
            problems.append(f"{row[0]}'s commit {sha} is not in the clone's history")
    return problems


def _breakdown_problems(plan_text):
    if plan_text is None:
        return ["no plan.md"]
    found = table(plan_text, "Work breakdown")
    if found is None:
        return ["plan.md has no work breakdown"]
    header, rows = found
    header = [h.lower() for h in header]
    problems = [f"the work breakdown has no {c} column" for c in ("test", "status", "commit") if c not in header]
    if not rows:
        problems.append("the work breakdown has no rows")
    return problems


def _scenario_plan_problems(scenario):
    if scenario is None:
        return ["no scenario.md"]
    import scenario as scenarios
    return [f"scenario.md: {p}" for p in scenarios.plan(scenario)[1]]


def _scenario_run_problems(scenario):
    if scenario is None:
        return ["no scenario.md"]
    problems = []
    closing = (section(scenario, "Closing") or "").strip()
    if not re.match(r"Verdict:\s*\w+", closing, re.I):
        problems.append("scenario.md has no closing verdict")
    if not re.search(r"^Ran at:\s*[0-9a-f]{7,}", closing, re.M):
        problems.append("scenario.md has no Ran at line: run it with scenario.py run --write")
    empty = empty_agent_blocks(scenario)
    if empty:
        problems.append(f"scenario.md has {empty} Agent block(s) with no output")
    return problems


def _checks_entry_problems(plan_text, entry):
    checks = section(plan_text or "", "Checks") or ""
    match = re.search(rf"^###[ \t]+{re.escape(entry)}\b[^\n]*\n(.*?)(?=^###\s|\Z)",
                      checks, re.M | re.S | re.I)
    if not match or not any(line.strip() and not line.strip().startswith(("```", "~~~"))
                            for line in match[1].splitlines()):
        return [f"plan.md's Checks needs a \"{entry}\" entry with the check's actual result"]
    return []


def _handoff_problems(handoff):
    if handoff is None:
        return ["no handoff.md"]
    return [f"handoff.md lacks {n}" for n in HANDOFF_SECTIONS if section(handoff, n) is None]


def command_log(pr, spec, task_dir):
    folder = None
    if task_dir and os.path.isdir(task_dir):
        folder = os.path.join(task_dir, "gate-logs")
        os.makedirs(folder, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", check_name(spec))
    head = (pr.get("headRefOid") or "nohead")[:8]
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    return tempfile.NamedTemporaryFile(
        "w+", encoding="utf-8", errors="replace", dir=folder,
        prefix=f"{name}-{head}-{stamp}-", suffix=".log", delete=False,
    )


def qa_test_scope(pr, spec, ctx):
    from fulltest import command_digest
    return {"repo": ctx["repo"], "task": ctx.get("task"), "pr": pr.get("number"), "base": pr.get("baseRefName"),
            "base_sha": pr.get("baseRefOid"), "head": pr.get("headRefOid"), "command_sha256": command_digest(spec["run"])}


def check_command(pr, spec, ctx):
    if spec.get("replay") == "qa":
        from fulltest import qa_proof
        scope = qa_test_scope(pr, spec, ctx)
        proof = qa_proof(ctx.get("task_dir"), scope)
        if proof:
            return True, f"reused QA full tests at {pr['headRefOid']} (log: {proof['log']})"
        notes = []
        for _, meta, _ in latest_answers(ctx["task_dir"], "qa") if ctx.get("task_dir") else ():
            proof, note = qa_evidence(ctx, scope, meta.get("launch_id"))
            if proof:
                return True, f"reused QA full tests: {note} (log: {proof['log']})"
            notes += [note] if note else []
        return False, ("no valid QA full-test record at this head; run QA with the generated full test command"
                       + "".join(f" ({note})" for note in notes))
    head, problem = committed_head(ctx.get("cwd"))
    if problem:
        return False, problem
    if head != pr.get("headRefOid"):
        return False, f"the checkout at {ctx['cwd']} is at {head}, not the pull request head {pr.get('headRefOid')}"
    env = {**os.environ, "AF_REPO": ctx.get("repo") or "", "AF_PR": str(pr.get("number") or ""),
           "AF_TASK": str(ctx.get("task") or ""), "AF_TASK_DIR": ctx.get("task_dir") or "",
           "AF_BASE": pr.get("baseRefName") or "", "AF_BASE_SHA": pr.get("baseRefOid") or "",
           "AF_HEAD": pr.get("headRefOid") or ""}
    script_path = None
    try:
        shell = False
        if spec.get("from_base"):
            script, why = base_script(ctx["cwd"], pr.get("baseRefOid"), spec["from_base"])
            if script is None:
                return False, why
            with tempfile.NamedTemporaryFile("w", suffix=".script", delete=False) as script_file:
                script_path = script_file.name
                script_file.write(script)
            os.chmod(script_path, 0o700)
            argv = [script_path] if script.startswith("#!") else ["sh", script_path]
        elif spec.get("full"):
            argv = [sys.executable, FULLTEST, "--min-free-gb", str(spec.get("min_free_gb", 0))]
            if spec.get("at") == "merge":
                argv.extend(["--head", pr["headRefOid"]])
            argv.extend(["--", spec["run"]])
        else:
            argv, shell = spec["run"], True
        with command_log(pr, spec, ctx.get("task_dir")) as log:
            result = subprocess.run(argv, shell=shell, cwd=ctx["cwd"], env=env, stdout=log, stderr=subprocess.STDOUT)
            log.seek(0)
            tail = log.read().strip().splitlines()[-3:]
            return result.returncode == 0, f"exit {result.returncode}: {' | '.join(tail)} (log: {log.name})"
    finally:
        if script_path is not None:
            os.unlink(script_path)


def check_branch_pushed(pr, spec, ctx):
    cwd = ctx.get("cwd")
    if not cwd:
        return False, "needs --cwd"
    branch = pr.get("headRefName") or ""
    head = pr.get("headRefOid") or ""
    if not branch or branch == "HEAD":
        return False, "HEAD is detached; commit on a named branch and push it"
    r = subprocess.run(["git", "-C", cwd, "ls-remote", "--heads", "origin", branch],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return False, f"git ls-remote origin {branch} failed: {r.stderr.strip()[:200]}"
    remote_sha = r.stdout.split()[0] if r.stdout.strip() else ""
    if not remote_sha:
        return False, f"branch {branch} is not pushed to origin"
    if head and remote_sha != head:
        return False, f"origin/{branch} is at {remote_sha[:9]}, expected {head[:9]}"
    return True, f"origin/{branch} matches {head[:9]}"


def local_ref(cwd, base="main"):
    """Build a PR-shaped metadata dict from a local git checkout for branch/local publish targets."""
    def git(*args):
        r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:200]}")
        return r.stdout.strip()
    head = git("rev-parse", "HEAD")
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    base_ref = base
    for cand in (f"origin/{base}", base):
        if subprocess.run(["git", "-C", cwd, "rev-parse", "--verify", "--quiet", f"{cand}^{{commit}}"],
                          capture_output=True).returncode == 0:
            base_ref = cand
            break
    base_oid = git("rev-parse", base_ref)
    numstat = git("diff", "--numstat", f"{base_oid}..{head}")
    files, additions, deletions = [], 0, 0
    for line in numstat.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3:
            add, dele, path = parts
            files.append({"path": path})
            if add.isdigit():
                additions += int(add)
            if dele.isdigit():
                deletions += int(dele)
    return {
        "state": "OPEN", "isDraft": False, "baseRefName": base, "baseRefOid": base_oid,
        "headRefName": branch, "headRefOid": head, "files": files,
        "additions": additions, "deletions": deletions, "commits": [], "statusCheckRollup": [],
    }


CHECKS = {"pr-open": check_pr_open, "target": check_target, "branch-pushed": check_branch_pushed,
          "loop-file": check_loop_file, "steps": check_steps, "docs": check_docs,
          "ci": check_ci, "base-fresh": check_base_fresh, "verdict": check_verdict, "qa-handoff": check_qa_handoff,
          "tests-weakened": check_tests_weakened, "size": check_size, "ready": check_ready, "command": check_command}


def check_name(spec):
    """How a check is named in --skip and in the report."""
    if spec["check"] == "verdict":
        return f"verdict:{spec['role']}"
    return spec.get("name") or spec["check"]


def qa_replay_check(gate):
    return next((spec for spec in gate["checks"] if spec.get("replay") == "qa"), None)


def evaluate(pr, gate, cwd=None, skip=(), task_dir=None, before_ready=False, before_qa=False):
    results = []
    ctx = {"cwd": cwd, "task_dir": task_dir, "repo": gate["repo"], "task": gate.get("task")}
    replay = qa_replay_check(gate)
    if replay:
        ctx["qa_scope"] = qa_test_scope(pr, replay, ctx)
    if before_qa and not pr.get("isDraft"):
        results.append({"check": "draft-before-qa", "ok": False, "severity": "block",
                        "evidence": "return the pull request to draft before handing off to QA"})
    for spec in gate["checks"]:
        name = check_name(spec)
        qa_verdict = replay and name == "verdict:qa"
        if (name in skip or ((before_ready or before_qa) and name == "ready")
                or (before_qa and (spec is replay or qa_verdict or (name == "ci" and spec.get("after_qa"))))
                or ((before_ready or before_qa) and spec.get("at") == "merge" and not qa_verdict)):
            continue
        ok, evidence = CHECKS[spec["check"]](pr, spec, ctx)
        results.append({"check": name, "ok": ok, "severity": spec.get("severity", "block"), "evidence": evidence})
    blocked = [r for r in results if not r["ok"] and r["severity"] == "block"]
    return {"repo": gate["repo"], "pr": gate["pr"], "head": pr["headRefOid"], "pass": not blocked,
            "blocked": [r["check"] for r in blocked], "checks": results}


def validate_gate(gate):
    problems = []
    if not isinstance(gate, dict) or not re.match(r"^[\w.-]+/[\w.-]+$", str(gate.get("repo", ""))):
        return ["gate: repo must look like owner/name"]
    if gate.get("pr") is not None and (not isinstance(gate["pr"], int) or isinstance(gate["pr"], bool)):
        problems.append("gate: pr must be a number, or null until the pull request exists")
    for i, spec in enumerate(gate.get("checks", [])):
        name = spec.get("check") if isinstance(spec, dict) else None
        if name not in CHECKS:
            problems.append(f"gate: check {i + 1} is {name!r}; known: {', '.join(CHECKS)}")
        elif name == "verdict" and not spec.get("role"):
            problems.append(f"gate: verdict check {i + 1} needs a role")
        elif name == "command" and bool(spec.get("run")) == bool(spec.get("from_base")):
            problems.append(f"gate: command check {i + 1} needs run or from_base, not both")
        elif name == "target" and not (isinstance(spec.get("base"), str) and spec["base"].strip()):
            problems.append(f"gate: target check {i + 1} needs base, the branch the task was briefed for")
        elif name == "loop-file" and not spec.get("sha256"):
            problems.append(f"gate: loop-file check {i + 1} needs sha256")
        if isinstance(spec, dict):
            if "replay" in spec and not (name == "command" and spec.get("full") is True
                                         and spec.get("replay") == "qa" and isinstance(spec.get("run"), str)):
                problems.append(f"gate: check {i + 1} replay needs the QA full test command")
            problems += _severity_at_problems(spec, i)
    if sum(isinstance(spec, dict) and spec.get("replay") == "qa" for spec in gate.get("checks", [])) > 1:
        problems.append("gate: only one full test check can replay QA evidence")
    problems += _name_problems([s for s in gate.get("checks", []) if isinstance(s, dict) and "name" in s])
    if not gate.get("checks"):
        problems.append("gate: no checks")
    return problems


def _severity_at_problems(spec, i):
    problems = []
    if spec.get("severity", "block") not in ("block", "warn"):
        problems.append(f"gate: check {i + 1} severity must be block or warn")
    if spec.get("at", "merge") != "merge":
        problems.append(f"gate: check {i + 1} at must be merge, or left out")
    return problems


def _name_problems(specs):
    problems, seen = [], set()
    for spec in specs:
        name = spec.get("name")
        if not isinstance(name, str):
            problems.append(f"gate: check name {name!r} must be lower-case letters, digits and '-'")
            continue
        if spec.get("check") != "command":
            problems.append(f"gate: only a command check takes a name, not {spec.get('check')!r}")
        elif not CHECK_NAME.match(name):
            problems.append(f"gate: check name {name!r} must be lower-case letters, digits and '-'")
        elif name in CHECKS or name == "gate-file" or name.startswith("verdict"):
            problems.append(f"gate: check name {name!r} is taken by a standard check")
        elif name in seen:
            problems.append(f"gate: check name {name!r} is used twice")
        seen.add(name)
    return problems


def project_check_problems(checks):
    """Problems in a project's own gate checks (`gate` in project.json): a
    list of command checks, each with a name and either `run` (a command) or
    `from_base` (a script path in the repository), and optionally a severity
    and "at": "merge"."""
    if not isinstance(checks, list):
        return ["gate: must be a list of checks"]
    problems = []
    for i, spec in enumerate(checks):
        if not isinstance(spec, dict):
            problems.append(f"gate: check {i + 1} must be an object")
            continue
        extra = sorted(set(spec) - PROJECT_CHECK_KEYS)
        if extra:
            problems.append(f"gate: check {i + 1} has unknown key(s) {', '.join(extra)}")
        if spec.get("check") != "command":
            problems.append(f"gate: check {i + 1} must be a command check (\"check\": \"command\")")
        if "name" not in spec:
            problems.append(f"gate: check {i + 1} needs a name")
        has_run = isinstance(spec.get("run"), str) and bool(spec["run"].strip())
        from_base = spec.get("from_base")
        inside_repo = (isinstance(from_base, str) and bool(from_base.strip()) and not from_base.startswith("/")
                       and ".." not in from_base.split("/"))
        if from_base is not None and not inside_repo:
            problems.append(f"gate: check {i + 1} from_base must be a path inside the repository")
        elif has_run == (from_base is not None):
            problems.append(f"gate: check {i + 1} needs run (a command) or from_base (a script on the base), "
                            f"one of them")
        problems += _severity_at_problems(spec, i)
    named = [s for s in checks if isinstance(s, dict) and s.get("check") == "command" and "name" in s]
    return problems + _name_problems(named)


def template(task_loop, loop_sha=None, pr=None):
    """The standard gate for a task, from its loop.json: the loop file itself,
    the steps the lead must end before finalize, the task folder's records,
    one verdict check per judging role that runs (the build session's before
    ready, the verification session's at merge), the full tests, the
    project's own checks, and the standing
    checks."""
    from loop import task_checks
    publish = task_loop.get("publish", "pr")
    excluded = excluded_profiles(task_loop)
    roles = task_loop.get("roles", {})
    work = task_loop["work"]
    qa = task_loop.get("qa")
    last_stage = work[-1]["stage"]
    if publish == "pr":
        checks = [{"check": "pr-open"}, {"check": "target", "base": task_loop["base"]}]
    elif publish == "branch":
        checks = [{"check": "branch-pushed"}]
    else:
        checks = []
    if loop_sha:
        checks.append({"check": "loop-file", "sha256": loop_sha})
    steps = {"check": "steps", "ids": [s["id"] for s in work if s["stage"] != last_stage]}
    if any(shortcut_outcome(s) == "approved" for s in work):
        steps["approved_review"] = True
        steps["not_profiles"] = excluded
    if route := task_loop.get("triage"):
        steps["triage"] = {key: route[key] for key in ("mode", "dag_required")}
    if publish == "pr":
        ci = {"check": "ci"}
        if qa:
            ci["required"] = True
        if qa and qa["timing"] == "before-merge":
            ci["after_qa"] = True
        checks += [steps, {"check": "docs", "trivial": task_loop["trivial"]}, ci, {"check": "base-fresh"}]
    else:
        checks += [steps, {"check": "docs", "trivial": task_loop["trivial"]}]
    for which, at in (("work", None), ("check", "merge")):
        for role in dict.fromkeys(s["actor"] for s in task_loop[which] if s["actor"] in roles):
            spec = {"check": "verdict", "role": role, "accept": roles[role].get("accept", ["approved"])}
            if excluded:
                spec["not_profiles"] = excluded
            if at:
                spec["at"] = at
                if publish == "pr" and task_loop.get("post_answers"):
                    spec["posted"] = True
            stage = {c["stage"]: c for c in task_checks((task_loop.get("triage") or {}).get("kinds", []),
                                                              task_loop["difficulty"])}.get("user-scenario")
            if role == "qa" and stage and not task_loop["trivial"]:
                spec["scenario"] = ["step-results"] + (["screenshots"] if "screen" in stage["files"] else [])
            checks.append(spec)
    if qa and publish == "pr":
        checks.append({"check": "qa-handoff", "trivial": task_loop["trivial"], "at": "merge"})
    if task_loop.get("tests_full"):
        full = {"check": "command", "run": task_loop["tests_full"], "full": True,
                "min_free_gb": task_loop.get("disk_min_free_gb", 0)}
        if qa and qa["timing"] == "after-merge":
            full["at"] = "merge"
        elif task_loop.get("tests_full_mode") == "qa-replay":
            if any(c.get("check") == "verdict" and c.get("role") == "qa" and c.get("at") == "merge" for c in checks):
                full["replay"] = "qa"  # else no QA step runs for this task, and the gate runs the full test
        checks.append(full)
    checks += [dict(spec) for spec in task_loop.get("gate") or []]
    checks += [{"check": "tests-weakened", "allow": []},
               {"check": "size", "max_lines": task_loop.get("max_lines", 400)}]
    if publish == "pr":
        checks.append({"check": "ready"})
    out = {"repo": task_loop["repo"], "pr": pr, "task": task_loop["task"], "difficulty": task_loop["difficulty"],
           "trivial": task_loop["trivial"], "checks": checks}
    if publish != "pr":
        out["publish"] = publish
        out["base"] = task_loop["base"]
    return out


def append_gate_run(task_dir, report, before_ready, skip=(), sha_checked=False, before_qa=False):
    row = {"time": utc_now(),
           "head": report["head"], "before_ready": before_ready or before_qa, "pass": report["pass"],
           "blocked": report["blocked"],
           "warned": [r["check"] for r in report["checks"] if not r["ok"] and r["severity"] == "warn"],
           "skipped": sorted(skip), "sha_checked": sha_checked}
    if before_qa:
        row["before_qa"] = True
    try:
        with open(os.path.join(task_dir, "gates.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except OSError as e:
        print(f"gate.py: could not record the run in {task_dir}/gates.jsonl: {e}", file=sys.stderr)


def main(argv):
    ap = argparse.ArgumentParser(prog="gate.py", description="agent-foreman pass conditions")
    ap.add_argument("command", choices=["template", "hash", "run", "record"])
    ap.add_argument("--step", help="record: the step that ended")
    ap.add_argument("gate", nargs="?")
    ap.add_argument("--loop", metavar="LOOP.json", help="template: the task's loop.json")
    ap.add_argument("--pr", type=int)
    ap.add_argument("--cwd")
    ap.add_argument("--task-dir", help="the task folder (status.py dir): reviews/ and the records")
    ap.add_argument("--skip", default="")
    phase = ap.add_mutually_exclusive_group()
    phase.add_argument("--before-ready", action="store_true")
    phase.add_argument("--before-qa", action="store_true", help="check a draft before QA-owned full tests")
    ap.add_argument("--sha", metavar="HEX", help="run: the gate file's hash the foreman recorded with the brief")
    args = ap.parse_args(argv)

    if args.command == "template":
        if not args.loop:
            print("gate.py: template needs --loop <the task's loop.json>", file=sys.stderr)
            return 2
        path = os.path.expanduser(args.loop)
        try:
            with open(path, encoding="utf-8") as f:
                task_loop = json.load(f)
            gate = template(task_loop, sha256_file(path), args.pr)
        except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
            print(f"gate.py: {args.loop} is not a task's loop.json (loop.py render --json): {e}", file=sys.stderr)
            return 2
        print(json.dumps(gate, indent=2))
        return 0

    if args.command == "record":
        if not (args.step and args.task_dir):
            print("gate.py: record needs --step and --task-dir", file=sys.stderr)
            return 2
        task_dir = os.path.abspath(os.path.expanduser(args.task_dir))
        try:
            with open(os.path.join(task_dir, "loop.json"), encoding="utf-8") as f:
                report = record_checks(json.load(f), args.step, task_dir,
                                       os.path.expanduser(args.cwd) if args.cwd else None)
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f"gate.py: {e}", file=sys.stderr)
            return 2
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if report["ok"] else EXIT_GATE_FAILED

    if not args.gate:
        print(f"gate.py: {args.command} needs a gate file", file=sys.stderr)
        return 2
    path = os.path.expanduser(args.gate)
    if args.command == "hash":
        print(sha256_file(path))
        return 0
    with open(path, encoding="utf-8") as f:
        gate = json.load(f)
    problems = validate_gate(gate)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 2
    if gate.get("pr") is not None and args.pr is not None and gate["pr"] != args.pr:
        print(f"gate.py: the gate file is for #{gate['pr']}, not #{args.pr}", file=sys.stderr)
        return 2
    publish = gate.get("publish", "pr")
    gate["pr"] = gate.get("pr") if gate.get("pr") is not None else args.pr
    if publish == "pr" and gate["pr"] is None:
        print("gate.py: the gate file names no pull request yet; add --pr N", file=sys.stderr)
        return 2
    if publish in ("branch", "local") and not args.cwd:
        print(f"gate.py: publish {publish!r} requires --cwd <checkout>", file=sys.stderr)
        return 2
    skip = {s.strip() for s in args.skip.split(",") if s.strip()}
    if "verdict" in skip:
        print("gate.py: --skip names a verdict check with its role, such as verdict:qa", file=sys.stderr)
        return 2
    task_dir = os.path.abspath(os.path.expanduser(args.task_dir)) if args.task_dir else None
    replay = qa_replay_check(gate)
    if args.before_qa and not (replay and task_dir):
        print("gate.py: --before-qa needs a QA-replay gate and --task-dir", file=sys.stderr)
        return 2
    if args.sha and sha256_file(path) != args.sha.strip().lower():
        report = {"repo": gate["repo"], "pr": gate["pr"], "head": None, "pass": False, "blocked": ["gate-file"],
                  "checks": [{"check": "gate-file", "ok": False, "severity": "block",
                              "evidence": "the gate file changed after the brief"}]}
        print(json.dumps(report, indent=2))
        if task_dir:
            append_gate_run(task_dir, report, args.before_ready, skip, sha_checked=True, before_qa=args.before_qa)
        return EXIT_GATE_FAILED
    cwd = os.path.expanduser(args.cwd) if args.cwd else None
    if publish in ("branch", "local"):
        try:
            pr = local_ref(cwd, gate.get("base") or "main")
        except RuntimeError as error:
            print(f"gate.py: {error}", file=sys.stderr)
            return 1
    else:
        comments = any(s.get("posted") for s in gate["checks"] if isinstance(s, dict))
        pr = fetch(gate["repo"], gate["pr"], comments)
    report = evaluate(pr, gate, cwd, skip, task_dir, args.before_ready, args.before_qa)
    # Distinguish diagnostic gate modes from publication-authorizing FINAL gates (F3, F8).
    from common import ensure_assay_path
    ensure_assay_path()
    from assay.evidence import classify_gate_failure

    if args.before_qa:
        run_phase = "BEFORE_QA"
    elif args.before_ready:
        run_phase = "BEFORE_READY"
    elif skip or not args.sha:
        run_phase = "DIAGNOSTIC"
    else:
        run_phase = "FINAL"
    report["phase"] = run_phase
    report["publication_authorized"] = bool(report["pass"] and run_phase == "FINAL" and not skip and bool(args.sha))
    if not report["pass"]:
        kind_map = {
            "checks": "pending_ci",
            "ci": "pending_ci",
            "behind-base": "stale_base",
            "tests-weakened": "weakened_test",
            "gate-file": "policy_violation",
        }
        report["failure_classifications"] = {
            chk: classify_gate_failure(kind_map.get(chk, "product_defect"))
            for chk in report.get("blocked", [])
        }
    if args.before_qa and report["pass"]:
        from fulltest import QA_RESULTS
        scope = qa_test_scope(pr, replay, gate)
        try:
            write_json(os.path.join(task_dir, QA_RESULTS, "request.json"), scope)
        except OSError as error:
            print(f"gate.py: cannot save the QA full-test request: {error}", file=sys.stderr)
            return 2
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if task_dir:
        append_gate_run(task_dir, report, args.before_ready, skip, sha_checked=bool(args.sha), before_qa=args.before_qa)
    return 0 if report["pass"] else EXIT_GATE_FAILED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

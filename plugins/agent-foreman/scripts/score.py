#!/usr/bin/env python3
"""Score a task's difficulty: likelihood L from the change's size, spread and
fix history, impact I from the paths it touches, then a level and low, mid
or high. The foreman adds what paths cannot show and decides.

Usage:
  score.py estimate --project OWNER/REPO --kind KIND [--kind KIND ...] [--issue N] [--paths P,...] [--lines N]
                    [--files N] [--bug] [--previous low|mid|high]
                    [--plan-check] [--approval-reason TEXT] [--complex]
  score.py diff [--base REF] [--cwd DIR] [--project OWNER/REPO] [--previous low|mid|high]
  score.py checks --level low|mid|high --kind KIND [--kind KIND ...]

`estimate` is for an issue before any code: the foreman gives the paths it
expects and a size estimate; `--issue` reads the issue's labels and title.
It adds the plan triage result: importance, approval mode, graph requirement
and the kinds of change the foreman names (--kind, one or more from CHECKS),
and prints `checks`, the stages those kinds need at the difficulty.
`diff` measures `git diff BASE...HEAD` in a checkout (default base
`origin/main`) and the touched files' fix history. With --previous the
difficulty never goes down.

`checks` prints the check stages a change of those kinds needs at that
level, from the static CHECKS table: the union over the kinds. It names
stages only; a project binds each stage to its own command or to a manual
record.

Level = I when L is 0 or 1, else I + 1, at most 3. Difficulty: low = level 0,
mid = 1, high = 2 or 3. Thresholds and path patterns come from the settings'
`difficulty` section (or the bundle's `config.json` when run from a bundle).

Prints one JSON object. Exit codes: 2 = bad arguments, 1 = git or gh failed.
"""
import argparse
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys

LEVELS = ["low", "mid", "high"]
QA_TIMINGS = ("before-merge", "after-merge")
IMPORTANCE = ("low", "normal", "high", "critical")
PLAN_CHECK_REASON = "the person requested a plan checkpoint"
LAUNCH_REASON = "the project's launch permissions require a pane for approval prompts"
# The approval reasons triage() derives from labels and difficulty; any other reason was given (--approval-reason).
DERIVED_REASON = re.compile(r"^(?:(?:%s) importance: |issue label: |high difficulty$)" % "|".join(IMPORTANCE))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The check stages, in the order they are listed. Every task gets focused-test and review.
STAGES = ("focused-test", "area-test", "full-test", "review", "deep-review", "user-scenario",
          "contract-check", "migration-check", "deploy-check", "supply-check", "person-approval")
FOCUSES = ("correctness", "attack-surface")
# What a user scenario observes to pass a step. FILE_EVIDENCE leaves a file per step that a gate can
# look for; the others are text in the step's output, and QA's pass or fail line judges them.
EVIDENCE = ("screen", "recording", "terminal", "request-response", "trace", "data-state", "side-effect",
            "artifact", "measurement")
FILE_EVIDENCE = ("screen", "recording", "artifact")
# Per kind of change, the level each check starts at; a higher level keeps it.
#   area      the change is code with tests of its own area (area-test), default true
#   full      full-test from this level on, in place of area-test
#   scenario  user-scenario evidence -> level
#   own       a kind's own stage -> level
#   deep      deep-review focus -> level
CHECKS = {
    "docs": {"area": False},
    "tests": {"area": False, "full": "high"},
    "refactor": {"full": "mid", "deep": {"correctness": "high"}},
    "ui": {"full": "high", "scenario": {"screen": "low", "recording": "high"}, "deep": {"correctness": "high"}},
    "cli": {"full": "high", "scenario": {"terminal": "low"}, "deep": {"correctness": "high"}},
    "api-contract": {"full": "high", "scenario": {"request-response": "mid", "artifact": "mid"},
                     "own": {"contract-check": "low"}, "deep": {"correctness": "mid", "attack-surface": "high"}},
    "data-schema": {"full": "mid", "scenario": {"data-state": "mid"}, "own": {"migration-check": "low"},
                    "deep": {"correctness": "high"}},
    "data-access": {"full": "high", "scenario": {"data-state": "mid"},
                    "deep": {"correctness": "mid", "attack-surface": "high"}},
    "identity": {"full": "high", "scenario": {"request-response": "mid"},
                 "deep": {"attack-surface": "low", "correctness": "high"}},
    "network": {"full": "high", "scenario": {"request-response": "mid", "trace": "mid", "side-effect": "high"},
                "deep": {"attack-surface": "low", "correctness": "high"}},
    "execution": {"full": "high", "scenario": {"request-response": "mid", "trace": "mid"},
                  "deep": {"correctness": "mid", "attack-surface": "high"}},
    "performance": {"full": "high", "scenario": {"measurement": "low"}, "deep": {"correctness": "mid"}},
    "config": {"full": "high", "own": {"deploy-check": "low"}},
    "deploy": {"area": False, "full": "high", "own": {"deploy-check": "low"}},
    "ci": {"area": False, "deep": {"attack-surface": "high"}},
    "dependency": {"full": "mid", "own": {"supply-check": "low"}, "deep": {"attack-surface": "high"}},
}
# The stages a task into an epic branch may leave to the epic's promotion into main.
DEFERRABLE = ("area-test", "full-test", "deep-review", "user-scenario", "contract-check", "migration-check",
              "deploy-check", "supply-check")


def checks(kinds, level):
    """The check stages for a change of `kinds` at `level`, in STAGES order:
    [{"stage"}, plus "focus" for deep-review, and "evidence" and "files" (the
    evidence that leaves a file per step) for user-scenario]."""
    if level not in LEVELS:
        raise ValueError(f"level must be one of: {', '.join(LEVELS)}")
    unknown = [k for k in kinds if k not in CHECKS]
    if not kinds or unknown:
        raise ValueError(f"kind must be one of: {', '.join(CHECKS)}")
    rank = LEVELS.index(level)

    def reached(table):
        return {name for name, start in table.items() if LEVELS.index(start) <= rank}

    stages, focus, evidence = {"focused-test", "review"}, set(), set()
    for rule in (CHECKS[k] for k in kinds):
        if rule.get("full") and LEVELS.index(rule["full"]) <= rank:
            stages.add("full-test")
        elif rule.get("area", True):
            stages.add("area-test")
        stages |= reached(rule.get("own", {}))
        focus |= reached(rule.get("deep", {}))
        evidence |= reached(rule.get("scenario", {}))
    if "full-test" in stages:
        stages.discard("area-test")  # the full test runs every area's tests
    if focus:
        stages.add("deep-review")
    if evidence:
        stages.add("user-scenario")
    if level == "high":
        stages.add("person-approval")
    out = []
    for stage in (s for s in STAGES if s in stages):
        item = {"stage": stage}
        if stage == "deep-review":
            item["focus"] = [f for f in FOCUSES if f in focus]
        if stage == "user-scenario":
            item["evidence"] = [e for e in EVIDENCE if e in evidence]
            item["files"] = [e for e in item["evidence"] if e in FILE_EVIDENCE]
        out.append(item)
    return out


def settings(project=None):
    """The difficulty and launch settings from the active bundle or project."""
    marker = os.path.join(ROOT, "bundle.json")
    if os.path.isfile(marker) and os.path.isfile(os.path.join(ROOT, "config.json")):
        with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as f:
            return json.load(f)
    from config import load
    return load(project)


def matches(path, pattern):
    """A glob where `**/` may match nothing: `**/auth/**` matches `auth/x.py`."""
    pat = pattern[3:] if pattern.startswith("**/") else pattern
    return fnmatch.fnmatch("/" + path, "*/" + pat) or fnmatch.fnmatch(path, pat)


def any_match(path, patterns):
    return [p for p in patterns if matches(path, p)]


def impact(paths, cfg):
    """(I, reasons, docs_only). Paths alone cannot see user-visible behavior;
    the foreman adds that."""
    if not paths:
        return 1, ["no paths known; impact 1 until the paths are"], False
    reasons, level = [], 0
    for path in paths:
        hit = any_match(path, cfg["critical"])
        if hit:
            level = 3
            reasons.append(f"{path}: critical ({hit[0]})")
            continue
        hit = any_match(path, cfg["public"])
        if hit:
            level = max(level, 2)
            reasons.append(f"{path}: public surface ({hit[0]})")
            continue
        if not any_match(path, cfg["docs_tests"]):
            level = max(level, 1)
    docs_only = all(any_match(p, cfg["docs"]) for p in paths)
    if level == 1 and not reasons:
        reasons.append("runtime code")
    if level == 0:
        reasons.append("docs or tests only")
    return level, reasons, docs_only


def likelihood(lines, files, dirs, bug, recent_fixes, cfg):
    """(L, reasons): one point each for size, spread and fix history."""
    reasons = []
    if lines is not None and lines > cfg["lines"]:
        reasons.append(f"{lines} changed lines > {cfg['lines']}")
    spread = []
    if files is not None and files > cfg["files"]:
        spread.append(f"{files} files > {cfg['files']}")
    if dirs is not None and dirs >= cfg["top_dirs"]:
        spread.append(f"{dirs} top-level directories >= {cfg['top_dirs']}")
    if spread:
        reasons.append("; ".join(spread))
    history = []
    if bug:
        history.append("a bug fix")
    if recent_fixes:
        history.append(f"fixes in the last {cfg['fix_days']} days: {', '.join(recent_fixes[:5])}")
    if history:
        reasons.append("; ".join(history))
    return min(3, len(reasons)), reasons


def result(L, l_reasons, I, i_reasons, docs_only, previous, metrics, judge):
    level = I if L <= 1 else min(3, I + 1)
    difficulty = LEVELS[min(2, level)]
    if previous and LEVELS.index(previous) > LEVELS.index(difficulty):
        difficulty = previous
        judge = judge + [f"kept {previous}: the difficulty never goes down"]
    return {"difficulty": difficulty, "level": level, "likelihood": L, "likelihood_reasons": l_reasons,
            "impact": I, "impact_reasons": i_reasons, "trivial_candidate": docs_only,
            "person_approves_merge": difficulty == "high", "metrics": metrics, "judge": judge}


def _git(cwd, *args):
    out = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True)
    if out.returncode != 0:
        print(f"score.py: git {' '.join(args)} failed: {out.stderr.strip()[:300]}", file=sys.stderr)
        sys.exit(1)
    return out.stdout


def fix_words(cfg):
    return re.compile(r"\b(" + "|".join(re.escape(w) for w in cfg["fix_words"]) + r")\b", re.I)


def diff_metrics(cwd, base, cfg):
    numstat = _git(cwd, "diff", "--numstat", f"{base}...HEAD")
    paths, lines = [], 0
    for row in numstat.splitlines():
        added, deleted, path = row.split("\t", 2)
        if " => " in path:  # a rename: score the new path
            path = re.sub(r"\{[^}]* => ([^}]*)\}", r"\1", path).split(" => ")[-1]
        paths.append(path)
        if added != "-":
            lines += int(added) + int(deleted)
    words = fix_words(cfg)
    subjects = _git(cwd, "log", "--format=%s", f"{base}..HEAD").splitlines()
    bug = any(words.search(s) for s in subjects)
    recent = []
    existing = [p for p in paths if os.path.exists(os.path.join(cwd, p))]
    if existing:
        history = _git(cwd, "log", f"--since={cfg['fix_days']}.days.ago", "--format=%h %s", base, "--", *existing)
        recent = [line.split(" ", 1)[0] for line in history.splitlines() if words.search(line)]
    dirs = len({p.split("/", 1)[0] if "/" in p else "." for p in paths})
    return paths, lines, dirs, bug, recent


def issue_facts(project, number, cfg):
    out = subprocess.run(["gh", "issue", "view", str(number), "--repo", project, "--json", "title,labels"],
                         capture_output=True, text=True)
    if out.returncode != 0:
        print(f"score.py: gh issue view failed: {out.stderr.strip()[:300]}", file=sys.stderr)
        sys.exit(1)
    data = json.loads(out.stdout)
    words = fix_words(cfg)
    labels = [label["name"] for label in data.get("labels", [])]
    return any(words.search(t) for t in [data.get("title", ""), *labels]), labels, data.get("title", "")


def label_name(label):
    return re.sub(r"\s*:\s*", ":", label.strip().casefold())


def staging_deployment(project, environment):
    from config import REPO, url_ok
    from gate import gh_json
    if not REPO.fullmatch(project):
        raise ValueError("--project must look like owner/name")
    deployments = gh_json("api", "--method", "GET", f"repos/{project}/deployments",
                          "-f", f"environment={environment}", "-F", "per_page=1")
    if deployments:
        deployment = deployments[0]
        number, sha = deployment.get("id"), deployment.get("sha", "")
        if (type(number) is int and number > 0 and isinstance(sha, str)
                and re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", sha)):
            states = gh_json("api", "--method", "GET", f"repos/{project}/deployments/{number}/statuses",
                             "-F", "per_page=1")
            if states and states[0].get("state") == "success" and url_ok(states[0].get("environment_url")):
                return {"id": number, "sha": sha, "url": states[0]["environment_url"]}
    raise ValueError(f"{environment} needs a successful deployment with its SHA and URL")


def triage(scored, labels, cfg, repo, issue=None, approval_reasons=(), complex_task=False, title="", kinds=()):
    names = {label_name(label): label for label in labels}
    importance = "normal"
    matched_priority = []
    for level in reversed(IMPORTANCE):
        aliases = cfg.get("importance_labels", {}).get(level, [])
        matches = [names[alias] for alias in dict.fromkeys(map(label_name, aliases)) if alias in names]
        if matches:
            importance, matched_priority = level, matches
            break

    reasons = list(approval_reasons)
    if importance in ("high", "critical"):
        reasons.append(f"{importance} importance: {', '.join(matched_priority)}")
    approval_labels = set(map(label_name, cfg.get("approval_labels", [])))
    reasons += [f"issue label: {label}" for normalized, label in names.items() if normalized in approval_labels]
    if scored["difficulty"] == "high":
        reasons.append("high difficulty")
    graph_reasons = ["complex work"] if complex_task else []
    for key in ("lines", "files", "dirs"):
        value = scored["metrics"][key]
        limit = cfg["top_dirs" if key == "dirs" else key]
        if value is not None and (value >= limit if key == "dirs" else value > limit):
            graph_reasons.append(f"estimated {key}: {value} (threshold {limit})")

    return {"repo": repo, "issue": issue, "title": title, "labels": labels, "importance": importance, "importance_labels": matched_priority,
            "mode": "pane" if reasons else "prompt", "approval_reasons": reasons,
            "dag_required": bool(graph_reasons), "dag_reasons": graph_reasons, "kinds": list(kinds)}


def rules_version(active):
    """A short hash of the settings that decide a task's steps: the
    `difficulty` section, each work and check step's id, actor and `run`
    table (a missing rule is "always"), `ops.qa` and `loop.epic`."""
    workflow = active.get("loop", {})
    rules = {"difficulty": active.get("difficulty"),
             "loop": {which: [{"id": s.get("id"), "actor": s.get("actor"),
                               "run": {level: (s.get("run") or {}).get(level, "always") for level in LEVELS}}
                              for s in workflow.get(which, []) if isinstance(s, dict)]
                      for which in ("work", "check")},
             "qa": active.get("ops", {}).get("qa"), "epic": workflow.get("epic")}
    text = json.dumps(rules, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def assess(metrics, labels, cfg, repo, issue=None, approval_reasons=(), complex_task=False, title="", kinds=(),
           previous=None):
    """An estimate's difficulty and triage from its metrics (paths, lines,
    files, dirs, bug) and the issue's labels."""
    L, l_reasons = likelihood(metrics["lines"], metrics["files"], metrics["dirs"], metrics["bug"], [], cfg)
    I, i_reasons, docs_only = impact(metrics["paths"], cfg)
    judge = ["user-visible behavior, a public API or a shared library the path patterns miss (impact 2)",
             "more than an hour of human work (likelihood)",
             "estimate mode: score again with `diff` once the change exists"]
    scored = result(L, l_reasons, I, i_reasons, docs_only, previous, metrics, judge)
    route = triage(scored, labels, cfg, repo, issue, approval_reasons, complex_task, title, kinds)
    scored["triage"] = route
    if route["mode"] == "pane":
        scored.update(difficulty="high", person_approves_merge=True, trivial_candidate=False)
    elif route["dag_required"]:
        scored["trivial_candidate"] = False
    if route["kinds"]:
        scored["checks"] = checks(route["kinds"], scored["difficulty"])
    return scored


def rescore(saved, active):
    """A saved estimate (triage.json) scored again with other settings: the
    same metrics, labels, kinds and given reasons; the plan-checkpoint and
    launch reasons, which no difficulty setting decides, are kept. Raises
    KeyError, TypeError or ValueError for a file of the wrong shape."""
    route, metrics = saved["triage"], saved["metrics"]
    reasons = route["approval_reasons"]
    if not isinstance(metrics["paths"], list) or not all(isinstance(r, str) for r in reasons + metrics["paths"]):
        raise TypeError("expected paths and approval reasons as text")
    kept = [r for r in reasons if r in (PLAN_CHECK_REASON, LAUNCH_REASON)]
    given = [r for r in reasons if r not in kept and not DERIVED_REASON.match(r)]
    scored = assess(metrics, route["labels"], active["difficulty"], route.get("repo"), route.get("issue"), given,
                    "complex work" in route["dag_reasons"], route.get("title", ""), route.get("kinds", []))
    scored["triage"]["approval_reasons"] += kept
    if kept:
        scored["triage"]["mode"] = "pane"
    if "qa" in route:
        scored["triage"]["qa"] = route["qa"]
    return scored


def main(argv):
    if argv[:1] == ["checks"]:
        ap = argparse.ArgumentParser(prog="score.py checks", description="the check stages for kinds of change")
        ap.add_argument("--level", required=True, choices=LEVELS)
        ap.add_argument("--kind", action="append", required=True, choices=list(CHECKS))
        args = ap.parse_args(argv[1:])
        print(json.dumps(checks(args.kind, args.level), indent=2))
        return 0
    ap = argparse.ArgumentParser(prog="score.py", description="agent-foreman difficulty score")
    ap.add_argument("mode", choices=["estimate", "diff"])
    ap.add_argument("--project", metavar="OWNER/REPO")
    ap.add_argument("--issue", type=int)
    ap.add_argument("--paths", default="")
    ap.add_argument("--lines", type=int)
    ap.add_argument("--files", type=int)
    ap.add_argument("--bug", action="store_true")
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--cwd", default=".")
    ap.add_argument("--previous", choices=LEVELS)
    ap.add_argument("--plan-check", action="store_true",
                    help="estimate: pause for plan approval at the task's measured difficulty")
    ap.add_argument("--approval-reason", action="append", default=[], metavar="TEXT",
                    help="estimate: escalate an unscored risk to high difficulty and human merge")
    ap.add_argument("--complex", action="store_true", help="estimate: plan an implementation graph")
    ap.add_argument("--qa-timing", choices=QA_TIMINGS, help="estimate: when the Tester verifies the change")
    ap.add_argument("--qa-reason", help="estimate: why this Tester route was selected")
    ap.add_argument("--kind", action="append", default=[], choices=list(CHECKS),
                    help="estimate: a kind of change the task makes; repeat it for each kind")
    args = ap.parse_args(argv)
    if args.mode == "estimate" and not args.project:
        print("score.py: estimate needs --project", file=sys.stderr)
        return 2
    if args.mode == "diff" and (args.complex or args.plan_check or args.approval_reason or args.qa_timing or args.qa_reason
                                or args.kind):
        ap.error("--complex, --plan-check, --approval-reason, --qa-timing, --qa-reason and --kind are only for estimate")
    if any(not reason.strip() for reason in args.approval_reason):
        ap.error("--approval-reason needs a nonempty reason")
    active = settings(args.project)
    cfg = active["difficulty"]

    if args.mode == "estimate" and not args.kind:
        ap.error(f"estimate needs --kind, one or more of: {', '.join(CHECKS)}")
    if args.mode == "estimate":
        paths = [p.strip() for p in args.paths.split(",") if p.strip()]
        issue_bug, labels, title = issue_facts(args.project, args.issue, cfg) if args.issue else (False, [], "")
        bug = args.bug or issue_bug
        files = args.files if args.files is not None else (len(paths) or None)
        dirs = len({p.split("/", 1)[0] if "/" in p else "." for p in paths}) if paths else None
        metrics = {"paths": paths, "lines": args.lines, "files": files, "dirs": dirs, "bug": bug}
        scored = assess(metrics, labels, cfg, args.project, args.issue, args.approval_reason, args.complex, title,
                        args.kind, args.previous)
        route = scored["triage"]
    else:
        paths, lines, dirs, bug, recent = diff_metrics(args.cwd, args.base, cfg)
        L, l_reasons = likelihood(lines, len(paths), dirs, bug, recent, cfg)
        I, i_reasons, docs_only = impact(paths, cfg)
        judge = ["user-visible behavior, a public API or a shared library the path patterns miss (impact 2)"]
        metrics = {"base": args.base, "lines": lines, "files": len(paths), "dirs": dirs, "bug": bug,
                   "recent_fixes": recent}
        scored = result(L, l_reasons, I, i_reasons, docs_only, args.previous, metrics, judge)
    if args.mode == "estimate":
        scored["rules"] = rules_version(active)
        if args.plan_check:
            route["approval_reasons"].append(PLAN_CHECK_REASON)
        if active["launch"]["permission"] == "default":
            route["approval_reasons"].append(LAUNCH_REASON)
        if route["approval_reasons"]:
            route["mode"] = "pane"
        qa = active.get("ops", {}).get("qa")
        if (args.qa_timing or args.qa_reason) and not isinstance(qa, dict):
            ap.error("QA timing options need a project qa policy")
        if isinstance(qa, dict):
            timing = args.qa_timing or "before-merge"
            default_reason = "project default" if qa.get("default", "before-merge") == timing else (
                "foreman selected the test timing" if args.qa_timing else "staging has not been verified for this task")
            reason = (args.qa_reason or default_reason).strip()
            if timing not in QA_TIMINGS or not reason:
                ap.error("choose a valid QA timing and a nonempty reason")
            if timing == "after-merge" and scored["person_approves_merge"]:
                timing, reason = "before-merge", "the person approves the merge"
            route["qa"] = {"timing": timing, "reason": reason}
            if timing == "after-merge":
                environment = qa.get("staging_environment")
                if not isinstance(environment, str) or not environment.strip():
                    ap.error("after-merge QA needs ops.qa.staging_environment")
                route["qa"]["environment"] = environment
                try:
                    route["qa"]["deployment"] = staging_deployment(args.project, environment)
                except (OSError, ValueError) as error:
                    ap.error(str(error))
    print(json.dumps(scored, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

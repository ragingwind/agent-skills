#!/usr/bin/env python3
"""Loops: stages made of steps, the roles that act in them, their skills, and
how they change with a task's difficulty.

Settings shape (`loop` in the settings):

  roles    name -> {"mode": "prompt"|"pane", "step": 0|1, "prompt": key, "no_edit": true|false,
                   "accept": [passing verdicts]}; no_edit takes the edit tools from the role's agent
  prompts  key -> fixed prompt text a role gets; `loop.py prompt` fills in
           <task>, <repo>, <base>, <head>, <diff>, <task folder>, <skill>,
           <skills>, <full test command>, <scenario command> and <trivial>
  work     the build session's steps (one task, one pull request), run by a lead
  check    the verification session's steps, started by the foreman once the
           lead is ready; an outcome may send the task back to a work step
  manage   the foreman's loop

A step's "does" gives the instructions, "skills" names any bound skills,
and "records" lists the checks for its evidence. A project's skills are
its checkout's `.claude/skills/*` and
`.claude/commands/*.md`; a skill of a plugin in the settings' plugin_dirs is
called `plugin:skill` and its plugin is loaded whole.

A loop is a list of steps. A step: {"id", "stage", "actor", "does",
"skills": [...], "next": {outcome: step id or "stop"}, and optionally "run":
{difficulty: "always"|"never"|"if-not-trivial"|"if-complex"}}. "if-complex" runs when task triage
requires an implementation graph. "if-not-trivial" runs unless the foreman
marked the task trivial: docs or text only, a typo, or a rename that changes
no behavior. A task triaged to a pane always runs plan-check, whatever its
rule: the person approves that task's plan. The last outcome in "next" is
the success path, and from the work loop's first step and from each check
step it must reach "stop"; a step that does not run for a task passes
straight to its success path.

A step whose `does` was extracted from part of a skill keeps where it came
from: "source": {"skill", "file" (relative to the checkout, or absolute),
"heading" (the heading line of the extracted section), "sha256" (of that
section only)}. `sources` with --file and --heading prints a section and
its hash for setup to save; without them it checks every step's source on
the machine and exits 1 when a section changed or is gone, so setup reviews
the extraction again. A change elsewhere in the skill is not a change.

A stage is a run of consecutive steps with the same "stage"; a step without
one is a stage of its own. Tab labels, status lines and reports follow the
stages; the rules above stay on the steps. A stage whose steps all do not
run for a task is skipped.

Usage:
  loop.py show [--project OWNER/REPO] [--loop work|check|manage]
  loop.py skills --project OWNER/REPO --machine MACHINE
  loop.py sources --project OWNER/REPO --machine MACHINE [--file FILE --heading HEADING]
  loop.py render --project OWNER/REPO --task N --difficulty low|mid|high (--machine MACHINE | --from-task LOOP.json)
                 [--base BRANCH] [--lead PROFILE] [--triage FILE | --chore] [--loop work|check] [--trivial]
                 [--agent KIND] [--json]
  loop.py prompt --step ID [--task-dir DIR] [--agent NAME]
  loop.py run --step ID [--task-dir DIR] [--agent NAME]
  loop.py post --step ID --pr N [--task-dir DIR] [--agent NAME]

`render --json` prints the task's loop as data: its work and check steps,
the base, the lead's profile (--lead, the one the lead really runs on; by
default the first of its tier), and each role's prompt and profiles. The
foreman saves it as `loop.json` in the task folder; `status.py note` checks
each status line against it, `gate.py template` builds the gate from it, and
`prompt` starts role agents from it, so a task keeps the settings it started
with.

`render --from-task` uses the task's saved workflow, skill resolution, and
model tiers when rendering a revised brief. Pass --trivial again when the
revised brief is still trivial; it is not carried over, and a task that
lost it cannot get it back.

`prompt`, run in a role agent's own clone, writes that agent's next prompt
into the task folder's reviews/ (`<agent>-<n>.prompt.md`), filled in from
loop.json and the clone's head, and prints the launch.py commands that run it:
the first profile, then each fallback for exit 5. --task-dir defaults to
AF_TASK_DIR, --agent to `<role>-1`. Pair and Redteam review prompts can use
the verified change since the same agent's previous answer. Each follow-up
keeps earlier unresolved must-fix findings in scope.

`run` runs one verification step in its role clone and records its outcome.
Exit 0 means the outcome was recorded, including findings. Exit 5 means
no profile finished, 6 needs attention. Posting remains a separate action.

`post`, for a project with `post_answers`, posts the latest saved answer of
the step's role (of --agent, when given) on pull request N, whole, as one
comment (`gate.py` answer_comment). The verdict checks of the verification
session then count an answer only when that comment is on the pull request,
so an answer that someone else posts or changes does not count. It posts
nothing when the same comment is already there, refuses a failed run, and
refuses an answer longer than one comment holds. Run it on the task's
machine: the answers are in its task folder.

Exit codes: 1 = a machine could not be read, or gh failed, or nothing to
post, 2 = bad arguments, 3 = setup needed.
"""
import argparse
import copy
import fcntl
import fnmatch
import glob
import json
import os
import re
import shlex
import subprocess
import sys

from score import DEFERRABLE, QA_TIMINGS

LEVELS = ["low", "mid", "high"]
LOOPS = ["work", "check", "manage"]
LEGACY_STEP_SKILLS = {
    "work": {
        "plan": ["work-breakdown", "cross-check"],
        "build": ["tdd", "unit", "commit"],
        "verify": ["unit", "smoke", "cross-check"],
        "review": ["review"],
        "simplify": ["simplify"],
        "recheck": ["review"],
        "finalize": ["handoff"],
    },
    "check": {"redteam-review": ["redteam-review"], "test": ["full", "cross-check"]},
}
LEGACY_SKILLS = tuple(dict.fromkeys(
    skill for steps in LEGACY_STEP_SKILLS.values() for skills in steps.values() for skill in skills
))
SETTINGS_VERSION = 2
PEOPLE = ["lead", "foreman", "person"]
MODES = ["prompt", "pane"]
RUNS = ["always", "never", "if-not-trivial", "if-complex"]
RECORDS = ("work-breakdown", "scenario-plan", "implementation-graph", "commits", "focused-tests",
           "smoke", "scenario-run", "handoff")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
REPLACED_NOTE = re.compile(r" \(flow and record: [^)]*\)$")
STOP = "stop"


def validate_loop(loop):
    """Problems in the `loop` settings, as lines."""
    problems = []
    if not isinstance(loop, dict):
        return ["loop must be an object"]
    roles = loop.get("roles", {})
    prompts = loop.get("prompts", {})
    if not isinstance(roles, dict) or not isinstance(prompts, dict):
        return ["loop: roles and prompts must be objects"]
    if not isinstance(loop.get("roles_may_share_lead_profile", False), bool):
        problems.append("loop: roles_may_share_lead_profile must be true or false")
    if "pair_round_limit" in loop:
        limit = loop["pair_round_limit"]
        if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
            problems.append("loop: pair_round_limit must be a positive whole number")
    epic = loop.get("epic", {"branch": "epic/*", "defer": []})
    if (not isinstance(epic, dict) or set(epic) != {"branch", "defer"} or not isinstance(epic["branch"], str)
            or not epic["branch"].strip() or not isinstance(epic["defer"], list)
            or not set(epic["defer"]) <= set(DEFERRABLE) or len(set(epic["defer"])) != len(epic["defer"])):
        problems.append(f"loop: epic must be {{\"branch\": a branch pattern, \"defer\": a list from "
                        f"{', '.join(DEFERRABLE)}}}")
    for key, text in prompts.items():
        if not isinstance(text, str) or not text.strip():
            problems.append(f"loop: prompt {key} is empty")
    for name, role in roles.items():
        if not NAME.match(name) or name in PEOPLE:
            problems.append(f"loop: role name {name!r} is not allowed")
        if role.get("mode") not in MODES:
            problems.append(f"loop: role {name}: mode must be one of {', '.join(MODES)}")
        if not isinstance(role.get("step", 0), int) or role.get("step", 0) < 0:
            problems.append(f"loop: role {name}: step must be 0 or more")
        if "prompt" in role and role["prompt"] not in prompts:
            problems.append(f"loop: role {name}: prompt {role['prompt']!r} does not exist")
        accept = role.get("accept", [])
        if not isinstance(accept, list) or not all(isinstance(x, str) and x for x in accept):
            problems.append(f"loop: role {name}: accept must be a list of verdicts")
        if not isinstance(role.get("no_edit", False), bool):
            problems.append(f"loop: role {name}: no_edit must be true or false")
        if "deny_tools" in role:
            problems.append(f"loop: role {name}: deny_tools is replaced by no_edit (true: the agent edits no file, "
                            f"whatever its kind)")
    if not loop.get("work"):
        problems.append("loop: the work loop has no steps")
    for which in LOOPS:
        steps = loop.get(which, [])
        if not isinstance(steps, list):
            problems.append(f"loop: {which} must be a list of steps")
            continue
        ids = [s.get("id") for s in steps if isinstance(s, dict)]
        targets = ids + (step_ids(loop) if which == "check" else [])
        problems += _stage_problems(which, [s for s in steps if isinstance(s, dict) and NAME.match(str(s.get("id", "")))])
        for i, s in enumerate(steps):
            where = f"loop: {which} step {i + 1}"
            if not isinstance(s, dict) or not NAME.match(str(s.get("id", ""))):
                problems.append(f"{where} needs an id of letters, digits, '.', '_' or '-'")
                continue
            where = f"loop: {which} step {s['id']}"
            if ids.count(s["id"]) > 1:
                problems.append(f"{where} appears twice")
            actor = s.get("actor")
            if actor not in PEOPLE and actor not in roles:
                problems.append(f"{where}: actor {actor!r} is neither {', '.join(PEOPLE)} nor a role")
            instructions = s.get("does")
            if not isinstance(instructions, str) or not instructions.strip():
                problems.append(f"{where} says nothing it does")
            if not isinstance(s.get("skills", []), list) or not all(isinstance(x, str) for x in s.get("skills", [])):
                problems.append(f"{where}: skills must be a list of names")
            source = s.get("source")
            if source is not None and not (
                    isinstance(source, dict) and all(isinstance(source.get(k), str) and source[k].strip()
                                                     for k in ("skill", "file", "heading"))
                    and re.fullmatch(r"[0-9a-f]{64}", str(source.get("sha256", "")))):
                problems.append(f"{where}: source needs skill, file, heading and a sha256 of that section")
            records = s.get("records", [])
            if not isinstance(records, list) or any(r not in RECORDS for r in records):
                problems.append(f"{where}: records must be a list of known checks ({', '.join(RECORDS)})")
            nxt = s.get("next")
            if not isinstance(nxt, dict) or not nxt:
                problems.append(f"{where}: next must name at least one outcome")
            else:
                for outcome, target in nxt.items():
                    if target != STOP and target not in targets:
                        problems.append(f"{where}: outcome {outcome} goes to {target!r}, which is not a step")
            table = s.get("run", {})
            if not isinstance(table, dict):
                problems.append(f"{where}: run must map difficulties to values")
                continue
            for level, value in table.items():
                if level not in LEVELS:
                    problems.append(f"{where}: run names {level!r}; use {', '.join(LEVELS)}")
                elif value not in RUNS:
                    problems.append(f"{where}: run for {level} must be one of {', '.join(RUNS)}")
    return problems or success_problems(loop)


def success_problems(loop):
    """A loop whose success path (each step's last outcome) does not reach
    stop: from the work loop's first step, and from each check step."""
    problems = []
    for which in ("work", "check"):
        steps = {s["id"]: s for s in loop.get(which, [])}
        for start in (list(steps)[:1] if which == "work" else list(steps)):
            at, seen = start, set()
            while at in steps and at not in seen:
                seen.add(at)
                at = list(steps[at]["next"].values())[-1]
            if at != STOP:
                problems.append(f"loop: {which}: the success path from {start} (each step's last outcome) "
                                f"does not reach stop")
    return problems


def stage_of(step):
    return step.get("stage") or step["id"]


def _stage_problems(which, steps):
    """A stage's steps must sit together, and a stage may not take the name
    of another stage's step."""
    problems, seen, last = [], [], None
    ids = {s["id"]: stage_of(s) for s in steps}
    for s in steps:
        if "stage" in s and not NAME.match(str(s["stage"])):
            problems.append(f"loop: {which} step {s['id']}: stage must be a name of letters, digits, '.', '_' or '-'")
            continue
        st = stage_of(s)
        if st != last and st in seen:
            problems.append(f"loop: {which} stage {st}: its steps must come one after another")
        if st not in seen:
            if ids.get(st, st) != st:
                problems.append(f"loop: {which} stage {st} has the name of step {st}, which is in stage {ids[st]}")
            seen.append(st)
        last = st
    return problems


def step_ids(loop, which="work"):
    return [s["id"] for s in loop.get(which, []) if isinstance(s, dict) and "id" in s]


def stage_ids(loop, which="work"):
    """The loop's stages in order."""
    out = []
    for s in loop.get(which, []):
        if isinstance(s, dict) and "id" in s and stage_of(s) not in out:
            out.append(stage_of(s))
    return out


def plan(loop, difficulty, trivial=False, which="work", complex_task=False, pane=False, kinds=(),
         defer=frozenset()):
    """The steps that run for one task, with `next` rewired past the ones
    that do not run, and each step's stage. With the task's kinds of change,
    a role in ROLE_CHECK acts only when score.checks names its stage, and
    never when its stage is in `defer`."""
    stages = {c["stage"] for c in task_checks(kinds, difficulty)}
    steps = loop.get(which, [])
    runs = {}
    for s in steps:
        rule = s.get("run", {}).get(difficulty, "always")
        check = ROLE_CHECK.get(s["actor"])
        runs[s["id"]] = ((rule == "always" or (rule == "if-not-trivial" and not trivial)
                          or (rule == "if-complex" and complex_task)
                          or (pane and s["id"] == "plan-check"))  # check_plan_route requires it
                         and not (check and ((kinds and check not in stages) or check in defer)))
    by_id = {s["id"]: s for s in steps}
    short_review = False
    default_verify = None
    if which == "work" and "review" in by_id and "verify" in by_id:
        from config import standard
        defaults = standard()["loop"]
        review_steps = ("review", "simplify", "fix", "recheck")
        default_steps = {s["id"]: s for s in defaults["work"]}
        default_verify = default_steps["verify"]
        # The two fast paths bypass the standard review suffix only. A project
        # can require different actions, evidence, skills or additional steps.
        start = steps.index(by_id["review"])
        short_review = (not trivial and runs.get("finalize") and
                        [s["id"] for s in steps[start:start + 5]] == [*review_steps, "finalize"] and
                        all(by_id[name] == default_steps[name] and runs[name] for name in review_steps) and
                        loop.get("roles", {}).get("pair") == defaults["roles"]["pair"] and
                        loop.get("prompts", {}).get("review") == defaults["prompts"]["review"])

    def land(target, seen=()):
        while target != STOP and target in runs and not runs[target]:  # a target in another loop stays as it is
            if target in seen:
                raise ValueError(f"loop: skipped steps form a cycle at {target}")
            seen = seen + (target,)
            target = list(by_id[target]["next"].values())[-1]
        return target

    out = []
    for s in steps:
        if not runs[s["id"]]:
            continue
        item = {k: v for k, v in s.items() if k != "run"}
        item["stage"] = stage_of(s)
        item["next"] = {k: land(v) for k, v in s["next"].items()}
        if s["id"] == "review" and short_review:
            item["next"] = {"approved": "finalize", **item["next"]}
        if s["id"] == "verify":
            if short_review and s == default_verify and by_id["verify"]["next"].get("done") == "review":
                item["next"] = {"scenario-fixed": "finalize", **item["next"]}
        out.append(item)
    return out


# The check stage each verification role performs (score.py STAGES).
ROLE_CHECK = {"redteam": "deep-review", "qa": "user-scenario"}


def deferred(loop, base, promoted=None):
    """The stages a task into an epic branch leaves to the epic's promotion:
    `promoted`, the list the promotion item sets for that branch (work.py
    promoted_defer), else loop.epic's default when the base matches its pattern."""
    if promoted is not None:
        return frozenset(promoted)
    epic = loop.get("epic")
    if not epic or not isinstance(base, str) or not fnmatch.fnmatchcase(base, epic["branch"]):
        return frozenset()
    return frozenset(epic["defer"])


def task_checks(kinds, difficulty):
    """score.checks for a task's kinds, or [] for a task without them."""
    from score import checks
    return checks(kinds, difficulty) if kinds else []


def triage_identity(route, repo, task):
    """None when a saved triage is the one score.py estimate wrote for this repository's issue `task`."""
    again = f"run score.py estimate --project {repo} --issue {task} again"
    if not isinstance(route, dict) or "repo" not in route:
        return f"the triage file names no repository (written before triage was bound to its issue); {again}"
    if route["repo"] != repo or str(route.get("issue")) != str(task):
        return f"the triage file is for {route['repo']} issue {route.get('issue')}, not {repo} issue {task}; {again}"
    return None


def triage_route(data, previous, difficulty):
    from score import CHECKS, IMPORTANCE
    route = copy.deepcopy(previous) if previous else None
    if data is not None:
        route = data["triage"]
        if data["difficulty"] not in LEVELS or LEVELS.index(data["difficulty"]) > LEVELS.index(difficulty):
            raise ValueError("--difficulty cannot be lower than the saved triage")
    if route is None:
        return None
    if (not isinstance(route, dict) or route.get("importance") not in IMPORTANCE
            or route.get("mode") not in MODES or type(route.get("dag_required")) is not bool
            or any(not isinstance(route.get(key), list) or not all(isinstance(item, str) for item in route[key])
                   for key in ("labels", "approval_reasons", "dag_reasons"))
            or not isinstance(route.get("kinds"), list) or not set(route["kinds"]) <= set(CHECKS)):
        raise ValueError("expected triage from score.py estimate")
    if previous and previous["dag_required"]:
        route["dag_required"] = True
        route["dag_reasons"] = list(dict.fromkeys(previous["dag_reasons"] + route["dag_reasons"]))
    if previous and previous["mode"] == "pane":
        route["mode"] = "pane"
        route["approval_reasons"] = list(dict.fromkeys(previous["approval_reasons"] + route["approval_reasons"]))
    if difficulty == "high" and route["mode"] == "prompt":
        route["mode"] = "pane"
        route["approval_reasons"].append("high difficulty")
    return route


def check_plan_route(steps, route):
    """Require the selected planning steps on every path into implementation."""
    required = ["plan"]
    if route["dag_required"]:
        required.append("implementation-graph")
    if route["mode"] == "pane":
        required.append("plan-check")
    by_id = {step["id"]: step for step in steps}
    for name in required:
        step = by_id.get(name)
        owner = "foreman" if name == "plan-check" else "lead"
        if step is None or step["stage"] != "plan" or step["actor"] != owner:
            raise ValueError(f"triage needs {name} in the plan stage, owned by {owner}")
    pending, seen = [(steps[0]["id"], 0, True)], set()
    while pending:
        name, completed, success_path = pending.pop()
        if name == STOP:
            if success_path and completed < len(required):
                raise ValueError(f"the work loop's success path skips {required[completed]}")
            continue
        state = (name, completed, success_path)
        if state in seen:
            continue
        seen.add(state)
        step = by_id[name]
        if (step["stage"] != "plan" or name in ("build", "finalize")) and completed < len(required):
            raise ValueError(f"the work loop reaches {name} before {required[completed]}")
        if name == "plan":
            completed = 1
        success_outcome = next(reversed(step["next"]))
        for outcome, following in step["next"].items():
            advances = name in required[1:] and completed < len(required) and name == required[completed]
            passed = advances and outcome == ("go" if name == "plan-check" else success_outcome)
            pending.append((following, completed + int(passed), success_path and outcome == success_outcome))


def task_steps(cfg, difficulty, trivial, which):
    route = cfg.get("triage")
    workflow = cfg["loop"]
    if which == "check" and (cfg.get("qa_route") or {}).get("timing") == "after-merge":
        # Rewire steps that point to the QA step the same way as an ordinary disabled step.
        workflow = {**workflow, "check": [
            {**step, "run": dict.fromkeys(LEVELS, "never")} if step["actor"] == "qa" else step
            for step in workflow.get("check", [])]}
    return plan(workflow, difficulty, trivial, which, complex_task=bool(route and route["dag_required"]),
                pane=bool(route and route["mode"] == "pane"), kinds=(route or {}).get("kinds", ()),
                defer=deferred(cfg["loop"], cfg.get("base"), cfg.get("promoted_defer")))


def task_qa_route(policy, route, previous, base, difficulty):
    if policy is None:
        return None
    qa = (route or {}).get("qa")
    if qa is None:
        return {"timing": "before-merge", "reason": "no saved Tester decision"}
    if (not isinstance(qa, dict) or qa.get("timing") not in QA_TIMINGS
            or not isinstance(qa.get("reason"), str) or not qa["reason"].strip()):
        raise ValueError("expected a Tester timing and reason from score.py estimate")
    if qa["timing"] == "before-merge":
        return qa
    if difficulty == "high":  # the person merges a high task, so QA cannot wait until after merge
        return {"timing": "before-merge", "reason": "the person approves the merge"}
    if base != "main":
        return {"timing": "before-merge", "reason": "the target branch is not main"}
    environment = policy.get("staging_environment")
    if not isinstance(environment, str) or not environment.strip() or qa.get("environment") != environment:
        raise ValueError("staging must match the task's configured ops.qa.staging_environment")
    if previous and previous["timing"] == "before-merge":
        return previous
    deployment = qa.get("deployment")
    if not isinstance(deployment, dict) or not all(deployment.get(key) for key in ("id", "sha", "url")):
        raise ValueError("after-merge QA needs the staging deployment recorded by score.py estimate")
    return qa


def shell_path(path):
    """`path` quoted for a remote shell. A leading `~` stays outside the quotes
    so the remote shell expands it: saved machine paths are written with `~`."""
    if path == "~" or path.startswith("~/"):
        return '"$HOME"' + shlex.quote(path[1:])
    return shlex.quote(path)


def section(text, heading):
    """The lines from `heading` to the next heading of its level or higher,
    outside code fences, or None when the heading is not there."""
    lines, out, level, fenced = text.splitlines(), None, 0, False
    for line in lines:
        if line.lstrip().startswith("```"):
            fenced = not fenced
        mark = re.match(r"(#+)\s", line) if not fenced else None
        if out is None:
            if mark and line.strip() == heading.strip():
                out, level = [line], len(mark.group(1))
            continue
        if mark and len(mark.group(1)) <= level:
            break
        out.append(line)
    return None if out is None else "\n".join(out).strip() + "\n"


def section_hash(text):
    import hashlib
    return hashlib.sha256(text.encode()).hexdigest()


def read_source(label, checkout, file, saved=None):
    """A skill file's text on a machine, or None when it is not there."""
    if label == "local":
        path = os.path.join(os.path.expanduser(checkout), os.path.expanduser(file))
        try:
            with open(path, encoding="utf-8") as f:
                return f.read()
        except OSError:
            return None
    from config import machine_target, project_machines
    target = machine_target(project_machines() if saved is None else saved, label)
    where = shell_path(file) if file.startswith(("/", "~")) else shell_path(checkout) + "/" + shlex.quote(file)
    out = subprocess.run(["ssh", "-o", "BatchMode=yes", target, "cat " + where], capture_output=True, text=True)
    return out.stdout if out.returncode == 0 else None


def check_sources(loop, label, checkout, saved=None):
    found = []
    for which in LOOPS:
        for step in loop.get(which, []):
            source = step.get("source") if isinstance(step, dict) else None
            if not isinstance(source, dict):
                continue
            text = read_source(label, checkout, source["file"], saved)
            part = None if text is None else section(text, source["heading"])
            state = ("missing" if part is None else "same" if section_hash(part) == source["sha256"] else "changed")
            found.append({"loop": which, "step": step["id"], "skill": source["skill"], "file": source["file"],
                          "heading": source["heading"], "state": state})
    return found


def project_skill_names(label, path, saved=None):
    """Skills and commands the project's own checkout has on a machine
    (`.claude/skills/*`, `.agents/skills/*`, and `.claude/commands/*.md`)."""
    if label == "local":
        claude_dir = os.path.join(os.path.expanduser(path), ".claude")
        commands_dir = os.path.join(claude_dir, "commands")
        roots = [os.path.join(os.path.expanduser(path), root, "skills") for root in (".claude", ".agents")]
        names = {e for root in roots if os.path.isdir(root) for e in os.listdir(root)
                 if e != "agent-foreman" and os.path.isfile(os.path.join(root, e, "SKILL.md"))}
        names |= {e[:-3] for e in (os.listdir(commands_dir) if os.path.isdir(commands_dir) else [])
                  if e.endswith(".md") and os.path.isfile(os.path.join(commands_dir, e))}
        return sorted(names)
    from config import machine_target, project_machines
    target = machine_target(project_machines() if saved is None else saved, label)
    probe = (f'cd {shell_path(path)} 2>/dev/null || exit 0; '
             'for d in .claude/skills/*/ .agents/skills/*/; do '
             'test -f "$d/SKILL.md" || continue; name=$(basename "$d"); '
             'test "$name" = agent-foreman || printf "%s\\n" "$name"; done; '
             'for f in .claude/commands/*.md; do test -f "$f" && basename "$f" .md; done; true')
    # Under sh, whatever the login shell is: zsh stops at a pattern that matches nothing.
    out = subprocess.run(["ssh", "-o", "BatchMode=yes", target, "sh -c " + shlex.quote(probe)],
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"{label}: {out.stderr.strip()[:300]}")
    return sorted({x for x in out.stdout.splitlines() if x.strip()})


def resolve_skill(name, project_names, local, whole=()):
    """Where one stage skill comes from: ("project", name), ("plugin", ref) for
    a skill of a plugin in `whole` (loaded into the agent whole), ("bundle",
    local ref) or ("missing", reason). A project skill wins over a user skill.
    A plugin:skill name takes only that plugin's skill."""
    short = name.split(":")[-1]
    if ":" not in name and short in project_names:
        return "project", short
    if ":" in name:
        matches = [name] if name in local else []
    else:
        matches = [ref for ref in local if ref.split(":")[-1] == short]
    if len(matches) > 1:
        return "missing", f"{name} matches {', '.join(matches)}; name one of them"
    if not matches:
        return "missing", f"{name} is neither a project skill there nor a skill on this machine"
    ref = matches[0]
    return ("plugin" if ":" in ref and ref.split(":")[0] in whole else "bundle"), ref


def resolve_all(loop, project_names, local, which=LOOPS, whole=()):
    """Every step skill of the given loops: name -> (source, value)."""
    out = {}
    for w in which:
        for s in loop.get(w, []):
            for name in s.get("skills", []):
                out.setdefault(name, resolve_skill(name, project_names, local, whole))
    return out


def shown_skills(step, resolved, call_name):
    return [call_name(*resolved[n]) for n in step.get("skills", []) if resolved[n][0] != "missing"]


def recorded_defaults(skills):
    """Read record markers from task snapshots written by the old kit workflow."""
    import adapters
    kit_plugin = re.escape(adapters.PLUGIN)
    defaults = []
    for skill in skills:
        m = (re.search(rf"\(flow and record: {kit_plugin}:([a-z-]+)\)", skill)
             or re.fullmatch(rf"{kit_plugin}:([a-z-]+)", skill))
        if m and m.group(1) in LEGACY_SKILLS and m.group(1) not in defaults:
            defaults.append(m.group(1))
    return defaults


def has_rounds(steps, stage):
    """Whether a stage repeats: one of its steps sends the task back to an
    earlier step."""
    order = [s["id"] for s in steps]
    return any(t != STOP and t in order and order.index(t) < order.index(s["id"])
               for s in steps if s["stage"] == stage for t in s["next"].values())


def issue_label(route):
    """`#<issue> <title>` for a triaged issue, the title cut at 40 characters; empty without one."""
    if not route or not route.get("issue") or not route.get("title"):
        return ""
    title = " ".join(str(route["title"]).split())
    return f"#{route['issue']} " + (title if len(title) <= 40 else title[:40].rstrip() + "…")


def stage_labels(cfg, task, steps):
    """The tab label of each stage, with `<N>` for the round where it repeats."""
    from config import label
    issue = issue_label(cfg.get("triage"))
    out = {}
    for s in steps:
        st = s["stage"]
        if st not in out:
            rounds = has_rounds(steps, st)
            out[st] = label(cfg, st, task=task, issue=issue, stage=st + (" <N>" if rounds else ""), round="<N>" if rounds else "",
                            project=cfg.get("workspace", ""))
    return out


def full_test_command(task_loop, role=None):
    """The project's full test command as a role runs it: through fulltest.py, next to this file, which runs
    one at a time on the machine and not under the disk floor."""
    command = task_loop.get("tests_full")
    if not command:
        return "none is set; write `not run: no full test command`"
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fulltest.py")
    record = " --record-qa" if role == "qa" and task_loop.get("tests_full_mode") == "qa-replay" else ""
    return (f"python3 {shlex.quote(script)} --min-free-gb {task_loop.get('disk_min_free_gb', 0):g}{record} -- "
            f"{shlex.quote(command)}")


def as_data(cfg, task, difficulty, trivial, resolved, call_name, repo, base, lead, profiles, machine=None):
    """A task's loop as data, for `loop.json` in its task folder: the work
    and check steps that run, and what the role prompts and the gate need.
    profiles: role -> candidate profiles in order (config.role_candidates)."""
    from config import role_effort, tier_effort
    loop = cfg["loop"]
    defer = deferred(loop, base, cfg.get("promoted_defer"))
    out = {"repo": repo, "task": task, "base": base, "difficulty": difficulty, "trivial": trivial,
           "lead_profile": lead, "tests_full": None if "full-test" in defer else cfg.get("tests", {}).get("full"),
           "roles_may_share_lead_profile": loop.get("roles_may_share_lead_profile") is True,
           "disk_min_free_gb": cfg["ops"]["disk_min_free_gb"] if cfg["ops"].get("disk_check", True) else 0,
           "post_answers": cfg.get("post_answers") is True,
           "gate": [dict(c) for c in cfg.get("gate", [])],
           "max_lines": cfg["difficulty"]["lines"],
           "pair_round_limit": loop.get("pair_round_limit", 5),
           "roles": {}}
    lead_eff = tier_effort(cfg, difficulty)
    if lead_eff:
        out["lead_effort"] = lead_eff
    if cfg.get("publish") in ("branch", "local"):
        out["publish"] = cfg["publish"]
    if machine:
        out["machine"] = machine
    out["workflow"] = copy.deepcopy({"loop": loop, "skills": resolved, "labels": cfg["labels"], "ops": cfg["ops"],
                                     "workspace": cfg.get("workspace", ""), "tiers": cfg["tiers"],
                                     "tier_effort": cfg.get("tier_effort", {}),
                                     "profiles": list(cfg["profiles"])})
    if defer:
        out["deferred"] = sorted(defer)
    if cfg.get("triage"):
        out["triage"] = cfg["triage"]
    qa = cfg.get("qa_route")
    if qa:
        out["qa"] = {**qa, "profiles": profiles.get("qa", [])}
        out["workflow"]["tests"] = cfg.get("tests", {})
    if (out["tests_full"] and (not qa or qa["timing"] == "before-merge")
            and cfg.get("tests", {}).get("full_mode") == "qa-replay"):
        out["tests_full_mode"] = "qa-replay"
    for which in ("work", "check"):
        steps = task_steps(cfg, difficulty, trivial, which)
        labels = stage_labels(cfg, task, steps)
        out[which] = [{"id": s["id"], "stage": s["stage"], "label": labels[s["stage"]], "actor": s["actor"],
                       "does": s["does"],
                       "skills": shown_skills(s, resolved, call_name),
                       "records": s.get("records", []),
                       "next": s["next"]} for s in steps]
        for s in steps:
            r = s["actor"]
            if r in loop["roles"] and r not in out["roles"]:
                role = loop["roles"][r]
                entry = {"mode": role["mode"], "prompt": loop["prompts"].get(role.get("prompt"), ""),
                         "accept": role.get("accept", ["approved"]),
                         "no_edit": role.get("no_edit", False), "profiles": profiles.get(r, [])}
                eff = role_effort(cfg, difficulty, r)
                if eff:
                    entry["effort"] = eff
                out["roles"][r] = entry
    return out


def successful_runs(task_dir, agent, role=None):
    """Saved successful runs, newest first."""
    runs = []
    for meta_file in glob.glob(os.path.join(task_dir, "reviews", "*.meta.json")):
        try:
            with open(meta_file, encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict) or meta.get("agent") != agent or meta.get("ok") is not True:
            continue
        if role is not None and meta.get("role") != role:
            continue
        number = re.search(r"-(\d+)\.meta\.json$", meta_file)
        ended = meta.get("ended")
        order = (ended if isinstance(ended, str) else "", int(number[1]) if number else 0, meta_file)
        runs.append((order, meta, meta_file[:-len(".meta.json")] + ".json"))
    return [(meta, answer) for _, meta, answer in sorted(runs, reverse=True)]


def previous_review(runs):
    from gate import last_verdict

    for meta, answer in runs:
        try:
            with open(answer, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        result = data.get("result") if isinstance(data, dict) else None
        verdict = last_verdict(result) if isinstance(result, str) else ""
        if verdict in ("approved", "changes"):
            return meta.get("head"), answer, verdict
    return None


def review_git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, errors="replace")


def incremental_diff(base, head, previous):
    """A verified scope in the review clone, or None for a full review."""
    if not isinstance(previous, str) or not re.fullmatch(r"[0-9a-fA-F]{7,64}", previous):
        return None
    matches = review_git("rev-parse", f"--disambiguate={previous.lower()}")
    objects = matches.stdout.split()
    if matches.returncode != 0 or len(objects) != 1:
        return None
    old = objects[0]
    kind = review_git("cat-file", "-t", old)
    if kind.returncode != 0 or kind.stdout.strip() != "commit" or old == head:
        return None

    ancestor = review_git("merge-base", "--is-ancestor", old, head)
    if ancestor.returncode == 0:
        return f"from {old} to {head} using `git diff {old}..{head}`"
    if ancestor.returncode != 1 or review_git("merge-base", old, head).returncode != 0:
        return None

    target = review_git("rev-parse", "--verify", f"refs/remotes/origin/{base}^{{commit}}")
    if target.returncode != 0:
        return None

    ranges, bases = [], []
    for commit in (old, head):
        merge_base = review_git("merge-base", "--all", target.stdout.strip(), commit)
        common_bases = merge_base.stdout.split()
        if merge_base.returncode != 0 or len(common_bases) != 1:
            return None
        common = common_bases[0]
        revision_range = f"{common}..{commit}"
        merges = review_git("rev-list", "--merges", "--max-count=1", revision_range)
        if merges.returncode != 0 or merges.stdout.strip():
            return None
        ranges.append(revision_range)
        bases.append(common)

    args = ["range-diff", "--no-color", *ranges]
    comparison = review_git(*args)
    if comparison.returncode != 0 or not comparison.stdout.strip():
        return None
    scope = f"across the rebase using `git {shlex.join(args)}` to review added, changed and removed commits"
    if bases[0] != bases[1]:
        scope += (
            f". Check relevant upstream changes with `git diff {bases[0]}..{bases[1]}` "
            "and their interaction with the reviewed code"
        )
    return scope


def role_run(task_loop, task_dir, step_id, agent, head, launch, preview=None, *, argv=False):
    """One run of a role agent: {"agent", "text", "prompt", "out", "commands"},
    the launch commands in the order to try. Raises ValueError for a step no role agent
    runs, a role with no profile, or a re-check with nothing to check against."""
    for which in ("work", "check"):
        steps = task_loop.get(which, [])
        step = next((s for s in steps if s["id"] == step_id), None)
        if step:
            break
    else:
        ids = [s["id"] for w in ("work", "check") for s in task_loop.get(w, [])]
        raise ValueError(f"step {step_id!r} is not in this task's loop; its steps are {', '.join(ids)}")
    r = step["actor"]
    if preview:
        from config import url_ok
        preview_url, preview_head = preview
        if r != "qa" or not url_ok(preview_url) or any(c.isspace() for c in preview_url):
            raise ValueError("--qa-preview needs a QA step and a deployment URL")
        if preview_head != head:
            raise ValueError("--qa-preview SHA must match the QA checkout's head")
    qa_replay = r == "qa" and task_loop.get("tests_full_mode") == "qa-replay"
    role = task_loop.get("roles", {}).get(r)
    if role is None:
        raise ValueError(f"step {step_id} is done by the {r}, not by a role agent")
    agent = agent or f"{r}-1"
    if not NAME.match(agent):
        raise ValueError(f"--agent may hold letters, digits, '.', '_' and '-' only, not {agent!r}")
    candidates = role.get("profiles", [])
    if not candidates:
        raise ValueError(f"role {r} has no eligible profile; add one with /agent-foreman:foreman-setup")
    base = task_loop["base"]
    diff = f"from origin/{base} to HEAD"
    skills = ", ".join(REPLACED_NOTE.sub("", s) for s in step["skills"])
    text = role["prompt"]
    if "records" in step:
        text += f"\n\nStep instructions: {step['does']}"
        if skills:
            text += f"\nSkills for this step: {skills}."

    earlier = [s["id"] for s in steps[:steps.index(step)] if s["actor"] == r]
    review = r in ("pair", "redteam")
    has_scope = "<diff>" in text
    previous_answer = ""
    prior_head = ""
    scoped_diff = False
    if earlier or (review and has_scope):
        runs = successful_runs(task_dir, agent, role=r if review else None)
        if r == "redteam":
            from gate import last_verdict
            completed_redteam = 0
            for meta, answer_path in runs:
                verdict_val = meta.get("verdict")
                if verdict_val not in step["next"]:
                    try:
                        with open(answer_path, encoding="utf-8") as f:
                            verdict_val = last_verdict(json.load(f).get("result", ""))
                    except (OSError, ValueError, AttributeError):
                        verdict_val = ""
                if verdict_val in step["next"]:
                    completed_redteam += 1
            if completed_redteam >= 2:
                decision_path = os.path.join(task_dir, "reviews", "redteam-decision.md")
                try:
                    with open(decision_path, encoding="utf-8") as f:
                        decision_text = f.read()
                except (OSError, UnicodeError):
                    decision_text = ""
                if not re.search(r"^Person:\s*\S", decision_text, re.M):
                    raise ValueError(
                        "a third red-team round needs a recorded person decision in reviews/redteam-decision.md "
                        "(Person: ...)"
                    )
        if earlier and not runs:
            raise ValueError(f"{agent} has no earlier answer to check against; run step {earlier[-1]} first")
        if review and has_scope:
            prior = previous_review(runs)
            if prior is not None:
                prior_head, previous_answer, verdict = prior
                whole_review = any(
                    phrase in text.lower() for phrase in ("review the whole diff", "review the full diff")
                )
                if not whole_review and (earlier or r == "redteam" or verdict == "approved"):
                    inc = incremental_diff(base, head, prior_head)
                    if inc:
                        diff = inc
                        scoped_diff = True
        elif earlier and not review:
            meta, answer = runs[0]
            diff = (f"from {meta.get('head')} to HEAD: only the fixes and the clean-up since your last review, "
                    f"whose answer is {answer}")

    values = {"task": task_loop["task"], "repo": task_loop["repo"], "base": base, "head": head, "diff": diff,
              "task folder": task_dir, "skill": skills or "none", "skills": skills or "none",
              "full test command": full_test_command(task_loop, r),
              "scenario command": "python3 " + shlex.quote(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                                        "scenario.py"))
                                  + " run " + shlex.quote(os.path.join(task_dir, "scenario.md")) + " --dir .",
              "trivial": "yes" if task_loop.get("trivial") else "no"}
    for key, value in values.items():
        text = text.replace(f"<{key}>", value)
    if qa_replay:
        text += ("\n\nRun the rendered full test command in this clone. The wrapper saves combined output "
                 "in the log path it prints. Read that log for failures. An exit of 75 with "
                 "`fulltest.py: QA full test exit 75` is a test failure. Only the wrapper's "
                 "`fulltest.py: not run` line means it skipped the run for low disk.")
    if preview and not task_loop.get("trivial"):
        text += (
            f"\n\nThe foreman verified Preview at {preview_url} for {head}. "
            "Run any configured source tests in this checkout. Run the user scenario only "
            "on that deployed Preview using the PR's How to test steps and the assigned test account. "
            "Use the existing deployment and report a blocker if its version or the user steps "
            "cannot be confirmed."
        )
    if previous_answer:
        head_note = f" (last reviewed head `{prior_head}`)" if prior_head else ""
        text += (
            f"\n\nRead your previous answer at `{previous_answer}`{head_note}. Check unresolved must-fix "
            "findings at the current head even outside the selected diff. Repeat each finding "
            "that is still open in this answer, with its number."
        )
        if scoped_diff and prior_head:
            text += (
                f" Limit new must-fix and should-fix findings to those earlier findings and the diff since "
                f"`{prior_head}`; put any new problem outside those lines under `could` for a follow-up issue."
            )
    reviews = os.path.join(task_dir, "reviews")
    taken = [int(m.group(1)) for p in glob.glob(os.path.join(reviews, f"{glob.escape(agent)}-*.prompt.md"))
             for m in [re.search(r"-(\d+)\.prompt\.md$", p)] if m]
    n = max(taken, default=0) + 1
    prompt_file, out = os.path.join(reviews, f"{agent}-{n}.prompt.md"), os.path.join(reviews, f"{agent}-{n}.json")
    stage = {c["stage"]: c for c in task_checks((task_loop.get("triage") or {}).get("kinds", []),
                                                task_loop["difficulty"])}.get(ROLE_CHECK.get(r))
    if r == "redteam" and stage:
        text += f"\n\nFocus on {' and '.join(f.replace('-', ' ') for f in stage['focus'])}."
    if r == "qa" and stage and not task_loop.get("trivial"):
        # gate.py scenario_problem checks these lines, and the screenshots, for each step of scenario.md.
        folder = os.path.join(reviews, f"{agent}-{n}")
        text += ("\n\nFor every scenario step, write one list item: `- step N: pass` when its output matched "
                 "its Agent block, or `- step N: fail — what differed`. Record what each step shows of: "
                 f"{', '.join(e.replace('-', ' ') for e in stage['evidence'])}.")
        if stage["files"]:
            text += (f" After each step, save its {' and '.join(stage['files'])} in `{folder}/` as `step-N` "
                     "with the file's extension, N the step number; a screenshot is `step-N.png`.")
    m = re.search(r"-(\d+)$", agent)
    from gate import excluded_profiles
    lead = task_loop.get("lead_profile")
    fallback = [lead] if lead in candidates and not excluded_profiles(task_loop) else []
    preferred = [profile for profile in candidates if profile not in fallback]
    first = (int(m.group(1)) - 1) % len(preferred) if m and preferred else 0
    no_edit = role.get("no_edit", bool(role.get("deny_tools")))  # a loop.json written before no_edit
    effort = role.get("effort")
    commands = []
    for i, profile in enumerate(preferred[first:] + preferred[:first] + fallback):
        answer = os.path.join(reviews, f"{agent}-{n}-{i + 1}.json") if qa_replay and i else out
        command = ["python3", launch, profile, "--print", "--role", r, "--step", step_id,
                   "--name", agent, "--task-dir", task_dir, "--prompt-file", prompt_file,
                   "--out", answer] + (["--no-edit"] if no_edit else []) + (["--effort", effort] if effort else [])
        commands.append(command if argv else shlex.join(command))
    return {"agent": agent, "text": text, "prompt": prompt_file, "out": out, "commands": commands}


def render(cfg, task, difficulty, trivial, resolved, profiles, call_name, which="work", machine=None):
    """One loop of a task, as Markdown: the work loop for the lead's brief, or
    the check loop for the foreman.

    resolved: skill name -> (source, value); profiles: role -> candidate
    profiles in order (config.role_candidates); call_name(source, value) ->
    the name the agent calls it by.
    """
    loop = cfg["loop"]
    steps = task_steps(cfg, difficulty, trivial, which)
    stage = {s["id"]: s["stage"] for s in steps}
    labels = stage_labels(cfg, task, steps)
    title = "Loop" if which == "work" else "Verification session"
    lines = [f"# {title} for {task} (difficulty {difficulty}{', trivial' if trivial else ''})", ""]
    if route := cfg.get("triage"):
        graph = "required" if route["dag_required"] else "not required"
        lines += [f"**Triage**: {route['importance']} importance · {route['mode']} · implementation graph {graph}", ""]
    qa = cfg.get("qa_route")
    if qa:
        lines += [f"**Tester**: {qa['timing']} ({qa['reason']}).", ""]
    defer = deferred(cfg["loop"], cfg.get("base"), cfg.get("promoted_defer"))
    if defer:
        lines += [f"**Deferred to the epic's promotion**: {', '.join(sorted(defer))}.", ""]
    full = "full-test" not in defer
    if full and (not qa or qa["timing"] == "before-merge") and cfg.get("tests", {}).get("full_mode") == "qa-replay":
        lines += ["**Full tests**: QA runs the suite. Use `--before-qa` for the draft handoff.", ""]
    elif full and qa and qa["timing"] == "after-merge" and cfg.get("tests", {}).get("full"):
        lines += ["**Full tests**: Foreman runs the source suite on the PR head at the merge gate. "
                  "Tester runs the scenario on staging after deployment.", ""]
    ops = cfg["ops"]
    lines += [f"**Status**: a `start` and an `end` line for every step you run (`status.py note`, as loop.md says), "
              f"and a `progress` line at least every {ops['report_minutes']} minutes in a long step; "
              f"{ops['stall_minutes']} minutes without a line counts as a stall. "
              "Never end a turn while a step is open without writing a `stop` line.", ""]
    if which == "work":
        host = f"`{machine}`" if machine else "this assigned machine"
        limit = loop.get("pair_round_limit", 5)
        max_lines = cfg.get("difficulty", {}).get("lines", 400)
        lines += [f"**Machine**: run only on {host}. Use no other machine, VM or container host; "
                  "report any test that cannot run there as `not run`.", ""]
        if cfg.get("publish") == "branch":
            lines += ["**Publish**: branch target — push the branch to `origin` and report it for the person to merge (no pull request).", ""]
        elif cfg.get("publish") == "local":
            lines += ["**Publish**: local fallback (no remote, single machine only) — commit on a local branch and report it for the person to merge.", ""]
        lines += [f"**Limits**: estimate changed lines per work item in `plan.md` (limit {max_lines} lines); "
                  f"if pair review passes {limit} rounds, stop and report a decision.", ""]
    missing = sorted({v for src, v in resolved.values() if src == "missing"})
    if missing:
        lines += ["**Missing skills** (use the step instructions for missing optional skills and report them):", ""]
        lines += [f"- {m}" for m in missing] + [""]
    lines += ["| # | Stage | Tab label | Step | Actor | Does | Skills | Next |",
              "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for i, s in enumerate(steps, 1):
        st = s["stage"]
        first = i == 1 or steps[i - 2]["stage"] != st
        tab = (f"`{labels[st]}`" if labels[st] else "-") if first else ""
        skills = ", ".join(shown_skills(s, resolved, call_name)) or "-"
        nxt = "; ".join(f"{k} → {v}" + (f" ({stage[v]})" if v in stage and stage[v] != st else "")
                        + (" (build session)" if v != STOP and v not in stage else "")
                        for k, v in s["next"].items())
        instructions = " ".join(s["does"].splitlines()).replace("|", r"\|")
        lines.append(f"| {i} | {st if first else ''} | {tab} | {s['id']} | {s['actor']} | {instructions} | "
                     f"{skills} | {nxt} |")
    acting = list(dict.fromkeys(s["actor"] for s in steps if s["actor"] not in PEOPLE))
    if acting:
        lines += ["", "| Role | Mode | Profile | Fallback |", "| --- | --- | --- | --- |"]
        for r in acting:
            candidates = profiles.get(r, [])
            lines.append(f"| {r} | {loop['roles'][r]['mode']} | {candidates[0] if candidates else '- (no profile for this role)'} | "
                         f"{', '.join(candidates[1:]) or '-'} |")
        lines += ["", "Start a role's agent with `loop.py prompt --step <step>` from the agent's own clone: it "
                      "writes the prompt from loop.json and prints the commands to run, as loop.md says."]
    return "\n".join(lines) + "\n"


def check_outcome(step, verdict, text):
    """Only an unambiguous script-only failure goes straight to Verify."""
    if not verdict or verdict not in step["next"]:
        raise ValueError(f"unexpected verdict {verdict!r}")
    if step["actor"] == "qa":
        if re.search(r"mismatch \(environment\)|\bnot run\b(?!.*no full test command)", text, re.I):
            raise ValueError("QA needs a decision about its environment or a skipped test")
        if verdict == "fail" and "script" in step["next"] and "mismatch (script)" in text.lower():
            items = [line.strip() for line in text.splitlines() if line.strip()]
            if all(re.match(r"(?:[-*+]\s+)?mismatch \(script\):|[-*] step \d+: pass\b|verdict: fail$", line, re.I)
                   for line in items):
                return "script"
            if "mismatch (product)" not in text.lower():
                raise ValueError("check whether QA found only script mismatches")
    return verdict


def run_check(task_dir, step, found, lock):
    """Keep stdout for the recorded outcome. The launcher saves each answer."""
    journal = os.path.join(task_dir, "status.jsonl")
    note = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "status.py"),
            "note", "--file", journal, "--stage", step.get("stage", step["id"]), "--step", step["id"]]

    def record(event, *args):
        result = subprocess.run([*note, "--event", event, *args], stdout=subprocess.PIPE, text=True)
        if result.stdout:
            print(result.stdout, end="", file=sys.stderr)
        return result.returncode

    def blocked(reason, code=6):
        print(f"loop.py: {reason}", file=sys.stderr)
        return record("progress", "--blocked", reason) or code

    code = record("start")
    if code:
        return code
    retried = False
    for command in found["commands"]:
        result = subprocess.run(command, stdout=subprocess.PIPE, text=True, pass_fds=(lock.fileno(),))
        if result.returncode == 5:
            continue
        if result.returncode:
            return blocked(f"launch.py exited {result.returncode}", result.returncode)
        out = found["out"]
        try:
            summary = json.loads(result.stdout)
            out, verdict = summary["out"], summary["verdict"]
            with open(out, encoding="utf-8") as answer:
                text = json.load(answer)["result"]
            if "fulltest.py: not run" in text:
                return blocked(f"free disk space before retrying QA, see {out}")
            if not verdict and not re.search(r"\bverdict\b", text, re.I):
                if retried:
                    break
                retried = True
                continue
            outcome = check_outcome(step, verdict, text)
        except (OSError, ValueError, KeyError, TypeError) as e:
            return blocked(f"{found['agent']} needs review ({e}), see {out}")
        done = f"{found['agent']}: Verdict {verdict}, {out}"
        code = record("end", "--outcome", outcome, "--done", done)
        if not code:
            print(json.dumps({"step": step["id"], "agent": found["agent"], "verdict": verdict,
                              "outcome": outcome, "to": step["next"][outcome], "out": out}))
        return code
    return blocked(f"no profile finished {step['id']} with a verdict", 5)


def prompt_cli(args):
    task_dir = args.task_dir or os.environ.get("AF_TASK_DIR")
    if not (args.step and task_dir):
        print(f"loop.py: {args.command} needs --step and a task folder (--task-dir or AF_TASK_DIR)", file=sys.stderr)
        return 2
    task_dir = os.path.abspath(os.path.expanduser(task_dir))
    try:
        with open(os.path.join(task_dir, "loop.json"), encoding="utf-8") as f:
            task_loop = json.load(f)
    except (OSError, ValueError) as e:
        print(f"loop.py: no readable loop.json in {task_dir}: {e}", file=sys.stderr)
        return 2
    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True)
    if head.returncode != 0:
        print("loop.py: run prompt in the role agent's own clone; this directory is not a git checkout",
              file=sys.stderr)
        return 2
    launch = os.path.join(os.path.dirname(os.path.abspath(__file__)), "launch.py")
    running = args.command == "run"
    lock = None
    try:
        step = next((s for s in task_loop.get("check", []) if s["id"] == args.step), None)
        if running and (not step or step["actor"] not in ("qa", "redteam")):
            raise ValueError("run needs a Redteam or QA check step")
        if running:
            from status import check_steps, stage_rows
            from timing import parse_time
            # One owner per role, including fallback profiles and QA replay.
            lock = open(os.path.join(task_dir, f".{step['actor']}.lock"), "a")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print(f"loop.py: {step['actor']} is already running", file=sys.stderr)
                return 6
            checks = check_steps(task_loop)
            for row in reversed(list(stage_rows(os.path.join(task_dir, "status.jsonl")))):
                if row["event"] == "start" and row.get("step") == args.step:
                    agent = args.agent or f"{step['actor']}-1"
                    for meta, answer in successful_runs(task_dir, agent, step["actor"]):
                        if (meta.get("step") == args.step and meta.get("round") == row.get("round")
                                and meta.get("head") == head.stdout.strip() and meta.get("verdict") in step["next"]
                                and (parse_time(meta.get("started")) or 0) >= (parse_time(row.get("time")) or 0)):
                            print(f"loop.py: reconcile saved verdict in {answer} before retrying", file=sys.stderr)
                            return 6
                    break
                if row["event"] != "end":
                    continue
                if row.get("step") not in checks and row.get("to") == "stop":
                    break
                if row.get("step") == args.step:
                    print(f"loop.py: {args.step} already finished for this handoff", file=sys.stderr)
                    return 6
        found = role_run(task_loop, task_dir, args.step, args.agent, head.stdout.strip(), launch,
                         args.qa_preview, argv=running)
        os.makedirs(os.path.dirname(found["prompt"]), exist_ok=True)
        with open(found["prompt"], "x", encoding="utf-8") as f:
            f.write(found.pop("text") + "\n")
        if running:
            return run_check(task_dir, step, found, lock)
        print(json.dumps({"step": args.step, **found}, indent=2))
        return 0
    except (ValueError, KeyError, OSError) as e:
        print(f"loop.py: {e}", file=sys.stderr)
        return 2
    finally:
        if lock is not None:
            lock.close()


COMMENT_LIMIT = 65536  # GitHub's longest comment body


def post_cli(args):
    import tempfile
    from gate import answer_comment, gh_pages, last_verdict, latest_answers, same_body
    task_dir = args.task_dir or os.environ.get("AF_TASK_DIR")
    if not (args.step and args.pr and task_dir):
        print("loop.py: post needs --step, --pr and a task folder (--task-dir or AF_TASK_DIR)", file=sys.stderr)
        return 2
    task_dir = os.path.abspath(os.path.expanduser(task_dir))
    try:
        with open(os.path.join(task_dir, "loop.json"), encoding="utf-8") as f:
            task_loop = json.load(f)
    except (OSError, ValueError) as e:
        print(f"loop.py: no readable loop.json in {task_dir}: {e}", file=sys.stderr)
        return 2
    step = next((s for w in ("work", "check") for s in task_loop.get(w, []) if s["id"] == args.step), None)
    if step is None or step["actor"] not in task_loop.get("roles", {}):
        print(f"loop.py: {args.step} is not a step of a role agent in this task's loop", file=sys.stderr)
        return 2
    role, repo = step["actor"], task_loop["repo"]
    answers = [a for a in latest_answers(task_dir, role) if args.agent in (None, a[0])]
    if not answers:
        print(f"loop.py: no saved {role} answer in {os.path.join(task_dir, 'reviews')}", file=sys.stderr)
        return 1
    agent, meta, text = max(answers, key=lambda a: str(a[1].get("ended", "")))
    if meta.get("ok") is not True:
        print(f"loop.py: the last run of {agent} failed; it has no answer to post", file=sys.stderr)
        return 1
    body = answer_comment(role, agent, args.pr, meta, text)
    if len(body) > COMMENT_LIMIT:
        print(f"loop.py: the answer of {agent} is {len(body)} characters; one comment holds {COMMENT_LIMIT}",
              file=sys.stderr)
        return 1
    out = {"step": args.step, "agent": agent, "head": meta.get("head"), "verdict": last_verdict(text),
           "pr": args.pr, "chars": len(body)}
    try:
        if any(same_body(c.get("body") or "", body)
               for c in gh_pages("api", "--paginate", f"repos/{repo}/issues/{args.pr}/comments?per_page=100")
               if isinstance(c, dict)):
            print(json.dumps({"status": "posted before", **out}, indent=2))
            return 0
    except RuntimeError as e:
        print(f"loop.py: {e}", file=sys.stderr)
        return 1
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
        f.write(body)
    try:
        r = subprocess.run(["gh", "pr", "comment", str(args.pr), "--repo", repo, "--body-file", f.name],
                           capture_output=True, text=True)
    finally:
        os.unlink(f.name)
    if r.returncode != 0:
        print(f"loop.py: gh pr comment failed: {r.stderr.strip()[:300]}", file=sys.stderr)
        return 1
    print(json.dumps({"status": "posted", "url": (r.stdout.strip().splitlines() or [""])[-1], **out}, indent=2))
    return 0


MUST_FIX_LINE = re.compile(r"^\s*(?:[-*+]|\d+[.)])?\s*[*_]*must-fix[*_]*\s*(?:\[(F\d+)\])?:?\s*(.+)$", re.I | re.M)


def _plan_work_items(plan_text):
    """Extract work item id, estimated lines/size, and status from plan.md's Work breakdown table."""
    from gate import table
    found = table(plan_text, "Work breakdown")
    if found is None:
        return []
    header, rows = found
    names = [h.lower().strip() for h in header]
    id_col = next((i for i, h in enumerate(names) if h in ("id", "item", "work item", "work")), 0)
    size_col = next((i for i, h in enumerate(names)
                     if h in ("lines", "est. lines", "estimated lines", "changed lines", "size")), None)
    status_col = next((i for i, h in enumerate(names) if h in ("status", "state")), None)
    items = []
    for row in rows:
        if not row or id_col >= len(row) or not row[id_col].strip():
            continue
        entry = {"id": row[id_col].strip()}
        if size_col is not None and size_col < len(row):
            raw = row[size_col].strip()
            nums = re.findall(r"\d+", raw)
            if nums:
                entry["lines"] = int(nums[0])
            elif raw:
                entry["size"] = raw
        if status_col is not None and status_col < len(row) and row[status_col].strip():
            entry["status"] = row[status_col].strip()
        items.append(entry)
    return items


def task_summary(task_dir):
    """Short structured summary of a task folder's records: estimated lines,
    work items, latest status, latest role verdicts, open must-fix findings,
    and latest gate result."""
    from gate import last_verdict, plan_estimated_lines

    out = {"task": None, "repo": None, "difficulty": None, "base": None, "max_lines": None,
           "estimated_lines": None, "work_items": [], "status": None,
           "verdicts": {}, "open_must_fix": {"count": 0, "findings": []},
           "gate": None, "gate_blocked": []}

    loop_file = os.path.join(task_dir, "loop.json")
    if os.path.isfile(loop_file):
        try:
            with open(loop_file, encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                for key in ("task", "repo", "difficulty", "base", "max_lines"):
                    out[key] = saved.get(key)
        except (OSError, ValueError):
            pass

    plan_file = os.path.join(task_dir, "plan.md")
    if os.path.isfile(plan_file):
        try:
            with open(plan_file, encoding="utf-8") as f:
                plan_text = f.read()
            out["estimated_lines"] = plan_estimated_lines(plan_text)
            out["work_items"] = _plan_work_items(plan_text)
        except (OSError, UnicodeError):
            pass

    status_file = os.path.join(task_dir, "status.jsonl")
    if os.path.isfile(status_file):
        last_status = None
        try:
            with open(status_file, encoding="utf-8") as f:
                for raw in f:
                    try:
                        row = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(row, dict) and row.get("event") in ("start", "progress", "end", "stop"):
                        last_status = row
        except OSError:
            last_status = None
        if last_status:
            out["status"] = {k: last_status[k] for k in ("stage", "step", "event", "round", "outcome", "blocked")
                             if last_status.get(k) is not None}

    latest_by_role = {}
    for meta_file in glob.glob(os.path.join(task_dir, "reviews", "*.meta.json")):
        try:
            with open(meta_file, encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict) or not isinstance(meta.get("role"), str):
            continue
        role = meta["role"]
        number = re.search(r"-(\d+)\.meta\.json$", meta_file)
        ended = meta.get("ended")
        order = (ended if isinstance(ended, str) else "", int(number[1]) if number else 0, meta_file)
        answer_file = meta_file[:-len(".meta.json")] + ".json"
        if role not in latest_by_role or order > latest_by_role[role][0]:
            latest_by_role[role] = (order, meta, answer_file)

    findings = []
    for role in sorted(latest_by_role):
        _, meta, answer_file = latest_by_role[role]
        result_text = ""
        try:
            with open(answer_file, encoding="utf-8") as f:
                result_text = str(json.load(f).get("result") or "")
        except (OSError, ValueError, AttributeError):
            pass
        verdict = meta.get("verdict") or (last_verdict(result_text) if result_text else "")
        out["verdicts"][role] = {
            "agent": meta.get("agent"),
            "verdict": verdict or None,
            "head": meta.get("head"),
            "ok": meta.get("ok"),
            "ended": meta.get("ended"),
            "file": f"reviews/{os.path.basename(answer_file)}",
        }
        if role in ("pair", "redteam") and verdict not in ("approved", "pass") and result_text:
            for m in MUST_FIX_LINE.finditer(result_text):
                findings.append({
                    "role": role,
                    "agent": meta.get("agent"),
                    "id": m.group(1).upper() if m.group(1) else None,
                    "title": m.group(2).strip()[:200],
                })
    out["open_must_fix"] = {"count": len(findings), "findings": findings}

    gates_file = os.path.join(task_dir, "gates.jsonl")
    if os.path.isfile(gates_file):
        last_gate = None
        try:
            with open(gates_file, encoding="utf-8") as f:
                for raw in f:
                    try:
                        row = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(row, dict):
                        last_gate = row
        except OSError:
            last_gate = None
        if last_gate:
            blocked = last_gate.get("blocked") if isinstance(last_gate.get("blocked"), list) else []
            warned = last_gate.get("warned") if isinstance(last_gate.get("warned"), list) else []
            out["gate"] = {
                "pass": last_gate.get("pass"),
                "head": last_gate.get("head"),
                "before_ready": last_gate.get("before_ready"),
                "blocked": blocked,
                "warned": warned,
                "time": last_gate.get("time"),
            }
            out["gate_blocked"] = blocked

    return out


def summary_cli(args):
    task_dir = args.task_dir or os.environ.get("AF_TASK_DIR")
    if not task_dir:
        print("loop.py: summary needs a task folder (--task-dir or AF_TASK_DIR)", file=sys.stderr)
        return 2
    task_dir = os.path.abspath(os.path.expanduser(task_dir))
    if not os.path.isdir(task_dir):
        print(f"loop.py: no task folder at {task_dir}", file=sys.stderr)
        return 2
    print(json.dumps(task_summary(task_dir), ensure_ascii=False, indent=2))
    return 0


def _cli(argv):
    ap = argparse.ArgumentParser(prog="loop.py", description="agent-foreman loops")
    ap.add_argument("command", choices=["show", "skills", "sources", "render", "prompt", "run", "post", "summary"])
    ap.add_argument("--file", help="sources: a skill file, relative to the checkout or absolute")
    ap.add_argument("--heading", help="sources: the heading line of the section to extract")
    ap.add_argument("--project", metavar="OWNER/REPO")
    ap.add_argument("--loop", default="work", choices=LOOPS)
    ap.add_argument("--machine")
    ap.add_argument("--task")
    ap.add_argument("--difficulty", choices=LEVELS)
    ap.add_argument("--trivial", action="store_true", help="docs or text only, a typo, a rename with no behavior change")
    ap.add_argument("--base", help="render --json: the branch the task starts from and merges into")
    ap.add_argument("--lead", metavar="PROFILE", help="render: the profile the lead runs on")
    ap.add_argument("--json", action="store_true", help="render: the task's loop as data, for loop.json")
    ap.add_argument("--from-task", metavar="LOOP.json", help="render a revised brief from the task's saved workflow")
    ap.add_argument("--triage", metavar="FILE", help="render: saved JSON from score.py estimate")
    ap.add_argument("--chore", action="store_true",
                    help="render --json: operational work with no issue, so no triage (a chore in the work record)")
    ap.add_argument("--step", help="prompt, run, post: the step a role agent runs")
    ap.add_argument("--task-dir", help="prompt, run, post, summary: the task folder (default: AF_TASK_DIR)")
    ap.add_argument("--agent", help="render: the agent kind; prompt: the role agent's name (default <role>-1); "
                                    "post: only this agent's answer")
    ap.add_argument("--pr", type=int, help="post: the pull request number")
    ap.add_argument("--qa-preview", nargs=2, metavar=("URL", "SHA"),
                    help="prompt: a Preview deployment verified at the QA checkout's head")
    args = ap.parse_args(argv)
    if args.qa_preview and args.command not in ("prompt", "run"):
        ap.error("--qa-preview is only for prompt or run")
    if args.command in ("prompt", "run"):
        return prompt_cli(args)
    if args.command == "post":
        return post_cli(args)
    if args.command == "summary":
        return summary_cli(args)

    import adapters
    from config import (EXIT_SETUP_NEEDED, REPO, project_machines, lead_profile, load, local_skills, plugin_dirs,
                        plugin_list, role_candidates, whole_plugins)
    kind = args.agent or adapters.DEFAULT
    if kind not in adapters.KINDS:
        print(f"loop.py: --agent must be one of {', '.join(adapters.KINDS)} for {args.command}", file=sys.stderr)
        return 2
    if args.project and not REPO.match(args.project):
        print(f"loop.py: --project must look like owner/name, not {args.project!r}", file=sys.stderr)
        return 2
    if args.from_task and args.command != "render":
        ap.error("--from-task is only for render")
    if (args.triage or args.chore) and args.command != "render":
        ap.error("--triage and --chore are only for render")
    if (args.file or args.heading) and (args.command != "sources" or not (args.file and args.heading)):
        ap.error("--file and --heading go together, and only with sources")
    if args.triage and args.chore:
        ap.error("--chore is for work with no triage; pass one of --triage and --chore")
    saved_triage = None
    saved_qa = None
    cfg = {} if args.from_task else load(args.project)
    if args.from_task:
        try:
            with open(args.from_task, encoding="utf-8") as f:
                previous = json.load(f)
            if previous["repo"] != args.project or previous["task"] != args.task:
                raise ValueError("the saved task does not match --project and --task")
            workflow = previous.get("workflow")
            if not workflow:
                raise ValueError("this task predates saved workflows; use the release that started it")
            resolved = workflow["skills"]
            cfg.update(loop=workflow["loop"], labels=workflow["labels"], ops=workflow["ops"],
                       workspace=workflow["workspace"], tiers=workflow["tiers"],
                       tier_effort=workflow.get("tier_effort", {}), profiles=workflow["profiles"],
                       tests=workflow.get("tests", {"full": previous["tests_full"],
                                                   "full_mode": previous.get("tests_full_mode", "inline")}),
                       gate=previous["gate"],
                       post_answers=previous["post_answers"])
            if previous.get("publish"):
                cfg["publish"] = previous["publish"]
            cfg["difficulty"] = {"lines": previous["max_lines"]}
            cfg["promoted_defer"] = previous.get("deferred", [])  # a started task keeps what it deferred
            if args.base and args.base != previous["base"]:
                raise ValueError("--base must match the task's saved base")
            args.base = previous["base"]
            if args.difficulty and LEVELS.index(args.difficulty) < LEVELS.index(previous["difficulty"]):
                raise ValueError("difficulty cannot be lower than the saved task's difficulty")
            lost_trivial = not previous["trivial"]
            args.lead = args.lead or previous["lead_profile"]
            args.machine = args.machine or previous.get("machine")
            saved_triage = previous.get("triage")
            saved_qa = previous.get("qa")
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f"loop.py: cannot read the saved workflow: {e}", file=sys.stderr)
            return 2
    problems = validate_loop(cfg.get("loop", {}))
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return EXIT_SETUP_NEEDED

    if args.command == "show":
        loop = cfg["loop"]
        print("| Stage | Step | Actor | Does | Skills | Next | low | mid | high |\n"
              "| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for s in loop.get(args.loop, []):
            cells = [s.get("run", {}).get(lv, "always") for lv in LEVELS]
            nxt = "; ".join(f"{k} → {v}" for k, v in s["next"].items())
            instructions = " ".join(s["does"].splitlines()).replace("|", r"\|")
            print(f"| {stage_of(s)} | {s['id']} | {s['actor']} | {instructions} | "
                  f"{', '.join(s.get('skills', [])) or '-'} | {nxt} | {' | '.join(cells)} |")
        return 0

    if args.command == "sources":
        machines = cfg.get("machines", {})
        if not (args.project and args.machine in machines):
            print("loop.py: sources needs --project and one of its --machine labels", file=sys.stderr)
            return 2
        saved = None if args.machine == "local" else project_machines(cfg=cfg, machine=args.machine)
        if args.file:
            text = read_source(args.machine, machines[args.machine], args.file, saved)
            part = None if text is None else section(text, args.heading)
            if part is None:
                print(f"loop.py: {args.file} has no section {args.heading!r} on {args.machine}", file=sys.stderr)
                return 1
            print(json.dumps({"file": args.file, "heading": args.heading, "sha256": section_hash(part), "text": part},
                             ensure_ascii=False, indent=2))
            return 0
        found = check_sources(cfg["loop"], args.machine, machines[args.machine], saved)
        print(json.dumps({"sources": found}, ensure_ascii=False, indent=2))
        return 1 if any(f["state"] != "same" for f in found) else 0

    if not args.from_task:
        if not (args.project and args.machine):
            print("loop.py: skills and render need --project and --machine", file=sys.stderr)
            return 2
        machines = cfg.get("machines", {})
        if args.machine not in machines:
            print(f"loop.py: {args.machine} is not one of the project's machines ({', '.join(machines) or 'none'})",
                  file=sys.stderr)
            return EXIT_SETUP_NEEDED
        try:
            project_names = project_skill_names(args.machine, machines[args.machine],
                                                None if args.machine == "local" else project_machines(cfg=cfg, machine=args.machine))
        except (ValueError, RuntimeError) as e:
            print(f"loop.py: cannot list the project's skills on {args.machine}: {e}", file=sys.stderr)
            return 1
        plugins = plugin_list(plugin_dirs(cfg))
        local = local_skills(plugins, agent=kind)
        resolved = resolve_all(cfg["loop"], project_names, local, whole=whole_plugins(cfg, plugins))
    if args.command == "skills":
        print(json.dumps({"machine": args.machine, "project_skills": project_names,
                          "skills": {k: {"source": v[0], "value": v[1]} for k, v in resolved.items()}}, indent=2))
        return 0

    if not (args.task and args.difficulty):
        print("loop.py: render needs --task and --difficulty", file=sys.stderr)
        return 2
    if args.trivial and args.from_task and lost_trivial:
        print("loop.py: --trivial cannot return to a task that already lost it", file=sys.stderr)
        return 2
    if args.json and not args.base:
        print("loop.py: render --json needs --base, the branch the task starts from", file=sys.stderr)
        return 2
    if args.json and args.loop == "work" and not (args.triage or args.chore or args.from_task):
        print("loop.py: render --json needs --triage (score.py estimate), or --chore for work with no issue",
              file=sys.stderr)
        return 2
    try:
        estimate = None
        if args.triage:
            with open(args.triage, encoding="utf-8") as f:
                estimate = json.load(f)
            if not isinstance(estimate, dict):
                raise ValueError("expected triage from score.py estimate")
            triage_problem = triage_identity(estimate.get("triage"), args.project, args.task)
            if triage_problem:
                raise ValueError(triage_problem)
        cfg["triage"] = triage_route(estimate, saved_triage, args.difficulty)
        if args.difficulty == "high":
            args.trivial = False
        if args.trivial and estimate is not None and estimate.get("trivial_candidate") is False:
            raise ValueError("--trivial needs an estimate that marks the task a trivial candidate")
        cfg["base"] = args.base or "main"
        if "promoted_defer" not in cfg:
            from work import promoted_defer
            cfg["promoted_defer"] = promoted_defer(args.project, cfg["base"])
        cfg["qa_route"] = task_qa_route(cfg["ops"].get("qa"), cfg["triage"], saved_qa, cfg["base"],
                                       args.difficulty)
        if cfg["triage"]:
            if cfg["qa_route"]:
                cfg["triage"]["qa"] = cfg["qa_route"]
            if cfg["triage"]["dag_required"]:
                args.trivial = False
            check_plan_route(task_steps(cfg, args.difficulty, args.trivial, "work"), cfg["triage"])
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"loop.py: invalid triage: {error}", file=sys.stderr)
        return 2
    lead = args.lead or lead_profile(cfg, args.difficulty)
    if lead not in cfg["profiles"]:
        print(f"loop.py: --lead {lead!r} is not a profile", file=sys.stderr)
        return 2
    adapter = adapters.get(kind)
    profiles = {r: role_candidates(cfg, args.difficulty, r, lead=lead) for r in cfg["loop"]["roles"]}

    def call_name(source, value):
        return value if source in ("project", "plugin") else adapter.skill_name(value)

    if args.json:
        print(json.dumps(as_data(cfg, args.task, args.difficulty, args.trivial, resolved, call_name, args.project,
                                 args.base, lead, profiles, machine=args.machine), indent=2))
    else:
        which = args.loop if args.loop in ("work", "check") else "work"
        print(render(cfg, args.task, args.difficulty, args.trivial, resolved, profiles, call_name, which,
                     machine=args.machine), end="")
    for src, value in resolved.values():
        if src == "missing":
            print(f"loop.py: missing skill: {value}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))

# Lead guide

The foreman started you as the lead of one task. You run the task's build
session in your own clone: plan → build → verify → review → finalize. Then
the foreman starts the red team and QA in their own clones. The foreman
sends you back to the build session for blocking
findings and records review follow-ups separately.

## Evidence at every step

Every step's `end` line names its result and where to find the evidence.
For example, a plan can report `plan.md: 4 rows, scenario.md: 6 steps`.
A build reports the commit for each work item. A reviewer reports where
the foreman can find its answer and verdict.

Run `status.py note --event end` from the working clone. It checks the step's
`records` in `loop.json` before returning the next step. On exit 6, correct
the evidence named in the message and retry the end command. Foreman can
inspect the same evidence with `gate.py record`. A skill can
choose how to do the work. Its results still need the records listed for
the step.

Evidence names files, counts and commits. Do not copy a program's output
into it; name the file and the step or line that holds the output. To
correct a step's evidence, write its `end` line again with the same outcome
and the corrected `--done`. The last `end` line of a step counts.

## What you get

- **The task folder**: `$AF_TASK_DIR` (also written in the brief). Keep
  the task's working records there, including `task.md` (the goal, the
  done-when, what is out of scope), `plan.md`, `scenario.md`, `handoff.md`,
  `reviews/`, `status.jsonl`, and `loop.json`.
- **The loop table** in the brief: each stage, its steps, who acts, what it
  does, the skill each step uses, and where each outcome goes.
- **The gate file** (`gate.json` in the task folder). Do not edit it or
  `loop.json`; the gate blocks when either changed.

The brief records the task's triage and the steps you can run. Continue
through the approved steps without asking again. At `plan-check`, stop and
wait for the Foreman to relay approval. If planning or implementation
uncovers a database change, critical infrastructure or another decision
the person must make, record the evidence and report `decision` before
continuing or publishing. In prompt mode, return the report and exit.

**At the start, and again after your conversation is summarized**: read the
brief, `plan.md` if it exists, and the last lines of `status.jsonl`. When
`plan.md` exists, do not plan again; go on from the step the last line names.

## Each step

`<bundle>` is the folder that holds this file.

1. Start it:

   ```bash
   python3 <bundle>/scripts/status.py note --stage <stage> --step <step> --event start [--round <N>]
   ```

   It refuses a stage or step that is not in your loop, names your tab,
   records the stage on your terminal, and prints what the step does.
2. Follow the step instructions and use the skills named in the table, if
   any. Write the required records in the format under "Records". When a
   skill starts its own agents, write a progress line while they work.
3. End it with the outcome that happened, one of the step's `Next` keys in
   the table:

   ```bash
   python3 <bundle>/scripts/status.py note --stage <stage> --step <step> --event end --outcome <outcome> --done "<evidence>"
   ```

   The command refuses an outcome the step does not have. It also refuses
   an `end` line without evidence ("Evidence at every step"). It prints the
   next step. Go there. When it says the next step is the foreman's, stop
   there. Write a stop line (`--event stop --done "waiting: <what the
   foreman checks>"`) and report `waiting`. The foreman tells you where to
   go on.

During a long step, add a `--event progress` line as often as the table's
**Status** line says. No line for as long as it says counts as a stall. The
gate checks the steps on the selected path before finalize.

`--round` is the build session's pass: 1 at first; the foreman gives the next
number when it sends the task back.

## Implementation graph

When the saved loop includes `implementation-graph`, run the skill bound
to that step. Use the step's instructions when no skill is bound. Write
`implementation-graph.json` in the task folder. Use one entry per work
item from `plan.md` and list only its direct prerequisites by ID.

```json
[
  {"id": "W1", "depends_on": []},
  {"id": "W2", "depends_on": ["W1"]}
]
```

Cite the file in the step's end evidence. The end command validates the
graph against the work items in the plan. Build an
item only after its prerequisites pass their checks. When review or QA
adds work items, update the graph to include them before starting build.
If planning first reveals that a saved task needs a graph, write a
`waiting` report with the dependencies so Foreman can add the graph step.

## Steps another agent does (the pair)

The pair agent reviews your diff in `review` and `recheck`. Start it in
its own clone using the commands saved for the task. The gate reads the
pair's answer from `reviews/` and applies the task's profile-sharing policy.

The default pair review gives `changes` for an open `must-fix` or a
`should-fix` without an approved deferral. Fix both in this pull request
unless the person agrees to defer a `should-fix`. A `could` finding is
optional.

Each `must-fix` carries a number (`[F3]`) that stays while the finding is
open. When a pair or red team finding is named again at a later head, your
fix did not hold: the next start is refused until you write
`reviews/rootcause-<role>-<id>.md` with a `Cause:` line (the mechanism, and
why the last fix missed it), a `Correction:` line (the smallest change that
removes the cause) and a `Regression test:` line (the test that fails before
it). At a third head, the start also needs the person's decision in a
`Person:` line: write a `waiting` report and let the foreman ask.

When the saved review offers `approved → finalize`, the Lead first assesses
the diff for cleanup and confirms any approved deferrals still apply. End
`review` with `approved` when the Pair approved this head in this round
and the Lead has no edits to make. Otherwise use `done` and follow
`simplify → fix → recheck`. A changed head needs fresh review evidence.
For a default recheck at the same committed
head, reuse the latest successful pair answer if it approved that head and
the deferral decisions it relied on still apply. Cite its path in the
`approved` end record's `--done`, as `reviews/<answer>.json`. Follow the saved loop's instructions for a
custom recheck.

For a new review or a recheck after changes, including simplify edits:

1. Give the pair its own clone at your head. Its agent-instruction files
   come from the base:

   ```bash
   python3 <bundle>/scripts/clone.py make --project <repo> --task <task> --agent pair-1 \
     --from <your clone> --ref <head SHA> --fresh --no-push --instructions-from <base SHA>
   ```

   To get the base SHA before the pull request exists, run `git rev-parse
   origin/<base>`. Once the pull request exists, run `gh pr view <N> --json
   baseRefOid -q .baseRefOid`.

2. From inside the `path` it prints:
   `python3 <bundle>/scripts/loop.py prompt --step <review or recheck>`. It
   writes the pair's prompt into `reviews/` from `loop.json` and prints JSON
   with `commands`. The prompt selects the review scope. It can use an
   earlier approval or, for a recheck, the same pair's previous answer.
   Check any earlier unresolved findings that the saved policy requires
   you to recheck, even outside the selected diff.
3. Run the first command there and wait. Exit 5 (a usage limit or a gateway
   error): run the next one. An allowed fallback to your profile comes last.
4. The last line it prints has `verdict`. In `review`, choose the saved
   outcome as described above. In `recheck`, end it with the verdict as the
   outcome (`approved` or `changes`). No verdict: run it once more; then stop
   as blocked.

After the third `recheck` that still says `changes` in the same round,
`status.py note` routes to `stop`; stop at a decision point and escalate to
the person.

## Finalize and the gate

Rebase and write `handoff.md`. Before pushing in prompt mode, check that
the worktree is clean (`git status --porcelain`) and re-score the exact
rebased change using `score.py diff --base origin/<base> --previous
<difficulty>` from the bundle. If it scores high or the scope now needs
the person's approval, write `REPORT: decision` with the evidence and
return before any push or PR creation. Otherwise push your task branch and
open a draft pull request on the first pass. On later passes, update the
existing pull request. With `tests_full_mode: qa-replay`, return an existing
ready PR to draft with `gh pr ready <N> --undo` before pushing a replacement
head.
Use handoff.md for the body unless the project provides its own format.
Include a **How to test** section in each PR with steps, the expected
result and a reference to the evidence from Verify.
When the task's `loop.json` contains `qa`, load the `foreman-kit:foreman-tester`
skill and follow **Publish the handoff**. Use the pushed head and current
verification evidence.
For an issue-based task, include `Closes #N` in the body using the task's
issue number and the project's closing-keyword convention. Once the pull
request has its number, record approved pair deferrals that are still
open under "Follow-up issue" below.
If the rebase needs a conflict fix, end the step with `conflict` so the
task returns to build and tests the fix. Run the gate once CI finishes.
For `qa-replay` with a saved before-merge Tester route, run the draft
handoff while CI runs so the Tester can start.

```bash
python3 <bundle>/scripts/gate.py run <task folder>/gate.json --pr <N> --cwd <your clone> \
  --task-dir <task folder> --before-ready
```

With `tests_full_mode: qa-replay` in `loop.json`, use `--before-qa` in that
command. On exit 0, leave the PR in draft, end finalize with `done`, and report
`REPORT: ready` with the draft PR number, checked head SHA and QA pending.
The foreman marks the checked head ready after verification.

With the default `--before-ready` flow, on exit 0 run `gh pr ready <N>`,
end finalize with `done`, and report `ready`. On exit 6 in either mode,
fix what it lists under `blocked` and run the gate again. Report any check
you think is wrong.

## When the verification session finds something

The foreman sends you the blocking Redteam and QA findings, the step to go
back to (build, or verify when only the scenario script was wrong), and the
next `--round`. Start that step with that round. In build, each finding you
fix is a new row in `plan.md`. Follow the saved work loop through finalize.
For a QA `script` return, correct and replay the scenario, record the
observed results, and end Verify with `scenario-fixed` when offered. This
requires the same committed product head, a Pair approval there and the
independent QA failure that sent the scenario back. Update the PR handoff
in Finalize and ask Foreman to rerun QA. If product code changed or another
fix is required, use the ordinary build and review path.

## Defer a should-fix

If you propose deferring a `should-fix`, use the decision stop below.
Give the foreman the original saved review answer, the finding's
description and location if available, and the costs of fixing it now
and deferring it. The foreman asks the person, logs their approval and
reason, and writes `reviews/deferred.md` on the task machine from that log.
Each entry identifies the original answer and finding. Do not edit the
file: the foreman compares it with its log.

A deferral applies while the same `should-fix` and its impact still
match that decision. The reviewer cites the decision when the finding
remains open. Without approval, fix the finding and have it rechecked.

## Follow-up issue

Keep approved `should-fix` deferrals that remain open in one issue per
pull request titled `Follow-ups from #<PR>`. The lead records the pair's
deferrals in finalize. The foreman adds Redteam deferrals to the same
issue once the reviewer confirms them. A `could` finding stays in the
review answer.

1. Check the follow-up issue linked in the pull request body or
   `handoff.md`. Confirm that it belongs to this repository and has the
   exact title. Otherwise look for the exact title among the repository's
   issues in all states. When there are open findings and no matching issue,
   create one with the follow-up labels specified by the project, if any.
   On a retry, look up the issue before creating one.
2. Add the finding, its location when available, its original saved
   answer, and the agreed reason for deferring it. Keep one entry per
   finding and retain its source references. Apply the record's usual
   rules for redacting secrets. Update the issue on later rounds.
3. Keep the issue link under `## Follow-ups` in `handoff.md` and in the
   pull request body. When the project has its own body format, put the
   link in its follow-up section. Preserve the other content and existing
   links when updating either record.

## Stop points

Stop only at these, and report:

1. **Ready**: finalize passed the gate. The pull request is ready in the
   default flow and stays in draft for the QA replay handoff. The finalize
   `end` line is the stop line.
2. **A decision for the person**: a proposed `should-fix` deferral, or a
   choice that the task leaves open about behavior, an interface, a schema
   or file format, or a core module. Write the question with your recommended
   option and its reason, keep working on everything that does not depend on
   it, and stop when nothing else is left. Put each decision in your
   `REPORT: decision` (or a file it names): what is decided, the options,
   each option's cost, and your recommendation. The foreman asks the person
   with a question dialog and relays the answer; a review request you post
   on GitHub records the decision, but the person does not answer there.
3. **Blocked**: something you cannot get or do, after trying once more.
4. **Waiting for the foreman**: the saved loop calls for `plan-check`.
   Write the stop line on that step (`--step
   plan-check`). Only the foreman writes that step's `end` line. When the
   foreman tells you to wait for something else, write the stop line on
   your current step, with `--done "waiting: <for what>"`.

For a decision, blocked or waiting, write the stop line yourself:

```bash
python3 <bundle>/scripts/status.py note --stage <current stage> --step <current step> --event stop \
  --done "<the REPORT line>" [--blocked "<what you need>"]
```

Never merge. The foreman merges after the gate, and `gh pr merge` is denied
to you. Decide any other question inside the task's scope with the option
you would recommend, also a question that a skill asks you. Write each
decision in `plan.md`'s Decisions in one line, with its reason.

## Report

At a stop point, after the stop line, end your turn with one line:

```
REPORT: <ready | decision | blocked | waiting> — <one line: the pull request, the verdicts and rounds, or what you need>
```

## Records

- Everything about the task goes in the task folder. A project skill in the
  table may also write its own records, such as labels and issue or pull
  request comments. Record approved deferrals that remain open in the
  follow-up issue. Put handoff material in the pull request body.
- No secrets: no token, key, password or environment value in any record;
  redact raw output.
- No AI attribution in any git or GitHub text.

### Plan and build

Write `plan.md` in this format.

````markdown
# Plan: <task title>

## Work breakdown

| id | goal | done when | files | test | status | commit |
|---|---|---|---|---|---|---|
| W1 | <goal> | <observable condition> | <paths> | <test-first or test-after> | todo | |

## Decisions
- <choice> — <reason>

## Checks
````

Use one row per work item. Each row has seven cells. Keep vertical bars out
of cells. Mark a row done only after its tests pass and its commit is in
the clone's history. Add a row when work returns to build. Put observed
test results under Checks and explain decisions in their own section.
For test-first, make the test fail before implementing. For test-after,
confirm the new test fails on the old code. Commit each completed item on
its own, following the project's commit format.

### Scenario and verification

For a nontrivial task, write `scenario.md` during planning. A machine runs
it, so every step is commands: no step a person does by hand, no `<...>`
placeholder in a command. The steps run in order in one bash shell with
`set -eo pipefail`, so a variable or directory from one step holds in the
next. Write each step's Expect lines before running it: each must appear in
the step's output, in order; write `{n}` for a number and `{*}` for any text
that changes from run to run (ids, times, ports, versions). Include
environment setup and cleanup as steps.

In Verify, run it in a fresh clone at your head:

```bash
python3 <bundle>/scripts/scenario.py run <task folder>/scenario.md --dir <fresh clone> --write
```

It fills the Agent blocks and the closing `Verdict:` and `Ran at:` lines.
After you change the script or the code, run it again from step 1.

````markdown
# Scenario: <task title>

Start directory: <the root of a clone at the head commit>
Environment: <the one command that brings it up>

### 1 · <the act, not the command>

<One line: why this step is here.>

**Expect**

```expect
<a line the output must hold, with {n} or {*} where it changes>
```

**Do**

```bash
<the commands>
```

**Agent**

```
<filled by scenario.py>
```

## Closing

Verdict: <filled by scenario.py>
- Brought up: <what>. Brought down: <how; it is gone>.
- Not verified: <what no step checks, or "nothing">.
````

Under Checks in `plan.md`, use a heading starting with
`### Tests near the change:` for focused tests and `### Smoke:` for smoke
tests. Record the command and actual output with secrets masked.
Replace the previous run's entries when Verify runs again. A trivial task
needs only its focused checks.

When the project has no smoke command, use its documented build or start
commands and exercise the changed behavior once. Decide what output to expect
before running the check. Record the command and output under Smoke, then
stop what you started.

### Review and cleanup

Use the reviewer's findings to guide cleanup. Read the project's comment rules, such as a `comment-rule.md` named in its guides. When code can express what a comment says, make the code express it
before you remove the comment. A clearer name, type, smaller function,
or test can carry that information. Keep public API contracts, external
constraints, lint or formatter markers, legal headers, and decision links.

### Handoff

Write `handoff.md` in this format.

````markdown
# Handoff: <task title>

## Purpose
<what the change does and why>

## Decisions
- <choice> — <reason>

## Tests
- `<command>` — <result, such as "48 passed">

## Not touched
- <what> — <why>

## Follow-ups
- <follow-up issue link, when one exists>
- <other follow-up> — <why it is deferred>
````

Keep the plan's decisions and the reason for any open must-fix in
`Decisions`. Use `none` for an empty section. Record commands actually run
and their results. Keep the required sections in handoff.md when the
project asks for a different pull request body.

## Removals

Run commands from outside any directory you are about to remove. When a
removal is refused, do not retry it or work around it: write the exact paths
under `--blocked` in the status file and go on with what does not need them.
Remove only what your run made. When the disk is full, do not free space by
removing anything else, such as another clone: report `blocked` with the
free space.

## Clean-up

Remove what your run made: build directories, containers and volumes of
stacks it started, temporary directories, and the pair's and the scenario's
clones (`clone.py remove --project <repo> --task <task> --agent <pair-1 or
scenario>`). Keep your clone, the branch and the task folder; the foreman
archives and removes them after the merge.

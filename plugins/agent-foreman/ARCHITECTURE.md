# agent-foreman architecture

This is the design the code follows. Where the code and this page differ, the
page is the target and the code is behind it.

`tests/test_architecture.py` checks the pictures in sections 1 and 6, and the
picture in `README.md`, against `defaults.json` and `status.py`: change a
loop or `status.py note` and its picture together. Every picture is plain
text; a loop is drawn as a sequence, with its outcomes listed under it.

> **Evidence at every step.** The foreman does not accept an agent's claim
> that a step is done. Every agent hands in evidence when it ends a step.
> The foreman checks that evidence before the task goes on:
>
> - **The lead**, at the end of each step: its `end` line names the step's
>   result and where to find the evidence (`status.py note --done`).
>   The script refuses an `end` line without `--done`. `gate.py record
>   --step <step>` checks the records required by the step.
> - **The pair, the red team and QA**: their answer, with the evidence of
>   each finding and a `Verdict:` line. `launch.py --role` saves the answer
>   at the commit that the agent judged.
> - **Before ready and before merge**: the gate checks the same records, as
>   code, at the head commit.
>
> When evidence is missing, or the records do not support it, the foreman
> sends the step back with what is missing. At high difficulty or in a pane,
> the foreman also checks the plan against the task before any code is built
> (`plan-check`). A task triaged to a pane waits for the person's approval.

## 1. Who does what

| Agent | Role | Started by | Runs as |
| --- | --- | --- | --- |
| Foreman | Registers and triages tasks, writes briefs and gates, sequences issues from a work guide, runs verification, handles merge and cleanup, and reports | The person | The person's Claude Code or Codex session |
| Lead | Runs one task in its own clone, starts its pair, runs the gate before marking the pull request ready, and reports | Foreman | A task pane for approval or a background prompt-mode run, as recorded by triage |
| Pair | Reviews the lead's diff (step `review`) and the fixes (step `recheck`) | Lead | A prompt-mode run (`launch.py --print --role pair`) in its own clone at the lead's head |
| Red team | Tries to break the change (step `redteam-review`) | Foreman | A prompt-mode run in its own clone at the lead's head |
| QA | Runs the PR scenario and assigned source tests, or tests the deployed version on a staging route | Foreman | An independent prompt-mode run |
| Person | Decisions that need approval, high-difficulty merges, blocked removals, permission prompts, findings no script can settle | — | — |

```text
 PERSON gives the foreman a task
   │
   ▼
 FOREMAN  register the task, triage it, and brief the lead
   │      launch the lead, watch its evidence, coordinate related tasks
   ▼
 LEAD     plan, plus a graph when required
   ├── approval needed ──► FOREMAN checks the plan ──► PERSON decides
   ▼
 LEAD     build, then verify
   │
   ▼
 LEAD     starts PAIR for code review ──► LEAD fixes findings ──► PAIR rechecks
   │
   ▼
 LEAD     finalize the pull request and report it ready
   │
   ▼
 FOREMAN  verify-session: start enabled checks in the test stage
   ├──► REVIEWER runs Redteam review ► verdict ┐
   └──► QA runs tests ───────────────► verdict ┤
                                               │
 FOREMAN  check returned verdicts ◀────────────┘
   ├── defect ──► LEAD revises the change
   ├── decision needed ──► PERSON
   └── checks pass ──► merge-gate, then merge and cleanup
                       FOREMAN reports the result to the PERSON
```

The foreman manages leads, not the pair. A lead moves from step to step on
its own and hands in evidence at the end of each step. The foreman checks the
evidence (`gate.py record`). When evidence is missing, the foreman sends the
step back. At high difficulty or in a pane, the lead waits after plan for
the foreman's `plan-check`. The foreman also steps in at stop points, on a missed report,
and on events that the lead cannot handle.

Every agent gets its own profile, so one task can mix gateways: a lead on a
token-factory model and a red team on Anthropic opus are two processes with
two environments (`launch.py` clears the gateway variables before it sets a
profile's). The pair, Redteam and QA use independent runs. When the saved
policy permits profile sharing, the lead's profile is their last eligible
candidate.

## 2. Layers

```text
┌──────────────────────────────────────────────────────────────────┐
│ foreman: loop control                                            │
├──────────────────────────────────────────────────────────────────┤
│ terminal commands: terminal.py selects Herdr or Rex              │
├───────────────────────────────────┬──────────────┬───────────────┤
│ tab: one task's session           │ tab 2        │ ...           │
│ pane 1: lead                      │              │               │
│ prompt runs: pair, red team, QA   │              │               │
├───────────────────────────────────┴──────────────┴───────────────┤
│ agent adapter: claude, codex                                     │
└──────────────────────────────────────────────────────────────────┘
```

### Terminal command layer

Foreman controls the interactive lead with `scripts/terminal.py`. A new
lead takes its machine’s backend override or the project default. The
controller stores its backend, server, machine, terminal IDs, launch ID
and session alias under the project's `terminals/<task>.json`. The task
machine receives a copy for stage labels. Pair, Redteam and QA continue
to use the one-shot prompt and result pipeline.

| Task operation | Herdr | Rex |
| --- | --- | --- |
| Start or resume | Open a tab in the project workspace and run the bundled launcher | Open a terminal block in the project session on the selected server |
| Inspect, read, rename | Query the saved pane and tab | Inspect and capture the saved block, rename its window |
| Send and wait | Submit to the ready agent and observe native state and launch hooks | Send text and Return to the live block and observe launch hooks and child exit |
| Current stage | The pane's label (`herdr pane get`, `herdr pane list`: `label`) | The block's label (`rex block inspect`, `rex block ls --json`: `label`) |
| Close | Release the task pane | Release the task block |

When a lead starts a step, `status.py` names the tab from the project's
`labels` (by default `#<issue> <title>`; work with no issue keeps its
name) and sets the lead pane's own label to the stage: `<stage>`, or
`<stage> <round>` from round 2. A viewer reads it from the current-stage
row above. Both run inside the lead's saved pane.

The task journal retains turn, approval and process events. A waiter reads
from the saved submission cursor, then blocks on notifications. It stops at
the first record that finishes its turn, so a turn another controller sent
later is not returned in its place. It opens a
streaming SSH command when the journal is on a remote machine. Rex's
native process wait detects exit or disconnection. Turn completion comes
from the managed harness hook. See the [task commands](manage/terminal-ops.md#terminal-operations),
[backend settings](setup/project.md#interactive-terminal) and
[verification runbook](../../docs/terminal-backends.md).

### Agent adapters

Agent adapters handle launch commands, skill delivery, transcripts,
checkout readiness, and screen handling. Two kinds exist: `claude` (Claude
Code) and `codex` (Codex CLI). One bundle serves both, so a task can mix
agent kinds and use the same skill names with either kind.

## 3. Settings

| Scope | What | File | Written by |
| --- | --- | --- | --- |
| Global | Models: providers (token variable names only), their models and the tiers | `~/.config/agent-foreman/providers.json` | the person, after setup: models makes it |
| Global | Standard loop: stages and steps, skills per step, variants per difficulty | `~/.config/agent-foreman/config.json` | setup: loop |
| Project | Machines (SSH devices) and the project path on each; loop changes for this project | `~/.local/state/agent-foreman/projects/<owner>-<repo>/project.json` | setup: project |
| Project | Memory: values only this project has (tag format, docs steps, disk floor, labels) | `.../projects/<owner>-<repo>/memory.md` | the foreman |

A level stores only what differs from the level below. The package ships the
standard values.

Two repositories whose names differ only in where `-` and `/` fall, such as
`acme-core/api` and `acme/core-api`, map to one `<owner>-<repo>` folder. The
folder belongs to the repository its `project.json` names, and every script
refuses the other one.

## 4. Models

- **Providers.** `providers.json` lists each provider (Anthropic, Codex's
  own login with `"agent": "codex"`, or an anthropic-compatible endpoint
  with its URL, auth and token variable name) and its models. A model's `name` (default: its `id`) is its **profile**:
  the name tiers, `loop.json` and `launch.py` use. Scripts turn the file
  into the gateways and profiles they run on (`config.py`).
- **Tiers.** `high`, `mid`, `low` (상·중·하), in the same file. Each tier is an
  ordered list of profiles.
- **Standard tiers** are the harness's own models: for Claude Code, low =
  `haiku`, mid = `sonnet`, high = `opus` then `sonnet`. `fable` is never in a
  standard tier.
- **Other models** (`fable`, token-factory models, any other provider) enter
  a tier only when the person puts them there in `providers.json`.
- **The lead.** The task's difficulty gives the lead's tier; the lead runs on
  its first profile, and on a usage limit on the next one.
- **A role** takes the difficulty's tier raised by the role's `step` in the
  settings, capped at high: standard, the pair 0, the red team and QA 1. It
  may run on that tier's profiles and then each higher tier's. `loop.json`
  records the actual lead and the sharing policy. `loop.py prompt` prints
  the launch commands in candidate order, followed by the lead profile
  when permitted and eligible. On exit 5 the next command runs.
- `config.py check` reports any difficulty without an eligible lead or
  checking profile.
- **No `providers.json`** means the standard tiers above: the harness's own
  models. `config.py providers --init` copies `skills/foreman-setup/providers.json.sample`, which
  holds them, into the file to edit.

## 5. Difficulty

The foreman sets each task's difficulty from a score and its own judgment.

- **Likelihood L** (0-3, one point each): more than 400 changed lines or more
  than an hour of human work; more than 10 files or 3 or more top-level
  directories; a bug fix, or touched files with a fix in the last 90 days.
- **Impact I** (the highest that applies): 3 authentication or secrets,
  money, schema or data migration, deletion, CI or deploy configuration, or a
  path on the project's critical list; 2 user-visible behavior, a public API
  or a shared library; 1 other runtime code; 0 docs or tests only.
- **Level** = I when L is 0 or 1, else I + 1 (at most 3).
- **Difficulty**: low = level 0, mid = level 1, high = level 2-3. The person
  merges every high-difficulty pull request.
- `score.py estimate` scores an issue before any code, from the paths and
  size the foreman expects and the issue's labels. `score.py diff` scores the
  change once it exists (`git diff BASE...HEAD` and the touched files' fix
  history); run it in the lead's clone, through `remote.py` on another
  machine. With `--previous` the difficulty only ever goes up.
- The thresholds (400 lines, 10 files, 3 top-level directories, 90 days) and
  the path patterns for critical, public, docs and test paths are the
  `difficulty` settings; a project adds its own critical paths there.
- The foreman adds what paths cannot show (does a user or caller observe the
  change? does it change a public API or a shared library?) and decides.
  `score.py` also flags a docs-only change as a trivial candidate.

Sources: Kamei et al. 2013 (just-in-time defect prediction), Meta Diff Risk
Score, ISTQB risk-based testing, Rigby & Bird 2013 (two reviewers), Google
small-CL guidance. The thresholds are a starting point; the log keeps each
task's level and outcome (reverts, follow-up fixes) to tune them.

## 6. Loops

A loop is a list of steps. Each step has an actor, what it does, the skills
it uses, and `next`: where each outcome goes, a step id or `stop`. The last
outcome in `next` is the success path; `config.py check` reports a loop whose
success path does not reach `stop` from the work loop's first step and from
each check step. Each step's `run` rule selects when it runs. `if-complex`
uses `triage.dag_required` from the task's saved triage. A task triaged to a
pane runs `plan-check` whatever its rule. A stage
is a run of steps with the same `stage`; tab labels, status lines and
reports follow the stages. Setup (loop) designs the loops;
each project can change them.

**The task's loop.** With the brief, the foreman writes the task's loop into
its task folder as `loop.json` (`loop.py render --json`): the work and check
steps that run for this task, its base, its triage, the lead's profile, and
each role's prompt and profiles. `status.py note`, `loop.py prompt` and the gate read
it, so a task keeps the settings it started with; the gate file holds its
hash.

### Work loop: the build session (lead)

```text
 WORK LOOP · the build session, round N
 LEAD (own clone)                                PAIR (other model)  status.py note
  │                                               │                   │
  │ plan      plan.md rows, scenario.md ─────────────────────────────▶│ end done + evidence
  │ implementation-graph  dependencies for complex work ───────────▶│ end done + evidence
  │ plan-check  on required approval, the lead waits; the FOREMAN reads│
  │           the plan against task.md's done-when ──────────────────▶│ end go | back (foreman)
  │ build     one row at a time, its tests ──────────────────────────▶│ end done + evidence
  │ verify    tests, smoke, scenario.md ─────────────────────────────▶│ end done | fail | scenario-fixed
  │ review    clone at head, loop.py prompt ─────▶│                   │
  │◀──────────────────────────── answer, Verdict ─│                   │
  │           ───────────────────────────────────────────────────────▶│ end approved | done
  │ simplify  clean-up commits ──────────────────────────────────────▶│ end done
  │ fix       address required findings ────────────────────────────▶│ end done | large
  │ recheck   only the fixes, loop.py prompt ────▶│                   │
  │◀──────────────────────────── answer, Verdict ─│                   │
  │           ───────────────────────────────────────────────────────▶│ end approved | changes
  │ finalize  rebase, handoff.md, draft PR,       │                   │
  │           gate --before-ready, gh pr ready ──────────────────────▶│ end done | conflict
  │                                               │                   │
 every end line carries its evidence, and the foreman checks it (gate.py record)
 outcomes:
   plan ─done─▶ implementation-graph   implementation-graph ─done─▶ plan-check
   plan-check ─go─▶ build
   plan-check ─back─▶ plan             build ─done─▶ verify
   verify ─done─▶ review               verify ─fail─▶ build
   review ─done─▶ simplify             simplify ─done─▶ fix
   review ─approved─▶ finalize         verify ─scenario-fixed─▶ finalize
   fix ─done─▶ recheck                 fix ─large─▶ build
   recheck ─approved─▶ finalize        recheck ─changes─▶ fix
   finalize ─done─▶ stop               finalize ─conflict─▶ build
 actors: lead = plan, implementation-graph, build, verify, simplify, fix, finalize · pair = review, recheck · foreman = plan-check
 a trivial task skips: review, simplify, fix, recheck
 low and mid skip: plan-check
 a task in a pane runs: plan-check
 work that does not need a graph skips: implementation-graph
```

- The stages are plan (work breakdown, an implementation graph when needed,
  and plan-check when approval is required), build, verify, review
  (review, simplify, fix, recheck) and finalize.
- **Every step ends with evidence, and the foreman checks it.** The lead's
  `end` line names the step's result and where to find the evidence
  (`status.py note --done`). The script refuses an `end` line without
  `--done`. It runs the same evidence checks as `gate.py record --step
  <step>` before publishing the end line (section 8). When a
  record is missing or the evidence does not match, the foreman goes back to
  the lead. The foreman asks a question, or sends the step back with what is
  missing.
- `plan-check` is the foreman's step. The lead stops and reports `waiting`.
  The foreman checks whether `plan.md` and `scenario.md` cover every
  done-when and checks the graph when required. For a task triaged to a
  pane, the foreman gets the person's approval before recording `go`.
- On the default review path, `review → approved` and
  `verify → scenario-fixed` reach finalize without a new review round;
  `loop.md` says when the Lead takes them. In `recheck` the pair's
  verdict is the outcome. The default prompt requests changes for an open
  `must-fix` or a `should-fix` without an approved deferral. A `should-fix`
  requires evidence of a specific regression risk or substantial maintenance
  cost from the pull request. A `could` finding is optional. The lead starts
  the pair in a clone at the lead's head (`clone.py make --no-push`), then runs `loop.py
  prompt --step <step>` there, which writes the filled prompt into `reviews/`
  and prints the launch commands.
- finalize: rebase, `handoff.md`, a draft pull request whose body is
  `handoff.md`, `gate.py run --before-ready`, then `gh pr ready`.
- A **trivial** task (docs or text only, a typo, a rename that changes no
  behavior; the foreman marks it in the brief) skips the steps the picture's
  last line names: its loop is plan → build → verify → finalize, with no
  scenario and no pair.
- A **round** is one pass of the build session: 1 at first; the foreman gives
  the next number when the verification session sends the task back
  (`status.py note --round`).

A **scenario** (`scenario.md`) drives the change end to end through whatever
surface it reaches, as a user or caller would: an API, a CLI, a UI, a job.
The lead writes it in plan and runs it in verify in a fresh clone; QA runs it
again without reading the diff. `scenario.py run` runs it: every step's
commands in one bash shell with `set -eo pipefail`, each step's Expect lines
matched in order against its output (`{n}` a number, `{*}` any text), and
with `--write` the Agent blocks, the verdict and the commit it ran at
(`Ran at:`) written back. The plan record refuses a step a machine cannot
run (no command, no Expect line, a `<...>` placeholder); the verify record
needs the `Ran at:` line.

### Check loop: the verification session (foreman)

```text
 CHECK LOOP · test stage, enabled steps run in parallel
 FOREMAN                                  RED TEAM       QA     status.py note --file
  │                                           │           │           │
  │ gate --before-ready on the lead's claim   │           │           │
  │ redteam-review  clone at head, prompt ───▶│           │           │
  │ test            clone at head, prompt ───────────────▶│           │
  │◀──────────────────────── answer, Verdict ─│           │           │
  │◀──────────────────────────────────── answer, Verdict ─│           │
  │                 ─────────────────────────────────────────────────▶│ end, once per step
  │                                           │           │           │
 outcomes:
   redteam-review ─approved─▶ stop     redteam-review ─changes─▶ build
   test ─pass─▶ stop                   test ─fail─▶ build
   test ─script─▶ verify
 actors: redteam = redteam-review · qa = test
```

- On `REPORT: ready` the foreman checks the lead's claim with
  `--before-ready` in the default flow or `--before-qa` for QA replay.
  Then it starts the enabled check steps in parallel, each in its own
  clone at the checked head, through `loop.py prompt`.
- The answer's verdict is the outcome, except when QA's `fail` comes only
  from `mismatch (script)` lines: then it is `script`.
- The person can agree to defer a `should-fix`. The foreman records the
  decision and the reviewer confirms it in a fresh verdict. The lead and
  foreman track approved deferrals that remain open in one follow-up issue
  per pull request.
- When all enabled steps end in `stop` or none are enabled, the foreman runs
  the merge gate. When a check names a work step, the foreman records the
  blocking findings in `reviews/findings-r<round>.md` and sends the lead
  back with the next round. When checks name different steps, the lead
  returns to the earlier step. After the lead is ready again, only the
  roles whose verdict check still blocks run again.
- To the person instead: no verdict, an `environment` mismatch, a `not run`
  test, a failure that also fails on the base, or 3 rounds that still find
  something. When the person says to merge anyway, the merge gate runs with
  `--skip verdict:<role>` for that role only.

**Variants by difficulty** (standard; setup changes them). Every difficulty
runs the same steps; only a trivial task skips the pair's steps.

| Difficulty | Lead | Pair | Red team, QA | Merge |
| --- | --- | --- | --- | --- |
| low | low tier | low tier and up | mid tier and up | foreman |
| mid | mid tier | mid tier and up | high tier | foreman |
| high | high tier | high tier | high tier | the person |

None of them runs on the lead's profile (section 4).

- Role agents start without edit tools (the role's `no_edit`: Claude
  Code's `Edit`, `Write` and `NotebookEdit` are disallowed, and a hook
  refuses Codex's `apply_patch`). That narrows them; it is not a sandbox. Their own
  clone, whose push to origin fails (`clone.py make --no-push`), and the
  gate's check that each verdict is at the head commit keep their writes from
  reaching the pull request. A role agent never starts other agents.

### How a step moves

```text
 the agent                              status.py note                 status.jsonl
 --event start --step S ──────────────▶ append ──────────────────────▶ S start, round N
 --event end --step S --outcome X ────▶ --done holds the evidence, and
   --done "<evidence>"                  X is one of S's next keys?
                                        ├─ no  ─▶ exit 2, nothing written
                                        └─ yes ─▶ check records
                                                  ├─ missing: exit 6, log the blocker
                                                  └─ valid: append ─▶ S end, X, to Y, evidence
                                                  prints "next: Y"
                                                  (Y = stop: a stop point)
 starts Y ◀──────────────────────────── loop.md: follow the printed next step
 FOREMAN ◀── reads the evidence; gate.py record --step S: in order, or back to S
```

- A script holds the outcome and the evidence. An `end` line must name one
  of the step's `next` keys and carry the step's evidence (`--done`). The
  script records where the outcome leads (`to`). Going there is the agent's
  part, which `loop.md` asks for. Checking the evidence is the foreman's part
  ("Evidence at every step", section 1).
- The gate's `steps` check needs an `end` line for every work step before
  finalize, from any round, so a step skipped in a later round passes it.
  The verdict checks still need answers at the head commit.

### Where it stops

| Stop | Who | When | Held by |
| --- | --- | --- | --- |
| Ready | Lead | Finalize passed the gate and ends with `done`. The PR is ready by default and stays in draft for QA replay | `status.py note` prints `next: stop`. The foreman checks the claim before the verification session |
| A decision for the person | Lead | A choice the task does not settle that changes what a user or caller sees, an interface, a schema or file format, or a core module | A prompt (`loop.md`); the lead writes the stop line with `status.py note --event stop` |
| Blocked | Lead | Something it cannot get or do, after trying once more | A prompt; the stop line with `--blocked` |
| Waiting for the foreman | Lead | After plan when triage requires a checkpoint or the person requests one | `status.py note` tells the Lead to wait. Foreman records the decision and returns the next step. |
| The third recheck still says `changes` | Lead | fix and recheck repeat | `status.py note` counts `recheck` `changes` per round and routes the third to `stop` (`cap_reached: "recheck"`) |
| Ask the person | Foreman | No verdict, an `environment` mismatch, a `not run` test, a failure that also fails on the base, 3 rounds that still find something | `status.py note` routes a check failure at round 3 to `stop` (`cap_reached: "rounds"`); other triggers are held by `skills/agent-foreman/SKILL.md`. Merging anyway takes `gate.py run --skip verdict:<role>`; the gate refuses a bare `verdict` |
| Merge blocked | Foreman | The merge gate exits 6 | A script (`gate.py`). A `gate-file` or `loop-file` block: tell the person and merge nothing |
| High difficulty | Person | The merge gate passed | A prompt (`skills/agent-foreman/SKILL.md`) |
| Done | Foreman | cleanup ended | — |

A script holds that every loop can reach `stop` (`config.py check`), and
`status.py note` caps repeated `recheck` changes (3 per round) and
verification send-backs (at round 3), routing both to `stop` for the person.

### Management loop

**Management loop** (foreman; the picture in section 1): register (`task.md`)
→ triage (`triage.json`) → brief (`loop.json`, `gate.json` and its hash,
`brief.md`) → launch → watch
→ coordinate (same-file tasks in sequence; relay the person's words as said)
→ verify-session → merge-gate → merge (high difficulty: the person) →
cleanup (record the item done, then `ops.after_merge`: archive, remove, the
project's steps from memory such as tags and docs). A review finding that
recurs goes to the next retro, which proposes a rule, test or hook for the
project's memory. Each report sorts the
open pull requests for the person: safe to merge, needs a real review, hold,
close.

**Work record.** Every task is an item in the project's work record, and
Foreman claims eligible items through `work.py`, up to `ops.batch` at once.
The priority order considers prerequisites that can advance the selected
milestones. An active claim holds the queue across sessions. Foreman
checks completion against the guide before releasing dependent items.
Cleanup records a merged item `done` and reports the items it released.
A dependency found later, such as scope deferred to another issue or a file
overlap, is added with `work.py link`. Before a pull request goes ready,
`work.py followups` checks that every issue named under its `## Follow-ups`
or after `until` waits on the task.
Each item still runs through the management loop. See the
[sequence and recovery procedure](manage/work-guide.md).

## 7. Skills

1. Each step has approved instructions in `does` and optional skill names
   (`loop.py show`). Setup fits a skill or drafts a short project prompt
   for the user to review. Recorded completion checks in `records` apply
   to either choice.
2. A bound skill resolves on the task's machine: a project skill or
   command from `.claude/` first, then a local skill. The bundle copies
   individual local skills as `foreman-kit:<name>` and carries plugins in
   `plugin_dirs` whole under `plugins/<name>/`.
   `loop.py skills --project <repo> --machine <machine>` shows the source.
   Missing optional bindings use the step's approved instructions.
3. A project's own orchestration is used one step at a time (`setup/loop.md`).
   A skill replaces a step's action, adds to a step, or runs a whole step. An
   example of a whole step is a skill that implements an issue up to a pull
   request, in `build`. No skill takes over a loop or a stage. The gate needs
   every step's `end` line and the task folder's records, including verdicts
   from separate role runs. A skill that merges, or that makes
   worktrees, is bound to no step. The foreman merges after the gate, and
   every agent works in its own clone. Setup shows where a bound skill
   overlaps a step, such as its own reviewers and the pair, or its own brief
   and plan. The person picks which one does the work.
4. Dependencies come from the issues' "Depends on" lines (`work.py add
   --from-issue`), from deferred scope, and from file overlap. A project's
   dependency planner adds to them: one that fits is bound to `register`
   and ends in `work.py add` and `link`; one with its own runner, worktrees
   or merging gives up only its dependency analysis, which setup extracts
   into the step's `does`. The step keeps the hash of that section
   (`source`), and `loop.py sources` asks for a review only when that
   section changes.

## 8. Gates

Pass conditions are code, not prose (`scripts/gate.py`).

- **Checks**, each reading the task folder, git or GitHub:
  - `pr-open`: the pull request exists and is open.
  - `target`: the pull request still targets the branch the task was
    triaged and briefed for. The Tester route and other choices depend on
    it, so a retargeted pull request needs triage and a rebrief, which
    writes a new gate.
  - `loop-file`: `loop.json` still has the hash the template wrote.
  - `steps`: `status.jsonl` has an `end` line for each work step before
    finalize.
  - `docs`: every row of `plan.md`'s work breakdown is done, `handoff.md` has
    its sections, and `scenario.md`'s closing verdict is pass with every
    Agent block filled (not for a trivial task).
  - `ci`: every status check finished and passed.
  - `base-fresh`: the head contains the base branch's head.
  - `verdict`: an agent of the role whose latest answer in `reviews/`
    (`launch.py --role`) ran to the end with a `Verdict:` the role accepts,
    at the head commit (with `--cwd`, also at an earlier commit whose change
    is the same, by `git patch-id` with or without context lines; the
    evidence names the head it carried to), on a profile the task's policy
    allows.
    For a project with `post_answers`, the verification session's verdict
    checks also need a pull request comment that holds that answer whole,
    as `loop.py post` writes it. For a nontrivial task whose checks
    (`score.py checks` for the triage's kinds at the task's difficulty) name
    `user-scenario`, QA's answer also needs a `- step N: pass` line for every
    numbered step of `scenario.md` and, for `screen` evidence, a nonempty
    image `step-N.png` (or `.jpg`, `.jpeg`, `.webp`) for each step in
    `reviews/<agent>-<n>/`, the folder its prompt names.
  - `tests-weakened`: no removed test file, added skip or focus marker,
    edited CI file, changed coverage threshold, or edited agent instructions
    (`.claude/`, `CLAUDE.md`, `AGENTS.md`), except what `allow` names.
  - `size`, `ready`, and `command`. A `command` check is a command that must
    pass in the clone. The clone must be at the PR head, with no
    uncommitted changes to tracked files; otherwise the check blocks
    without running and names both commits. The command gets `AF_REPO`, `AF_PR`, `AF_TASK`,
    `AF_TASK_DIR`, `AF_BASE`, `AF_BASE_SHA` and `AF_HEAD`. With `from_base`
    instead of `run`, the gate takes the script from GitHub's base commit
    itself and runs it. A script that the gate cannot get blocks.
  - A check can be a warning instead of a block.
- **A project's own checks**: `gate` in the project's settings. It is a list
  of command checks, each with a `name`. Examples are a script that the
  project has for a pull request, or a lint check that its guides require.
  The checks are saved in `loop.json`, so the hash of `loop.json` covers
  them. A name stands for its check in the report and in `--skip`. The
  unnamed command is the full test command. A repository script is a
  `from_base` check. It is never a `run` check from the lead's clone,
  because the lead controls that clone's files and refs. A label that an
  agent sets itself is only a warning.
- **Each step's evidence** (`gate.py record --step <step> --task-dir <task
  folder> --cwd <lead's clone>`), when the step ends. The check reads the
  `end` line's evidence and the step's required records. These include the
  work breakdown, the scenario, a commit in the clone's history for each
  completed item, test results, the handoff, and role verdicts. Exit 6 names what is missing.
  The foreman sends the step back with that list.
- `gate.py template --loop <loop.json>` writes a task's gate file: `pr-open`,
  `loop-file`, `steps`, `docs`, `ci`, `base-fresh`, a verdict check per role
  (the pair's before ready and at merge, the red team's and QA's at merge),
  the full test command when the project has one, the project's own checks,
  `tests-weakened`, `size` (a warning) and `ready`. The foreman adds
  commands, or an `allow` for what the task asks.
- The foreman records `gate.py hash <gate.json>` in the work record and passes it
  to every gate run of its own with `--sha`; a changed gate file blocks as
  `gate-file`.
- On a staging route, see [Tester routing](setup/loop.md#tester-routing)
  for who runs the source suite and who runs the scenario.
- With pre-merge `tests.full_mode: qa-replay`, the lead's draft
  handoff and foreman's preflight use `--before-qa`. The gate saves the
  PR's head, base and full-command hash as a QA request. Under the
  machine's full-test lock, QA records its exit status and log digest in
  the task folder's `full-tests/`. The ready and merge gates match that
  record or a recorded reuse to the exact head and the accepted QA
  answer. After a clean rebase, with `--cwd`, the record carries to the
  new head when the change is the same by `git patch-id` and the base
  commits gained since QA touch none of the PR's files; otherwise QA runs
  again. QA checks that tracked files match the head and the restored
  instructions match the base before and after the suite. Missing evidence
  blocks the gate. The shared task folder is writable by the lead, so
  these records support reuse.
- The lead runs `gate.py run --before-ready` in finalize before it marks the
  pull request ready in the default flow. That skips `ready` and every
  check marked `at: merge`.
  The foreman runs the same on the lead's report, and every check before it
  merges. Exit 6 lists what blocks. Each run with `--task-dir` adds a line to
  the task folder's `gates.jsonl`. The line holds the head, what blocked and
  warned, what was skipped, and whether the hash was checked. The retro
  counts from `gates.jsonl`. The lead can write to that file, so the file
  proves nothing. Instead, the foreman logs each merge-gate pass in its own
  log (`merge-gate` event). When a pull request is found merged with no such
  event at its head, the foreman reports it to the person.
- No agent merges. The adapter denies `gh pr merge` to every agent that
  `launch.py` starts. This was checked on 2026-11-15 with the agent's own
  permission prompts off: the command alone, and the command joined with
  `&&` or `;`, were all refused. The deny does not match a merge through
  `gh api`, `gh -R <repo> pr merge` or a script. The merge check above
  catches those merges.
- The red team's clone and QA's clone restore the agent-instruction files as
  GitHub's base commit has them (`clone.py make --instructions-from`). So a
  change to `.claude/`, `CLAUDE.md` or `AGENTS.md` cannot change the
  instructions that those agents read. The lead makes the pair's clone
  itself, so no other agent checks that the pair's files were restored. In
  either case, `tests-weakened` names the change for the merge gate.
- Known limit: the lead can write in its own task folder, so no script stops
  it from writing a fake answer file into `reviews/`.

## 9. Reporting

- **Status file**: `status.jsonl` in the task folder, on the task's machine
  (`status.py path`). `launch.py --task-dir` hands the folder to an agent as
  `AF_TASK_DIR` and the file as `AF_STATUS_FILE`; without `--task-dir` or
  `--status` both are cleared, so an agent never writes into its starter's
  file.
  - The bundle's hooks (claude: `PostToolUse` and `Stop`) run
    `heartbeat.py`: a `heartbeat` line at most once a minute while tools run,
    and a `turn-end` line at every turn's end. Managed interactive leads also
    record the final message supplied by the Stop hook. Role agents
    start with the task folder too, so a long review shows as heartbeats.
    Checked 2026-11-13: plugin hooks fire in `claude -p`,
    `${CLAUDE_PLUGIN_ROOT}` resolves, and the variable reaches the hook.
  - The lead writes a `start` line and an `end` line with its outcome for
    every step (`status.py note`, section 6), `progress` lines during a long
    one, and a `stop` line at a decision or when blocked. The foreman writes
    the verification session's lines with `--file`.
- **The foreman** runs `status.py read` on every check (one SSH call per
  machine). It reports step spans and elapsed seconds since each last
  relevant update. Stage time is the union of its step spans. Concurrent
  review and QA time overlaps, and a step without a recorded start has
  unknown elapsed time.
- **Repeated findings**: a pair or red team `must-fix` carries an id
  (`[F3]`) kept while it is open. `status.py note --event start` of a lead
  step refuses while an id stood at two reviewed heads without
  `reviews/rootcause-<role>-<id>.md` (Cause, Correction, Regression test),
  and at three heads without the person's `Person:` line in it.
- **Epic deferral**: a task into an epic branch leaves check stages to the
  epic's promotion into main. Each epic sets them on its promotion item
  (`work.py add --promotes B --defer ...`, or `none`); with no choice there,
  `loop.epic` (`{"branch": pattern, "defer": [stages]}`, none deferred by
  default) gives the default for a base matching the pattern. A task keeps
  the stages it deferred at launch when it is rendered again. Its
  `loop.json` lists them as `deferred`; a deferred role does not run, and a
  deferred `full-test` leaves the gate without the full test. The setting
  is part of the rules version, so a replay shows the change.
  A work item with `promotes` names the epic branch it merges into main and
  depends on every item that goes into it; `work.py read` collects their
  deferred stages and kinds, and `work.py check` reports an item going into
  the branch that the promotion does not depend on, and with `--gh` a branch
  merged into main before its promotion is done.
- **Order**: `work.py` orders ready items by priority milestone (a
  prerequisite takes the priority of the work it unblocks), then by the
  length of the chain of remaining work each heads, then by record order.
- **Immediate alerts**: `status.py watch --project` runs on the foreman's
  machine. It refreshes active locations every three seconds, sharing a
  current bundle per remote machine. It returns on the first ready batch,
  on repeated failure, or at the project review deadline. The foreman
  acknowledges handled task alerts with `status.py ack` before rearming.
  Private journal sidecars store IDs by generation, revision, reason and
  step. A pending check for one role survives an ACK for another.
  `status.py watch --file` follows the task journal on the
  machine that writes it. It waits for a recorded block or input request,
  a stop report, a failed role launch, a silent start (`ops.start_minutes`
  after launch with no status line, to which `status.py watch --project`
  attaches the saved pane's visible `screen`), or an active step's
  `ops.stall_minutes` deadline. A stop report alerts once, at once, on
  the step it names, and holds that step until its next start, progress
  or end line. A handoff the foreman acts on alerts the same way:
  `verify-ready` on each check step the ended work loop opens and
  `sent-back` on the work step a check returns the task to, each until
  that step starts, and `merge-ready` once every check step's last end
  passed, until a work step starts again. In Codex, `codex_timer.py alert`
  runs the watch and queues what it returns, so the alert starts a turn.
  It returns every alert due at that moment, one JSON line each. A work
  step handed on but not yet started closes when a work step starts or
  ends or a check starts, a `stop` after a handoff holds the step handed
  to as waiting, and a start replaces the round a handoff guessed. A check
  step counts the round of the work loop it verifies (`status.py note` and
  `launch.py` record it so). The lead's `end` lines record the commit of
  its checkout as `head`, and role-run lines record the commit the role
  judged. When the work loop ends at a commit a check already passed, that
  check stays closed. Each role's updates belong to its launch ID, so a
  fallback can supersede a failed reviewer and active QA stays visible
  when Redteam ends.
- **Pull request changes**: a merge or a new head happens on GitHub and
  writes no journal line. `pr_wait.py` runs in the background on the
  foreman's machine for each pull request the foreman waits on. It returns
  one line when the pull request merges, closes or changes head, so a
  project without the check timer still sees them. A failed `gh` read is
  not a change.
- **Report interval**: each project status report adds a `status-report`
  entry with the time since the previous report. The project log owns
  this clock. The task journal owns the clocks for task and step updates.
- **`REPORT:`** at the end of a turn only at stop points: ready, a decision
  for the person, blocked, waiting (for the foreman's `plan-check`).
- **Prompt-mode runs** of a role leave three files in `reviews/`:
  `<agent>-<n>.prompt.md` (from `loop.py prompt`), `<agent>-<n>.json` (the
  JSON result, in Claude Code's names for every agent kind: `result`,
  `session_id`, `total_cost_usd`, `permission_denials`) and `<agent>-<n>.meta.json` (role, agent, profile,
  model, the commit it ran at, verdict, start and end).

## 10. Isolation and trust

- Every agent that touches files works in its own clone (`clone.py make`):
  `~/.cache/agent-foreman/work/<project>/<task>/<agent>`. It starts inside
  that clone, never in a shared checkout.
  - The lead's clone comes from the project's checkout on that machine. The
    pair's, the red team's, QA's and the lead's scenario clone come from the
    lead's clone at its head, with `--fresh --no-push`. Either way `origin`
    is then set to the source's GitHub URL and fetched: without it `gh` fails
    ("none of the git remotes … point to a known GitHub host", checked
    2026-11-13).
  - A clone starts detached at the task's base or the head SHA, with no
    local branch, and holds a marker in `.git` that the foreman made it.
  - A judging agent's clone gets `--no-push`: origin's push URL points
    nowhere, so `gh` still works and `git push` to origin fails.
- `launch.py --role` runs only with `--task-dir`, `--name`, an `--out` inside
  the task folder's `reviews/`, and a git checkout to run in; the commit
  checked out goes into the meta file the gate reads.
- A new clone is an untrusted folder, and a trusted parent does not count:
  Claude Code looks for a trusted folder only up to the git repository's
  root, and a clone is its own root (checked 2026-11-17 with 2.1.326).
  - Prompt mode needs no trust step and still loads the clone's project
    skills (checked 2026-11-13).
  - For a managed pane, `terminal.py trust --wait` checks the clone marker,
    foreground directory, visible question and selection before sending
    trust input. It waits for the launch hooks after answering. Other
    dialogs go to the person. With an empty initial prompt, Codex's input
    line on screen also counts as ready, because Codex sends SessionStart
    only with its first prompt; that check sends no keys.
- Cleanup (`clone.py remove`) removes the task's clones and task folder.
  It refuses a folder without the marker, one holding the caller's working
  directory, and, unless forced, a clone with changes to tracked files or,
  for a clone that can push, commits that are on no remote.

## 11. Records

Each fact has one record. Other places read it there or derive it, and a
script compares a copy the lead can write against the record it cannot.

| Fact | Record | Derived or compared |
| --- | --- | --- |
| Which work exists, its order, state, claim and where it runs | Work record (`work.json`) | Reports (`work.py read`, `show`); `work.py check` |
| Step and round | Task journal (`status.jsonl`) | Reports (`status.py read`) |
| Lead profile and difficulty | `loop.json` | `terminal.py resume` takes the profile from it; `triage.json` is the estimate it started from |
| Tab, pane and session | Terminal record (`terminals/<task>.json`) | |
| The foreman's plan-check, merge-gate pass and the person's approved deferrals | Log | `log.py compare` checks `status.jsonl`, the merged head and `reviews/deferred.md` (written by `log.py deferred`) |
| Cleanup steps | `ops.after_merge` | SKILL.md and the manage step name it |
| Changes to `memory.md` | Retro, with the person | |

- **Task folder**, on the task's machine:
  `~/.local/state/agent-foreman/tasks/<owner>-<repo>/<task>/` (`status.py
  dir`). Every record of the task is there. A project skill that a step uses
  may also write its usual output, such as labels and comments. Apart from
  that, nothing goes in issue or pull request comments except the pull
  request body and, for a project with `post_answers`, the verification
  session's answers, which the foreman posts whole (`loop.py post`).

  | File | Written by | Holds |
  | --- | --- | --- |
  | `task.md` | foreman | The goal, the done-when, what is out of scope |
  | `triage.json` | foreman | Issue title and labels, importance, difficulty, execution mode, approval reasons and whether planning needs a graph |
  | `brief.md` | foreman | What the lead reads first |
  | `loop.json` | foreman | The task's loop (section 6) |
  | `gate.json` | foreman | The task's gate (section 8) |
  | `plan.md` | lead | The work breakdown, the decisions, the checks |
  | `implementation-graph.json` | lead | Work-item dependencies for large or complex tasks |
  | `lead-<attempt>.json` and `lead-<attempt>.meta.json` | `launch.py` | Saved result and run metadata for a prompt-mode lead |
  | `scenario.md` | lead | The user scenario: steps, Agent blocks, a closing verdict |
  | `handoff.md` | lead | The pull request body |
  | `status.jsonl` | lead, foreman, hooks | Section 9 |
  | `reviews/` | `launch.py`, foreman | Each role run's prompt, answer and meta; the foreman's `findings-r<round>.md` |
  | `gates.jsonl` | `gate.py run` | Each gate run: the head, whether it passed, what blocked and what warned |
  | `gate-logs/` | `gate.py run` | Full stdout and stderr for each command check, in one private file per run |

- After the merge, `clone.py archive` copies the task folder to the
  foreman's project folder (`projects/<owner>-<repo>/tasks/<task>`) and checks
  that every file arrived; `clone.py remove` then removes it with the clones.
- **Log**: `~/.local/state/agent-foreman/projects/<owner>-<repo>/log.jsonl`,
  append only (`log.py add`, `log.py tail`): every event, instruction sent,
  report received, decision of the person, sub-agent run, difficulty and
  outcome. No secret values.
- **Work record**: `work.json` in the same folder is the single source for
  which work exists, its order, its state and where it runs. Each item is
  an issue (keyed by its number, or split under its own id) or a chore
  with no issue. It holds dependencies with their evidence, milestone
  priorities, the optional work guide, claims, the `run` fields (machine,
  clone, task folder, base, pull request, gate hash) and what the item
  waits on. `work.py` is its only writer, under one lock. Facts kept
  elsewhere are not copied: step and round in the task journal, tab, pane
  and session in the terminal record, difficulty in `loop.json`. A new
  foreman reads it to take over. Decisions, findings and briefs live in
  the task folder. The plugin's hooks hold the foreman session to it: a
  PreToolUse hook (`session.py guard`) refuses hand edits of the record,
  and the Stop hook blocks a turn's end once while `work.py check` finds
  work off the DAG. `clone.py` refuses to archive or remove an active
  item's task.
- **Retro**: `retro.py facts` reads the archived task folders and the log. It
  reports the steps that tasks went back to, minutes per step, findings by
  role and severity, gate blocks, stops and stalls. The foreman reads these
  facts against the loop and proposes changes: a step, a skill, a gate check,
  a `run` rule, or a line in memory. Each change comes with its evidence and
  the fact it should change. The person decides. The log holds the setup's
  open items (`setup` log event) and each retro's changes and expectations
  (`retro` log event), so the next retro checks them. No skill file is
  edited.
- **Rule replay**: the step rules are the `difficulty` settings, each work
  and check step's id, actor and `run`, and `ops.qa`; `score.py estimate`
  writes their short hash as `rules` into each triage.json, and the retro
  log event records the version it adopted. `retro.py facts --escapes`
  adds each task's pull request and escapes (fix or revert pull requests
  merged within 14 days on its files), from one `gh pr list` per run;
  outcomes settled 14 days after the merge stay in `outcomes.json` in the
  project folder, numbers and file paths only. `retro.py replay` scores
  each archived task's saved estimate again under the current settings and
  a candidate file and plans its steps with `loop.py`'s own functions, so
  a proposed rule comes with the must-fix findings it would have missed,
  the minutes it saves or adds, and the escapes of the tasks it changes.
- **Foreman token use**: `usage.py collect` reads every foreman session in
  the project's registry (below), Claude Code or Codex, from where it last
  stopped, and keeps per session in `usage/<harness>-<session>.json` in the
  project folder: tokens by kind, context per call, compactions, what
  started each turn, an estimated composition of the context by category
  with the estimate's error, and rereads. It keeps numbers and category,
  tool and file-kind names, never the conversation's text. `usage.py
  report` lists the largest sources for the retro.
- **Error reports**: `error-reports/E<n>.json` in the same folder, one per
  problem, in one form (`errors.py`, `skills/foreman-error/SKILL.md`): what happened, the
  evidence, how to reproduce it, the cause, the fixes and their owners.
  `errors.py collect` copies the task's records into `E<n>/`, so they
  outlast the clean-up.
- **The foreman's place**: `~/.local/state/agent-foreman/foreman/<owner>-<repo>.json`,
  the project's last foreman session (id, transcript, folder, time). The
  plugin's `Stop` hook writes it at each turn's end, and adds a session
  the first time to the project's registry beside it,
  `<owner>-<repo>.sessions.jsonl`, which `usage.py` reads (the Codex
  Foreman's hooks too); its `SessionStart` hook,
  in a new foreman session, adds that session's last exchanges, at most 9,000
  characters (`scripts/session.py`). Only in a session started with
  `claude --agent agent-foreman`, whose hooks see `agent_type`
  `agent-foreman:agent-foreman`.

## 12. Layout

The plugin keeps its skills under `skills/<name>/SKILL.md` so Claude Code and
Antigravity load every skill natively under one layout, while `install.py`
installs a thin root `SKILL.md` entry in `~/.agents/skills/agent-foreman/` for
Codex (`$agent-foreman`).

| Path | Holds |
| --- | --- |
| `skills/agent-foreman/SKILL.md` | The main foreman coordinator skill |
| `skills/foreman-setup/SKILL.md` | Setup entry skill; drives `setup/{models,project,loop,other}.md` |
| `skills/foreman-config/SKILL.md` | Read-only workflow, stage, and prompt report |
| `skills/foreman-tester/SKILL.md` | Pre-merge, Preview, and Staging QA coordination (also bundled for QA projects) |
| `skills/foreman-retro/SKILL.md` | Retrospective facts, token usage, and rule replay |
| `skills/foreman-error/SKILL.md` | Structured error report workflow (`errors.py`) |
| `skills/foreman-assay/SKILL.md` | Live verification probes, policy validation, and harness checks (`assay`) |
| `manage/*.md` | The foreman's step guides read on demand (`evidence`, `preflight`, `terminal-ops`, `watch`, `triage`, `brief`, `verification`, `merge`, `person`, `work-guide`, `work-record`) |
| `setup/*.md` | Setup parts (`models.md`, `project.md`, `loop.md`, `other.md`) |
| `skills/agent-foreman/loop.md` | The lead's guide to its loop; every bundle carries it as `loop.md` |
| `scripts/`, `terminals/`, `adapters/`, `defaults.json` | The scripts, the terminal layer, the agent kinds, the standard settings |
| `skills/foreman-setup/providers.json.sample` | The standard models by provider; setup copies it to `~/.config/agent-foreman/providers.json` for the person to edit |
| `agents/agent-foreman.md` | `claude --agent agent-foreman`; only with the Claude Code plugin installed |
| `antigravity/` | Native Antigravity plugin manifest and main agent (`foreman-antigravity`) |
| `hooks/hooks.json` | The foreman's place across sessions (section 11); only with the plugin installed |

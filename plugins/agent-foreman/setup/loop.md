# Part: loop

The build session's loop (`work`) and the verification session's loop
(`check`): their stages and steps, who acts in each step, the skill each step
uses, and how the loops change with a task's difficulty. Also the foreman's
management loop and the project's own gate checks. They are
saved at the person's level (every project) or at a project's level.

A step can use a project or personal skill. Bind the skill to the step
when it fits the work. It can do the main action, add a check, or run
several actions within that step. The step still has its own outcome and
required records. For a step with no matching skill, draft a short prompt
from the project's guides and confirmed commands.

A loop is a list of steps: who acts, what it does, the skills it uses, and
where each outcome goes. Consecutive steps with the same `stage` form a
stage; tab labels, status lines and reports follow the stages.

## View the workflow

Use `/agent-foreman config` to read the saved workflow and the expected
results of its stages. The [foreman-config skill](../skills/foreman-config/SKILL.md)
defines this report.

## Tester routing

Confirm who runs the source suite separately from where Tester exercises
the user scenario. With a saved `tests.full` command, recommend QA replay
for compatible new setups. On a before-merge task with replay, QA records the suite
in its checkout and the gates verify that result. On an after-merge task,
Foreman runs the source suite on the PR head at the merge gate and Tester
checks the deployed service. CI remains required on both configured routes.

Set `ops.qa.default` to `before-merge` to use the PR Tester and require a current
test handoff in the PR body. To allow after-merge QA, set
`ops.qa.staging_environment` to the name of a working staging environment.
Set `ops.qa.default` to `after-merge` to prefer staging for ordinary tasks.
Foreman explicitly selects it in triage after checking the latest deployment.
High-risk work requiring human approval
and work targeting a branch other than `main` use pre-merge QA. Give every
step a skill or short instructions whose inputs, outputs and permitted
actions fit the role. Keep the Builder's scenario format separate from the
Tester's execution instructions. See [the Tester skill](../skills/foreman-tester/SKILL.md#choose-the-route).

## 1. Detect

- `python3 <skill>/scripts/loop.py show [--project <repo>] --loop work` (and
  `check`): each step with its stage, actor, skills and next step,
  and what runs at low, mid and high.
- Skill candidates:
  - the project's own skills and commands (`.claude/skills/*`,
    `.claude/commands/*.md`) on one of its machines, and where each current
    step's skill would come from:
    `python3 <skill>/scripts/loop.py skills --project <repo> --machine <label>`;
  - the person's skills: `python3 <skill>/scripts/config.py skills`;
  - plugin directories that this session loads and the settings do not have
    yet, and plugins installed on this machine but not enabled here, such as
    one installed for another project:
    `python3 <skill>/scripts/config.py plugin-dir-candidates`. Before anything
    is saved, list their skills: `python3 <skill>/scripts/config.py skills
    --plugin-dir <dir>` (repeat the option for each directory). Scripts start
    a bare `claude`, so they find those skills only through `plugin_dirs`.
- What each candidate does: read its `SKILL.md`, or a command's file, in full,
  not only its description. A project's skill is at `<checkout>/.claude/...`
  on that machine. A person's skill is at the path that `config.py skills`
  prints.
- The project's guides: `CLAUDE.md`, `AGENTS.md`, its rules folder, its
  contributing file, its CI files, and its `Makefile` or `package.json`
  scripts. Note each rule they state for a step: branch names, commit format,
  the tests to run, how and by whom a pull request merges, which changes the
  person approves.

For existing settings, use `config.py paths --project <repo>` to locate
the saved files. If they have a top-level `skills` map, compare its entries
with `loop.py show` for work and check and read the warnings from
`config.py show --project <repo>`. Show the migrated step bindings in
the preview. If an entry has no clear target in the current loop, surface it
and let the person choose where it belongs before saving.

For an existing project, also run `loop.py sources --project <repo>
--machine <label>`. A `changed` or `missing` source means the section a
step was extracted from has changed: read it again and redo that step's
extraction ("Dependency planners"). Offer to fit the project's dependency
planners again when its settings predate them: a planner left unbound, or
bound only to `implementation-graph`.

## 2. Fit each step

Do this always, also when no one asked for it. For each step of `work` and
`check`, and for the foreman's register and merge steps, go through this list
in order:

1. **The project has a skill or command for it** (the same name, or the same
   work): a candidate, at the level that fits.
2. **The project has none**: ask with AskUserQuestion whether to look in the
   person's own skills. The options are `Search my skills` (recommended) and
   `Draft a prompt`. On search, ask which skills the person mostly uses for
   this kind of work. Offer a multi-select of the person's skills found in
   "1. Detect" that come closest, closest first. Read the chosen skills, and
   fit them the same way.
3. **No skill, but the guides state a rule for the step**: the rule becomes
   a line in the step's `does`, a project gate check ("4. Project gate"), or
   a line in the project's `memory.md`. The merge method goes in
   `memory.md`. The classes of change the person approves become
   `difficulty` patterns, so those tasks are high and the person merges
   them.
4. **No matching skill**. Draft one paragraph for each unmatched step
   using the project guides, test commands and settings you confirmed.
   Address the agent doing the step. Say what to do and what result it
   should produce. Use only commands you found in the project or confirmed
   with the person. Save project-specific drafts at the project scope in
   that step's `does` field. For a user-level setup, use the general step
   description. Keep the step's required records and outcomes.

For `implementation-graph`, look specifically for a skill that breaks work
into implementation items and identifies prerequisites. Check the project's
skills and, when approved, personal skills. Propose the best fit for this
step and confirm it can produce the dependency record from the work
breakdown in `plan.md`. Bind the approved skill to `implementation-graph`
so it runs only on tasks that triage marks as large or complex. When no
skill fits, keep the built-in instructions for `implementation-graph.json`.

### Dependency planners

Every task is an item in the work record, and Register reads each issue's
"Depends on" lines (`work.py add --from-issue`). That is the default source
of dependencies; a skill only adds to it. Look for the project's planning
or DAG skills at two levels: issue level (orders an epic's sub-issues,
splits issues) and task level (breaks one task into work items). Read each
in full and show the person, part by part, what fits and what conflicts:

| Part | Fits | Conflicts |
| --- | --- | --- |
| Dependency analysis, ordering, splitting | yes | |
| Its own runner, waves or batches | | The foreman starts every lead (`ops.batch`) |
| Worktrees, a checkout on the default branch | | Each agent works in its own clone |
| Merging | | The foreman merges after the gate |
| Its own reviewers or testers | | An overlap ("3. Overlaps") |

- **Fully compatible, issue level**: bind it to the manage `register` step.
  Its `does` tells the foreman to turn the skill's result into `work.py add`
  (one item per issue) and `work.py link` (one edge per dependency, with
  the skill's reason as evidence).
- **Task level**: bind it to `implementation-graph`, as above.
- **Partly compatible**: with the person's approval, extract the part that
  fits into that step's `does` at the project scope, and bind nothing.
  Extract whole sections: `loop.py sources --project <repo> --machine
  <label> --file <its SKILL.md> --heading "<the section's heading line>"`
  prints the section and its hash. Save the hash with the step as
  `"source": {"skill", "file", "heading", "sha256"}`. Only that section is
  checked again later, so syncing a vendored skill does not ask again
  unless the extracted section changed.
- **Another output format**: write in `does` how its result maps to items
  and edges (which field is the issue, which names its prerequisites), so
  the step still ends in `work.py add` and `work.py link`.

Review the project's issue label conventions and propose mappings for
`difficulty.importance_labels` and `difficulty.approval_labels`. Show
which labels would open a pane for approval and which tasks would run in
prompt mode through PR creation. Save the mappings with the approved
settings.

Check each candidate against this list, and show the person what you found:

| The candidate | The rule |
| --- | --- |
| merges a pull request | Bound to no step; a part that fits can be extracted ("Dependency planners"). The foreman merges after the gate, and every agent is denied `gh pr merge`. The candidate's merge method goes in `memory.md` |
| makes worktrees, or needs the primary checkout on the default branch | Bound to no step; a part that fits can be extracted. Each agent works in its own clone |
| starts its own reviewers or testers | An overlap ("3. Overlaps") |
| pushes after the pair's review | Only in a step before `review`. A later push moves the head, and the verdicts must be at the head |
| asks the person midway | Bound with its non-interactive options in `does`. A question it still asks is a decision stop |
| writes labels or pull request comments | Allowed, as the project's own records. A label is never a verdict |
| calls a script by a path under `~` | Test that path on each machine. A missing script is the person's to fix |

Then ask with AskUserQuestion: one question per step that has a candidate, up
to four per call. Offer `Keep: <what it uses now>` first, then each candidate
with its level and where it comes from. Recommend a good match when the step has no chosen skill. Otherwise, recommend `Keep`.

## 3. Overlaps

A bound skill may do work that another step also does. Examples are its own
reviewers and the pair's review, its own brief and `plan`, its own finalizer
and `finalize`, and its own test run and `verify`. Show every overlap in one
table: the two, what each does, and the cost of each choice (time, tokens,
what is lost). Then ask with AskUserQuestion, one question per overlap. The
options are to keep one or to keep both. Recommend keeping the one that does
the work better, so the work is done once.

The pair, Redteam and QA verdicts stay in every option. When the project's
review is the better one, it becomes the role's skill (`review` and
`recheck`). The separate reviewer follows the saved candidate order.
A project's QA procedure becomes the QA role's skill the same
way. A role agent reads such a skill as the base branch has it (`clone.py
make --instructions-from`), so the change under review cannot rewrite the
skill.

Keep `loop.roles_may_share_lead_profile` off unless the person approves
the fallback. When it is on, `loop.py render` saves the policy and eligible
roles try the lead's profile last. Existing tasks retain their saved policy.

## 4. Project gate

The standard gate always runs (`ARCHITECTURE.md` "8. Gates"). The project can
add its own checks:

- A script it has for a pull request, such as a closing-keyword check or a
  body-format check.
- A check its guides require that CI does not run, such as a lint or format
  check that changes no file.
- A label that its skills set.

Each one is a named command check in the project's `gate`:

```json
"gate": [
  {"check": "command", "name": "pr-body", "from_base": "scripts/check-pr-body.sh", "at": "merge"},
  {"check": "command", "name": "lint", "run": "make lint-check"},
  {"check": "command", "name": "done-label", "run": "gh pr view \"$AF_PR\" --json labels -q '.labels[].name' | grep -qx status:done", "severity": "warn"}
]
```

- A command runs in the lead's clone with `AF_REPO`, `AF_PR`, `AF_TASK`,
  `AF_TASK_DIR`, `AF_BASE`, `AF_BASE_SHA` (the base branch's head on GitHub)
  and `AF_HEAD` set.
- A script from the repository is a `from_base` check. The gate takes the
  script from `AF_BASE_SHA` itself and runs it. A script that the gate cannot
  get blocks. Never `run` a repository script, or a script that reads
  `origin/...`, because the lead can change its own clone and its refs. In
  the script, name commits by `AF_BASE_SHA` and `AF_HEAD`. Make the script
  fail on an empty or unreadable range.
- `"at": "merge"` runs a check only at the merge gate. `"severity": "warn"`
  reports without blocking. A label that an agent sets itself is always
  `warn`, because it proves only that the agent said so.
- A name is lower-case letters, digits and `-`. It is used once, and it is
  not a standard check's name. The name stands for the check in the report
  and in `--skip`.

Ask with AskUserQuestion (multi-select), with each check you found. Put the
ones that a guide or CI requires first.

## 5. Ask about the rest once

Show the work loop's table. Ask with AskUserQuestion (multi-select): `Keep:
the loop as shown` (recommended); stages and steps (names, which steps a
stage holds, add or remove a step); skills or instructions a step uses; what each difficulty runs and the roles (mode, prompt). When the person
changes anything here, ask the scope too: this project only (recommended when
this setup has a project), or the standard for every project.

Describe the two checks in the default `test` stage. **Redteam review**
(`redteam-review`) looks for cases where the finished change fails to meet
the issue's requirements. **QA** (`test`) runs the tests. Explain that
enabled checks run in parallel and show which difficulties enable each step.
The default pair and Redteam prompts request changes for open
`must-fix` and `should-fix` findings. A `should-fix` needs evidence of a
specific regression risk or substantial maintenance cost from this pull
request. The person can agree to defer it to a follow-up. A `could`
finding is optional.

Go into the chosen parts only.

## 6. Change

- **Stages**: show the steps in order with what each does, and let the
  person type each stage's name and the steps it holds (as
  `<name> <first>-<last>` by row number). Write the name into each of its
  steps' `stage`. A stage's steps stay together, and a stage may not take the
  name of a step in another stage; step ids stay as they are. Labels per
  stage (`labels.events`) move to the new names.
- **Skills per step**. Save the selected references in that step's `skills`.
  For each step the person picks, `Keep: <its skills now>` first, then the
  project's skills, then the person's. Save the bare name (`cross-e2e`).
  Where it comes from is decided per machine when a task starts. Save the full
  `plugin:skill` only when the bare name matches more than one of the
  person's skills. A skill from a plugin directory found in step 1 adds that
  directory to `plugin_dirs`, at the scope of the choice: the project's, when
  this setup has a project. The bundle carries that plugin whole, so no
  machine needs the plugin installed. Prefer a directory that stays the same
  across the plugin's versions to a cache path.
- **Step instructions**. Put the person's approved paragraph in `does`.
  If a selected skill runs several actions, state how to use it and where
  to stop. Describe the action so the agent can still perform it if the
  skill is unavailable. Keep required record checks in the step's `records`, independent
  of the chosen skill and prompt.
- **Steps**: a new step needs an `id`, its `stage`, an `actor` (`lead`,
  `foreman`, `person`, or a role), what it `does`, its `skills`, and `next`
  (each outcome to a step id or `stop`; the last outcome is the success
  path, which must reach `stop`). Put it in the list where it runs, with no
  `"after"` key: saving works out its place, and the dry run's `written`
  shows it. A step is removed with `{"id": "<id>", "remove": true}`. The
  order of existing steps stays. The outcomes `approved` on `review` and
  `scenario-fixed` on `verify` are reserved: ending a step with one needs
  the Pair's approval at the current head, and the gate then skips
  `simplify`, `fix` and `recheck`.
- **Difficulty**: per step, `run` at low, mid and high (`always`, `never`,
  `if-not-trivial`, `if-complex`). `if-complex` uses the saved triage graph
  requirement. A task triaged to a pane runs `plan-check` whatever its rule. A stage whose steps all do not run is skipped.
- **Roles**: `mode` (`prompt` or `pane`), `step` (tiers above the lead's),
  `no_edit` (`true`: the agent edits no file, whatever its kind), and the
  fixed prompt for the role. `loop.py prompt` appends the step's approved
  `does` paragraph and its skills, then fills in `<task>`, `<repo>`, `<base>`,
  `<head>`, `<diff>`, `<task folder>`, `<skill>`, `<skills>`, `<full test
  command>` and `<trivial>`; write no other `<...>` in a prompt. A judging
  prompt must keep its `Verdict:` line, and each verdict word must be an
  outcome of the role's steps: the gate reads the last one in the answer that
  `launch.py --role` saves in the task folder. To have the verification
  session's answers on the pull request, set `post_answers` (below) instead
  of telling the agent to post. When a prompt still has the agent post its
  answer (a pull request comment), say that the final message is still the
  whole answer, ending with the plain `Verdict:` line. An agent told to post
  often ends with a note about the post instead, with the verdict inside a
  sentence, and the gate finds no verdict.
- **Answers on the pull request**: `"post_answers": true`, at the project's
  level, when the project's rules want the red team's and QA's answers on
  the pull request. The foreman posts each saved answer whole (`loop.py
  post`), and the merge gate counts a verdict only when its comment is
  there. So no agent posts another's answer, and an edited answer does not
  count. A check the project runs on comment bodies goes in the project gate
  as a `from_base` check ("4. Project gate").
- **Project gate** (step 4): save the chosen checks in `gate`, at the
  project's level.

## 7. Save and share

Show the validated draft and its scope. For each changed step, show what
it would do and which skill or command it would use. Show the full text of
new or edited prompts. Include changes to the checks and to when steps run.

Ask with AskUserQuestion, "Does this workflow match how you want tasks to run?"

- **Save this workflow** (recommended when the draft matches the person's
  choices). Save the shown draft to the selected scope.
- **Revise the draft**. Ask what to change, update the draft, and run the dry
  run again. Show the revised draft and ask for confirmation again.
- **Keep the current workflow**. Discard the draft and continue setup with
  the current settings.

After saving the accepted draft, show `loop.py show` again and one task's
loop with `loop.py render --project <repo> --task <N>
--difficulty mid --machine <label>`. For each skill it lists as missing:

- a person's skill that the machine lacks is installed with the bundle: offer
  `python3 <skill>/scripts/bundle.py push <label> --project <repo>`;
- a name found nowhere is a typo or a skill to write; say which.

Not every step fits at once. Show one table: each step, what it uses now,
where that comes from, its level, and its state. The state is bound, the
prompt, or open (a gap, or a question left for later). Use the approved
step prompt for an unmatched step and the general description when no
project prompt has been saved. Log the open steps, so the retro
comes back to them (`../skills/foreman-retro/SKILL.md`):

```bash
python3 <skill>/scripts/log.py add --project <repo> --event setup --text "<n> steps fitted, <m> open" \
  --data '{"open": ["<step>: <what is open>"]}'
```

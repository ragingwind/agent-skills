# Triage

Part of the `agent-foreman` skill (`../skills/agent-foreman/SKILL.md`); its words and rules apply here.

## Triage

Before starting the lead, read the issue, its GitHub labels and expected
scope. Use the project's `difficulty.importance_labels` and
`difficulty.approval_labels`. Critical or high importance, an approval
label, or high-impact work such as critical infrastructure or a database
change requires a pane and the person's plan approval. A task that scores
high also uses a pane. Use `--approval-reason` for risks the labels and
path patterns miss. Use `--plan-check` when the person only wants to approve
the plan. This opens a pane and adds the checkpoint while preserving the
measured difficulty and the project's merge policy. Use prompt
mode for other work when the launch settings permit unattended operations.
Delegate it through
pull request creation and the ready handoff. Resolve a failed issue lookup
before classifying it. Every issue item is triaged; a chore item has no
issue and skips triage (Brief passes `--chore`).

```bash
python3 <skill>/scripts/score.py estimate --project <repo> --issue <N> \
  [--paths <comma-separated paths>] [--lines <estimate>] [--files <estimate>] \
  [--bug] [--plan-check] [--approval-reason <reason>] [--complex] [--qa-timing <route>] [--qa-reason <reason>] \
  [--kind <kind>]
```

The output names the repository and issue. `loop.py render --triage`
refuses a file written for another issue or repository, and a file from
before this binding: run the estimate again for that issue.
Save the JSON as `triage.json` in the task folder and log a `triage` event
for every task with its importance, difficulty, matching labels, mode and
reason. When no priority label matches, record `normal`. Large estimates and `--complex` enable the
`implementation-graph` step under `plan`. Use `--complex` when work needs an
explicit dependency order even if the estimated diff is small.
Mark the task **trivial** only for docs or text only, a typo, or a rename
that changes no behavior: a trivial task skips the scenario steps.
Pass `--kind` for each kind of change the task makes (`score.py checks
--help` lists them; for example `ui` and `api-contract`). The triage records
the kinds, and the estimate prints `checks`: the check stages those kinds
need at the difficulty. Show the person the kinds, the difficulty and the
checks, and start the task once they confirm. The red team runs only when
the checks name `deep-review`, with its focus; QA only when they name
`user-scenario`, recording what each step shows of its evidence. Put the
other stages the checks name (such as `contract-check` or
`migration-check`) in task.md's done-when for the Lead. A task into an epic
branch leaves the stages its epic defers to the promotion: `loop.json` lists
them under `deferred`, and its loop and gate leave them out, so do not
`--skip` them. QA reports every
scenario step as passing and, for `screen` evidence, saves a screenshot of
each step; the merge gate's `verdict:qa` check refuses an answer without
them. Never tell QA to skip or reuse scenario steps: the gate counts only
steps QA ran and reported in that answer.

Before briefing the Lead, choose the Builder roles and Tester route.
For a project with `ops.qa` settings, load `agent-foreman:foreman-tester`
with the Skill tool in Claude Code or `$foreman-tester` in Codex. Follow
**Choose the route**. The saved loop's `qa` entry gives the
timing, reason and Tester profiles. Tell both teams which evidence they
must supply. Recheck the route whenever planning or the diff raises risk.

When build ends ("Evidence at every step"), and again when the pull request
exists, measure the real change in the lead's clone, on its machine:

```bash
python3 <skill>/scripts/remote.py <machine> --project <repo> --cwd <lead's clone> -- \
  python3 <bundle>/scripts/score.py diff --cwd <lead's clone> --base origin/<base> --previous <difficulty>
```

(`local`: run the `score.py` part there directly.) When the difficulty rises
or the change expands beyond a trivial edit, write `loop.json`,
`gate.json` and the brief's loop again (Brief) with the new difficulty and the
same `--lead`, keep the checks you added, record the new gate hash, and tell
the lead to read the brief's loop again. For a newly requested plan pause,
let the prompt run end, re-estimate with `--plan-check`, and use the measured
difficulty in the new brief. For newly discovered high risk, record the risk
with `--approval-reason` and rebrief at high. Continue in a pane in the same clone. Send it
back to plan for the person's approval before it resumes implementation.
If planning only uncovers a need for a graph, re-run the estimate with
`--complex` and keep the same approval route unless the risk also changed.
Rebrief the lead and start a new plan round with the updated loop.

# Evidence at every step

Part of the `agent-foreman` skill (`../skills/agent-foreman/SKILL.md`); its words and rules apply here.

**The foreman does not take an agent's word that a step is done. It takes
evidence from every agent at every step. It checks the evidence before the
task goes on.**

| Who | Evidence | How the foreman checks it |
| --- | --- | --- |
| The lead, at each step's end | The `--done` of its `end` line: what the step produced and where each record is (`plan.md: 4 rows, scenario.md: 6 steps`, `commits: W1 3f2a9c1, W2 8b1d0e4`). `status.py` refuses an `end` line without it | `gate.py record --step <step> --task-dir <task folder> --cwd <lead's clone>` checks the records required by the step |
| The pair, the red team, QA | Their answer, saved by `launch.py --role` at the commit they judged: each finding with its evidence, and a `Verdict:` | The gate's verdict checks, and `gate.py record` for their step |
| The lead before ready, and the foreman before merge | The gate | `gate.py run` |

When a step ends ("stage" under `manage/watch.md`):

1. Read the `end` line's evidence (`status.py read`, or the task folder's
   `status.jsonl`).
2. With the current bundle, `status.py note --event end` checks the records
   from the working clone before it saves the end line or prints the next
   step. Exit 6 names the missing evidence and keeps the step open. On
   resume or with an older bundle, use `gate.py record --step <step>
   --task-dir <folder> --cwd <lead's clone>` to check the recorded result.
3. When the evidence matches the task, log it
   (`log.py add --event evidence --task <task> --text "<step>: <the
   evidence>"`) and let the task go on. When the exit is 6, or the records
   do not match the evidence, ask the lead one question that names what is
   missing. When the lead cannot show it, send the lead back: "Go back to
   <step>: <what is missing>." Log the question or the send-back.
4. After `build`, measure the change in the lead's clone (`score.py diff`,
   `manage/triage.md`). When the difficulty rises or work previously marked
   trivial changes behavior, write the loop and the gate again.

## Plan check

**When the saved loop includes a plan checkpoint, the lead waits after plan.** This wait is
`plan-check`, the foreman's step, and the lead's stop report says `waiting`.
Start with `python3 <bundle>/scripts/loop.py summary --task-dir <task folder>`
for the plan's estimated lines, work items, and latest status. Open the full
`task.md`, `plan.md`, or `scenario.md` only when a scope, done-when, or approval
decision needs details not in the summary. Check
two things. First, every done-when of `task.md` has a work item and an
applicable test that would show it. Second, the plan stays inside the task's
scope. When the task requires an implementation graph, check its latest
round with `gate.py record --step implementation-graph --task-dir <task folder>`.
For a task with `triage.mode: pane`, give the person the plan, scope, reason for review and
any graph, and ask for approval of that round before recording `go`. Log
the person's decision with its round and evidence.

When the plan's estimated changed lines exceed the loop's `max_lines` and
the implementation graph splits the work into layers, record `go` for the
split. The bottom layer is this task's pull request. Add each higher layer
as its own work item that depends on the layer below (`work.py add
--depends-on <lower item> --evidence <plan.md>`); its pull request is based
on the layer below. Send the lead to build the bottom layer in the same
turn. Size alone is never a question for the person. Ask the person only when a layer changes an interface or a
behavior that needs the person's approval.

Then write the step's `end` line yourself. `<N>` is the round on the plan
step's `end` line:

```bash
python3 <skill>/scripts/status.py note --file <task folder>/status.jsonl --stage plan \
  --step plan-check --event end --outcome <go or back> --round <N> \
  --done "<what you checked, and what is missing for back>"
```

Send the lead one line: "Go on to build." or tell it what must change and
to start plan again with the next `--round`. Then log it. The lead can write the status file but not your
log, so you compare the two before the merge (`manage/merge.md`):

```bash
python3 <skill>/scripts/log.py add --project <repo> --event plan-check --task <task> \
  --data '{"round": <N>, "outcome": "<go or back>"}'
```

Your `--done` names files, counts and commits, as the lead's does. Do not
copy a program's output into it; name the file and the step or line that
holds the output. To correct the evidence of an `end` line, yours or the
lead's, write the line again with the same outcome and the corrected
`--done`. The last `end` line of a step counts.

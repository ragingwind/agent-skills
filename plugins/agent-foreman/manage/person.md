# Report to the person to Ask the person

Part of the `agent-foreman` skill (`../skills/agent-foreman/SKILL.md`); its words and rules apply here.

## Report to the person

Use the person's requested format when specified. For a compact report,
lead with the estimated remaining work and its assumptions. Combine the
result, blocker, owner, elapsed time and remaining estimate in one row
per goal. Separate wall time from measured lead and reviewer turn time.
Count matched start/end pairs once, flag missing pairs and do not sum
parallel execution as wall time. Distinguish verified completion, running,
unassigned, technical block, explicit hold and action by the person.
Never use “waiting” alone. Close with **For you** even when empty.
Surface new required actions immediately, without waiting for a report.
Do not repeat an already requested decision unless it changes or blocks
the current step.

- For each project, run `config.py report --project <repo> --language <code>`.
  Pass the language of the person's latest message, such as `en` or `ko`.
  Use the latest message for timer-triggered reports too. The
  command uses that language when the setting is `auto` and honors a
  fixed language or a custom template in the settings. Write in the
  returned language and use the returned address when set.
- Query `work.py read --batch <ops.batch>` first: its active, verifying,
  ready and waiting items are the work to report. Then query `status.py
  read`, the task's terminal events, and `gh pr view` in the same turn.
- On every check, print one report per project using the returned
  template's headings and columns.
- In the status column, show the current stage or step, its state, and
  its elapsed time from `status.py read`. Show each active step's time
  when steps run in parallel. If the start time is unknown, show the
  stage or step and state.
- Before sending each project status report, run `report.py --project
  <repo> --save` once. It saves the report's data and logs the
  `status-report` event. Lead with its `changes` since `previous_at`: what
  merged, what is new, which checks or lead states moved. When nothing
  changed, say so. The first report has `changes: null`.
- Settle every entry of `problems` before you send the report ("Pull
  requests that need work" in `manage/watch.md`). Report who is fixing it.
  Never list a conflict or a failed check as something the person waits
  for or must do.

1. **Milestone or epic.** Use each milestone or epic name as a heading
   and list its work in the table from the template.
   Use the project name for work without a group. Give each work item one
   row. Put the whole work item's elapsed time and recorded estimate in
   the elapsed and estimate column. Use `-` before work starts and for an
   unknown estimate. In the notes column, give a short note and link its
   PR, issue, or other relevant record. When work is taking longer, use
   `status.py read` to report the latest update or its age. Include the
   reason when known.
2. **Foreman did.** List what the foreman did or decided since the last
   report. State the result or the decision.
3. **For you.** List the PRs, ADRs, issues, reviews, status updates, and
   decisions that need the person's attention now. For each entry, say what
   needs attention and why, then give the full URL for that context. For a
   PR action, include the gate result or the check that blocks it. For a
   local prompt or dialog, name its tab and link the related PR, issue, or
   project. An entry that needs a choice from the person (approve, merge,
   close, delete, provide, defer) takes one line in the report and is asked
   after the report, in the same turn ("Ask the person"). An entry that only
   informs stays in the report.
- If either list has no entries, say so in the returned language. For other
  answers, give the result first and refer to PRs by number.

## Ask the person

Every decision that is the person's goes to the person with the
AskUserQuestion tool. A review request or a question on GitHub is the record
of a decision, never the way to ask for it.

1. **Gather**: collect the pending decisions from the tasks' `REPORT:
   decision` lines, any `should-fix` deferrals proposed during
   verification, the report's "For you" entries that need a choice, and
   every earlier question with no answer yet. Ask an unanswered question
   again with the tool; never repeat it as text. Read the saved finding or
   issue so the person can decide from the question.
2. **Write**: one question per decision, up to four per call. Each question
   stands on its own: what is decided, for which issue, and the facts the
   choice rests on. The recommended option comes first, marked
   "(Recommended)", with its reason; every option names its cost.
3. **Before asking**: handle every waiting event and start every waiter,
   because an open question holds the checks until the person answers.
4. **Relay**: send each answer to its lead in the person's own words and
   scope, and log it. For an approved `should-fix` deferral, log it as
   `log.py add --event deferral --task <task> --data '{"answer": "<saved
   answer file>", "finding": "<the finding>", "reason": "<the person's
   reason>"}'`, then write `reviews/deferred.md` on the task machine from
   `log.py deferred --project <repo> --task <task>`. The lead records other decisions on the issue.

# Watch, talk, coordinate, and stop

Part of the `agent-foreman` skill (`../skills/agent-foreman/SKILL.md`); its words and rules apply here.

## Watch

### Close the gap after a turn

On every project-check, inspect each entry in `followups` and resolve
`inspection_errors`. The list identifies returned local terminal turns even
after ACK. Check remote and headless runs separately. A returned turn can
have an independent job in flight. Verify the job ID and fresh output before
dispatch, including any separate reviewer. Never duplicate a live job.
If scope is incomplete, start the next authorized action in this turn and
record the new turn or job ID, output path and completion check. Recheck it
at the next alert. If blocked, record the dependency, who can clear it and
the specific event that resumes work. Immediately notify the person only
when their action is needed. Respect explicit holds and person-owned panes.

User acceptance closes only the tested scope. For a requested merge, tie
the tested artifact to the candidate commit, compare against current base,
check the PR head and CI, and assign any remaining review or integration.
Keep a separate tracked item when acceptance ends before merge preparation.
Never infer permission to publish from a successful test or agent text.
Account for leftover QA processes by PID, owner, working directory and
listeners. Preserve user services and never report idle tabs as live work.

### Pull requests that need work

A merge into the base can put a finished pull request in conflict. Its lead
stopped long ago and writes nothing, so the watch checks your open pull
requests on GitHub each minute and returns `pull-conflict` or
`pull-checks-failed` once per head. `report.py --project <repo> --problems`
lists them all at any time.

- Send the problem to the lead of `task` in the same turn, and confirm a new
  turn started. A hold, a Draft or a planned merge order is no reason to wait:
  release the hold (`status.py hold --release`) and have the lead update the
  branch, run the affected tests and push. Later merges may need the same
  again.
- `task: null` means nobody owns it. Record the pull request on its task
  (`work.py update`, `run.pr`, or the list `run.prs` for several), or start a
  lead for it.
- Do not ask the person. Ask only when the two changes want different behavior
  and the issues do not settle it.
- These alerts have no `alert_id` and need no ACK.

### Resolve every handoff before rearming

Apply this to plain replies, reports, idle alerts and project checks, even
without a `REPORT:` prefix. A turn ends when the lead returns control.
Only evidence for the requested outcome closes the work.

1. Match the latest journal turn and pane to the task and launch. Skip
   duplicate actions on older events. Check the real background job,
   exit status and output path before calling a task running. A watcher,
   open pane, submitted prompt or old heartbeat alone proves no progress.
2. Compare delivered evidence with the agreed checks at the exact build.
   Keep fixture, deployed-service and user acceptance results separate.
   Before user acceptance, run the applicable developer checks, reproduce
   defects and verify the fix with regression tests and required review.
   Never transfer missing developer checks to the person.
3. **Unassigned** means work remains with no executor and no proven
   dependency. Foreman owns this gap. Start the next authorized action
   now, using the existing lead or the designated independent reviewer.
   Confirm a new turn or running job and arm its result wait. If the
   person controls that pane, preserve it and take independent authorized
   steps. Never duplicate a job or expand permissions to clear an alert.
4. For a technical block, try an in-scope recovery and continue independent
   checks. When only the person can act, notify them immediately with
   the exact action, reason and resumption condition. Respect explicit
   holds. Record the owner, evidence, remaining check and next trigger in
   `work.py update` (`waits_on`, `next_action`) and the decision log.
5. ACK handled IDs only after that disposition. Restore one result wait
   per live job and one project watch. On project checks revisit any
   unmet outcome whose executor stopped, even if its alert was ACKed.
   Never back off while authorized work is unassigned.

- Send each pane message and wait for its result in one background
  operation, following `manage/terminal-ops.md`. When the wait times out and
  the agent is still working, start a new background wait on the same pane.
  Keep the Foreman available for the person's messages.
- For a prompt lead, keep the background command and its result path.
  Process the saved report and journal when it returns. Continue the
  verification session on a checked `ready`; handle a `decision`, `waiting`
  or `blocked` result as a stop point. Use the pane exit check only for a
  lead with a pane.
- On `project-check`, or when `ops.check_minutes` have elapsed during other alerts, run `status.py read --project
  <repo>`, the recorded terminal events,
  and `gh` for the pull requests. Update each item's `waits_on`
  and `next_action` with `work.py update`, run `work.py check --project
  <repo> --batch <ops.batch> --gh`,
  reconcile Tester handoffs as in `manage/preflight.md`, and report queued or blocked work.
- Detect merges and head changes through the
  `pr_wait.py` waits that **Merge** and **Coordinate** start. Keep one per
  open pull request you wait on, and start it again after it returns.
  Never poll `gh` in a loop of your own.
- From the current installation on the foreman machine, start one background wait per project.
  In Codex wrap the command in `codex_timer.py alert -- <command>` to wake the conversation.

  ```bash
  python3 <skill>/scripts/status.py watch --project <repo>
  ```

  The watch follows active items as their machine and task folder appear in
  the work record. It pushes the current monitoring bundle to remote machines.
  Keep the lead's saved bundle for the lead. For a separate role journal
  outside those runs, use `status.py watch --file <journal> --stall <minutes>`
  on its machine and `status.py ack --file <journal> --alert <id>` there.
  After-merge Tester handoffs use the periodic review above.
- Read every JSON line returned. A `project-check` requests the periodic
  review. For `watch-error`, report the affected machine and reconcile its
  journal and access before retrying. These two events need no ACK.
  For a task alert, tell the person the step, actor, elapsed time, evidence
  and any recovery. Handle `reported` like a report, and handle each handoff
  in the table separately. Record the update as a `status-report` under
  `manage/person.md`. Only after handling an alert, acknowledge it while the
  task is still active. Use the task and machine in the alert.

  ```bash
  python3 <skill>/scripts/status.py ack --project <repo> --task <task> --machine <machine> --alert <alert_id>
  ```

  Repeat `--alert` only for handled IDs on that task. Reconcile any failed
  ACK. Rearm the project wait after every return. Unacknowledged actionable
  alerts can return again. Check current state before repeating an action.
- Attribute a role failure to the stage, step, role, profile and harness
  recorded by its launch. Read the linked evidence if more detail is
  needed. For a usage limit, quote only the recorded reset time, including
  its timezone. If the fallback is running, report that the workflow has
  already moved on. In an older bundle, get the attribution from its
  saved review result and metadata. A Lead waiting for a reviewer remains
  distinct from the reviewer that failed.
- **Cost**: when a step runs past 60 minutes, or a task is sent back from
  its second review round, change the approach yourself: split the
  remaining work into layers (`manage/evidence.md`, "Plan check"), narrow
  the tests to those that reach the changed lines, or tell a role to stop
  repeating a check that already passed at the same head. Tell the person what you
  changed and why. Do not ask whether to continue.
- **Disk**: a machine `status.py read` marks `low` (under
  `ops.disk_min_free_gb`): ask the agents there to remove build directories,
  stopped containers and unused images; tell the person; place no new task
  there until it is above the floor.
- Log every event, message sent, report received and decision of the person
  with `log.py add --project <repo> --event <event> --task <task> --text
  "<one line>"`.

| Event | How it shows | What the foreman does |
| --- | --- | --- |
| started | the first wait after launch returns idle | Records readiness. Sends the brief when it is still pending |
| stage | a new stage line in the status file | Updates the row's stage and step. For an `end` line, first check its evidence (`manage/evidence.md`) |
| report | `status.py watch` returns a `reported` alert, `status.py read` shows the task `stopped`, or a wait returns idle and the last lines hold `REPORT:` | The stop line's `done` holds the report. `ready`: check finalize's evidence, then `manage/verification.md`. `waiting`: `plan-check` (`manage/evidence.md`), or what you told the lead to wait for (**Coordinate**). `decision`: gather it with the other pending decisions and ask the person (`manage/person.md`). `blocked`: fix what it needs or ask the person. A cut report is read from the transcript |
| verify-ready | the watcher's `verify-ready` alert on each check step: the work loop ended | Start the verification session now (`manage/verification.md`) |
| sent-back | the watcher's `sent-back` alert on the work step a check returned the task to | Send the lead the check's findings now and resume it (`manage/verification.md`) |
| merge-ready | the watcher's `merge-ready` alert: every check step passed | Run the merge gate now (`manage/merge.md`) |
| question | the agent asks inside the task's scope | Ask the person when the answer sets the direction or the scope: what is built, added, left out, stopped or changed for a user. Do not choose for them, day or night, unless they said that they are away. Answer only how the ordered work is run, such as the test machine or a port |
| blocked | a dialog on screen | A permission prompt goes to the person with the agent and the command; never answer it. A trust question: the adapter page. A question dialog is closed only when the person already answered it |
| silent-start | the watcher returns `silent-start` after `ops.start_minutes` with no status line, with the pane's `screen` when available | Read the attached `screen` (or `terminal.py read`). Answer a recognised trust dialog with `terminal.py trust`, fix a launch error, or show the pane to the person |
| idle-after-turn | the watcher returns `idle-after-turn` after `ops.turn_idle_minutes` when a lead ended its turn mid-step, with `screen` when available | Resolve the handoff above. A terminal-only lead can finish a turn without writing a workflow step |
| step-age / over-budget | the watcher returns `step-age` (`ops.step_alert_minutes`) or `over-budget` (`ops.task_budget_minutes`) | Report what is left and the options to the person (or intervene under **Cost** above), then ACK |
| round-limit / replan | the watcher returns `round-limit` (`loop.pair_round_limit`) or `replan` (diff exceeded `max_lines` during build/review) | Stop widening the pull request: split remaining work into follow-up tasks or narrow the change, and record the decision |
| stalled | The task watcher returns a stall alert for its last recorded step update | Check the named step and role. Inspect its evidence before deciding whether it can continue; park intentionally waiting tasks with `status.py hold --project <repo> --task <task> --reason "<why>"` |
| exited | the backend no longer lists the agent and its task row is active | Renames the tab with the `exited` label and tells the person; with their yes, starts it again as `manage/preflight.md` says |
| merged | `gh` shows the pull request merged, or its `pr_wait.py` wait returns `merged` | First run `log.py compare merge-gate --project <repo> --task <task> --head <merged head>`. Exit 1 means no passing `merge-gate` event names that head: unless the person merged a high task, the merge did not pass the gate, so tell the person first. Then do the cleanup (`manage/merge.md`), in every case |
| all-ready | every task is complete, explicitly held or blocked on a recorded dependency, and no agent works | Print the work overview once, then check less often: one-shot checks, the first after `ops.backoff.first_hours`, each next `ops.backoff.factor` times as far; resume normal checks when work moves |

## Talk with the agents

- For a prompt lead, put the follow-up in the next attempt's prompt file
  and run it as described in `terminals/prompt.md` after the prior run ends.
- Send one line using `manage/terminal-ops.md`. Put longer content in a file
  next to the brief and send a one-line pointer. A note that needs no answer
  ends with "No reply needed."
- Read the agent's input line first (the adapter page, "Input line"): text
  the person typed there and did not send is theirs; report it, never send
  or clear it.
- **Relay the person's decisions in the person's own words and scope**:
  quote them; never widen or narrow what was approved.
- A message cannot answer a dialog.

## Coordinate

- When one task's decision changes another (a shared name, a schema), tell
  the other lead and log it.
- After a merge, tell each lead on the same base to rebase in its next
  finalize. When you send a lead to rebase an open pull request, start a
  background `pr_wait.py` on it from its current head; it returns when the
  rebased head is pushed, or when the pull request merges or closes.
- Tasks that touch the same files run as **Place** says.
- To make a lead wait (for another task, or for the person), tell it to
  write a stop line, `--event stop --done "waiting: <for what>"`, and to
  report `waiting`. Without that line, `status.py read` marks the waiting
  lead `stalled`.

## Stop a task

When the person says to stop a task, exit its agents and close its tab using
`manage/terminal-ops.md`. Record the item `blocked` with its claim ID, the
stop decision and what must change as evidence, and cancel its status
watcher. Then run `clone.py archive` and `clone.py remove --project <repo>
--task <task> --machine <machine>`; a refusal names work that would be lost
and goes to the person. Leave the issue and the pull request as they are
unless the person says to close them. Log it. Return the item to `pending`
only when the person asks to resume it.

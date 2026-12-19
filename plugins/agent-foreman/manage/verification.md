# Verification session

Part of the `agent-foreman` skill (`../skills/agent-foreman/SKILL.md`); its words and rules apply here.

## Verification session

On `REPORT: ready`, check the claim first. Run the command in "Merge gate"
with the flag the lead used:

- With `tests_full_mode: qa-replay` in `loop.json`, the report gives a draft
  PR and a checked head. Run `--before-qa` and use the head and base in the
  request it writes to `<task folder>/full-tests/request.json`. If the report
  and request name different heads, reconcile the draft and confirm the
  current head before starting QA. Run only one QA attempt at a time for
  the task. Use the generated full-test command, which records QA's run
  under the machine's full-test lock.
  With a saved `qa.timing: before-merge` route, start QA while CI runs.
  The ready and merge gates still require passing CI.
- For other tasks, run `--before-ready`.

When the gate blocks, send the lead what it lists. When it passes and the task's
`loop.json` has no check steps, proceed to the merge gate. Otherwise read the free disk of
the task's machine (`status.py read`, `disk`). When it is `low`, free space
first, as for a `low` machine in "Watch", and start the roles after it is
above the floor. Start the steps in the task's `check` list in parallel. Use each entry's `stage` for `<stage>` and its `id` for `<step>`
when recording status. By default both steps belong to the `test` stage.
A role that runs on another machine records there: check its end in the
task folder on the machine it runs on, not only in this machine's
`status.py read`.
For a PR tested on Preview, load `foreman-tester` and follow **Test a pull
request** before starting the Tester. For `qa.timing: after-merge`, the saved
check steps contain only the pre-merge review roles. The Tester starts from
the staging handoff.

1. A clone at the lead's head, whose agent-instruction files come from the
   base: `clone.py make --project <repo> --task <task> --agent <role>-1
   --from <lead's clone> --ref <head SHA> --fresh --no-push --machine
   <machine> --instructions-from <base SHA>`. The base SHA is GitHub's: `gh
   pr view <N> --repo <repo> --json baseRefOid -q .baseRefOid`. So a change
   the lead made to `.claude/`, `CLAUDE.md` or `AGENTS.md` cannot steer the
   red team and QA. The gate's `tests-weakened` check names such a change.
   When a role runs on another machine than the lead (for example, low disk or
   missing KVM on the lead's machine), omit `--from` (so it clones from the
   project's checkout on `<machine>`) and add `--lead-machine <lead machine>`
   so `clone.py make` syncs the task folder to `<machine>` automatically.
   After the role ends, sync its review files and full-test logs back so the
   gate on the lead's machine sees the verdict:
   `clone.py sync-task --project <repo> --task <task> --from-machine <machine> --to-machine <lead machine> --only results`.
2. In that clone, start one harness background command per check. For a
   remote clone, prefix it with `remote.py <machine> --project <repo> --cwd
   <clone> --`.

   ```bash
   python3 <bundle>/scripts/loop.py run --step <step> --task-dir <task folder>
   ```

   The command writes the role prompt, records the start, tries profiles
   in the saved order on launch exit 5, and retries an interrupted answer
   with no mention of a verdict once. It records the checked outcome and
   returns JSON with the answer path and next step. Exit 0 includes a
   valid failing verdict. Run `python3 <bundle>/scripts/loop.py summary
   --task-dir <task folder>` first to see each role's latest verdict, open
   `must-fix` count and titles, and latest gate blockers; open a full review
   answer only when a decision or exception below needs its exact lines. A QA failure containing only script mismatches goes to
   Verify. Use `loop.py prompt` to inspect launch commands separately.
3. Exit 5 means no profile finished with a verdict. Exit 6 needs attention.
   Inspect the journal and saved answer before retrying. Free disk first
   for `fulltest.py: not run`. For an ambiguous QA answer, check whether
   only script mismatches caused the failure. If so, use `status.py note`
   to record the end with outcome `script` and the answer as evidence.
   For other unclear outcomes, ask the person. Never start a second run
   while the role is busy or repeat a completed handoff.
4. When `loop.json` has `"post_answers": true`, post the answer on the pull
   request, on the task's machine: `python3 <bundle>/scripts/loop.py post
   --step <step> --task-dir <task folder> --pr <N>`. It posts the saved
   answer whole, once. The merge gate counts the role's verdict only when
   that comment is there. On exit 1, tell the person what it printed.

Under the default review policy, ask the person about any proposed
Redteam `should-fix` deferral as described in "Defer a should-fix" in
`loop.md`. When the person approves, record the decision on the task
machine. If the deferrals cover all Redteam blockers and the pull request
head is unchanged, rerun the same Redteam agent on that head using the
steps above. Use the new verdict as evidence and keep any QA pass at
that head. Add approved deferrals that Redteam confirms are still open to
the same follow-up issue the lead uses for the pair.

When a ruling or a pull request defers scope to another issue, link that
issue to the task at once (`work.py link --id <that issue's item>
--depends-on <task> --evidence '<the ruling or PR>'`) and add the deferred
item to that issue's body, naming the task's issue or pull request. Until
then a claim could take the deferred work before the task merges.

When all enabled steps print `stop`, run the merge gate. For
`tests_full_mode: qa-replay`, first run the hashed gate with `--before-ready`
after posting QA's answer if required. If CI is still running, wait for the
checks on that head and rerun the gate. Check the deferred scope:
`gh pr view <N> --repo <repo> --json body -q .body | work.py followups
--project <repo> --id <task> --file - --gh`, and the same with the task
folder's `handoff.md`. Exit 1 lists a named issue that does not wait on the
task, with the `link` command that fixes it, or one whose body does not
name the deferred item: fix each before going on. Confirm the PR still has the checked
head with `gh pr view <N> --repo <repo> --json headRefOid,isDraft`, then run
`gh pr ready <N> --repo <repo>` and check its head again. If the head moved,
return the PR to draft and repeat the draft handoff for that head.

When a step sends the task back, copy the blocking findings with their evidence to
`<task folder>/reviews/findings-r<round>.md`. Under the default policy,
send Redteam `must-fix` findings, `should-fix` findings without approved
deferrals, and QA failures or mismatches that require another pass. For
older snapshots and custom checks, follow the saved prompts and outcomes.
Tell the lead which file to read, which step to return to, and the next
`--round`. When two checks name different steps, send the earlier one in
the build session. After the lead is ready again, start only the roles
whose verdict check remains blocked.
For a QA `script` return with an unchanged product head, send the Lead to
Verify (`loop.md`, "When the verification session finds something").
Rerun independent QA and check the PR head before accepting the result.

A `not run` full test because the disk was under the floor (`fulltest.py:
not run`) is not QA's finding: free space on the machine and start QA
again.

These go to the person instead, with the answer's lines: no verdict, an
`environment` mismatch, any other `not run` test (other than `no full test
command`), or a failure that also fails on the base. When the person says
to merge anyway, run the merge gate with `--skip verdict:<role>` for that
role only and log the person's words. When a lead waits on a must-fix
that stood at three heads (`reviews/rootcause-<role>-<id>.md`), ask the
person about it with the root cause, and add their decision to that file as
a `Person:` line.

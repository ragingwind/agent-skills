# Merge gate to Cleanup

Part of the `agent-foreman` skill (`../skills/agent-foreman/SKILL.md`); its words and rules apply here.

## Merge gate

Start with `python3 <bundle>/scripts/loop.py summary --task-dir <task folder>`
to check the latest verdicts, open `must-fix` count, and previous gate blockers;
read full review answers or logs only when a blocker or decision requires them.

When a review cites an approved deferral, run `log.py compare deferral
--project <repo> --task <task> --file -` with the task machine's
`reviews/deferred.md` on stdin before accepting the verdict. Exit 1 means
the file differs from your `deferral` events: write it again from `log.py
deferred` and tell the person.

Run the gate again, every check included, in the lead's clone on its
machine:

```bash
python3 <skill>/scripts/remote.py <machine> --project <repo> --cwd <lead's clone> -- \
  python3 <bundle>/scripts/gate.py run <task folder>/gate.json --pr <N> --cwd <lead's clone> \
  --task-dir <task folder> --sha <the gate hash in the work record>
```

(`local`: run it there directly.) Exit 6 lists what blocks; send it to the
lead, except in two cases. `gate-file` or `loop-file` blocked means the lead
changed a file it must not: tell the person, and merge nothing.

For staging QA, the merge gate runs the configured source suite in the clean
PR checkout. Tester later runs the scenario on the deployed version. For
pre-merge QA with `tests_full_mode: qa-replay`, the ready and merge gates reuse the
successful full-test log for the exact PR head, base and command. The
accepted QA answer must match the execution or a reuse recorded by that QA
attempt. QA runs the scenario as usual. The lead can write to the task
folder, so the log digest and QA linkage support reuse but provide no
independent proof. If evidence is missing or mismatched, return the PR
to draft and repeat the QA handoff. A new head requires new QA, except after
a clean rebase: with `--cwd`, QA's record carries to the new head when the
change is the same by `git patch-id` and the base commits gained since QA
touch none of the PR's files. The gate's evidence names both heads. Keep other still-valid role answers when only QA needs a retry.

In the default mode, the full tests run one at a time on a machine
(`scripts/fulltest.py`), so
the gate may wait for another task's run. When `command` blocks with
`fulltest.py: not run`, the disk is under the floor: free space on the
machine, as for a `low` machine in "Watch", and run the gate again. Do not
send it to the lead.

In the default mode, when the full tests (`command`) fail, find the failed tests in the log named
in the gate's evidence. Read it on the task's machine and rerun those tests
alone at the head in the lead's clone. Send repeat failures to the lead.
When the tests pass alone, tell the person
the test and both results. When the person says to merge anyway, run the
merge gate with `--skip command` and log the person's words. Do not run the
whole suite again yourself: each run is another full build on the machine's
disk.

When the task's loop has `plan-check`, run `log.py compare plan-check
--project <repo> --task <task> --file -` with the task folder's
`status.jsonl` on stdin before the merge. It passes when the last
`plan-check` `end` line there and your last `plan-check` event both say
`go` for the same round. Exit 1 means the lead went on to build without
your plan-check: tell the person, and merge nothing.

Exit 0: before you merge, log the pass: `log.py add --project <repo> --event
merge-gate --task <task> --data '{"head": "<head SHA>", "pass": true,
"gate_hash": "<the work record's hash>"}'`.
This log is yours, and the lead cannot write it. The lead can write the task
folder's `gates.jsonl`. A clean rebase after approval keeps eligible
review verdicts when the change is the same, also when only context lines
differ. The gate compares patches with `--cwd` and names the carried head in
the verdict evidence. Do not skip a role by hand for such a rebase. QA
replay also needs the gained base commits to leave the PR's files alone.

## Merge

For `qa.timing: after-merge`, load `foreman-tester` and follow **Save the
staging handoff** after the gate passes and before the PR is merged.

- **Low and mid**: merge as the project's memory says, once the gate
  passes.
- **High** (`person_approves_merge`): the person merges. Report the pull
  request ready with its gate result, then start one background wait on it
  from the head you reported:

  ```bash
  python3 <skill>/scripts/pr_wait.py --repo <repo> --pr <N> --head <head SHA>
  ```

  `merged` starts **Cleanup**. `closed` goes to the person. `head-changed`
  means the checked head is gone: return the PR to draft and run the
  verification session again for the new head.

## Merge queue

When several pull requests into one base branch pass and you merge them
(not **High**), merge them in one pass, one at a time. After each merge, for
the next pull request:

1. Rebase it on the new base: `gh pr update-branch <N> --repo <repo>
   --rebase`.
2. Wait for its CI on the new head in one background command: `gh pr checks
   <N> --repo <repo> --watch`.
3. Run the merge gate with `--cwd`. Review verdicts carry over by the clean
   rebase rule above.
4. Merge it when the gate passes, run its **Cleanup**, and go to the next.

After every merge, by you or the person, run `report.py --project <repo>
--problems` once GitHub has worked out the conflicts, and send each entry to
its lead at once (**Pull requests that need work** in `manage/watch.md`).

Do not return a pull request to its lead in the queue unless the rebase
conflicts or the gate blocks: then send the lead what blocks, and go on
with the next one.

## Cleanup

First record the item `done` with the merged PR URL and merge commit as
evidence (`work.py record --claim-id <its claim ID>`), or `verifying` for
after-merge QA ("Sequence issues from a work guide"); `clone.py` refuses to
archive an active item. The output has the same fields as `read`. Tell the
person which `ready` items depended on the merged one, and claim the next
ones up to `ops.batch`.

Then run `ops.after_merge` in order (`config.py show --project <repo>`): it
is the whole cleanup, and its last step logs the `cleanup` event that
`work.py check` looks for. Use **Terminal operations** for the agent and tab
steps. Write nothing into `memory.md` here; a finding that recurs goes to
the next **Retro**.

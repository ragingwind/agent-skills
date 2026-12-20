---
name: foreman-tester
description: >-
  Run Tester coordination for an agent-foreman task. Load it when Foreman
  chooses pre-merge or staging QA in triage, prepares Preview QA, or follows
  up on a merged PR in staging. Builder loads it to write the PR's How to
  test section.
---

# Assign Tester

Follow the section named by the calling workflow.

## Choose the route

When the project sets `ops.qa`, choose a route in Foreman's triage before
briefing the Lead. Use `score.py estimate --project <repo> --qa-timing
<before-merge|after-merge> --qa-reason <reason>` with the normal estimate
inputs. Save its output as `triage.json`. The brief and gate use the
route in the saved `loop.json`. The estimate requires an explicit after-merge
selection and checks the latest GitHub deployment status.

- **Before merge.** Use this for required pre-merge verification, human
  approval, or a target branch other than `main`. Builder fixes defects
  in the same PR. Foreman checks CI and the Tester verdict at the final
  PR head.
- **After merge.** Use this for eligible work targeting `main` after
  checking that the configured staging environment publishes the
  deployed SHA, URL and readiness. Tester owns only the scenario on the
  deployed build; Foreman runs the source suite at the merge gate. Keep pre-merge QA when the target
  or deployment cannot be verified.

When the plan or diff raises risk, rebrief and regenerate the gate
before merge. A task already committed to pre-merge QA keeps that route.

## Publish the handoff

The Lead writes one `scenario.md` in plan and fills its results in verify.
Publish the evidence once at the tested PR head. The PR body needs:

```markdown
## How to test

- Head: <full PR head SHA>
- Steps: <what to do on Preview or staging, including prerequisites>
- Expected: <what the Tester should observe>
- Evidence: <URL of the current run or manual-test record>
```

For a trivial change, explain why a user scenario does not apply and
state what was checked. Publish updated evidence if the PR head changes.
The merge gate checks the fields and head against GitHub.

## Test a pull request

Start the Tester when the checked PR head and handoff are ready. For a
Preview deployment, confirm its successful status, URL and exact PR head
using the project's deployment record. Run QA in the QA checkout at that
head with `python3 <bundle>/scripts/loop.py run --step <QA step> --task-dir
<task folder> --qa-preview <URL> <deployed SHA>` (reserve `loop.py prompt`
for inspecting launch commands; follow exit-code and retry handling in
`../../manage/verification.md`). QA uses the deployed service for the
scenario and the checkout for configured source tests. If Preview is
optional and unavailable, use the project's clean-checkout QA procedure. If
Preview is required, report that the test is blocked until a matching
deployment exists. The Tester returns its answer to Foreman; Foreman posts
the saved answer with `loop.py post` only when `loop.json` has
`"post_answers": true`. Rerun affected checks after fixes.

## Save the staging handoff

Before handing off a gate-passed PR to merge, write a handoff with
`log.py add --project <repo> --event tester-handoff --task <task>
--data <JSON>`. Include the PR number and URL, PR head, `How to test` text
and evidence URL, staging environment and eligible Tester profiles from
`loop.json`. Use `pr`, `pr_head`, and `environment` consistently on
the handoff, start and result so a later attempt is matched to its own PR
revision. Note that `pending-testers` ignores a `pr_head` already seen for
the same `(pr, environment)`, so if a PR reverts to a previously handed-off
SHA, reconcile against the PR's actual merged head on GitHub before
cleanup.

## Test a merged change

1. Run `log.py pending-testers --project <repo>`. For each unresolved handoff, verify the PR's merged state and merge SHA
   with GitHub.
   Match it to a successful deployment in the configured environment.
   Use a trusted record such as the GitHub deployment and its latest
   status. Confirm the live service runs that SHA. A later main deployment
   can cover multiple handoffs when each merge is an ancestor of the
   deployed commit. Record a blocker if the deployment cannot be verified.
2. Start one QA run for that deployment and handoff. Give every attempt—
   including a retry after `blocked` on the same `deployed_sha`—its own
   unique `result_path` stored outside the task folder (for example under
   the project state directory) so it survives Builder cleanup. Record a
   `tester-start` event with the PR, `pr_head`, merged SHA, `deployed_sha`,
   `environment`, URL and `result_path`. Check existing starts and results
   before resuming to avoid duplicate runs. Treat a tag on the same commit
   as a version label. A single Foreman owns this queue.
3. Write the Tester prompt (with the URL, deployed SHA, prerequisites, test
   account and PR procedure) to a per-attempt prompt file and run a
   separate prompt-mode agent with an eligible Tester profile from the
   handoff:

   ```bash
   python3 <bundle>/scripts/launch.py <eligible-profile> --print --no-edit \
     --prompt-file <attempt-prompt> --out <result_path>
   ```

   Do not pass `--role` for post-merge staging runs (it requires a task
   folder `reviews/` output path and a git checkout). The Tester exercises
   the deployed UI, CLI or API and records each expected and actual result.
   The Tester checks the deployment version again before accepting the run.
   Keep full source-checkout tests separate from deployed scenarios.
4. Record a `tester-result` event with the exact same `pr`, `pr_head`,
   `environment`, `deployed_sha`, and `result_path` as `tester-start`, plus
   links to evidence. Put **pass**, **fail** or **blocked** in `verdict`
   and recheck `log.py pending-testers --project <repo>` after the update.
   A blocked run stays in the queue (a retry needs a new unique
   `result_path`). On a product failure, the Foreman records the resulting
   issue in `issue_url` to complete the handoff. File the issue with the
   original PR, deployed SHA, reproducible steps and output. Builder makes
   a fix PR. Tester repeats the failing scenario on the deployed fix. Keep
   unresolved staging work in the status report after Builder cleanup.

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
using the project's deployment record. Pass the URL to `loop.py prompt
--step <QA step> --task-dir <task folder> --qa-preview <URL> <deployed SHA>` in the QA
checkout at that head. QA uses the deployed service for the scenario and
the checkout for configured source tests. If Preview is optional and
unavailable, use the project's clean-checkout QA procedure. If Preview
is required, report that the test is blocked until a matching deployment
exists. Post results on the PR and rerun affected checks after fixes.

## Save the staging handoff

Before handing off a gate-passed PR to merge, write a handoff with
`log.py add --project <repo> --event tester-handoff --task <task>
--data <JSON>`. Include the PR number and URL, PR head, `How to test` text
and evidence URL, staging environment and eligible Tester profiles from
`loop.json`. Use `pr`, `pr_head`, and `environment` consistently on
the handoff, start and result so a later attempt is matched to its own PR revision.

## Test a merged change

1. Run `log.py pending-testers --project <repo>`. For each unresolved handoff, verify the PR's merged state and merge SHA
   with GitHub.
   Match it to a successful deployment in the configured environment.
   Use a trusted record such as the GitHub deployment and its latest
   status. Confirm the live service runs that SHA. A later main deployment
   can cover multiple handoffs when each merge is an ancestor of the
   deployed commit. Record a blocker if the deployment cannot be verified.
2. Start one QA run for that deployment and handoff. Record a
   `tester-start` event with the PR, merged SHA, deployed SHA, environment,
   URL and result path. Put the deployed commit in `deployed_sha`.
   Check existing starts and results before resuming
   to avoid duplicate runs. Treat a tag on the same commit as a version
   label. A single Foreman owns this queue.
3. Give the Tester a prompt with the URL, deployed SHA, prerequisites,
   test account and PR procedure. Use a separate prompt-mode agent
   with `launch.py --print --no-edit`. The Tester exercises the deployed
   UI, CLI or API and records each expected and actual result. The Tester
   checks the deployment version again before accepting the run. Keep
   full source-checkout tests separate from deployed scenarios.
4. Record a `tester-result` event with the same identifiers and links
   to evidence. Put **pass**, **fail** or **blocked** in `verdict`.
   A blocked run stays in the queue. On a product failure, the Foreman
   records the resulting issue in `issue_url` to complete the handoff.
   File the issue with the original PR, deployed
   SHA, reproducible steps and output. Builder makes a fix PR. Tester
   repeats the failing scenario on the deployed fix. Keep unresolved
   staging work in the status report after Builder cleanup.

# Runbook for a Codex Foreman session

Path: `docs/codex-foreman.md`. This step list is Step 5 of the runbook skill.
Steps 6, 7, and 8 run after its last line.

## Scope

Implement [#54](https://github.com/ragingwind/agent-skills/issues/54) for a Codex
Foreman and local Codex leads, using the journal from #53. Keep Claude Foreman
and one-shot review and QA entry points. Herdr and Rex backend parity stays in
[#53](https://github.com/ragingwind/agent-skills/issues/53).

## Inputs

- The issue and the audit against main `c6a72f9`, with #53's journal at
  `b632be0`. The failed setup commands, zero recovered transcript turns, missing
  alias fallback, and null plan round are recorded in the issue.
- `SKILL.md`, `setup/`, `terminals/`, and the matching configuration,
  bundle, clone, launch, status, session and event scripts.
- Installed Codex CLI supports `exec --json` and `exec resume --json UUID`.
  The CLI emits a native thread ID and a terminal turn result. Use a named
  disposable Git checkout and isolated Foreman state for live checks.
- The base tree has no tracked GitHub Actions or other repository CI file.
  The root README gives `python3 -m unittest discover -s tests` and
  `claude plugin validate .` and `claude plugin validate --strict plugins/agent-foreman`.

## Required behavior

- A project opens a named, interactive Codex Foreman through a repository
  entry point. It can reopen only its own prior Codex conversation.
- Setup discovers Codex-native project and personal skills, shows the proposed
  stages and settings, offers revision, and writes after direct confirmation.
  Working locally with Codex requires neither Claude nor Herdr.
- Each local lead gets a separate checkout and a durable turn ID. A second
  turn uses the first one's native thread ID. A Foreman can reconnect to
  an existing turn without submitting it again.
- A wait returns the matching completion, decision, failure, or timeout
  without interval checks. A read-only observer can reconnect. The interactive
  Foreman keeps its own native confirmations, and a headless lead reports a
  decision to Foreman when it needs one.
- Plan end and handoff carry the active round. Existing status logs remain
  readable and one-shot role results keep their evidence format.

## Steps

1. Add targeted tests in `tests/test_codex_foreman.py` and existing launch and
   status tests. First reproduce the missing session, missing tool, and missing
   round assertions against the base.
2. In `scripts/config.py`, `scripts/loop.py`, and `scripts/bundle.py`, make
   machine discovery conditional on needing a remote. When Claude is
   unavailable, read explicitly referenced valid plugins from disk. Discover
   native skills beside compatible Claude settings and use the existing bundle
   copy rules. Propose distinct lead and reviewer models from the visible
   catalog reported by the installed Codex. Use the bundled sample if the
   catalog is unavailable. Initialize only after the user confirms,
   and preserve an existing mixed providers file. Accept linked worktrees in the
   machine probe and clone source. Continue to validate remote machine labels.
3. Extend `scripts/session.py` for explicit Codex controller identity and
   engine-specific saved state. Add the native launcher in
   `scripts/codex_foreman.py`. Install only the Foreman skill link in the
   target checkout and fail on an existing foreign path. Launch with an explicit
   Foreman marker, startup prompt and checkout. Record the native UUID at
   SessionStart and Stop in a dedicated per-checkout file. Reject malformed
   IDs and never select the last unrelated conversation. Introduce a Codex journal
   path in `terminals/codex.md` and dispatch to it before the Claude timer.
4. Use the same launcher adapter for a local lead's one-turn subprocess and
   exact `exec resume` continuation. Store live turn state in the task
   directory. The submitter takes the task lock and records a caller-generated
   turn UUID before starting a detached supervisor, which inherits the lock
   until the terminal event is written. The worker process inherits the lock
   across launch, so an interrupted supervisor cannot allow overlapping edits.
   Discard inherited controller identity before launching worker and review
   sessions. Repeating the UUID returns the original
   state and cannot send twice. With `launch.permission=auto`, use a workspace
   sandbox scoped to the lead checkout and task evidence, with automatic review
   for eligible approval requests. `bypass` explicitly disables tool approvals
   and sandboxing. With `default`, use the workspace sandbox and deny approval
   requests on a headless turn. A native SessionStart hook records the alias
   even if the worker is interrupted before a completed answer.
   Report decision and blocked from the lead's final REPORT and ask the user
   before submitting an answer. Headless turns do not park at approval dialogs.
   Report ordinary child errors immediately. Wait by replaying the journal and
   subscribing to its FIFO, using the requested UUID. On reconnect or at the
   caller's deadline, recheck the lock and replay the journal once to classify
   an abruptly killed supervisor as interrupted. A live supervisor with no
   terminal event gives timeout. Keep existing review and QA result formats.
5. Have `status.py note` fill an omitted round from the existing task evidence
   for that step or its incoming handoff. Preserve any explicit round. Check
   the latest attempt and reject known conflicting rounds without treating
   missing legacy data as a mismatch. Update the
   README and setup pages with the installed launcher command and copyable
   prompts.

## Smoke and scenarios

Run from the branch root. The integration test module drives the launcher and
workers with a temporary checkout, a fake CLI for failure cases and a named
live Codex profile when requested. The live scenario runs against the sandbox
only. It uses local test artifacts in its checkout and never opens a PR.

| Case | Run | Expect | Agent | Person |
| --- | --- | --- | --- | --- |
| Local setup | `PYTHONPATH=tests python3 -m unittest test_codex_foreman.Setup` | Native skill selected with no Claude or Herdr. Dry run leaves settings intact. Accepted save passes check. | `OK`. Native skill was available and `make -s test` was saved after the draft. | |
| Session and failures | `PYTHONPATH=tests python3 -m unittest test_codex_foreman.Worker test_codex_foreman.Controller` | Reject unknown UUID and overlapping work. Replay decision and failure. Report wait timeout. Recover the exact controller UUID. | `OK`. An abandoned turn remained interrupted while the next turn ran. | |
| Handoff | `PYTHONPATH=tests python3 -m unittest test_status test_gate.Record` | The plan round survives a stop, explicit retries and gate validation. | `OK`. The gate rejected an older approval after a second plan. | |
| Real Codex lead | `FOREMAN_LIVE_CODEX=1 PYTHONPATH=tests python3 -m unittest test_codex_foreman.Live` | Real lead takes two prompts with the same UUID, and a saved turn is readable after the caller exits. | `OK`. One session remembered `cedar`, wrote it to the task folder, and committed `smoke` in the lead clone. | |
| Real Codex controller | Follow [the interactive scenario](#interactive-scenario) in a disposable checkout with empty Foreman settings. | Revision stays unwritten until confirmation. A real lead reaches plan-check. The resumed controller reopens its own conversation and identifies the saved turn. | The settings files were absent until approval. The accepted `make -s test` passed two tests. The approved worker reached `plan-check` in round 1. `--resume` reopened the saved controller and inspected the completed turn. The journal contained one submission for task 43. | |

### Interactive scenario

From the branch root, create a fixture with a local Git origin.

```sh
audit_dir=$(mktemp -d)
mkdir -p "$audit_dir/remote/o"
git init --bare -b main "$audit_dir/remote/o/r.git"
cp -R fixture/repo "$audit_dir/stock"
git -C "$audit_dir/stock" init -b main
git -C "$audit_dir/stock" add -A
git -C "$audit_dir/stock" -c user.name=Fixture -c user.email=fixture@example.invalid commit -m fixture
git -C "$audit_dir/stock" remote add origin "$audit_dir/remote/o/r.git"
git -C "$audit_dir/stock" push -u origin main
export XDG_CONFIG_HOME="$audit_dir/config"
export XDG_STATE_HOME="$audit_dir/state"
export XDG_CACHE_HOME="$audit_dir/cache"
python3 plugins/agent-foreman/scripts/codex_foreman.py --cwd "$audit_dir/stock"
```

1. Trust the fixture checkout in the Codex window. Enter `Set up Agent Foreman
   for this checkout. Use o/r and its local Git origin. Show the proposed
   stages, skills, and full test command before saving.`
2. Enter `Revise the full test command to make -s test. Show the revised
   proposal before saving.` Both commands below must pass before approval.
   After the revised proposal, approve and run the tests. Check the saved
   project file with the second command block.

   ```sh
   test ! -e "$XDG_CONFIG_HOME/agent-foreman/providers.json"
   test ! -e "$XDG_STATE_HOME/agent-foreman/projects/o-r/project.json"
   ```

   ```sh
   python3 -m json.tool "$XDG_STATE_HOME/agent-foreman/projects/o-r/project.json"
   ```

3. Enter `Plan task 43 at high difficulty. Add an optional --min quantity
   filter to stock list. Stop at plan-check. Use a local Codex lead and this
   bare Git origin. The task has no GitHub issue or PR.` Approve the native
   shell prompt for this worker start if shown. Check that the turn, plan end
   and plan-check stop are recorded.

   ```sh
   cat "$XDG_STATE_HOME/agent-foreman/tasks/o-r/43/status.jsonl"
   ```

4. Exit Codex, then reopen the same controller. Check the prior task in the
   restored conversation and confirm its journal contains the original turn.

   ```sh
   python3 plugins/agent-foreman/scripts/codex_foreman.py --cwd "$audit_dir/stock" --resume
   ```

## Evidence

Run the full Python suite with native Codex enabled.

```text
FOREMAN_LIVE_CODEX=1 python3 -m unittest discover -s tests
Ran 346 tests in 129.378s

OK
```

The independent verifier reran the setup, controller, worker, status,
gate, clone, launch and session suites.

```text
Ran 102 tests in 34.650s

OK
```

```text
claude plugin validate .
✔ Validation passed
```

```text
claude plugin validate --strict plugins/agent-foreman
⚠ Found 1 plugin directory warning: ICON_MISSING
✔ Validation passed
```

The live fixture used a local Git origin. It exercised native worker approval,
plan evidence, and native session resume. GitHub PR operations and live
Herdr or Rex sessions were outside the fixture.

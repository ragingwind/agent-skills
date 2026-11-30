# Remove the default kit skills

**Path** `docs/remove-default-kit.md`.

The implementation and local verification are described below.

## Scope

Replace the skills shipped in `plugins/agent-foreman/kit/skills/` with
project-specific prompts for steps that lack a suitable project or personal
skill. Keep the existing stages, roles, transitions, and evidence checks.
The bundle still carries runtime files and selected external skills to agents.

## Inputs

- `setup/loop.md` discovers skills and gathers the person's choices.
  `setup/setup.md` describes validation and approval before save.
- `scripts/loop.py` snapshots the task loop and builds role prompts.
  `scripts/gate.py` currently selects record checks from kit names.
- `scripts/config.py` layers user and project settings over defaults.
  `scripts/bundle.py` packages the runtime and selected skills.
- Commit `14a641b` groups QA and Redteam review under `test`.
  The working tree also has pending setup, reporting, and review-skill edits.
  Review those changes before touching their files.
- No repository CI workflow was found in the tracked tree. The development
  commands are in the root README. The stock fixture workflow runs
  `make test` when copied into a sandbox repository.

## What must hold

- Setup offers a matching project skill or command first, then a matching
  personal skill. For an unmatched step, it drafts one short paragraph from
  the project's guides, commands, and confirmed settings.
- Setup shows the draft and its scope. A revision returns to review. The
  user can save the accepted draft or retain the current settings.
- Lead, pair, Redteam review, and QA receive the approved instructions
  when their step runs. Existing role constraints and verdict formats apply.
- The gate checks required artifacts and verdicts on steps with or without
  a bound skill. Missing or malformed evidence blocks the step.
- Existing skill bindings remain usable after upgrade. Resuming a task
  uses its saved instructions, gate files, and bundle.
- Saving user settings keeps the legacy bindings of unchanged steps
  available to older projects. Saving a project preserves explicitly
  stored bindings, including an empty list. Rebriefing uses the models
  available in the task's saved bundle.

## Steps

### 1. Move evidence requirements onto the steps

**Do.** In `defaults.json` and `scripts/loop.py`, declare the record checks
each step requires and include them in the task's `loop.json`. Reuse the
existing validators in `scripts/gate.py`. Preserve the current checks for
plans, scenarios, commits, focused tests, smoke tests, handoffs, and role
verdicts. Reject unknown record check names. Read the old kit references
when a saved snapshot lacks explicit record checks. Exercise each artifact
check with valid evidence and again with that artifact removed or malformed.

**Done when.** A valid completion note alone fails a plan step with missing
artifacts. An older task snapshot yields the same record checks as before.

### 2. Draft and deliver project-specific instructions

**Do.** Extend `setup/loop.md` to use the discovered project guides and
confirmed test commands when drafting an unmatched step's short prompt.
Save project-derived text at the project scope. Reuse the existing `does`
field and the preview, revise, or save flow.
Use the bound skill when one fits. The default step descriptions must work
as plain instructions before a project adopts a customized prompt. When an
optional skill disappears on the task machine, report it and use the
approved step prompt or the default description. Preserve the error for
explicitly required bundle skills.

Move the record formats that gate checks require into the lead guide and
applicable role instructions. Address each step's instructions to its actor.
Keep commands that start the reviewer or QA in the caller's guide. Carry the
step text in the lead brief and in the role prompt built by
`scripts/loop.py`. Keep the review and recheck diff ranges, verdict format,
and role permissions. Verify delivery by running the emitted launch command
against fake Claude Code and Codex executables and comparing the text they
receive.

**Done when.** The same approved text reaches the lead and the relevant
review or test agent through the normal Claude Code and Codex launch paths.
A draft the person rejects leaves the saved settings intact.

### 3. Preserve saved configurations and running tasks

**Do.** In `scripts/config.py`, map legacy kit overrides to the steps that
used them before removing the default kit references. Resolve their scope
through the existing defaults, user, and project layers. Show the proposed
mapping in setup before saving. Keep explicit overrides, including empty
skill lists. Flag a binding whose original target cannot be determined.
On resume, use the task's saved loop and the bundle path recorded in its
brief. Keep the preceding release and its settings available during rollout.
Run legacy tasks that need a revised brief on that release. They have saved
definitions for enabled steps only, and their bundle expects the legacy
record format.

For new tasks, capture approved definitions for steps that may become
enabled later. Use those definitions when rebuilding a brief for a
difficulty or lead-profile change. Regenerate the gate and record its new
hash through the existing rebrief procedure.

**Done when.** A project override still beats a user override after upgrade.
An old task resumes with its existing bundle and can be rebriefed on the
preceding release. A new task uses its captured instructions when a
difficulty or profile change enables another step.

### 4. Remove the shipped kit and update the docs

**Do.** Remove the kit files and their automatic inclusion in
`scripts/bundle.py` after the replacement paths work. Keep the existing
adapter bundle name for selected external skills. Update the setup guides,
lead guide, README, architecture docs, and fixture expectations. Review the
pending edits in the kit review and simplify skills before deleting those
files. Carry forward the relevant behavior in the new prompts or step
requirements.

**Done when.** A fresh bundle contains the runtime and any selected external
skills. No default action loads a deleted kit file.

## Smoke test

Run from the repository root after extending the local CLI test to cover a
project with an unmatched step. The test harness uses temporary settings.

```sh
PYTHONPATH=tests python3 -m unittest test_loop.Cli.test_render_local_machine
```

Assert that `loop.py render --json` exits zero. The unmatched step carries
its approved text and record checks. A matched step carries its skill
reference. Neither step lists a shipped kit skill.

## Scenario tests

Run these commands from the repository root after extending the existing
tests. Use Python 3.11 or newer for the tests. For interactive setup, use
the GitHub sandbox procedure in `fixture/README.md`. Run it in a disposable
environment because the fixture uses fixed task and clone paths under the
home directory. From the checkout under test, set
`plugin_dir="$PWD/plugins/agent-foreman"`. Take `sandbox_repo` and the issue
number for task 1 from the sandbox creation output. In the sandbox clone,
run `claude --plugin-dir "$plugin_dir" --agent agent-foreman`. Use a project
with at least one unmatched step. Compare
`python3 "$plugin_dir/scripts/config.py" show --project "$sandbox_repo" | jq -S .loop`
before approval, after decline, and after save. The scripted fixture omits
interactive setup.

| # | Run | Expect | Agent | Person |
| --- | --- | --- | --- | --- |
| 1 | `python3 -m unittest discover -s tests -p test_e2e_projects.py` | Project and personal skills remain bound across the fixture projects. | `OK`, included in the independent suite below. | |
| 2 | `PYTHONPATH=tests python3 -m unittest test_loop.Prompt test_adapters test_launch` | Both test adapters deliver the approved step text and the expected verdict format. | `OK`, including the emitted QA launch against both fake clients. | |
| 3 | `PYTHONPATH=tests python3 -m unittest test_gate.Record test_gate.RoleChecks test_loop.Cli test_walk` | Complete records pass. Missing records and stale verdicts block. Rebriefing uses saved settings after the project changes. | `OK`. The old release and saved bundle also regenerated a legacy brief and gate in a temporary checkout. | |
| 4 | `PYTHONPATH=tests python3 -m unittest test_config.Levels test_config.Save test_config.SaveAStep test_bundle` | Project bindings take precedence. A dry run leaves settings intact. An optional missing skill falls back to instructions. A required missing skill blocks. | `OK`. Added cases for editing a different user binding, preserving an explicit empty project binding, and removing a custom step. | |
| 5 | In the sandbox, enter `/agent-foreman setup` in the foreman session. Revise a proposed prompt once, then keep the current workflow. Repeat and save the revision. | The first run leaves the saved loop unchanged. The second asks again and saves the revised text only after acceptance. | Unrun. The isolated Claude API call returned HTTP 429. | |
| 6 | In the same isolated sandbox, give the foreman the issue number for task 1. Use the approved prompts for unmatched steps. | The lead produces the required records. Both verification roles return verdicts, and the gate accepts the completed records. | Unrun. The isolated Claude API call returned HTTP 429. | |

## Evidence

On Python 3.12.8, the independent grouped run of smoke, role, gate, config,
bundle and fixture tests returned `Ran 114 tests in 35.681s` and `OK`.
The remaining migration findings were reproduced and covered by targeted
tests before the final local suite.

```text
# Python 3.12.8 unittest discovery, excluding ModelLists
Ran 323 tests in 79.401s
OK

# PYTHONPATH=tests /opt/homebrew/bin/python3.13 -m unittest test_config.ModelLists
Ran 2 tests in 5.319s
OK

# Final independent rerun of the three migration regressions
Ran 3 tests in 0.016s
OK
```

The two ModelLists tests were run separately because they bind a loopback
HTTP server. There was no pull request or repository CI workflow to check.

```text
# claude plugin validate .
✔ Validation passed
```

```text
# claude plugin validate --strict plugins/agent-foreman
⚠ Found 1 plugin directory warning: icon
✔ Validation passed
```

```text
Old bundle and current gate both accepted legacy records.
Pinned release rendered plan-check at high difficulty and regenerated the gate.
```

```text
# claude -p with an isolated synthetic setup prompt
api_error_status: 429
api_error: usage_limit_reached
```

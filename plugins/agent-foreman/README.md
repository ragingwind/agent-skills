# agent-foreman

> A coordinating agent for coding tasks, using your project's tools and workflow.

During setup, the foreman suggests which project or personal skills, commands, and workflows fit each step. For each task, it follows the workflow you confirmed, tracks progress, and asks you when it needs a decision.

## Install

Have Python 3.11+, Git, curl, and the CLI you want to use. Run the installer in
a terminal and select Codex, Claude Code, or Antigravity (`agy`).

```sh
curl -fsSL https://raw.githubusercontent.com/ragingwind/agent-skills/main/plugins/agent-foreman/scripts/install.sh | sh
```

The installer creates both launchers for each selected CLI in `~/.local/bin/`. For unattended
installs, use `sh -s -- --harness codex`, `sh -s -- --harness claude`, or
`sh -s -- --harness antigravity` at the end of the command. Repeat `--harness`
to install more than one.

## Start the foreman

From your project checkout, choose a launcher. If `~/.local/bin` is outside
your `PATH`, use the full path printed by the installer.

**Skip tool approvals for the Foreman session**

- `foreman-codex` uses `--yolo`, which also disables the Codex sandbox.
- `foreman-claude` and `foreman-antigravity` use `--dangerously-skip-permissions`.

**Use the CLI's automatic approval mode**

- `foreman-codex-auto` uses `--approve-for-me` with the workspace sandbox.
- `foreman-claude-auto` uses `--permission-mode auto`.
- `foreman-antigravity-auto` uses `--mode auto`.

Both launchers forward options to their CLI. Use `/resume` to reopen a
conversation in Codex or Antigravity. Codex may ask you to trust a new checkout.

Leads and reviewers use `launch.permission` from your Foreman settings. It
defaults to `auto`. Set it to `bypass` to skip worker approvals as well.

### Claude Code marketplace

You can also install the Foreman plugin directly in Claude Code.

```text
/plugin marketplace add ragingwind/agent-skills
/plugin install agent-foreman@ragingwind-agent-skills
```

From your project checkout, start the agent with `claude --agent agent-foreman`.

## Setup

The first time you use the foreman with a project, enter this prompt in the foreman session.

```text
/agent-foreman setup
```

In Codex or Antigravity, use this prompt.

```text
Set up Agent Foreman for this checkout. Show me the proposed stages, skills, and full test command before saving.
```

The foreman reads your project guides, skills, and test commands. You confirm the models, machines, and full test command, then review the proposed workflow. You can save it, ask the foreman to revise it, or keep your current settings.

```text
Use our review skill for code review. For verification, draft a short prompt using the test commands in our project guide. Show me the workflow before saving.
```

Interactive leads use Herdr by default. During setup you can select Rex for the whole project or for individual machines. For each remote Rex machine, provide its Rex server and the SSH host that holds its checkout and task files. See [terminal settings](setup/project.md#interactive-terminal).

```text
Use Rex for interactive leads. Our builder uses Rex server rex-builder and SSH host builder-ssh. Show me the project settings before saving.
```

After setup, you can ask the Foreman to plan a task and pause for you.

```text
Plan issue #42. Stop at plan-check and show me the plan before implementation.
```

To choose where a Codex lead runs, name the machine in your request.

```text
Use the local machine. Open a separate tab for the Codex lead, plan issue #42, and stop at plan-check.
```

### Default task stages

| Stage | Owner | Result |
| --- | --- | --- |
| Triage | Foreman | Before assigning the task, chooses roles, approvals, and where the source tests and Tester scenario will run. |
| Plan | Lead | Work breakdown and test scenario. Complex tasks include a dependency graph. |
| Build | Lead | Implementation, related tests, and commits. |
| Verify | Lead | Records the checks that exercise the change. Nontrivial work includes a smoke test and scenario evidence. |
| Review | Pair reviewer and Lead | A clean approval goes to Finalize. Open findings or further edits require a recheck. |
| Finalize | Lead | A pull request with **How to test**, expected results, and links to evidence. |
| Test | Redteam reviewer and Tester | Redteam checks the PR. Tester independently runs the user scenario on the selected version. |

Setup matches skills to each step's job. Foreman writes a short instruction
when no skill fits.

### Default task flow by role

```text
Foreman   Register → triage → brief the Lead
── plan. Lead defines the work and scenario
── build. Lead implements, tests, and commits
── verify. Lead records the test evidence
── review. Pair approves → finalize; open findings or edits → Lead fixes → Pair rechecks
── finalize. Lead opens the PR and publishes How to test
── test. Redteam reviewer checks the PR
   Before merge   Tester checks the PR version → fix and retest on the same PR → CI and merge
   After merge    CI and merge → staging deployment → Tester checks the deployed version
                  A defect opens an issue → a new fix PR → Tester verifies the fix
```

By default, QA tests the PR. Configuring Tester routing also makes the
PR's **How to test** handoff a gate requirement. For compatible pre-merge
workflows, setup offers one independent full-suite run whose result the
gates reuse. Outstanding staging handoffs stay in the project log after
Builder cleanup.

```text
During triage, choose whether Tester should check the PR before merge or
the deployed main commit after merge. Show the route and its reason in
the brief. Put the test steps and expected results in the pull request.
```

[Set up Tester routing](setup/loop.md#tester-routing) · [Tester skill](skills/foreman-tester/SKILL.md)

## Run a task

Give the foreman an issue in the same session (replace `#42` with yours).

```text
Work on issue #42 in this repository.
```

The foreman records what will count as done, assesses the issue, and starts a lead in a separate clone. Prompt-mode leads carry the approved work through pull request creation. When tasks touch the same files, the foreman coordinates their order.

### Run issues from a work guide

Give the foreman the guide and the milestones to prioritize. It records
the issue dependencies and starts eligible issues, up to the project's
`ops.batch` at once. An issue is finished when it meets the guide's
completion criteria.

When an issue's pull request merges, the foreman records the issue as done
and tells you which issues can now start. When work shows a new dependency,
such as scope deferred to another issue, the foreman adds it to the
project's work record, where every task and its dependencies are kept.

```text
Follow our work guide. Prioritize M5 Observability and Monitoring and
M7 External channels. Map the remaining issue dependencies, then assign
and finish eligible issues.
```

See [how Foreman sequences issues](manage/work-guide.md).

### Check progress

The foreman's report shows the current stage, the pull request, and any decision it needs from you. You can ask for it while agents are working.

```text
What stage is issue #42 in? Does it need anything from me?
```

### Inspect the project workflow

Use `/agent-foreman:foreman-config` (or `/agent-foreman config`) to see each stage's work, assigned skills or
prompts, and expected results. Use `/agent-foreman config plan` to see
triage and when the implementation graph runs. Use `/agent-foreman config
prompt redteam-review` for a step's prompt template.

### Included skills

Agent Foreman ships as modular skills under `skills/`:

- `agent-foreman`: Main coordinator for running, watching, and merging tasks.
- `foreman-setup`: First-time setup and targeted setting updates (`/agent-foreman:foreman-setup`).
- `foreman-config`: Read-only workflow, stage, and prompt report (`/agent-foreman:foreman-config`).
- `foreman-tester`: Pre-merge, Preview, and Staging QA coordination (`/agent-foreman:foreman-tester`).
- `foreman-retro`: Retrospective facts, token usage, and rule replay (`/agent-foreman:foreman-retro`).
- `foreman-error`: Structured error reporting for unexpected failures (`/agent-foreman:foreman-error`).
- `foreman-assay`: Live verification probes, harness capability checks, policy validation, and rollback (`/agent-foreman:foreman-assay`).

## Documentation

- [Assay — independent verification & control core](skills/foreman-assay/ASSAY.md)
- [Configure stages and skills](setup/loop.md), [machine setup](setup/project.md), and [permissions](setup/other.md)
- [Stages and retry rules](ARCHITECTURE.md#6-loops) and [status reports](ARCHITECTURE.md#9-reporting)
- [Terminal command layer and Herdr and Rex commands](ARCHITECTURE.md#terminal-command-layer)

<details>
<summary>Update or uninstall</summary>

To update, run `claude plugin update agent-foreman@ragingwind-agent-skills` and restart Claude Code.

To uninstall, run `claude plugin uninstall agent-foreman@ragingwind-agent-skills`.
Configuration, task records, and cached files stay on the machines that used them.

</details>

## License

[MIT](../../LICENSE).

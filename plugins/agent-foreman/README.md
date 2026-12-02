# agent-foreman

> A coordinating agent for coding tasks, using your project's tools and workflow.

During setup, the foreman suggests which project or personal skills, commands, and workflows fit each step. For each task, it follows the workflow you confirmed, tracks progress, and asks you when it needs a decision.

## Install

Have Python 3, Git, curl, and the CLI you want to use. Run the installer in
a terminal and choose Codex, Claude Code, or both.

```sh
curl -fsSL https://raw.githubusercontent.com/ragingwind/agent-skills/main/plugins/agent-foreman/scripts/install.sh | sh
```

The installer creates the selected wrapper commands in `~/.local/bin/`
(`codex-foreman` or `claude-foreman`). For unattended installs, replace
`sh` with `sh -s -- --harness codex` or `sh -s -- --harness claude`.
To install both, use `sh -s -- --harness codex --harness claude`.

## Start the foreman

From your project checkout, run the command for your harness. If `~/.local/bin` is outside your `PATH`, use the full path printed by the installer.

**Codex**

```sh
codex-foreman
```

`codex-foreman` loads `$agent-foreman` with `--yolo`, which disables approval prompts and sandboxing. Pass Codex options directly, such as `codex-foreman -C "$PWD"`. On first launch, Codex may ask you to trust the checkout. Use `/resume` to reopen a conversation.
Run `codex-foreman` from a Herdr pane to coordinate leads. Foreman opens a task tab when the plan needs your approval. Other leads run in prompt mode and return their result.

**Claude Code**

```sh
claude-foreman
```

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

In Codex, use this prompt.

```text
Set up Agent Foreman for this checkout. Show me the proposed stages, skills, and full test command before saving.
```

The foreman reads your project guides, skills, and test commands. You confirm the models, machines, and full test command, then review the proposed workflow. You can save it, ask the foreman to revise it, or keep your current settings.

```text
Use our review skill for code review. For verification, draft a short prompt using the test commands in our project guide. Show me the workflow before saving.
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

A **stage** groups related steps under one name in status reports. Setup shows who performs each step and suggests matching skills or commands from your project and your own collection. When nothing fits, the foreman drafts a short prompt using your project guides and confirmed commands. The step's required evidence stays the same.

The **foreman** starts a **lead agent** in its own clone and checks the evidence it submits. When the pull request is ready, the foreman starts the verification steps enabled for that task.

- **`plan`** — The **foreman** checks the issue labels and scope, records its importance, and selects how to run the lead. The **lead** writes the work items and a user scenario. Large or complex tasks also get a dependency graph. When your approval is required, the lead waits before building.
- **`build`** — The **lead** implements, tests, and commits each work item.
- **`verify`** — The **lead** runs focused tests and a smoke test, then tries the user scenario in a fresh clone.
- **Code review** (`review`) — The **lead** asks the **pair reviewer**, “Is the code correct?” The lead fixes any problems, and the reviewer checks the fixes.
- **`finalize`** — The **lead** rebases and opens a draft pull request. When the checks pass, the lead marks it ready and tells the foreman.
- **`test`** — By default, the **foreman** starts a reviewer and a QA agent in parallel. Both report back to the foreman.
  - **Redteam review.** The reviewer looks for cases where the finished change fails to meet the issue's requirements.
  - **QA** runs the configured test suite and repeats the user scenario when present.

For trivial changes such as typo fixes, the lead skips pair review and the user scenario. If verification finds a defect, the foreman sends the findings to the lead. If work needs your decision, the foreman asks you.

During setup you can regroup steps into stages and choose when each step runs. To run Redteam review only for high-difficulty tasks, tell the foreman.

```text
Run QA on every task. Run Redteam review only on high-difficulty tasks.
```

The foreman saves the workflow you confirm and uses it when you assign a task.

### Default task flow by role

```text
  User             Foreman              Lead         Pair reviewer   Redteam reviewer      QA
    │ Delegate issue  │                   │                │                 │              │
    ├────────────────▶│                   │                │                 │              │
   Foreman records importance and chooses a pane or prompt mode before starting the lead.
    │                 │    Start lead     │                │                 │              │
    │                 ├──────────────────▶│                │                 │              │
   Foreman checks progress and evidence as the lead works.
── plan. Lead breaks down the task and writes a user scenario ───────────────────────────────
   Lead adds an implementation graph for large or complex tasks.
   When your plan approval is required
    │                 │    Submit plan    │                │                 │              │
    │                 │◀┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┤                │                 │              │
    │◀┄┄ Plan approval ┤                   │                │                 │              │
    ├┄┄ Decision ┄┄┄┄▶│    Relay decision │                │                 │              │
    │                 ├┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄▶│                │                 │              │
── build. Lead implements, tests, and commits ───────────────────────────────────────────────
── verify. Lead runs focused tests and tries the user scenario ──────────────────────────────
── review. Lead requests a pair review when enabled ─────────────────────────────────────────
    │                 │                   │  Review diff   │                 │              │
    │                 │                   ├───────────────▶│                 │              │
    │                 │                   │    Findings    │                 │              │
    │                 │                   │◀┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┤                 │              │
   Lead fixes the findings and asks the same reviewer to recheck.
    │                 │                   │ Recheck fixes  │                 │              │
    │                 │                   ├───────────────▶│                 │              │
    │                 │                   │    Verdict     │                 │              │
    │                 │                   │◀┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┤                 │              │
── finalize. Lead prepares the pull request and runs the required checks ────────────────────
    │                 │     PR ready      │                │                 │              │
    │                 │◀┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┤                │                 │              │
── test. Foreman checks readiness and starts the enabled checks in parallel ─────────────────
    │                 │          Check the change against the issue          │              │
    │                 ├───────────────────┼────────────────┼────────────────▶│              │
    │                 │                    Run tests and the user scenario   │              │
    │                 ├───────────────────┼────────────────┼─────────────────┼─────────────▶│
    │                 │             Review findings and verdict              │              │
    │                 │◀┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┤              │
    │                 │                   │  Test results and verdict        │              │
    │                 │◀┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┼┄┄┄┄┄┄┄┄┄┄┄┄┄┄┤
── Result ───────────────────────────────────────────────────────────────────────────────────
   If changes are needed
    │                 │   Send findings   │                │                 │              │
    │                 ├──────────────────▶│                │                 │              │
    │  Report status  │                   │                │                 │              │
    │◀┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┤                   │                │                 │              │
```

## Run a task

Give the foreman an issue in the same session (replace `#42` with yours).

```text
Work on issue #42 in this repository.
```

The foreman records what will count as done, assesses the issue, and starts a lead in a separate clone. Prompt-mode leads carry the approved work through pull request creation. When tasks touch the same files, the foreman coordinates their order.

### Run issues from a work guide

Give the foreman the guide and the milestones to prioritize. It records
the issue dependencies and starts one eligible issue at a time. It moves
on when the issue meets the guide's completion criteria.

```text
Follow our work guide. Prioritize M5 Observability and Monitoring and
M7 External channels. Map the remaining issue dependencies, then assign
and finish eligible issues one at a time.
```

See [how Foreman sequences issues](SKILL.md#sequence-issues-from-a-work-guide).

### Check progress

The foreman's report shows the current stage, the pull request, and any decision it needs from you. You can ask for it while agents are working.

```text
What stage is issue #42 in? Does it need anything from me?
```

### Inspect the project workflow

Use `/agent-foreman config` to see each stage's work, assigned skills or
prompts, and expected results. Use `/agent-foreman config plan` to see
triage and when the implementation graph runs. Use `/agent-foreman config
prompt redteam-review` for a step's prompt template.

## Documentation

- [Configure stages and skills](setup/loop.md), [machine setup](setup/project.md), and [permissions](setup/other.md)
- [Stages and retry rules](ARCHITECTURE.md#6-loops) and [status reports](ARCHITECTURE.md#9-reporting)
- [Terminal command layer and Herdr/Rex backend status](ARCHITECTURE.md#terminal-command-layer)

<details>
<summary>Update or uninstall</summary>

To update, run `claude plugin update agent-foreman@ragingwind-agent-skills` and restart Claude Code.

To uninstall, run `claude plugin uninstall agent-foreman@ragingwind-agent-skills`.
Configuration, task records, and cached files stay on the machines that used them.

</details>

## License

[MIT](../../LICENSE).

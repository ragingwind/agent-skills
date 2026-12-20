---
name: foreman-config
description: Show an Agent Foreman project's saved workflow, including what each stage does, the skills or prompts it uses, and its expected results. Use for config reports, a single stage, or a step's prompt template.
---

# Foreman configuration report

Report the workflow a new task would use. Use read-only queries and stop
after showing the report. Setup and task execution have their own entry
points in [Setup](../foreman-setup/SKILL.md) and [Agent Foreman](../agent-foreman/SKILL.md).

## Read the effective settings

1. Use the project named in the request, or resolve the repository of the
   current project checkout. Show its `owner/repo`. Find the saved project
   file with `config.py paths --project <repo>`. If it is absent, label
   the report a preview of the user and bundled settings.
2. Run `config.py show --project <repo>` and use its effective `work` and
   `check` steps in order. Include the `triage` step from `loop.manage`
   as Foreman's intake before the Lead's `plan`. Find the scripts under `../../scripts/` relative
   to this skill file and run them with `python3`. Use the saved settings
   paths to verify which values come from the project, the user, or the
   bundled defaults.
3. On a configured local checkout, resolve the bindings with
   `loop.py skills --project <repo> --machine local`. Pass `--agent codex`
   in Codex. Use a remote machine when the person names it. If the skills
   cannot be checked, show the saved bindings and identify the machine
   whose availability is unverified.

## Report the stages

Give each stage a heading such as `plan (Work plan and test scenario)`.
Keep the configured stage name and write its purpose in the person's
language. Describe every configured step under its stage.

- **Work.** Name the actor and explain what it does. Show the skills it
  uses, where they resolve, and the role prompt template and its settings
  source when applicable. A step can use both skills and a prompt. For a
  step that runs the full tests, show the configured command or say it is
  unset.
- **Expected result.** Name the artifact or verdict and explain what it
  must demonstrate. Ground this in `does`, `records`, the role verdict,
  and the step's `next` outcomes. Use `run` to explain difficulty/triviality
  conditions and follow the enabled path when a step is skipped. For
  `loop.check` roles, also explain that Redteam (`deep-review`) and Tester
  (`user-scenario`) are filtered per task by change `kinds` (`score.py
  checks`), `loop.epic.defer`, and `ops.qa` timing—the task's rendered
  `loop.json.check` is authoritative. Mention consequential gates and what
  goes back for rework. Apply the same rules to project steps that extend
  the default workflow.

Show Foreman's triage first, followed by the Lead's plan.

- **Triage.** Show `difficulty.importance_labels`,
  `difficulty.approval_labels` and the launch permission policy. Explain
  how Foreman records importance and selects pane or prompt mode in
  `triage.json` before the Lead starts. A requested plan checkpoint and the
  `default` launch permission open a pane but preserve measured difficulty
  and merge ownership. When `ops.qa` is set, show its preferred Tester timing
  and configured staging environment. Foreman selects the timing for
  each task during triage.
- **Implementation graph.** When the step uses `if-complex`, say that it
  runs when triage requires a graph. Say that `plan-check` also runs
  whenever triage opens a pane, whatever its rule. Name the bound skill or the step's
  instructions and describe the dependency checks for `implementation-graph.json`.
- **Plan check.** When present, explain how Foreman checks `plan.md`,
  `scenario.md` and any required graph. For a task triaged to a pane,
  Foreman asks for approval before the Lead starts building.

## Show requested details

- A stage name limits the report to that stage and includes the full
  saved step instructions.
- `prompt <step>` shows its `does` and the effective role prompt template,
  when one exists. Keep task-specific placeholders such as `<head>` and
  `<diff>`. Read the template from settings. `loop.py prompt` is for
  preparing a task and writes a prompt file.
- Flag `<skill>` or `<skills>` in a role template when its step has no
  usable skill. When a supplied name is unknown, list the valid stage or
  step names.

Show workflow values and redact secrets in the displayed text.

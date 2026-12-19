# Part: other settings

Everything that is not a project, a model or the loop. Each has a standard
value that works; change one only when the person wants it different. Saved
at the person's level (every project) or a project's.

| Section | Keys | Standard |
| --- | --- | --- |
| `launch` | `permission` (`auto`, `default`, or `bypass`) | `auto` |
| `labels` | `default` (the tab label), `events` (a label per stage, or for `blocked`, `exited`, `owner-decision`). Placeholders: `{task}`, `{issue}` (`#<number> <title>`, the title cut at 40 characters; empty for work with no issue), `{stage}`, `{round}`, `{machine}`, `{profile}`, `{project}`. An empty label leaves the tab's name as it is. The current stage goes to the terminal apart from the label (ARCHITECTURE.md, Terminal command layer) | `{issue}` |
| `report` | `language`, `address` (how to address the person, or empty), optional custom `template` | automatic language selection, empty address, and the [English](../i18n/en.json) or [Korean](../i18n/ko.json) template |
| `ops` | `check_minutes`, `report_minutes` (a lead's stage line at least this often), `stall_minutes` (more than `report_minutes`), `start_minutes` (silent start), `step_alert_minutes` (step age), `task_budget_minutes` (whole task budget), `turn_idle_minutes` (idle after turn-end mid-step), `backoff` (`first_hours`, `factor`), `batch` (tasks at once, or null), `placement` (`least-busy` or `ask`), `disk_check`, `disk_min_free_gb`, `after_merge` (steps) | 10, 15, 30, 5, 60, 180, 5, 1 h ×2, none, `least-busy`, on, 20, 8 steps |
| `difficulty` | `lines`, `files`, `top_dirs`, `fix_days`, `fix_words`, path patterns, the issue-label mappings `importance_labels`, `approval_labels`, and `kinds`: task kinds triage can name (`score.py estimate --kind`), each with `about` and the scenario evidence QA must give (`requires`: `screenshots`) | 400, 10, 3, 90; `kinds.ui` requires screenshots; see `config.py show` |
| `bundle` | `skills`: skills every agent carries besides the loop's | none |

## 1. Show and ask once

Show the sections above with their current values, one line each
(`python3 <skill>/scripts/config.py show [--project <repo>]`). Ask with
AskUserQuestion: `Keep: every value as shown` (recommended), or change some.
To change, ask in one call:

- **Scope**: every project (the person's settings), or one project.
- **Sections** (multi-select): the ones to change. A question holds at most
  four options, so split the six sections over two questions.

## 2. Change

For each chosen section, ask for the keys the person wants to change, each
with `Keep: <its value now>` first. Notes:

- `permission: auto` uses Claude Code auto mode or Codex automatic review
  with a workspace sandbox. The CLI can block an action or still require
  review. `permission: bypass` explicitly skips worker permission prompts.
- `permission: default` makes agents stop at permission prompts; the person
  answers them in the agent's tab, never the foreman. Every task then runs
  in a pane and pauses at `plan-check`, but keeps its measured difficulty,
  so the foreman still merges low and mid work.
- A label per stage uses the loop's stage names (`loop.py show`).
- A `bundle` skill must be one `config.py skills` lists.
- Set `report.language` to `auto` to follow the person's language or
  use `en` or `ko` to fix it. Other languages use the English template
  with the report written in the chosen language. A saved custom
  `report.template` takes precedence. Set it to `null` to use the
  bundled templates, including when a custom template is inherited.

Preview the template Foreman uses:

```bash
python3 <skill>/scripts/config.py report --project <repo> --language ko
```

## 3. Save

At the scope the person chose (`../skills/foreman-setup/SKILL.md` "4. Save").

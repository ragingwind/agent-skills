---
name: foreman-setup
description: >-
  Set up or update Agent Foreman settings for models, project machines, loop
  stages and skills, and operational defaults. Use when the person runs
  `/agent-foreman:foreman-setup`, `/agent-foreman setup`, asks to change a setting, or
  when `config.py check` reports missing or invalid settings.
argument-hint: "[project or setting to change]"
---

# Setup

Run this skill when the person runs `/agent-foreman:foreman-setup` (or
`/agent-foreman setup`), asks in words to change a setting, or when
`config.py check` fails.

In a Codex Foreman session, follow the setup and confirmation steps in
`../../terminals/codex.md`. The setup files below define the settings and their
validation. Ask in chat where they name a Claude question tool.

Settings have three levels, each laid over the one before: the standard
(`defaults.json` in the plugin root), the person's (default
`~/.config/agent-foreman/config.json`) and a project's (default
`~/.local/state/agent-foreman/projects/<owner>-<repo>/project.json`). A level
stores only what differs from the level below. The models are not in these
levels: they are in `providers.json` (default
`~/.config/agent-foreman/providers.json`), which the person edits
(`../../setup/models.md`). Resolve the effective paths with
`config.py paths [--project <repo>]` (XDG environment variables override the
defaults). Everything is personal and lives outside any repository. Never
ask for, read, print or store a token value; a provider holds only the name
of the variable that carries it.

`<skill>` is the plugin root directory (`../..` from this file). Run its
scripts with `python3`.

## 1. The parts

| Part | File | What it sets |
| --- | --- | --- |
| Models | `../../setup/models.md` | Providers, their models and the low, mid and high tiers, in `providers.json`, which the person edits |
| Project | `../../setup/project.md` | The repository, the machines, the checkout path on each, the full test command |
| Loop | `../../setup/loop.md` | Skills and prompts, triage labels, the implementation graph step, and project gate checks |
| Other | `../../setup/other.md` | Launch, permissions, tab labels, the report, check and stall times, disk, merge steps, difficulty thresholds, bundled skills |

**`setup`, and a failed check, run every part**, in this order: models,
project, loop, other. Models come first so that the project's machine check
covers the new providers' token variables. Words after `setup` pick no part;
a repository they name is the project part's guess.

**A request in words to change one setting** ("add machine build-02", "put
opus first in high") goes to the part the table names for it, and only that
part.

## 2. Keep what is set

Every question about a setting that already has a value offers that value
first, as `Keep: <value>`, marked recommended. A person who wants nothing
changed answers each part with its first options. A part whose answers keep
every value saves nothing. There is one exception, in the loop part. When a
project or personal skill fits an unbound step, recommend it
(`../../setup/loop.md` "2. Fit each step").

## 3. Do each part

Read each part's file under `../../setup/` and follow it, in the order above.

## 4. Save

Every part except **Models** saves the same way (Models live in
`providers.json`, initialized with `config.py providers --init` and edited by
the person; see `../../setup/models.md`—`config.py save` rejects model
keys). Take the settings in effect (`config.py show`, with `--project <repo>`
for a project's level), change what the person chose, and write the whole
object to a scratch file. A key left out is lost: the file is rewritten
whole, storing only what differs from the level below.

```bash
python3 <skill>/scripts/config.py save user --dry-run < <file>
python3 <skill>/scripts/config.py save project --project <repo> --dry-run < <file>
```

On a non-zero exit, fix the printed problems with the person and run it
again. On exit 0, `written` is exactly what will be stored. For the loop
part, review the draft with the person as described in `../../setup/loop.md`
"7. Save and share". Save that draft only after the person accepts it.
For the other parts, save the validated settings. To save, run the command
without `--dry-run`.

## 5. Finish

Run `python3 <skill>/scripts/config.py check [--project <repo>]` and show the
result. Tell the person what changed, and that agents already running keep
the settings and bundle they started with. After first-time project setup
in a foreman session, ask the person for a task in this session (for example,
"Work on issue #42 in this repository."). If setup ran in an ordinary
session, tell the person to start a Foreman session from the project checkout
(`claude --agent agent-foreman`, `foreman-codex`, or `foreman-antigravity`)
and give it the task there.

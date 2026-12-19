# Part: project

The repository, the machines its agents run on, the checkout path on each,
and the project's full test command. Saved at the project's level.

## 1. Detect

- The repository and this machine's checkout: a repository the words after
  `setup` name, else the current directory's (`gh repo view --json
  nameWithOwner -q .nameWithOwner` and `git rev-parse --show-toplevel`).
  Outside a checkout and with no name, there is no guess.
- The machines and the backend for each. For a saved project, use
  `config.py show --project <repo>` and `config.py machines --project <repo>`.
  To discover Herdr remotes, use `config.py machines`. For each Rex machine,
  use the server the person supplies and, for a remote, its SSH host.
  See **Interactive terminal**.
- Whether the project exists (`config.py projects`); if it does, its
  settings: `python3 <skill>/scripts/config.py show --project <repo>`.
- For each selected machine, a guessed checkout path: this machine's
  path under `~`, written with `~` (`~/src/api`). Check it as in step 3
  before offering it.
- The full test command, from the checkout: first what `CLAUDE.md` (or
  `AGENTS.md`) says runs the tests, then the commands of the CI files'
  test jobs (`.github/workflows/*.yml` and the like), then a `Makefile` or
  `package.json` test target. Note where each one came from. A CI job's
  test step often needs what the job sets up first. Write the job's `env:`
  values before its command as `NAME=value`, and put the steps the test
  step needs first (install, build) before it, joined with `&&`.

## 2. Show and ask once

Show what was found in one short table: the repository, and each machine
with its path and whether the check passed. Then ask with AskUserQuestion,
in one call:

- **Repository**: the detected one (recommended), or the person types
  `owner/name`.
- **Machines**: for a saved project, `Keep: <its machines and paths>`
  (recommended) or change them. To change, or for a new project
  (multi-select): `local` with its path, and each selected remote machine with
  its guessed path when the guess passed.
- **Full test command**: for a saved project with one, `Keep: <it>`
  (recommended). Otherwise the one found first (recommended), the others
  found, or none. The project's own file comes before any guess: when
  `CLAUDE.md` names one, recommend it. State which source checks this
  command covers and which checks CI already runs. Choose none when CI
  covers the required suite and the person wants CI to own it.
- **Executor**: for a new full command with one prompt-mode QA step per
  task variant and `<full test command>` in that step's prompt or
  instructions, recommend `qa-replay`. QA runs the suite on the PR head
  once and Foreman checks its saved result. Offer `inline` when the
  workflow needs fresh runs at each gate or lacks a compatible QA step.
  Keep an existing project's mode unless the person approves a change.
  For staging routes, see [Tester routing](loop.md#tester-routing).

For a chosen machine with no passing path, ask for its path in one more
call, one question per machine.

## 3. Check each machine

```bash
python3 <skill>/scripts/config.py check-machine <machine> <path> --project <repo>
```

For a new Rex remote, first confirm the proposed server, SSH host and
checkout with the person, dry-run and save that machine mapping, then run
the check. The command uses the saved SSH target and its login shell. Exit 0:
ready. Exit 3 lists the problems:

| Problem | What to tell the person |
| --- | --- |
| no git checkout at the path | Clone the repository there, or give the right path |
| the origin is another repository | The path holds another repository; give the right one |
| `claude`, `git`, `gh` or `python3` is not on PATH | Install it on that machine, or put it on PATH in the shell's profile; `gh` also needs `gh auth login` there |
| a token variable is not set | Set it in that machine's shell profile. Name the variable only |

Save a machine that has problems only when the person says so; the
foreman's preflight checks it again.

## 4. Save

At the project's level (`../skills/foreman-setup/SKILL.md` "4. Save"). When the full test command
is new or changed, save without `tests` first: the clone and the remote
run in step 5 read the machines from the saved settings. A new project's
settings, with `tests` as step 5 adds it:

```json
{
  "repo": "acme/api",
  "workspace": "api",
  "machines": {
    "local": "~/src/api",
    "build-01": "~/work/api"
  },
  "tests": {"full": "make test", "full_mode": "qa-replay"}
}
```

`machines` maps a machine label (or `local`) to the checkout path
there. `workspace` is the project workspace label on every machine, the
repository's name unless the person says otherwise. `tests.full` is the
full test command; leave `tests` out when there is none. For an existing
project, start from its `config.py show --project <repo>` output and change
the machine, terminal and test settings the person approved.

Preview the complete settings with
`config.py save project --project <repo> --dry-run` before saving.
An omitted `full_mode` means `inline`. Each task uses its saved loop.

## 5. Run the full test command once

A new or changed full test command runs once before it is saved. The run
uses the machines saved in step 4. Ask with
AskUserQuestion: `Run it once` (recommended), or `Save without running`.
Say that a run takes the time and disk of a whole test run, and that a
command saved without a run may fail at the first gate.

To run it, take one chosen machine, with no task running there when
possible. Make a clone at the default branch, run the command in it in the
background, and remove the clone:

```bash
python3 <skill>/scripts/clone.py make --project <repo> --task setup --agent tests --ref origin/<default branch> --no-push --machine <label>
python3 <skill>/scripts/remote.py <label> --project <repo> --cwd <clone> -- sh -c '<full test command>'
python3 <skill>/scripts/clone.py remove --project <repo> --task setup --agent tests --machine <label>
```

Exit 0: save it: start from `config.py show --project <repo>`, add
`tests`, and save again. Otherwise show the last lines of the output, and ask for
the command to save: a fixed one (it runs again), or none.

## Interactive terminal

With no `terminal` setting, new pane tasks follow the terminal the Foreman
runs in: **Rex** when `REX_SERVER` is set, **Herdr** when `HERDR_ENV` is set
(falling back to Herdr when neither is set). On Rex, a remote machine's server
is matched automatically from `rex hosts` by its SSH target; if no Rex host
matches, `terminal.py start` stops and names the machine and missing host
rather than falling back to Herdr.

Set `terminal.backend`, `terminal.backends`, or `terminal.servers` only when
you want to override that default for a project or a named machine.
The keys match the labels in `machines`, including `local`. For example,
this Mac can use Rex while every remote continues to use Herdr:

```json
{
  "terminal": {
    "backend": "herdr",
    "backends": {"local": "rex"},
    "servers": {"local": "unix:///absolute/path/to/local-rex.sock"}
  }
}
```

Each Rex machine needs a running server that can access its checkout and
bundle. Put its selector in `terminal.servers.<machine>`. The existing
`terminal.server` shorthand applies to the local machine or the only machine
in a project. The controller uses the Rex CLI on PATH or in Rex.app.

For a **remote Rex machine**, also set `ssh_targets.<machine>` to the SSH host
that holds the task files. Remote Herdr machines use the SSH target and
enabled status from the Herdr catalog. For example, to use Rex only on a
remote named `tester`:

```json
{
  "terminal": {
    "backends": {"tester": "rex"},
    "servers": {"tester": "rex-tester"}
  },
  "ssh_targets": {"tester": "tester-ssh"}
}
```

New tasks pick up these settings at launch. An existing task resumes on
its recorded backend and connection.

Example setup prompt:

```text
Use Rex on this Mac and keep our four remote builders on Herdr. Use the
local Rex socket I provide. Show me the proposed settings and dry-run
result before saving.
```

## Blocked commands (`never_run`)

Agents run without interactive permission prompts. Propose project-specific
`never_run` regex patterns in `project.json` for destructive or irreversible
commands (for example `terraform\s+apply`, `kubectl\s+apply`, `helm\s+upgrade`,
or deploy/release commands):

```json
{
  "never_run": ["terraform\\s+apply", "\\bdeploy\\b"]
}
```

The bundle's `PreToolUse` hook (`hook.py guard`) blocks matching Bash/shell
commands with exit 2 and records a `blocked-command` / `stop` event so the task
stops and goes to the person.

## Publish target (`publish`)

By default (`"publish": "pr"`), tasks publish to GitHub pull requests. For
projects that do not use GitHub pull requests:

- `"publish": "branch"` — leads push a named branch to `origin`, the gate
  checks that `origin/<branch>` matches `HEAD` (skipping PR/CI checks), and the
  person merges the branch.
- `"publish": "local"` — fallback for a repository with no remote. It is not
  recommended, works on machine `local` only, and must be confirmed explicitly
  during setup.

# Terminal operations and script catalog

Part of the `agent-foreman` skill (`../skills/agent-foreman/SKILL.md`); its words and rules apply here.

## Terminal operations

Use `scripts/terminal.py` on the controller for an interactive lead. Address
every operation with `--project <repo> --task <task>`. The task record holds
the machine, backend, terminal IDs, launch ID and conversation alias. New
tasks use the assigned machine's configured backend. Resume uses the saved record.
`list --project <repo>` shows saved terminals. Use `inspect` to reconcile a
specific terminal with its journal on startup or after a lost connection.
An `opening` record means the server did not acknowledge the start. Check
the task tab on the saved server. Once the person confirms it is absent,
use `close --confirm-absent` before starting it again.

Start the lead in its assigned clone, using absolute paths on that machine:

```bash
python3 <skill>/scripts/terminal.py start --project <repo> --task <task> \
  --machine <machine> --cwd <clone> --bundle <bundle> --task-dir <task-folder> \
  --profile <profile> --session-id <uuid> --initial-prompt "Read <task-folder>/brief.md and follow it."
python3 <skill>/scripts/terminal.py wait --project <repo> --task <task>
python3 <skill>/scripts/terminal.py send --project <repo> --task <task> --text "The plan is approved." --wait
```

If the harness shows a folder trust dialog for the owned clone, use this
command to answer it and receive the startup result in the same call:

```bash
python3 <skill>/scripts/terminal.py trust --project <repo> --task <task> --wait --timeout 90
```

With an initial prompt it waits for that turn's reply. With an empty initial
prompt it waits for readiness: the harness's SessionStart, or Codex's input
line on screen, since Codex sends SessionStart only with its first prompt.
`send` accepts the first instruction on the same evidence. On `needs-inspection`, show the dialog to the
person. On `blocked`, relay the approval request and continue after the person
responds with `wait --after <offset>`. Run long waits in the background.

Apply [Resolve every handoff](watch.md#resolve-every-handoff-before-rearming)
to every terminal reply. A prompt awaiting input tells you only that
the turn ended. It cannot establish completion or who owes an action.

For a completed turn, read `state: reply` and the `reply` text from the
wait result. The task journal records the message before the screen may
finish drawing. If the hook supplied no message or the bundle predates this
field, `reply` is null. Consult the session transcript if the text is needed.
Use `read` to inspect the terminal screen and `rename --label <stage>` for a
stage label. At shutdown, `close` releases the task terminal. Use `resume`
after closing an ended terminal to continue its saved conversation.
Tasks started before this interface keep their saved bundle and use the
legacy pane procedure in the [terminal command layer](../ARCHITECTURE.md#terminal-command-layer).
For prompt-mode agents use `terminals/prompt.md`.

## Scripts and guides

`<skill>` is the plugin root directory (the folder holding `scripts/`, `skills/`, `manage/`, `setup/`). Run every script with `python3`.

| File | What it does |
| --- | --- |
| `scripts/config.py` | Settings: `providers` (`--init` makes it), `check` (`--models` queries provider model lists), `show`, `report`, `paths`, `save`, `check-machine`, `machines`, `projects`, `profiles`, `tier`, `skills` |
| `scripts/score.py` | `estimate` records issue triage and difficulty; `diff` checks the actual change for escalation |
| `scripts/work.py` | The work record: every item of work, its dependencies (`add --from-issue`), claims up to `ops.batch`, where it runs, its state, `check`, `followups`, and `migrate` |
| `scripts/loop.py` | Loops: `show`, `render` (`--json` for `loop.json`), `prompt`, `run`, `post`, `sources`, `skills` |
| `scripts/gate.py` | Pass conditions as code: `record`, `template`, `hash`, `run` |
| `scripts/bundle.py` | `build` / `push <machine>`: the project's bundle (skills, scripts, lead guide), put on a machine once |
| `scripts/clone.py` | Agent clones: `make`, `check`, `remove` (refuses to lose work), `archive` |
| `scripts/launch.py` | Starts one agent from a profile; run it from the bundle |
| `scripts/terminal.py` | Interactive terminal lifecycle (`start`, `wait`, `send`, `trust`, `inspect`, `read`, `rename`, `resume`, `list`, `close`) across Herdr and Rex |
| `scripts/status.py` | Task folder paths, `note` (records steps and enforces caps), `read`, `watch` (`--project` / `--file`), and `ack` |
| `scripts/scenario.py` | Runs `scenario.md` steps end-to-end and checks `Expect` lines |
| `scripts/pr_wait.py` | Wait in the background until one pull request merges, closes or changes head |
| `scripts/report.py` | Status report data: open pull requests, tasks, changes since the last saved report, conflicts and failed checks |
| `scripts/log.py` | Project log: `add`, `tail`, `deferred`, `compare`, `pending-testers` |
| `scripts/retro.py` | `facts` (`--escapes`) and `replay` for retrospectives |
| `scripts/codex_timer.py` | Codex Foreman check timer and alert queue wrapper |
| `scripts/usage.py` | `collect` and `report` Foreman session token usage for retrospectives |
| `scripts/transcript.py` | A session's last answers, whole |
| `scripts/remote.py` | Run a command on a machine inside its login shell |
| `scripts/fulltest.py` | Runs the full test command under the machine's lock and disk floor; records QA replay results |
| `scripts/errors.py` | Error reports: `new`, `collect`, `set`, `add`, `list`, `show`, `check` |
| `scripts/session.py` | Plugin hooks (`start`, `stop`, `guard`, `codex`, `codex-guard`) |
| `scripts/common.py` | Shared zero-dependency paths, JSON I/O, identifiers, and UTC timestamps |
| `skills/` | Foreman skills: `agent-foreman`, `foreman-setup`, `foreman-config`, `foreman-tester`, `foreman-retro`, `foreman-error`, `foreman-assay` |
| `manage/` | Foreman step guides (`evidence`, `preflight`, `terminal-ops`, `watch`, `triage`, `brief`, `verification`, `merge`, `person`, `work-guide`, `work-record`) |
| `setup/` | Setup parts (`models.md`, `project.md`, `loop.md`, `other.md`) used by `skills/foreman-setup` |
| `terminals/` | `codex.md`, `herdr.md`, `prompt.md` |
| `adapters/<kind>.md` | Trust prompt, input line, and exit for `claude` or `codex` |
| `skills/agent-foreman/loop.md` | The lead's guide to its build session; every bundle carries it as `loop.md` |
| `defaults.json` | Standard settings |
| `skills/foreman-setup/providers.json.sample` | Standard models by provider; `config.py providers --init` copies it for the person to edit |

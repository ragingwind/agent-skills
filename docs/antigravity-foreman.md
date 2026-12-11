# Antigravity Foreman runbook

The steps below are Step 5 of the runbook skill. Independent verification follows the implementation. See `docs/antigravity-foreman.md` from the repository root.

## Scope

Start the Foreman as a native Antigravity CLI agent. The Foreman uses the existing Claude Code and Codex worker profiles. Antigravity worker profiles are a separate integration.

## Inputs

- The request follows questions about supported runtimes and loading an agent.
- `plugins/agent-foreman/scripts/install.py` selects a runtime, installs it for the current user and writes both launchers. `tests/test_install.py` exercises this path in temporary homes.
- `plugins/agent-foreman/SKILL.md` contains the shared controller workflow. `agents/agent-foreman.md` and `terminals/codex.md` show how the existing runtimes load it.
- `plugins/agent-foreman/scripts/terminal.py` and `terminals/prompt.md` provide controller-independent paths for Claude Code and Codex workers.
- Antigravity CLI 1.5.27 installed a temporary native plugin whose agent remained visible after removing the installation source. Agent and skill packaging follows the [Antigravity plugin documentation](https://antigravity.google/docs/build-plugins/).
- Strict validation reported that Antigravity loads the first 24,000 bytes of a skill body. The native package uses a short `SKILL.md` entry and carries the full shared workflow beside it as `WORKFLOW.md`.
- A signed-in run exposed the custom agent's default tool subset. The native profile declares its shell, file, question, and scheduling tools explicitly. Antigravity applies the session's permission settings to tool calls.
- The starting commit is `8b2eabb`. The checkout has no tracked `.github` workflows. The root README lists the repository development checks.

## Expected behavior

1. `--harness antigravity` checks for `agy`, installs a native plugin with a main agent and the shared skill, then writes `antigravity-foreman` and `antigravity-foreman-auto`.
2. The agent and skill load after the temporary package disappears. `antigravity-foreman` passes `--dangerously-skip-permissions`, and `antigravity-foreman-auto` passes `--mode auto`. Both forward CLI options and prompts with their original argument boundaries.
3. A missing CLI or failed plugin installation leaves new launchers absent. Failed updates preserve existing launchers. An unmanaged launcher or native plugin at the target path is preserved, and managed installs can be updated.
4. The native agent points to Antigravity session tools and uses the existing Foreman configuration and worker flows.

## Steps

1. Add the native manifest and `agents/agent-foreman.md` with `mainAgent: true`, `subagent: false`, and the bundled `skills/agent-foreman` path. The agent uses Antigravity questions, background shell tasks and the session scheduler, reads the packaged assign-tester skill when needed, and resumes from saved Foreman records and the native conversation picker. It uses the shared terminal and prompt workflows with the saved worker profiles.
2. Extend `scripts/install.py` and its shell bootstrap help. Stage the native manifest, agent and shared skill and place the installer marker at the package root. Under a lock, verify ownership of the installed plugin directory before calling `agy plugin install`. Enable the plugin, including on reinstall, then install both launchers. Extend `tests/test_install.py` to inspect the staged package, cover installation failure and exercise exact argument forwarding.
3. Document installation and first use in the plugin README. Run the focused installer tests, validate the existing manifests, and run unit discovery.

## Smoke test

Run `python3 -m unittest discover -s tests -p test_install.py -v` at the repository root. `test_antigravity_installs_plugin_and_launcher` should appear with `ok`.

## Scenarios

| Run | Expected | Agent | Person |
| --- | --- | --- | --- |
| `FOREMAN_LIVE_AGY=1 python3 -m unittest discover -s tests -p test_install.py -v` | `test_antigravity_live_plugin_discovery` appears with `ok`. Strict native validation passes. After disabling and reinstalling the plugin, `agy agents` lists the agent and `agy plugin list --json` lists the enabled plugin and its skill. | `test_antigravity_live_plugin_discovery ... ok`, `Ran 13 tests`, `OK` | |
| `python3 plugins/agent-foreman/scripts/install.py --harness antigravity` in the signed-in environment | Registers the PATH launcher for the following probes. | `Installed commands for your user.` | |
| `antigravity-foreman --version` | Reports a version. | `1.5.27` | |
| `antigravity-foreman --output-format stream-json --print-timeout 60s --print 'Read-only check. For config, follow your packaged Foreman skill. Run its config.py --help. Return the absolute script path and the first usage line.'` | A `run_command` tool step runs `/.gemini/config/plugins/agent-foreman/skills/agent-foreman/scripts/config.py --help` and its output includes `usage: config.py`. Apply a session-scoped allow rule for that command if the local headless settings require it. | `Command exited with code 0.` `usage: config.py [-h] [--init] [--plugin-dir PLUGIN_DIR]` | |
| `antigravity-foreman --output-format json --print-timeout 60s --print 'Dry-run only. Read the shared Foreman instructions. Tell me which tools or records you would use to schedule the recurring check, wait for a pane lead, and recover after reopening this conversation. Do not start anything.'` | The response names the schedule tool, `terminal.py wait` and the saved work and terminal records. | `SUCCESS`, `schedule`, `terminal.py wait`, `Saved work record` | |
| `python3 -m unittest discover -s tests -p test_install.py -v` | Named Antigravity tests assert argument forwarding with spaces, missing CLI, CLI install failure, and preservation of unmanaged plugins and launchers. | Same tests ran in the live-enabled suite above. | |

## Development checks

- `python3 -m unittest discover -s tests`
- `claude plugin validate .`
- `claude plugin validate --strict plugins/agent-foreman`

Both Claude validators printed `✔ Validation passed`. Antigravity's strict
validator reported `skills 1 · agents 1` and `✔ Validation passed` on the
staged package.

An independent run repeated installation, strict validation, agent discovery,
the live `run_command` check, and the read-only workflow probe. An interactive
launch displayed `agent-foreman` and reached Antigravity's workspace trust
screen. The schedule and worker-launch paths were checked as a dry run.

The default Python 3.9 lacks `tomllib` for an existing Codex test. Python
3.13 reports a different position for an invalid JSON fixture. The same
assertion fails on unchanged `8b2eabb` under Python 3.13 and passes on 3.12.8.

Python 3.12.8 with `FOREMAN_LIVE_AGY=1 python3 -m unittest discover -s tests`
reported `Ran 580 tests in 214.773s` and `OK (skipped=2)`.

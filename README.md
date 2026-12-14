# agent-skills

> A collection of agent plugins, standalone skills, and user-level instructions.

## Plugins

- [Agent Foreman](plugins/agent-foreman/README.md) coordinates coding agents
  using your project's tools and workflow. Its README covers installation
  and first use in Codex, Claude Code, and Antigravity.

This repository is also a Claude Code plugin marketplace.

## User instructions

`user/AGENTS.md` (with `user/CLAUDE.md` symlinked to it) holds shared
user-level agent instructions. Run the install script from a checkout to link
them into each detected harness (`~/.claude/CLAUDE.md`,
`${CODEX_HOME:-~/.codex}/AGENTS.md`, and `~/.gemini/config/AGENTS.md`):

```bash
./scripts/install.sh
```

Pass `--harness claude`, `--harness codex`, or `--harness antigravity`
(repeatable), or `--all`, to select specific harnesses.

## Standalone skills

Standalone skills that do not require plugin hooks, agents, or launchers belong
under `skills/<name>/SKILL.md` and can be installed globally across harnesses
with the open Agent Skills CLI:

```bash
npx skills add ragingwind/agent-skills -g
```

## Development

Requires Python 3.11+.

```bash
python3 -m unittest discover -s tests
claude plugin validate .
claude plugin validate --strict plugins/agent-foreman
sh -n scripts/install.sh
```

## License

MIT. See [LICENSE](LICENSE).

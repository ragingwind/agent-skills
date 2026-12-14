# agent-skills

> A collection of agent plugins, standalone skills, and user-level instructions.

## Plugins

- [Agent Foreman](plugins/agent-foreman/README.md) coordinates coding agents
  using your project's tools and workflow. Its README covers installation
  and first use in Codex, Claude Code, and Antigravity.

This repository is also a Claude Code plugin marketplace.

## Standalone skills

- [plain-prose](skills/plain-prose/SKILL.md) removes mannered prose and keeps
  agent responses and English documentation clear and direct.

Install standalone skills globally across harnesses with the Agent Skills CLI:

```bash
npx skills add ragingwind/agent-skills -g
```

## User instructions

[user/AGENTS.md](user/AGENTS.md) holds shared user-level instructions, with
`user/CLAUDE.md` symlinked to it. Run the install script from a checkout to
link them into each detected harness (`~/.claude/CLAUDE.md`,
`${CODEX_HOME:-~/.codex}/AGENTS.md`, and `~/.gemini/config/AGENTS.md`). The
script backs up any existing unmanaged file to `.bak.<YYYYMMDD-HHMMSS>`:

```bash
./scripts/install.sh
```

To choose harnesses explicitly, pass `--all` or repeat `--harness` with
`claude`, `codex`, or `antigravity`.

## Development

Requires Python 3.11+.

```bash
python3 -m unittest discover -s tests
claude plugin validate .
claude plugin validate --strict plugins/agent-foreman
sh -n scripts/install.sh
sh -n plugins/agent-foreman/scripts/install.sh
```

## License

MIT. See [LICENSE](LICENSE).

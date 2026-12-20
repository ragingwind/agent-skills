# User instructions

[AGENTS.md](AGENTS.md) holds shared user-level rules for coding agents, with `CLAUDE.md` symlinked to it. The Korean source lives in [AGENTS.kr.md](AGENTS.kr.md).

## Install

Run directly without cloning the repository:

```sh
curl -fsSL https://raw.githubusercontent.com/ragingwind/agent-skills/main/scripts/install.sh | sh
```

Or run from a local checkout to link directly to your clone:

```sh
./scripts/install.sh
```

The installer sets up two paths:

- `~/.agents/AGENTS.md`
- `${CLAUDE_CONFIG_DIR:-~/.claude}/CLAUDE.md`

When run remotely, the installer writes `~/.agents/AGENTS.md` directly and symlinks `~/.claude/CLAUDE.md` to it. Any existing unmanaged file is backed up to `<target>.bak.<YYYYMMDD-HHMMSS>`.

## Code principles

The coding section of `AGENTS.md` is an index into the [principle-code](../skills/principle-code/SKILL.md) skill. The installer does not install skills; install them separately:

```sh
npx skills add ragingwind/agent-skills -g
```

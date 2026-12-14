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

The installer detects installed harnesses and creates symlinks at:

- Claude Code: `${CLAUDE_CONFIG_DIR:-~/.claude}/CLAUDE.md`
- Codex: `${CODEX_HOME:-~/.codex}/AGENTS.md`
- Antigravity: `~/.gemini/config/AGENTS.md`

When run remotely, the installer stores `AGENTS.md` and `CLAUDE.md` under `${XDG_DATA_HOME:-~/.local/share}/agent-skills/user/` and links each harness there. Any existing unmanaged file is backed up to `<target>.bak.<YYYYMMDD-HHMMSS>`.

## Select harnesses

Pass `--all` or repeat `--harness` with `claude`, `codex`, or `antigravity`:

```sh
./scripts/install.sh --harness claude --harness antigravity
curl -fsSL https://raw.githubusercontent.com/ragingwind/agent-skills/main/scripts/install.sh | sh -s -- --all
```

# Agent kind: codex (Codex CLI)

Codex launch settings live in `scripts/adapters/codex.py`. Use the backend
guide in the [terminal command layer](../ARCHITECTURE.md#terminal-command-layer)
to read the screen and send input. Screen behavior checked with Codex CLI
0.172.0.

| Item | Codex |
| --- | --- |
| Profile | A model of a provider with `"agent": "codex"` and no `base_url`: Codex's own login (`setup/models.md`) |
| Command | `codex --model <model> [--dangerously-bypass-approvals-and-sandbox] -c allow_login_shell=false -c hooks.… --dangerously-bypass-hook-trust`, in the agent's clone; `codex resume … <id>` for `--resume`. Its commands run in a plain shell, so the PATH launch.py gave stays in front |
| Skills in a brief | `foreman-kit:<skill>`, as for claude |
| Skills on disk | `launch.py` links them into the clone's `.agents/skills/`, which `.git/info/exclude` keeps out of git: the bundle's skills, each plugin's skills, and the project's `.claude/skills/` |
| Transcript | `~/.codex/sessions/<y>/<m>/<d>/rollout-<time>-<id>.jsonl`, read by `transcript.py --agent codex` |
| Session id | Codex takes none at its start. The SessionStart hook keeps Codex's own id under the foreman's in `~/.local/state/agent-foreman/sessions/<id>.json`, so `transcript.py` and `launch.py --resume` take the foreman's id |
| Prompt mode | `codex exec --json` with the prompt on stdin; `launch.py --print` keeps the answer in Claude Code's JSON names (`result`, `session_id`) |
| Edits and merges | The PreToolUse hook (`hook.py guard`) refuses `gh pr merge` for every agent, and `apply_patch` for a role with `no_edit` |
| Trust | Asked once per folder; Codex keeps the answer in `~/.codex/config.toml`. See [Trust question](#trust-question) |

## Trust question

A new folder, such as a fresh clone, opens with this before the input line:

```
 Folder access

 <folder>

 Trust this folder?
 Codex can read, edit, and run files here, subject to your permission settings.
 ...
 › 1. Trust and continue
   2. Back to Agent Command Center

 enter continue · esc back
```

- The cursor starts on **Trust and continue**; Enter answers it.
- After launching the agent, use `terminal.py trust --project <repo> --task <task>`
  when the question appears. It checks the owned clone, current directory
  and visible dialog. Wait for the startup reply before the next prompt.
- `codex exec` (prompt mode) does not ask.

## Screen

The bottom rows hold the input line (`›`), then the status line (model,
effort, folder, the last prompt) and `← for agents · ? for shortcuts`. Above
them is the last answer, each answer after `•`.

`⚠ 2 warnings · f2 to view` at the right of the bottom row is expected: the
`-c` hook options run Codex without its shared background server, and the
hooks run without Codex's review. Leave it.

## Input line

Before typing into the agent, use the backend guide to read the bottom
six visible rows with ANSI formatting.

On the `›` line, text drawn dim (`ESC[2m`, as in `ESC[2mAsk Codex to do
anything`) is Codex's placeholder and is typed over. Plain text there is the
person's unsent input: leave it and report it.

## Exit

1. Send `/exit` as text. Wait until `exit Codex` appears under the input,
   then send Enter. If `/exit` remains on the input line, send Enter once
   more to execute the selected command.
2. Codex ends with `To continue this session, run: codex resume <id>`.
3. If the backend still lists the agent, close its task tab to end the
   process. Remove its clone with `clone.py remove`.

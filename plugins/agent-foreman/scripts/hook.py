#!/usr/bin/env python3
"""PreToolUse and SessionStart hook commands for bundled agents (Claude and Codex).

  hook.py session            SessionStart: keep Codex's own session id under
                             the id the foreman chose (AF_SESSION_ALIAS), so
                             transcript.py and launch.py --resume find it
  hook.py guard [--no-edit]  PreToolUse: refuse `gh pr merge`, since the
                             foreman merges, with --no-edit the edit tool,
                             and any Bash/shell command matching the project's
                             `never_run` patterns (reporting a stop/blocked
                             event to AF_STATUS_FILE so the task goes to the
                             person)

A refused call exits 2 with the reason on stderr, which the agent harness
shows the agent. Anything else that goes wrong lets the call through and
prints nothing, so a hook never breaks the agent.
"""
import json
import os
import re
import sys

from adapters.base import NEVER_MERGE
from adapters.codex import EDIT_TOOLS, record_session

MERGE = re.compile(r"\b" + r"\s+".join(map(re.escape, NEVER_MERGE.split())) + r"\b")
SHELL_TOOLS = {"Bash", "shell", "exec_command", "local_shell", "shell_command", "container.exec", "exec"}
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ASSAY_SCRIPTS = os.path.join(ROOT, "skills", "foreman-assay", "scripts")
if os.path.isdir(_ASSAY_SCRIPTS) and _ASSAY_SCRIPTS not in sys.path:
    sys.path.insert(0, _ASSAY_SCRIPTS)

from assay.evidence import EvidenceStore
from assay.harness import evaluate_guard_call, validate_never_run_patterns


def load_never_run():
    """Project `never_run` command patterns from AF_NEVER_RUN (JSON list) or the bundle's config.json."""
    env_raw = os.environ.get("AF_NEVER_RUN")
    if env_raw:
        try:
            data = json.loads(env_raw)
        except ValueError:
            data = []
        if isinstance(data, list):
            return [p for p in data if isinstance(p, str) and p.strip()]
    cfg_path = os.path.join(ROOT, "config.json")
    if os.path.isfile(os.path.join(ROOT, "bundle.json")) and os.path.isfile(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return []
        patterns = data.get("never_run") if isinstance(data, dict) else None
        if isinstance(patterns, list):
            return [p for p in patterns if isinstance(p, str) and p.strip()]
    return []


def extract_command(data):
    """Extract the shell command string from a PreToolUse payload, or '' when not a shell call."""
    tool = data.get("tool_name")
    inp = data.get("tool_input")
    if not isinstance(inp, dict):
        return ""
    if tool and tool not in SHELL_TOOLS and "command" not in inp and "cmd" not in inp:
        return ""
    raw = inp.get("command") if "command" in inp else inp.get("cmd")
    if isinstance(raw, list):
        return " ".join(str(x) for x in raw)
    return raw if isinstance(raw, str) else ""


def match_never_run(data, patterns=None):
    """Return (pattern, command) if a shell command matches a `never_run` pattern, else None."""
    patterns = load_never_run() if patterns is None else patterns
    if not patterns:
        return None
    cmd = extract_command(data)
    if not cmd:
        return None
    for pat in patterns:
        try:
            if re.search(pat, cmd):
                return pat, cmd
        except re.error:
            continue
    return None


def report_blocked_command(data, pattern, command, reason):
    """Record a blocked-command event in orchestrator-owned evidence (when configured)
    and in AF_STATUS_FILE so the task stops and goes to the person (F4)."""
    evidence_root = os.environ.get("AF_EVIDENCE_DIR")
    if evidence_root:
        try:
            task_id = os.environ.get("AF_TASK_ID") or os.environ.get("AF_LAUNCH_ID") or "unknown"
            EvidenceStore(evidence_root).record_guard_block(
                task_id=task_id,
                pattern=pattern or "",
                command=command or "",
                reason=reason,
                tool=str(data.get("tool_name") or ""),
                agent=os.environ.get("AF_AGENT", ""),
            )
        except Exception:
            pass
    status_file = os.environ.get("AF_STATUS_FILE")
    if not status_file:
        return
    try:
        from common import utc_now
        from events import append
    except Exception:
        return
    at = utc_now()
    base = {"time": at, "agent": os.environ.get("AF_AGENT", ""), "tool": data.get("tool_name"),
            "pattern": pattern, "command": command[:200], "blocked": reason}
    for key in ("session_id", "turn_id"):
        if isinstance(data.get(key), str):
            base[key] = data[key]
    if launch_id := os.environ.get("AF_LAUNCH_ID"):
        base["launch_id"] = launch_id
    try:
        append(status_file, {**base, "event": "blocked-command"})
        append(status_file, {**base, "event": "stop", "stage": "blocked-command", "step": "blocked-command"})
    except OSError:
        pass


def refusal(data, no_edit, never_run=None):
    if no_edit and data.get("tool_name") in EDIT_TOOLS:
        return "this agent judges the change and edits no file"
    if MERGE.search(json.dumps(data.get("tool_input"))):
        return "the foreman merges pull requests; an agent never runs gh pr merge"
    hit = match_never_run(data, never_run)
    if hit:
        pattern, _ = hit
        return f"command blocked by project never_run pattern {pattern!r}; task stopped for the person"
    return None


def main(argv):
    if argv[:1] in (["-h"], ["--help"]):
        print((__doc__ or "").strip())
        return 0
    if argv[:1] not in (["session"], ["guard"]):
        return 0
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(data, dict):
        return 0
    if argv[:1] == ["session"]:
        if os.environ.get("AF_SESSION_ALIAS") and isinstance(data.get("session_id"), str):
            record_session(os.environ["AF_SESSION_ALIAS"], data)
        return 0
    if argv[:1] == ["guard"]:
        patterns = load_never_run()
        fail_closed = os.environ.get("AF_FAIL_CLOSED_GUARD", "1") != "0"
        decision = evaluate_guard_call(
            data,
            never_run_patterns=patterns,
            no_edit="--no-edit" in argv[1:],
            edit_tools=EDIT_TOOLS,
            fail_closed=fail_closed,
        )
        if decision["blocked"]:
            if decision["kind"] in ("never_run", "guard_error", "malformed_payload"):
                report_blocked_command(
                    data,
                    decision.get("pattern") or decision["kind"],
                    decision.get("command") or "",
                    decision["reason"],
                )
            print(decision["reason"], file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    try:
        code = main(sys.argv[1:])
    except Exception as exc:
        if sys.argv[1:2] == ["guard"] and os.environ.get("AF_FAIL_CLOSED_GUARD", "1") != "0":
            print(f"guard failed closed on unexpected error: {exc}", file=sys.stderr)
            code = 2
        else:
            code = 0
    sys.exit(code)

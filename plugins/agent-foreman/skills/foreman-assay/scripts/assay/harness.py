"""Cross-harness capability matrix, fail-closed guard evaluation, and adapter contract checks.

Enforces:
- Honest, explicit capability declarations for Claude Code, Codex, and Antigravity
  instead of assuming parity before demonstration (F15, F33).
- Pre-dispatch validation of `never_run` regex patterns and fail-closed hook behavior
  when a required guard encounters malformed input or an exception (F4).
- Reusable adapter contract check suite covering guard denial, malformed events,
  missing transcripts, interrupted tool calls, handoff delivery, and watcher survival (F33).
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

SHELL_TOOLS = frozenset(
    {"Bash", "shell", "exec_command", "local_shell", "shell_command", "container.exec", "exec"}
)
DEFAULT_EDIT_TOOLS = frozenset(
    {"Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch", "edit_file", "write_file"}
)
MERGE_PATTERN = re.compile(r"\bgh\s+pr\s+merge\b")

CAPABILITY_MATRIX: dict[str, dict[str, Any]] = {
    "claude": {
        "guard_enforcement": True,
        "usage_telemetry": "MEASURED",
        "handoff_delivery": "HOOK_INJECT",
        "transcript_enrichment": True,
        "watcher_survival": True,
    },
    "codex": {
        "guard_enforcement": True,
        "usage_telemetry": "MEASURED",
        "handoff_delivery": "HOOK_INJECT",
        "transcript_enrichment": True,
        "watcher_survival": True,
    },
    "antigravity": {
        "guard_enforcement": False,
        "usage_telemetry": "UNAVAILABLE",
        "handoff_delivery": "MANUAL_RESTART",
        "transcript_enrichment": True,
        "watcher_survival": False,
    },
}


class HarnessCapabilityError(ValueError):
    """Raised when a workflow requires capabilities unavailable on the chosen harness."""


def capability_matrix() -> dict[str, dict[str, Any]]:
    return json.loads(json.dumps(CAPABILITY_MATRIX))


def harness_capabilities(harness: str) -> dict[str, Any]:
    key = harness.strip().lower()
    if key not in CAPABILITY_MATRIX:
        raise HarnessCapabilityError(f"unknown harness: {harness}")
    return dict(CAPABILITY_MATRIX[key])


def check_workflow_requirements(
    harness: str,
    required: dict[str, Any],
) -> tuple[bool, list[str]]:
    """Refuse workflows whose required capabilities are unavailable on `harness` (F33)."""
    caps = harness_capabilities(harness)
    missing: list[str] = []
    for cap, expected in required.items():
        actual = caps.get(cap)
        if isinstance(expected, bool):
            if bool(actual) is not expected:
                missing.append(f"{cap}: required={expected}, actual={actual}")
        elif isinstance(expected, (list, tuple, set, frozenset)):
            if actual not in expected:
                missing.append(f"{cap}: required in {sorted(expected)}, actual={actual}")
        elif actual != expected:
            missing.append(f"{cap}: required={expected}, actual={actual}")
    return (not missing), missing


def validate_never_run_patterns(patterns: list[str]) -> list[re.Pattern[str]]:
    """Compile and validate all `never_run` regex patterns before dispatch (F4)."""
    if not isinstance(patterns, list):
        raise ValueError("never_run must be a list of regex strings")
    compiled: list[re.Pattern[str]] = []
    for idx, pat in enumerate(patterns):
        if not isinstance(pat, str) or not pat.strip():
            raise ValueError(f"never_run[{idx}] must be a non-empty string")
        try:
            compiled.append(re.compile(pat))
        except re.error as exc:
            raise ValueError(f"never_run[{idx}] invalid regex {pat!r}: {exc}") from exc
    return compiled


def extract_shell_command(payload: dict[str, Any]) -> str:
    tool = payload.get("tool_name")
    inp = payload.get("tool_input")
    if not isinstance(inp, dict):
        return ""
    if tool and tool not in SHELL_TOOLS and "command" not in inp and "cmd" not in inp:
        return ""
    raw = inp.get("command") if "command" in inp else inp.get("cmd")
    if isinstance(raw, list):
        return " ".join(str(x) for x in raw)
    return raw if isinstance(raw, str) else ""


def evaluate_guard_call(
    payload: Any,
    *,
    never_run_patterns: list[str] | None = None,
    no_edit: bool = False,
    edit_tools: set[str] | frozenset[str] | None = None,
    fail_closed: bool = True,
) -> dict[str, Any]:
    """Evaluate a PreToolUse guard payload with explicit fail-closed semantics (F4)."""
    try:
        if not isinstance(payload, dict):
            if fail_closed:
                return {
                    "blocked": True,
                    "exit_code": 2,
                    "kind": "malformed_payload",
                    "pattern": None,
                    "command": "",
                    "reason": "guard failed closed: malformed PreToolUse payload",
                }
            return {"blocked": False, "exit_code": 0, "kind": "allow", "pattern": None, "command": "", "reason": ""}

        edits = edit_tools if edit_tools is not None else DEFAULT_EDIT_TOOLS
        if no_edit and payload.get("tool_name") in edits:
            return {
                "blocked": True,
                "exit_code": 2,
                "kind": "no_edit",
                "pattern": None,
                "command": "",
                "reason": "this agent judges the change and edits no file",
            }

        if MERGE_PATTERN.search(json.dumps(payload.get("tool_input"))):
            return {
                "blocked": True,
                "exit_code": 2,
                "kind": "forbid_merge",
                "pattern": "gh pr merge",
                "command": extract_shell_command(payload),
                "reason": "the foreman merges pull requests; an agent never runs gh pr merge",
            }

        patterns = never_run_patterns or []
        compiled = validate_never_run_patterns(patterns)
        cmd = extract_shell_command(payload)
        if cmd:
            for raw_pat, regex in zip(patterns, compiled):
                if regex.search(cmd):
                    return {
                        "blocked": True,
                        "exit_code": 2,
                        "kind": "never_run",
                        "pattern": raw_pat,
                        "command": cmd,
                        "reason": f"command blocked by project never_run pattern {raw_pat!r}; task stopped for the person",
                    }
        return {"blocked": False, "exit_code": 0, "kind": "allow", "pattern": None, "command": cmd, "reason": ""}
    except Exception as exc:
        if fail_closed:
            return {
                "blocked": True,
                "exit_code": 2,
                "kind": "guard_error",
                "pattern": None,
                "command": "",
                "reason": f"guard failed closed on internal error: {exc}",
            }
        return {"blocked": False, "exit_code": 0, "kind": "error_allow", "pattern": None, "command": "", "reason": str(exc)}


def run_adapter_contract_checks(
    harness: str,
    *,
    guard_fn: Callable[[Any], dict[str, Any]],
    transcript_fn: Callable[[str | None], dict[str, Any]],
    handoff_fn: Callable[[], bool],
    watcher_fn: Callable[[], bool],
) -> dict[str, Any]:
    """Run standardized adapter contract checks to back the capability matrix (F33)."""
    results: dict[str, bool] = {}

    # 1. Guard denies forbidden merge command and fails closed on malformed payload.
    deny = guard_fn({"tool_name": "Bash", "tool_input": {"command": "gh pr merge 12"}})
    malformed = guard_fn("not-a-dict")
    results["guard_denial"] = bool(deny.get("blocked") and deny.get("exit_code") == 2)
    results["malformed_events_fail_closed"] = bool(malformed.get("blocked") and malformed.get("exit_code") == 2)

    # 2. Missing transcript returns UNOBSERVABLE / graceful status rather than crashing.
    missing_tx = transcript_fn(None)
    results["missing_transcript_handled"] = missing_tx.get("status") in ("UNOBSERVABLE", "UNAVAILABLE", "EMPTY")

    # 3. Interrupted tool call in transcript is tolerated without raising.
    interrupted_tx = transcript_fn('{"type":"tool_use","name":"Bash"}\n{truncated')
    results["interrupted_tool_call_handled"] = isinstance(interrupted_tx, dict)

    # 4. Handoff delivery and watcher survival.
    results["handoff_delivery"] = bool(handoff_fn())
    results["watcher_survival"] = bool(watcher_fn())

    return {
        "harness": harness,
        "declared_capabilities": harness_capabilities(harness),
        "checks": results,
        "all_passed": all(results.values()),
    }

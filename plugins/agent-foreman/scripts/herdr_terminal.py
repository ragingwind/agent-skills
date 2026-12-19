"""Foreman terminal operations on a saved Herdr machine, tab and pane."""
import json
import os
import shlex
import subprocess


STATES = {"idle": "ready", "done": "ready", "working": "working", "blocked": "blocked"}
DISCONNECTED = {"server_not_running", "server_disconnected", "machine_disconnected", "connection_error"}


class HerdrError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _prefix(ref):
    machine = ref.get("machine")
    if machine and machine != "local":
        return ["herdr", f"--machine={machine}"]
    if ref.get("session"):
        return ["herdr", f"--session={ref['session']}"]
    if ref.get("socket"):
        return ["env", "-u", "HERDR_SESSION", f"HERDR_SOCKET_PATH={ref['socket']}", "herdr"]
    return ["env", "-u", "HERDR_SESSION", "-u", "HERDR_SOCKET_PATH", "herdr"]


def _output(completed):
    if completed.returncode:
        message = (completed.stderr or completed.stdout or "").strip()
        try:
            error = json.loads(message).get("error", {})
        except (ValueError, AttributeError):
            error = {}
        if not isinstance(error, dict):
            error = {}
        if not error and message == "Error: Custom { kind: Other, error: EmptyResponse }":
            error = {"code": "server_disconnected", "message": "Herdr closed its connection during the request"}
        raise HerdrError(error.get("code"), error.get("message") or message or
                         f"herdr returned {completed.returncode}")
    return completed.stdout


def _run(ref, *args):
    return _output(subprocess.run([*_prefix(ref), *args], capture_output=True, text=True))


def _parse(output):
    try:
        result = json.loads(output)["result"]
    except (TypeError, ValueError, KeyError) as error:
        raise RuntimeError("Herdr did not return a valid API response") from error
    if not isinstance(result, dict):
        raise RuntimeError("Herdr did not return a valid API response")
    return result


def _json(ref, *args):
    return _parse(_run(ref, *args))


def _value(value, description):
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"Herdr needs {description}")
    return value


def _details(ref, row):
    if not isinstance(row, dict) or any(
        row.get(field) != _value(ref.get(key), f"the saved {key} ID")
        for field, key in (("workspace_id", "workspace"), ("tab_id", "tab"),
                           ("pane_id", "pane"), ("terminal_id", "terminal_id"))
    ):
        raise ValueError("Herdr terminal no longer matches the saved workspace, tab and pane")
    return row


def _pane(ref):
    return _details(ref, _json(ref, "pane", "get", ref["pane"]).get("pane"))


def _state(row):
    state = STATES.get(row.get("agent_status"), "unknown")
    if row.get("launch_pending") or state == "ready" and row.get("interactive_ready") is False:
        state = "unknown"
    cwd = row.get("foreground_cwd") or row.get("cwd")
    return {"state": state, **({"cwd": cwd} if isinstance(cwd, str) and cwd else {})}


def _terminal_error(error):
    if error.code in ("pane_not_found", "agent_not_running"):
        return {"state": "exited"}
    if error.code in DISCONNECTED:
        return {"state": "disconnected", "error": str(error)}
    raise error


def open_terminal(machine, cwd, label, argv, workspace=None, connection=None):
    if machine:
        _value(machine, "a machine name")
    if not os.path.isabs(_value(cwd, "an absolute working directory")):
        raise ValueError("Herdr needs an absolute working directory on its machine")
    label = _value(label, "a tab label")
    if (not isinstance(argv, (tuple, list)) or not argv
            or any(not isinstance(arg, str) or "\0" in arg for arg in argv)
            or not argv[0] or argv[0].startswith("-")):
        raise ValueError("Herdr needs a command and its argument strings")

    ref = {"backend": "herdr", "machine": machine or "local"}
    if ref["machine"] == "local" and connection is not None:
        ref.update({k: connection[k] for k in ("session", "socket") if connection.get(k)})
    elif ref["machine"] == "local":
        if os.environ.get("HERDR_SESSION"):
            ref["session"] = os.environ["HERDR_SESSION"]
        elif os.environ.get("HERDR_SOCKET_PATH"):
            ref["socket"] = os.environ["HERDR_SOCKET_PATH"]

    workspace_id = None
    if workspace is not None:
        _value(workspace, "a workspace name or ID")
        workspaces = _json(ref, "workspace", "list")["workspaces"]
        matches = [item for item in workspaces if workspace in (item.get("label"), item.get("workspace_id"))]
        if len(matches) > 1:
            raise ValueError(f"more than one Herdr workspace matches {workspace!r}; use its full ID")
        if matches:
            workspace_id = _value(matches[0].get("workspace_id"), "a workspace ID")

    ref["workspace_owned"] = workspace_id is None
    if workspace_id is None:
        result = _json(ref, "workspace", "create", "--cwd", cwd, "--label", workspace or label, "--no-focus")
        workspace_id = _value(result["workspace"].get("workspace_id"), "a workspace ID")
    else:
        result = _json(ref, "tab", "create", "--workspace", workspace_id, "--cwd", cwd,
                       "--label", label, "--no-focus")

    pane = result["root_pane"]
    ref.update(workspace=workspace_id, tab=_value(result["tab"].get("tab_id"), "a tab ID"),
               pane=_value(pane.get("pane_id"), "a pane ID"),
               terminal_id=_value(pane.get("terminal_id"), "a terminal ID"))
    _details(ref, pane)
    if ref["workspace_owned"]:
        _run(ref, "tab", "rename", ref["tab"], label)
    command = ["/bin/sh", "-c", 'cd "$1" || exit; shift; exec "$@"', "foreman-cwd", cwd, *argv]
    _run(ref, "pane", "run", ref["pane"], "exec " + shlex.join(command))
    return ref


def inspect_terminal(ref):
    try:
        pane = _pane(ref)
        state = _state(pane)
        if state["state"] == "ready":
            try:
                agent = _details(ref, _json(ref, "agent", "get", ref["pane"]).get("agent"))
            except HerdrError as error:
                if error.code == "agent_not_found":
                    return {**state, "state": "unknown"}
                raise
            return {**state, **_state(agent)}
        return state
    except HerdrError as error:
        return _terminal_error(error)


def send(ref, text):
    try:
        agent = _details(ref, _json(ref, "agent", "get", ref["pane"]).get("agent"))
    except HerdrError as error:
        if error.code == "agent_not_found":
            raise RuntimeError("Herdr does not detect an agent in the saved terminal") from error
        raise
    # A harness can be in the foreground before Herdr recognizes its lifecycle
    # events. The task journal has already confirmed this turn can be submitted.
    if (not agent.get("agent") or agent.get("interactive_ready") is False or agent.get("launch_pending")
            or _state(agent)["state"] in ("working", "blocked")):
        raise RuntimeError("Herdr terminal is not ready to accept an agent prompt")
    _run(ref, "agent", "prompt", ref["pane"], text)


def read(ref):
    _pane(ref)
    return _run(ref, "pane", "read", ref["pane"], "--source", "recent-unwrapped", "--lines", "120")


def read_visible(ref):
    _pane(ref)
    return _run(ref, "pane", "read", ref["pane"], "--source", "visible", "--lines", "40")


def key(ref, key_name):
    _pane(ref)
    _run(ref, "pane", "send-keys", ref["pane"], key_name)


def rename(ref, label):
    _pane(ref)
    _run(ref, "tab", "rename", ref["tab"], _value(label, "a tab label"))


def label_pane(ref, label):
    """Set the pane's own label, which `herdr pane get` and `pane list` report."""
    _run(ref, "pane", "rename", ref["pane"], _value(label, "a pane label"))


def close(ref):
    try:
        _pane(ref)
    except HerdrError as error:
        if _terminal_error(error)["state"] == "exited":
            return
        raise
    if not ref.get("workspace_owned"):
        workspace = _json(ref, "workspace", "get", ref["workspace"]).get("workspace", {})
        if workspace.get("workspace_id") != ref["workspace"]:
            raise ValueError("Herdr did not confirm the borrowed workspace")
        tab = _json(ref, "tab", "get", ref["tab"]).get("tab", {})
        if tab.get("tab_id") != ref["tab"] or tab.get("workspace_id") != ref["workspace"]:
            raise ValueError("Herdr did not confirm the task's tab in the borrowed workspace")
        if not (workspace.get("tab_count", 0) > 1 or tab.get("pane_count", 0) > 1):
            raise RuntimeError("closing this pane would remove a borrowed Herdr workspace")
    _run(ref, "pane", "close", ref["pane"])


def wait_command(ref):
    _pane(ref)
    return [*_prefix(ref), "agent", "wait", ref["pane"], "--until", "blocked"]


def decode_wait(ref, completed):
    try:
        agent = _parse(_output(completed)).get("agent")
    except HerdrError as error:
        if error.code == "agent_not_found":
            return inspect_terminal(ref)
        return _terminal_error(error)
    return _state(_details(ref, agent))


def scan_machine(machine="local"):
    """List open Herdr agents on `machine` with their workspace and tab labels."""
    ref = {"backend": "herdr", "machine": machine or "local"}
    workspaces = {}
    for ws in _json(ref, "workspace", "list").get("workspaces") or []:
        if isinstance(ws, dict) and ws.get("workspace_id"):
            workspaces[ws["workspace_id"]] = ws.get("label") or ""
    tabs = {}
    for tab in _json(ref, "tab", "list").get("tabs") or []:
        if isinstance(tab, dict) and tab.get("tab_id"):
            tabs[tab["tab_id"]] = {"label": tab.get("label") or "", "workspace_id": tab.get("workspace_id") or ""}
    found = []
    for agent in _json(ref, "agent", "list").get("agents") or []:
        if not isinstance(agent, dict) or not agent.get("pane_id"):
            continue
        tab_id = agent.get("tab_id") or ""
        ws_id = agent.get("workspace_id") or tabs.get(tab_id, {}).get("workspace_id") or ""
        found.append({
            "machine": ref["machine"],
            "backend": "herdr",
            "workspace": ws_id,
            "workspace_label": workspaces.get(ws_id, ""),
            "tab": tab_id,
            "tab_label": tabs.get(tab_id, {}).get("label", ""),
            "pane": agent["pane_id"],
            "terminal_id": agent.get("terminal_id") or "",
            "agent": agent.get("agent") or "",
            "agent_status": agent.get("agent_status") or "",
            "cwd": agent.get("foreground_cwd") or agent.get("cwd") or "",
            "session_id": agent.get("session_id") or "",
        })
    return found

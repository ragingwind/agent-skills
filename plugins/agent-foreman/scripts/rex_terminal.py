"""Foreman terminal operations over an explicit Rex server connection."""
import json
import os
import re
import shutil
import subprocess


APP_REX = "/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"
REX_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z", re.I)
STYLE = re.compile(r"\x1b\[[0-9:;]*m|\x1b\]8;[^\x00-\x1f\x7f-\x9f]*\x1b\\")
CURSOR_FORWARD = re.compile(r"\x1b\[([0-9]{1,5})C")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _prefix(server, *, on_host=False):
    if not on_host and (not isinstance(server, str) or not server.strip() or server.startswith("-")):
        raise ValueError("Rex needs an explicit server address or host label")
    executable = shutil.which("rex")
    if not executable and os.path.isfile(APP_REX) and os.access(APP_REX, os.X_OK):
        executable = APP_REX
    if not executable:
        raise RuntimeError("rex is not on PATH and the Rex.app CLI was not found")
    return [executable, "--autostart=false"] if on_host else [executable, "--server", server, "--autostart=false"]


def _run(server, *args, on_host=False):
    result = subprocess.run([*_prefix(server, on_host=on_host), *args], capture_output=True, text=True)
    if result.returncode:
        message = result.stderr.strip() or f"Rex returned {result.returncode}"
        if result.returncode == 4:
            raise ConnectionError(message)
        if result.returncode == 3:
            raise FileNotFoundError(message)
        raise RuntimeError(message)
    return result.stdout


def _json(server, *args, on_host=False):
    output = _run(server, *args, on_host=on_host)
    try:
        data = json.loads(output)
    except ValueError as error:
        raise RuntimeError(f"invalid Rex response for {' '.join(args[:2])}") from error
    if not isinstance(data, dict):
        raise RuntimeError(f"invalid Rex response for {' '.join(args[:2])}")
    return data


def _id(value, kind):
    prefix = f"{kind}:"
    if not isinstance(value, str) or not value.startswith(prefix) or not REX_ID.fullmatch(value[len(prefix):]):
        raise ValueError(f"Rex needs a full {kind} ID")
    return value


def _target(ref):
    return (ref["server"], _id(ref["workspace"], "session"), _id(ref["tab"], "window"),
            _id(ref["pane"], "block"))


def list_hosts():
    """Configured Rex hosts from `rex hosts --json`: [{"label": str, "endpoints": [str]}]."""
    data = _json(None, "hosts", "--json", on_host=True)
    raw = data.get("hosts")
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        host = item.get("host") if isinstance(item.get("host"), dict) else item
        label = host.get("label")
        if not isinstance(label, str) or not label.strip():
            continue
        endpoints = host.get("endpoints")
        if not isinstance(endpoints, list):
            ep = host.get("endpoint")
            endpoints = [ep] if isinstance(ep, str) else []
        out.append({"label": label.strip(), "endpoints": [e for e in endpoints if isinstance(e, str)]})
    return out


def _endpoint_ssh_target(endpoint):
    """Extract the SSH host/alias (or user@host) from an ssh:// endpoint, or None."""
    if not isinstance(endpoint, str):
        return None
    ep = endpoint.strip()
    if ep.startswith("ssh://"):
        body = ep[len("ssh://"):].split("/", 1)[0]
    elif "://" in ep:
        return None
    else:
        body = ep.split("/", 1)[0]
    if body.endswith(":22"):
        body = body[:-3]
    return body or None


def match_host(ssh_target, hosts=None):
    """Find the Rex host label whose endpoint matches `ssh_target`, or None."""
    if not isinstance(ssh_target, str) or not ssh_target.strip():
        return None
    want = ssh_target.strip()
    if want.endswith(":22"):
        want = want[:-3]
    entries = list_hosts() if hosts is None else hosts
    matches = []
    for entry in entries:
        label = entry.get("label")
        for ep in entry.get("endpoints") or []:
            if _endpoint_ssh_target(ep) == want and label not in matches:
                matches.append(label)
    if len(matches) > 1:
        raise ValueError(f"more than one Rex host matches SSH target {ssh_target!r}: {', '.join(matches)}")
    return matches[0] if matches else None


def open_terminal(server, cwd, label, argv, workspace=None):
    if not isinstance(cwd, str) or not cwd.startswith("/"):
        raise ValueError("Rex needs an absolute working directory on its server")
    if (not isinstance(argv, (tuple, list)) or not argv or not all(isinstance(arg, str) for arg in argv)
            or not argv[0] or argv[0].startswith("-")):
        raise ValueError("Rex needs a command and its argument strings")
    for name in (label, workspace if workspace is not None else label):
        if not isinstance(name, str) or not name.strip() or name.startswith("-"):
            raise ValueError("Rex session and window labels must be nonempty and cannot begin with a dash")

    session = None
    if workspace is not None:
        matches = [item for item in _json(server, "ls", "--json").get("sessions", [])
                   if workspace in (item.get("label"), item.get("session_id"))]
        if len(matches) > 1:
            raise ValueError(f"more than one Rex session matches {workspace!r}; use its full ID")
        if matches:
            session = _id(matches[0].get("session_id"), "session")

    # Rex may fall back to its home directory when --cwd is missing on the server.
    # Require the requested directory before starting the lead's argv.
    options = ["--cwd", cwd, "--keep-open", "--json"]
    command = ["--", "/bin/sh", "-c", 'cd "$1" || exit; shift; exec "$@"', "foreman-cwd", cwd, *argv]
    if session:
        window = _json(server, "window", "new", "-s", session, *options, "--focus=false", label, *command)
    else:
        created = _json(server, "new", *options, "--window", label, workspace or label, *command)
        session = _id(created.get("session_id"), "session")
        windows = created.get("initial_windows")
        if not isinstance(windows, list) or len(windows) != 1 or not isinstance(windows[0], dict):
            raise RuntimeError("Rex did not report the new session's window")
        window = windows[0]
    tab = _id(window.get("window_id"), "window")
    blocks = window.get("block_ids")
    if not isinstance(blocks, list) or len(blocks) != 1:
        raise RuntimeError("Rex did not report the new window's terminal")
    return {"backend": "rex", "server": server, "workspace": session, "tab": tab, "pane": _id(blocks[0], "block")}


def _verify_block(server, session, tab, pane, *, on_host=False):
    detail = _json(server, "block", "inspect", "-s", session, pane, "--json", on_host=on_host)
    block = detail.get("block")
    if (not isinstance(block, dict) or detail.get("session_id") != session
            or block.get("block_id") != pane or block.get("window_id") != tab):
        raise ValueError("Rex terminal no longer matches the saved session, window and block")


def inspect_terminal(ref):
    server, session, tab, pane = _target(ref)
    try:
        _verify_block(server, session, tab, pane)
        process = _json(server, "block", "call", "-s", session, "-b", pane, "process")
    except FileNotFoundError:
        return {"state": "exited"}
    result = process.get("last_exit")
    if isinstance(result, dict):
        return _exit_result(result)
    child = process.get("child")
    if not isinstance(child, dict) or not child.get("pid"):
        return {"state": "unknown"}
    foreground = process.get("foreground") or {}
    cwd = foreground.get("cwd") or child.get("cwd")
    return {"state": "running", **({"cwd": cwd} if isinstance(cwd, str) and cwd else {})}


def _input(ref, *commands):
    if inspect_terminal(ref)["state"] != "running":
        raise RuntimeError("Rex terminal is not accepting input")
    server, session, _, pane = _target(ref)
    for method, value in commands:
        _run(server, method, "-s", session, "-b", pane, "--", value)


def send(ref, text):
    _input(ref, ("send", text), ("send-key", "enter"))


def key(ref, key_name):
    _input(ref, ("send-key", key_name))


def read(ref):
    server, session, _, pane = _target(ref)
    return _run(server, "capture", "-s", session, "-b", pane, "--trim", "--unwrap")


def read_visible(ref):
    """Return the current viewport or require human trust when it cannot be verified."""
    server, session, _, pane = _target(ref)
    call = ("block", "call", "-s", session, "-b", pane)
    try:
        before = _json(server, *call, "size")
        rows = before.get("rows")
        columns = before.get("columns")
        if type(rows) is not int or rows <= 0 or type(columns) is not int or columns <= 0:
            return ""
        # Plain capture drops blank screen rows. Rex's VT format keeps them as
        # physical CRLF rows, including the empty row at the end of a viewport.
        frame = _json(server, *call, "format", '{"format":"vt","trim":false,"unwrap":false}')
        after = _json(server, *call, "size")
    except (FileNotFoundError, RuntimeError):
        return ""
    content = frame.get("content")
    if type(content) is not str or "id" in frame or (after.get("rows"), after.get("columns")) != (rows, columns):
        return ""
    lines = content.split("\r\n")
    if len(lines) < rows:
        return ""
    screen = [CURSOR_FORWARD.sub(lambda match: " " * min(int(match[1]), columns), STYLE.sub("", line))
              for line in lines[-rows:]]
    return "\n".join(screen) if all(not CONTROL.search(line) for line in screen) else ""


def rename(ref, label):
    server, session, tab, _ = _target(ref)
    _run(server, "window", "rename", "-s", session, "--", tab, label)


def show_on_host(ref, label, pane_label):
    """From inside the saved Rex pane, using its task machine's connection:
    name the tab `label` (unless empty) and set the block's own label, which
    `rex block ls` and `block inspect` report."""
    _, session, tab, pane = _target(ref)
    if os.environ.get("REX_BLOCK") != pane:
        raise ValueError("this process is not in the saved Rex pane")
    _verify_block(None, session, tab, pane, on_host=True)
    if label:
        _run(None, "window", "rename", "-s", session, "--", tab, label, on_host=True)
    _run(None, "block", "rename", "-s", session, "--", pane, pane_label, on_host=True)


def close(ref):
    server, session, _, pane = _target(ref)
    try:
        _run(server, "block", "close", "-s", session, "--", pane)
    except FileNotFoundError:
        pass


def exit_command(ref):
    server, session, _, pane = _target(ref)
    return [*_prefix(server), "wait", "-s", session, "--json", "--", pane]


def _exit_result(payload):
    code = payload.get("exit_code")
    return {"state": "exited", **({"exit_code": code} if type(code) is int else {})}


def decode_exit(ref, completed):
    """Interpret Rex wait's event before its status, since a child can exit 4."""
    if completed.stdout.strip():
        try:
            payload = json.loads(completed.stdout)
        except ValueError as error:
            raise RuntimeError("invalid Rex wait response") from error
        if isinstance(payload, dict):
            if type(payload.get("exit_code")) is int:
                return _exit_result(payload)
            if completed.returncode == 1 and payload.get("block_id") == ref["pane"]:
                return {"state": "exited"}
        raise RuntimeError("invalid Rex wait response")
    if completed.returncode == 4:
        return {"state": "disconnected", "error": completed.stderr.strip() or "Rex server disconnected"}
    if completed.returncode == 3:
        return {"state": "exited"}
    raise RuntimeError(completed.stderr.strip() or f"rex wait returned {completed.returncode}")

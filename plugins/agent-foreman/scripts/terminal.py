#!/usr/bin/env python3
"""Control the interactive lead identified by a project and task."""
import argparse
import asyncio
from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

import adapters
from common import utc_now
import config
from launch import write_atomic
from remote import remote_argv


def backend(ref):
    if ref["backend"] == "rex":
        import rex_terminal
        return rex_terminal
    if ref["backend"] == "herdr":
        import herdr_terminal
        return herdr_terminal
    raise ValueError("unknown terminal backend")


def worker(ref, operation, *options):
    command = ["python3", ref["bundle"] + "/scripts/terminal_wait.py", operation,
               ref["task_dir"], ref["launch_id"], *options]
    return remote_argv(ref["ssh_target"], command) if ref.get("ssh_target") else command


def persist(path, ref):
    write_atomic(str(path), json.dumps(ref, ensure_ascii=False) + "\n")


@contextmanager
def locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def journal_result(output):
    # Remote login shells may prepend their own startup message.
    lines = output.strip().splitlines()
    try:
        result = json.loads(lines[-1] if lines else "")
    except ValueError as error:
        raise RuntimeError("task-machine journal command returned no valid result") from error
    if not isinstance(result, dict) or not isinstance(result.get("state"), str):
        raise RuntimeError("task-machine journal command returned no state")
    return result


def worker_failure(ref, code, stderr):
    detail = stderr.strip()
    if ref.get("ssh_target") and code == 255:
        return ConnectionError(detail or "SSH lost the task-machine journal connection")
    return RuntimeError(detail or f"task-machine journal command exited {code}")


def sync_worker(ref, operation, *args, data=None):
    proc = subprocess.run(worker(ref, operation, *args), input=data, capture_output=True, text=True)
    if proc.returncode:
        raise worker_failure(ref, proc.returncode, proc.stderr)
    if operation != "save-ref":
        return journal_result(proc.stdout)


def boundary(ref):
    options = ["--cursor", str(ref.get("cursor", 0))]
    if ref.get("generation"):
        options += ["--generation", ref["generation"]]
        if ref.get("previous_turn"):
            options += ["--previous-turn", ref["previous_turn"]]
    if ref.get("generation") or ref.get("initial_prompt"):
        options += ["--initial", "submitted"]
    return options


async def wait_result(ref, until, timeout, after=None):
    adapter = backend(ref)
    args = worker(ref, until, *boundary(ref), "--timeout", str(timeout), "--after", str(after or 0))
    children = []
    jobs = {}
    try:
        commands = [("journal", args)]
        if ref["backend"] == "rex":
            commands.append(("exit", adapter.exit_command(ref)))
        else:
            commands.append(("native", adapter.wait_command(ref)))
        for name, command in commands:
            proc = await asyncio.create_subprocess_exec(*command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            children.append(proc)
            jobs[asyncio.create_task(proc.communicate())] = (name, proc)
        deadline = asyncio.get_running_loop().time() + timeout
        while jobs:
            remaining = max(0, deadline - asyncio.get_running_loop().time())
            done, _ = await asyncio.wait(jobs, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                return {"state": "timeout"}
            # A durable hook answer takes priority over a simultaneous native exit.
            for job in sorted(done, key=lambda j: jobs[j][0] != "journal"):
                name, proc = jobs.pop(job)
                out, err = job.result()
                if name == "journal":
                    if proc.returncode:
                        raise worker_failure(ref, proc.returncode, err.decode(errors="replace"))
                    return journal_result(out)
                result = subprocess.CompletedProcess([], proc.returncode, out.decode(errors="replace"),
                                                     err.decode(errors="replace"))
                if name == "exit":
                    return adapter.decode_exit(ref, result)
                native = adapter.decode_wait(ref, result)
                if native["state"] == "blocked" and after is None:
                    return {**native, "offset": ref.get("cursor", 0)}
                if native["state"] in ("disconnected", "exited"):
                    return native
                # Idle alone cannot identify which turn completed; keep the journal wait.
    finally:
        for proc in children:
            if proc.returncode is None:
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
        await asyncio.gather(*(proc.wait() for proc in children))
        await asyncio.gather(*jobs, return_exceptions=True)


def _task_loop(ref):
    """Read loop.json for the task on its machine, returning {} when unreadable."""
    command = ["cat", ref["task_dir"] + "/loop.json"]
    proc = subprocess.run(remote_argv(ref["ssh_target"], command) if ref.get("ssh_target") else command,
                          capture_output=True, text=True)
    if proc.returncode != 0:
        return {}
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def task_lead(ref):
    """The lead's profile from the task's loop.json, which a profile switch rewrites."""
    lead = _task_loop(ref).get("lead_profile")
    if not isinstance(lead, str):
        raise ValueError(f"cannot read lead_profile from {ref['task_dir']}/loop.json")
    return lead


def launch(path, args, cfg, old):
    if old and old["state"] != "closed":
        raise ValueError("terminal already recorded; inspect or close it before starting another")
    if args.command == "resume":
        if not old:
            raise ValueError("resume needs a saved terminal")
        ref = dict(old)
        for key in ("cursor", "generation", "previous_turn", "trust_attempted", "workspace", "tab", "pane", "terminal_id"):
            ref.pop(key, None)
        lead = task_lead(ref)
        if lead not in cfg["profiles"]:
            raise ValueError(f"loop.json names {lead}, which is not a launch profile")
        kind = adapters.kind_of(cfg["profiles"][lead])
        if kind != ref["kind"]:
            raise ValueError(f"the lead moved to {lead}, a {kind} profile; the saved {ref['kind']} session "
                             "cannot resume there, so start a new lead")
        ref["profile"] = lead
        loop_effort = _task_loop(ref).get("lead_effort")
        effort = getattr(args, "effort", None) or (loop_effort if isinstance(loop_effort, str) else None) or ref.get("effort")
    else:
        machine = args.machine
        policy = config.terminal_settings(cfg, machine=machine)
        if policy.get("backend") not in ("rex", "herdr"):
            raise ValueError("unknown terminal backend in project settings")
        if machine not in cfg.get("machines", {}):
            raise ValueError("machine is not configured for this project")
        target = None
        if machine != "local":
            target = config.project_machines(cfg=cfg, machine=machine).get(machine)
            if not target or not target["enabled"]:
                raise ValueError("remote machine is unavailable")
        if policy["backend"] == "rex" and not config.valid_rex_server(policy.get("server")):
            if machine != "local":
                import rex_terminal
                ssh_target = target["target"]
                matched = rex_terminal.match_host(ssh_target)
                if not matched:
                    raise ValueError(
                        f"machine {machine}: no Rex host matches SSH target {ssh_target!r}; "
                        f"add it with `rex hosts add` or set terminal.servers.{machine}"
                    )
                policy = {**policy, "server": matched}
            else:
                raise ValueError("project settings need a Rex server for this machine")
        for field in ("bundle", "cwd", "task_dir"):
            if not os.path.isabs(getattr(args, field)):
                raise ValueError(f"{field} must be an absolute path on the task machine")
        if args.profile not in cfg["profiles"]:
            raise ValueError("unknown launch profile")
        ref = {**policy, "machine": machine, "cwd": args.cwd, "task_dir": args.task_dir,
               "workspace_label": cfg["workspace"], "bundle": args.bundle, "profile": args.profile, "kind": adapters.kind_of(cfg["profiles"][args.profile]),
               "session_id": str(uuid.UUID(args.session_id)) if args.session_id else str(uuid.uuid4())}
        if target is not None:
            ref["ssh_target"] = target["target"]
        effort = getattr(args, "effort", None)
        if not effort and machine == "local" and os.path.isfile(os.path.join(args.task_dir, "loop.json")):
            saved_effort = config.read_settings(os.path.join(args.task_dir, "loop.json")).get("lead_effort")
            if isinstance(saved_effort, str) and saved_effort in config.EFFORTS:
                effort = saved_effort
    if effort:
        ref["effort"] = effort
    ref.update(task=args.task, project=args.project, launch_id=uuid.uuid4().hex,
               initial_prompt=bool(args.initial_prompt), launched_at=utc_now(), state="opening")
    command = ["python3", ref["bundle"] + "/scripts/launch.py", ref["profile"], "--name", args.task,
               "--launch-id", ref["launch_id"], "--task-dir", ref["task_dir"]]
    command += ["--resume" if args.command == "resume" else "--session-id", ref["session_id"]]
    if effort:
        command += ["--effort", effort]
    if ref["kind"] == "codex":
        command.append("--managed-turn")
    if args.initial_prompt:
        command += ["--initial-prompt", args.initial_prompt]
    command = ["python3", ref["bundle"] + "/scripts/terminal_wait.py", "run", ref["task_dir"],
               ref["launch_id"], "--", *command]
    adapter = backend(ref)
    target = ref.get("server") if ref["backend"] == "rex" else ref["machine"]
    # The server can create a terminal even if the acknowledgement never arrives.
    persist(path, ref)
    options = {"workspace": ref["workspace_label"]}
    if args.command == "resume" and ref["backend"] == "herdr":
        options["connection"] = ref
    ids = adapter.open_terminal(target, ref["cwd"], args.task, command, **options)
    ref.update(ids, state="open", mirror_pending=True)
    persist(path, ref)
    save_task_ref(path, ref)
    return ref


def save_task_ref(path, ref):
    mirrored = {k: v for k, v in ref.items() if k != "mirror_pending"}
    sync_worker(ref, "save-ref", data=json.dumps(mirrored))
    ref.pop("mirror_pending", None)
    persist(path, ref)


def pane_trust(ref, reserve_trust=None, answer=True):
    """clone.trust on the saved pane. With answer=False it only reports whether
    the owned clone's harness shows its input line, and never types."""
    from clone import trust

    saved = {ref["machine"]: {"target": ref["ssh_target"], "enabled": True}} if ref.get("ssh_target") else {}
    return trust(ref["machine"], ref["pane"], ref["cwd"], ref["kind"], 1, saved, ref, reserve_trust, answer=answer)


CODEX_SUBMIT_WAIT = 2.0
CODEX_SUBMIT_POLL = 0.25


def _codex_working(ref, adapter):
    snap = sync_worker(ref, "snapshot", *boundary(ref))
    if snap.get("state") in ("working", "blocked", "reply", "exited"):
        return True
    try:
        screen = adapter.read_visible(ref) if hasattr(adapter, "read_visible") else ""
    except Exception:
        screen = ""
    if isinstance(screen, str) and screen:
        tail = "\n".join(line for line in screen.splitlines() if line.strip())[-1000:].lower()
        if "esc to interrupt" in tail or "working (" in tail:
            return True
    return False


def confirm_codex_send(ref, adapter):
    """Confirm a Codex pane started the submitted turn; retry Enter once if it stayed in the input box."""
    for attempt in range(2):
        deadline = time.monotonic() + CODEX_SUBMIT_WAIT
        while True:
            if _codex_working(ref, adapter):
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(CODEX_SUBMIT_POLL, remaining))
        if attempt == 0:
            adapter.key(ref, "Enter")
    raise RuntimeError("Codex pane did not start the turn after retrying Enter; inspect the pane")


def startup_ready(ref, timeout, trust_result):
    """Readiness for an empty initial prompt: SessionStart in the journal, or
    the input line on screen for a harness that sends SessionStart only with
    its first prompt. Answering trust alone is not readiness."""
    from clone import TRUST_POLL

    deadline = time.monotonic() + timeout
    if trust_result and trust_result["ready"]:
        return {"state": "ready"}
    while True:
        result = asyncio.run(wait_result(ref, "ready", min(TRUST_POLL, max(0, deadline - time.monotonic())), after=0))
        if result["state"] != "timeout" or time.monotonic() >= deadline:
            return result
        if pane_trust(ref, answer=False)["ready"]:
            return {"state": "ready"}


def startup_trust(path, ref, wait):
    if ref.get("generation") and wait:
        raise ValueError("the startup turn has finished; use wait for the current turn")
    if ref.get("trust_attempted") or sync_worker(ref, "snapshot")["state"] != "starting":
        if wait:
            # Reattach without sending keys. The journal decides readiness.
            return None
        raise ValueError("the lead has already started or received trust input; inspect the pane")

    def reserve_trust():
        ref["trust_attempted"] = True
        persist(path, ref)

    result = pane_trust(ref, reserve_trust)
    if result.get("error"):
        raise ValueError(result["error"])
    return result


def scan_open(args):
    """Scan configured machines for open agents/panes not yet tracked for this project."""
    import herdr_terminal
    import re as _re
    cfg = config.load(args.project)
    directory = Path(config.project_dir(args.project)) / "terminals"
    tracked_panes = set()
    for p in directory.glob("*.json") if directory.is_dir() else []:
        saved = config.read_settings(str(p))
        if saved.get("state") in ("opening", "open") and saved.get("pane"):
            tracked_panes.add((saved.get("machine") or "local", saved["pane"]))
    work_ids = set()
    work_file = config.work_path(args.project)
    if os.path.isfile(work_file):
        doc = config.read_settings(work_file)
        for item in doc.get("items", []):
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                work_ids.add(item["id"])
    hosts = cfg.get("machines") if isinstance(cfg.get("machines"), dict) else {}
    target_machines = [args.machine] if args.machine else list(hosts)
    workspace_label = cfg.get("workspace") or ""
    key = args.project.replace("/", "-")
    candidates, unmatched, errors = [], [], []
    for machine in target_machines:
        policy = config.terminal_settings(cfg, machine=machine)
        if policy.get("backend") != "herdr":
            continue
        try:
            items = herdr_terminal.scan_machine(machine)
        except (OSError, RuntimeError, ValueError) as exc:
            errors.append({"machine": machine, "error": str(exc)})
            continue
        checkout = os.path.expanduser(hosts.get(machine, "")) if machine == "local" else (hosts.get(machine) or "")
        clone_marker = f"/agent-foreman/work/{key}/"
        for entry in items:
            if (machine, entry["pane"]) in tracked_panes:
                continue
            reasons = []
            if workspace_label and entry.get("workspace_label") == workspace_label:
                reasons.append("workspace")
            cwd = entry.get("cwd") or ""
            if cwd and ((checkout and (cwd == checkout or cwd.startswith(checkout.rstrip("/") + "/")))
                        or clone_marker in cwd):
                reasons.append("cwd")
            tab_label = entry.get("tab_label") or ""
            m_issue = _re.search(r"\bissue-(\d+)\b", tab_label, _re.I)
            if m_issue or any(wid and wid in tab_label.split() for wid in work_ids):
                reasons.append("name")
            if reasons:
                candidates.append({**entry, "matched_by": reasons})
            else:
                unmatched.append(entry)
    return {"project": args.project, "candidates": candidates, "unmatched": unmatched, "errors": errors}


def adopt_terminal(path, args, cfg, old):
    """Record an already-open tab/pane as adopted (not launched by the foreman)."""
    if old and old.get("state") != "closed":
        raise ValueError("terminal already recorded; inspect or close it before adopting another")
    machine = args.machine or "local"
    if machine not in cfg.get("machines", {}):
        raise ValueError("machine is not configured for this project")
    policy = config.terminal_settings(cfg, machine=machine)
    kind_backend = args.backend or policy.get("backend") or "herdr"
    if kind_backend not in ("herdr", "rex"):
        raise ValueError("backend must be herdr or rex")
    ref = {
        "backend": kind_backend,
        "machine": machine,
        "project": args.project,
        "task": args.task,
        "pane": args.pane,
        "state": "open",
        "adopted": True,
        "adopted_at": utc_now(),
    }
    if args.workspace:
        ref["workspace"] = args.workspace
    if args.tab:
        ref["tab"] = args.tab
    if args.terminal_id:
        ref["terminal_id"] = args.terminal_id
    if args.cwd:
        ref["cwd"] = args.cwd
    if kind_backend == "rex":
        server = args.server or policy.get("server")
        if not config.valid_rex_server(server):
            raise ValueError("adopt on Rex requires --server or a configured Rex server")
        ref["server"] = server
    persist(path, ref)
    return ref


def execute(args):
    if not config.REPO.fullmatch(args.project) or (args.command not in ("list", "scan") and not config.NAME.fullmatch(args.task)):
        raise ValueError("expected a repository owner/name and a task ID")
    directory = Path(config.project_dir(args.project)) / "terminals"
    if args.command == "list":
        return {"terminals": [config.read_settings(str(path)) for path in sorted(directory.glob("*.json"))]}
    if args.command == "scan":
        return scan_open(args)
    path = directory / (args.task + ".json")
    with locked(path):
        ref = config.read_json(str(path)) if path.exists() else None
        op = args.command
        if op in ("start", "resume"):
            return launch(path, args, config.load(args.project), ref)
        if op == "adopt":
            return adopt_terminal(path, args, config.load(args.project), ref)
        if ref is None:
            raise ValueError("no saved terminal for this task")
        if ref["state"] == "opening":
            if op == "close" and args.confirm_absent:
                ref["state"] = "closed"
                persist(path, ref)
            elif op != "inspect":
                raise ValueError("launch acknowledgement missing; inspect the saved server before retrying")
            return ref
        if op in ("inspect", "close") and ref["state"] == "closed":
            return ref
        if ref["state"] != "open":
            raise ValueError("terminal is closed")
        adapter = backend(ref)
        if op == "close":
            if args.confirm_absent:
                raise ValueError("--confirm-absent is only valid for an unacknowledged launch")
            if ref.get("adopted") and not getattr(args, "force", False):
                raise ValueError("this terminal was adopted, not created by the foreman; ask the person and pass --force to close it")
            adapter.close(ref)
            ref["state"] = "closed"
            persist(path, ref)
            return {"state": "closed"}
        if ref.get("mirror_pending"):
            save_task_ref(path, ref)
        if op == "read":
            return {"text": adapter.read(ref)}
        if op == "rename":
            adapter.rename(ref, args.label)
            return {"label": args.label}
        if op == "trust":
            trust_result = startup_trust(path, ref, args.wait)
            if not args.wait:
                return trust_result
            if trust_result and not (trust_result["answered"] or trust_result["ready"]):
                return {**trust_result, "state": "needs-inspection"}
        else:
            native = adapter.inspect_terminal(ref)
            if native["state"] in ("exited", "disconnected"):
                return native
            if ref.get("adopted") and not ref.get("bundle"):
                if op == "inspect":
                    return {**ref, "terminal": native}
                if op == "send":
                    if not args.text.strip():
                        raise ValueError("prompt must contain text")
                    adapter.send(ref, args.text)
                    return {"state": "submitted"}
                raise ValueError("adopted terminal has no foreman journal for wait; use inspect or read")
            snap = sync_worker(ref, "snapshot", *boundary(ref))
            if op == "inspect":
                return {**ref, "terminal": native, "journal": snap}
        if op == "send":
            first = snap["state"] == "starting" and not ref.get("initial_prompt")
            if snap["state"] not in ("ready", "reply") and not (first and pane_trust(ref, answer=False)["ready"]):
                raise ValueError(f"lead is {snap['state']}; inspect the existing turn before sending")
            if not args.text.strip():
                raise ValueError("prompt must contain text")
            ref.update(cursor=snap["offset"], generation=snap["generation"], previous_turn=snap.get("turn_id"))
            # A failed submit can mean the connection died after delivery. Preserve
            # the cursor and require reconciliation instead of repeating that input.
            persist(path, ref)
            adapter.send(ref, args.text)
            if ref.get("kind") == "codex":
                confirm_codex_send(ref, adapter)
            if not args.wait:
                return {"state": "submitted"}
    if op == "trust":
        # The native backend may still display the trust prompt we just answered.
        # Subsequent approval requests and replies are delivered by launch hooks.
        if ref.get("initial_prompt"):
            result = asyncio.run(wait_result(ref, "reply", args.timeout, after=0))
        else:
            result = startup_ready(ref, args.timeout, trust_result)
        result.update(answered=bool(trust_result and trust_result["answered"]), ready=result["state"] in ("ready", "reply"),
                      waiting=result["state"] in ("timeout", "blocked"))
    else:
        result = asyncio.run(wait_result(ref, args.until, args.timeout, getattr(args, "after", None)))
    if result["state"] == "reply":
        result.setdefault("reply", None)  # Old bundles can report completion without the message.
    if result.get("conversation_id"):
        with locked(path):
            current = config.read_settings(str(path))
            if current.get("launch_id") == ref["launch_id"]:
                current["conversation_id"] = result["conversation_id"]
                persist(path, current)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "list", "scan", "adopt", "inspect", "send", "wait", "trust", "read", "rename", "close", "resume"):
        sub = commands.add_parser(name)
        sub.add_argument("--project", required=True)
        if name not in ("list", "scan"):
            sub.add_argument("--task", required=True)
        if name == "scan":
            sub.add_argument("--machine", help="scan only this machine (default: all configured machines)")
        if name == "adopt":
            sub.add_argument("--pane", required=True)
            sub.add_argument("--machine", default="local")
            sub.add_argument("--workspace")
            sub.add_argument("--tab")
            sub.add_argument("--terminal-id")
            sub.add_argument("--cwd")
            sub.add_argument("--backend", choices=("herdr", "rex"))
            sub.add_argument("--server")
        if name == "start":
            for field in ("cwd", "bundle", "profile", "task-dir"):
                sub.add_argument("--" + field, required=True)
            sub.add_argument("--session-id")
            sub.add_argument("--machine", default="local")
        if name in ("start", "resume"):
            sub.add_argument("--initial-prompt", default="Report ready for the Foreman brief and wait for instructions.")
            sub.add_argument("--effort", choices=config.EFFORTS, help="reasoning/model effort level for the lead")
        if name == "send":
            sub.add_argument("--text", required=True)
        if name in ("send", "trust"):
            sub.add_argument("--wait", action="store_true")
        if name in ("send", "wait", "trust"):
            sub.add_argument("--timeout", type=float, default=3600)
        if name in ("send", "wait"):
            sub.add_argument("--until", choices=("ready", "reply"), default="reply")
        if name == "wait":
            sub.add_argument("--after", type=int, help="wait past the preceding blocked result offset")
        if name == "close":
            sub.add_argument("--confirm-absent", action="store_true",
                             help="clear an unacknowledged start after confirming the terminal is absent")
            sub.add_argument("--force", action="store_true",
                             help="close an adopted terminal when the person explicitly asked")
        if name == "rename":
            sub.add_argument("--label", required=True)
    args = parser.parse_args(argv)
    if hasattr(args, "timeout") and (not math.isfinite(args.timeout) or args.timeout <= 0):
        parser.error("--timeout must be finite and positive")
    try:
        result = execute(args)
        print(json.dumps(result, ensure_ascii=False))
        if result.get("state") == "timeout":
            return 124
        return 1 if result.get("state") == "disconnected" else 0
    except ConnectionError as exc:
        print(json.dumps({"state": "disconnected", "error": str(exc)}))
        return 1
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"terminal.py: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

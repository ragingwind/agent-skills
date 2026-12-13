"""One foreground project wait. Run on the foreman's machine, outside task bundles."""
import asyncio
import json
import os
from pathlib import Path
import sys

import config
from events import cleanup_on_signal
from remote import remote_argv
import work

HERE = Path(__file__).resolve().parent
DISCOVERY_SECONDS = 3


def targets(repo):
    """A claim can precede launch. Only follow recorded active runs with a location."""
    items = work.validate(work.load(repo))
    result = {}
    for key, item in items.items():
        run = item.get("run") or {}
        if item["state"] != "active" or not run.get("machine") or not run.get("task_folder"):
            continue
        machine, folder = run["machine"], run["task_folder"]
        if not isinstance(machine, str) or not config.NAME.fullmatch(machine) or not isinstance(folder, str):
            raise ValueError(f"{key}: invalid machine or task folder")
        if not folder.startswith(("/", "~/")):
            raise ValueError(f"{key}: expected an absolute task folder or ~/ path")
        result[key] = (machine, os.path.join(folder, "status.jsonl"))
    return result


async def execute(command, timeout=None):
    proc = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    finally:
        if proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), 3)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
            except ProcessLookupError:
                pass
    if proc.returncode:
        raise RuntimeError(err.decode(errors="replace").strip()[-500:] or f"exit {proc.returncode}")
    return out.decode().splitlines()


async def monitor_command(repo, machine):
    if machine == config.LOCAL:
        return [sys.executable, str(HERE / "status.py")], None
    # Push the current monitor once per host. Leave the lead's terminal.json pinned.
    lines = await execute([sys.executable, str(HERE / "bundle.py"), "push", machine, "--project", repo], 120)
    pushed = json.loads("\n".join(lines))
    bundle, target = pushed["path"], pushed["target"]
    if not isinstance(target, str) or not target or target.startswith("-"):
        raise ValueError("bundle push returned no valid SSH target")
    if not isinstance(bundle, str) or not os.path.isabs(bundle):
        raise ValueError("bundle push returned no absolute path")
    return ["python3", os.path.join(bundle, "scripts/status.py")], target


async def file_command(monitor, path, args, timeout=None):
    prefix, target = monitor
    cmd = [*prefix, *args, "--file", path]
    if target:
        cmd = remote_argv(target, cmd)
        cmd[1:1] = ["-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3", "-o", "ConnectTimeout=15"]
    return await execute(cmd, timeout)


async def follow(repo, task, location, stall, monitors):
    machine, path = location
    for attempt in range(3):
        if machine not in monitors:
            monitors[machine] = asyncio.create_task(monitor_command(repo, machine))
        setup = monitors[machine]
        try:
            monitor = await asyncio.shield(setup)
            lines = await file_command(monitor, path, ["watch", "--stall", str(stall)])
            alerts = [json.loads(line) for line in lines if line.strip()]
            if not alerts or not all(isinstance(a, dict) and a.get("reason") and a.get("alert_id") for a in alerts):
                raise ValueError("file watcher returned no valid alerts")
            return [dict(a, project=repo, task=task, machine=machine) for a in alerts]
        except (OSError, ValueError, RuntimeError, KeyError, asyncio.TimeoutError) as exc:
            if monitors.get(machine) is setup:
                del monitors[machine]
            if attempt == 2:
                return [dict(project=repo, task=task, machine=machine, reason="watch-error",
                             error=str(exc) or type(exc).__name__)]
            await asyncio.sleep(2 ** attempt)


async def watch(repo, stall, interval):
    """Reconcile registrations until an alert or the next scheduled project review."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + interval
    monitors, workers = {}, {}
    try:
        while True:
            current = targets(repo)
            for key, (loc, worker) in list(workers.items()):
                if current.get(key) != loc:
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)
                    del workers[key]
            alerts = []
            for key, loc in current.items():
                if key not in workers:
                    workers[key] = loc, asyncio.create_task(follow(repo, key, loc, stall, monitors))
                elif workers[key][1].done():
                    alerts.extend(workers[key][1].result())
            remaining = deadline - loop.time()
            if remaining <= 0:
                alerts.append(dict(project=repo, reason="project-check"))
            if alerts:
                return alerts
            delay = min(DISCOVERY_SECONDS, remaining)
            if workers:
                await asyncio.wait([w for _, w in workers.values()], timeout=delay,
                                   return_when=asyncio.FIRST_COMPLETED)
            else:
                await asyncio.sleep(delay)
    finally:
        pending = [w for _, w in workers.values()] + list(monitors.values())
        for job in pending:
            job.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


async def dispatch(args):
    repo = args.project
    if args.command == "ack":
        loc = targets(repo).get(args.task)
        if not loc or loc[0] != args.machine:
            raise ValueError("ack needs --task and --machine matching an active run")
        monitor = await monitor_command(repo, args.machine)
        flags = [arg for key in args.alert for arg in ("--alert", key)]
        await file_command(monitor, loc[1], ["ack", *flags], 60)
        return 0
    if args.ignore_alert or args.machine or args.task:
        raise ValueError("watch --project follows all active runs; use ack for handled alerts")
    ops = config.load(repo)["ops"]
    alerts = await watch(repo, args.stall or ops["stall_minutes"], ops["check_minutes"] * 60)
    for alert in alerts:
        print(json.dumps(alert, ensure_ascii=False), flush=True)
    return int(any(a["reason"] == "watch-error" for a in alerts))


def main(args):
    cleanup_on_signal()
    try:
        return asyncio.run(dispatch(args))
    except (ValueError, RuntimeError, OSError, KeyError, asyncio.TimeoutError) as exc:
        print(f"status.py: {exc or type(exc).__name__}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130

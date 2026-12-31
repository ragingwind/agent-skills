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
SCREEN_LINES = 24
SCREEN_CHARS = 1500
SCREEN_TIMEOUT = 10
PULL_SECONDS = 60


def _pane_screen(repo, task):
    """Read the task's saved open terminal pane, returning (screen, error)."""
    path = Path(config.project_dir(repo)) / "terminals" / f"{task}.json"
    if not path.is_file():
        return None, None
    try:
        ref = config.read_json(str(path))
    except (OSError, ValueError) as exc:
        return None, str(exc) or type(exc).__name__
    if not isinstance(ref, dict) or ref.get("state") != "open":
        return None, None
    try:
        import terminal
        adapter = terminal.backend(ref)
        text = adapter.read_visible(ref) if hasattr(adapter, "read_visible") else ""
        if not (text and text.strip()):
            text = adapter.read(ref)
        lines = [line for line in (text or "").splitlines() if line.strip()][-SCREEN_LINES:]
        screen = "\n".join(lines)
        if len(screen) > SCREEN_CHARS:
            screen = screen[-SCREEN_CHARS:]
        return screen, None
    except Exception as exc:
        return None, str(exc) or type(exc).__name__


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


async def follow(repo, task, location, stall, monitors, start_timeout=None, extra_args=()):
    machine, path = location
    args = ["watch", "--stall", str(stall)]
    if start_timeout is not None:
        args += ["--start-timeout", str(start_timeout)]
    args += list(extra_args)
    for attempt in range(3):
        if machine not in monitors:
            monitors[machine] = asyncio.create_task(monitor_command(repo, machine))
        setup = monitors[machine]
        try:
            monitor = await asyncio.shield(setup)
            lines = await file_command(monitor, path, args)
            alerts = [json.loads(line) for line in lines if line.strip()]
            if not alerts or not all(isinstance(a, dict) and a.get("reason") and a.get("alert_id") for a in alerts):
                raise ValueError("file watcher returned no valid alerts")
            enriched = []
            for alert in alerts:
                item = dict(alert, project=repo, task=task, machine=machine)
                if item.get("reason") in ("silent-start", "idle-after-turn"):
                    try:
                        screen, err = await asyncio.wait_for(asyncio.to_thread(_pane_screen, repo, task),
                                                             SCREEN_TIMEOUT)
                    except asyncio.TimeoutError:
                        screen, err = None, "timed out reading terminal pane"
                    if screen is not None:
                        item["screen"] = screen
                    elif err:
                        item["screen_error"] = err
                enriched.append(item)
            return enriched
        except (OSError, ValueError, RuntimeError, KeyError, asyncio.TimeoutError) as exc:
            if monitors.get(machine) is setup:
                del monitors[machine]
            missing = "No such file or directory" in str(exc)
            if attempt == 2 or missing:
                return [dict(project=repo, task=task, machine=machine, reason="watch-error",
                             error=str(exc) or type(exc).__name__)]
            await asyncio.sleep(2 ** attempt)


def project_check(repo, current):
    """Revisit returned leads even when their one-shot alert was acknowledged."""
    check = dict(project=repo, reason="project-check")
    for task, (machine, journal) in current.items():
        if machine != config.LOCAL:
            continue
        path = Path(journal).expanduser()
        try:
            terminal = json.loads(path.with_name("terminal.json").read_text())
            launch = terminal.get("launch_id")
            if not launch or terminal.get("state") != "open":
                continue
            held, turn, ended = False, None, None
            with path.open() as rows:
                for line in rows:
                    row = json.loads(line)
                    event = row.get("event")
                    if event in ("hold", "unhold"):
                        held = event == "hold"
                    if row.get("agent") != task or row.get("launch_id") != launch:
                        continue
                    key = row.get("turn_id")
                    if event == "turn-start" and key and key != turn:
                        turn, ended = key, None
                    if event == "turn-end" and key and turn in (None, key):
                        turn, ended = key, row.get("time")
            if ended and not held:
                check.setdefault("followups", []).append(dict(task=task, turn_id=turn, ended_at=ended))
        except FileNotFoundError:
            continue  # A claim can precede launch.
        except (OSError, ValueError, AttributeError) as exc:
            check.setdefault("inspection_errors", []).append(dict(task=task, error=type(exc).__name__))
    return check


async def pull_problems(repo, delay):
    """Conflicts and failed checks on open pull requests. A merge causes them, not a lead, so no journal shows them."""
    await asyncio.sleep(delay)
    lines = await execute([sys.executable, str(HERE / "report.py"), "--project", repo, "--problems"], 180)
    return json.loads("\n".join(lines))


def new_problems(repo, problems):
    """Alert once per pull request, head and reason. `report.py` lists each one until it is gone."""
    path = os.path.join(config.project_dir(repo), "pull-alerts.json")
    seen = config.read_json(path, [])
    fresh = [p for p in problems if [p["pr"], p["head"], p["reason"]] not in seen]
    if fresh:
        config.write_json(path, (seen + [[p["pr"], p["head"], p["reason"]] for p in fresh])[-500:])
    return [dict(p, project=repo, reason=f"pull-{p['reason']}") for p in fresh]


async def watch(repo, stall, interval, start_timeout=None, extra_args=(), pull_seconds=None):
    """Reconcile registrations until an alert or the next scheduled project review."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + interval
    monitors, workers, failed = {}, {}, {}
    pull_check = asyncio.create_task(pull_problems(repo, 0)) if pull_seconds else None
    pull_error = None
    try:
        while True:
            current = targets(repo)
            for key, (loc, worker) in list(workers.items()):
                if current.get(key) != loc:
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)
                    del workers[key]
            for key, (loc, _) in list(failed.items()):
                if current.get(key) != loc:
                    del failed[key]
            alerts = []
            for key, loc in current.items():
                if key in failed:
                    continue
                if key not in workers:
                    if start_timeout is None and not extra_args:
                        call = (repo, key, loc, stall, monitors)
                    elif not extra_args:
                        call = (repo, key, loc, stall, monitors, start_timeout)
                    else:
                        call = (repo, key, loc, stall, monitors, start_timeout, extra_args)
                    workers[key] = loc, asyncio.create_task(follow(*call))
                elif workers[key][1].done():
                    result = workers.pop(key)[1].result()
                    if all(a.get("reason") == "watch-error" for a in result):
                        failed[key] = (loc, result)
                    else:
                        alerts.extend(result)
            if pull_check and pull_check.done():
                try:
                    alerts.extend(new_problems(repo, pull_check.result()))
                    pull_error = None
                except (OSError, ValueError, RuntimeError, asyncio.TimeoutError) as exc:
                    pull_error = str(exc) or type(exc).__name__
                pull_check = asyncio.create_task(pull_problems(repo, pull_seconds))
            remaining = deadline - loop.time()
            if remaining <= 0:
                alerts.append(project_check(repo, current))
                if pull_error:
                    alerts[-1]["pull_check_error"] = pull_error
            if alerts or (failed and not workers):
                errors = [err for _, batch in failed.values() for err in batch]
                return errors + alerts
            delay = min(DISCOVERY_SECONDS, remaining)
            if workers:
                await asyncio.wait([w for _, w in workers.values()], timeout=delay,
                                   return_when=asyncio.FIRST_COMPLETED)
            else:
                await asyncio.sleep(delay)
    finally:
        pending = [w for _, w in workers.values()] + list(monitors.values()) + ([pull_check] if pull_check else [])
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
    if args.command == "hold":
        loc = targets(repo).get(args.task)
        if loc and (not args.machine or loc[0] == args.machine):
            machine, journal = loc
        else:
            import status as status_mod
            machine = args.machine or config.LOCAL
            journal = status_mod.path_for(repo, args.task, machine)
        monitor = await monitor_command(repo, machine)
        flags = ["hold", "--release"] if args.release else ["hold", "--reason", args.reason.strip()]
        out = await file_command(monitor, journal, flags, 60)
        for line in out:
            print(line, flush=True)
        return 0
    if args.ignore_alert or args.machine or args.task:
        raise ValueError("watch --project follows all active runs; use ack for handled alerts")
    ops = config.load(repo)["ops"]
    start_timeout = args.start_timeout if getattr(args, "start_timeout", None) is not None else ops["start_minutes"]
    extra = []
    for flag, attr, key in (("--step-alert", "step_alert", "step_alert_minutes"),
                            ("--task-budget", "task_budget", "task_budget_minutes"),
                            ("--turn-idle", "turn_idle", "turn_idle_minutes")):
        val = getattr(args, attr, None)
        if val is None:
            val = ops.get(key)
        if val is not None:
            extra += [flag, str(val)]
    if getattr(args, "pair_round_limit", None) is not None:
        extra += ["--pair-round-limit", str(args.pair_round_limit)]
    alerts = await watch(repo, args.stall or ops["stall_minutes"], ops["check_minutes"] * 60,
                         start_timeout=start_timeout, extra_args=tuple(extra), pull_seconds=PULL_SECONDS)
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

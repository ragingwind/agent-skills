#!/usr/bin/env python3
"""Start a coding agent from a agent-foreman profile.

Usage:
  python3 launch.py PROFILE [--name NAME] [--session-id UUID | --resume UUID] [--project OWNER/REPO]
                    [--task-dir DIR] [--status FILE] [--initial-prompt TEXT] [--no-edit] [--dry-run]
  python3 launch.py PROFILE --print --prompt-file FILE --out FILE [--role ROLE | --lead-prompt] [--name NAME]
                    [--session-id UUID] [--task-dir DIR] [--status FILE] [--no-edit] [--dry-run]

--resume UUID starts the agent again with its earlier conversation (the
session id the terminal record or launch event holds), in the clone it ran in: a lead whose process
ended keeps what it knew. It does not go with --print or --session-id.

--no-edit takes the edit tools from the agent (a reviewer edits no file).
The adapter also denies merging a pull request to every agent: the foreman
merges. Both narrow what the agent can do; neither is a sandbox.

Run from a bundle, each plugin its config.json names (one whose skill the
project's loops use) is loaded into the agent whole from the bundle's
plugins/<name>/, so a plugin's skills keep their agents and scripts.

--task-dir DIR gives the agent its task folder (`status.py dir`): it sets
AF_TASK_DIR, and AF_STATUS_FILE to the folder's status.jsonl unless --status
names another file. --status FILE sets AF_STATUS_FILE alone. Both expand `~`
on this machine and set AF_AGENT (the --name, or the profile). The bundle's
hooks then append heartbeats there, and `status.py note` writes there. Without
them the variables are cleared, so an agent never writes into the status file
of the agent that started it.

The profile's `agent` kind (default `claude`) picks the adapter that builds
the command (scripts/adapters/) and prepares the folder the agent runs in
(for codex, it links the skills there). Run from a bundle (a directory that
holds `bundle.json` and `config.json` next to `scripts/`), it uses the
bundle's settings and loads the bundle's skills into the agent. Run from the
skill, it uses the merged settings (`--project` adds the project's).

PROFILE is the one the foreman picked from the tier. The script sets the
gateway's environment for this process only and replaces itself with the
agent, so it runs the same in any shell.

--print runs the agent once in prompt mode, where it is started: the
prompt comes from --prompt-file, the agent's JSON result goes
to --out, and one line of JSON is printed: ok, session_id, cost, denials,
out, and verdict (the word on the answer's last `Verdict:` line). Next to
--out it writes `<out without .json>.meta.json`: the role (--role), the
agent's name, the profile and its model, the commit checked out where the
agent ran, its verdict, when it started and ended, and the agent's exit
code and the last 2000 characters of its stderr. A run whose result says
success but whose exit code is not 0 is not ok. The gate reads
verdicts from there, so --role needs --task-dir and --name, an --out inside
the task folder's reviews/, and a git checkout to run in (`loop.py prompt`
prints this command whole).

--dry-run prints the command and the names of the variables it sets or
clears, never their values.

Exit codes: 3 = setup needed, 4 = the gateway's token variable is not set,
5 = a prompt-mode run failed (a usage limit, a gateway error, no result; try
the tier's next profile), 2 = bad arguments.
"""
import argparse
import fcntl
import json
import re
import os
import shutil
import subprocess
import sys
import tempfile
import uuid

from events import append

import adapters
from config import (EFFORTS, EXIT_AGENT_ERROR, EXIT_SETUP_NEEDED, EXIT_TOKEN_MISSING, REPO, load, read_json,
                    user_path, validate_launch)
from gate import last_verdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATUS_VARS = ("AF_STATUS_FILE", "AF_AGENT", "AF_TASK_DIR", "AF_LAUNCH_ID", "AF_FOREMAN_CHECKOUT",
               "AF_FOREMAN_CODEX_MODELS", "AF_ROLE", "AF_ROLE_HEAD", "AF_TERMINAL_REPLIES", "AF_HEADLESS")


def fail(code, message):
    print(f"launch.py: {message}", file=sys.stderr)
    sys.exit(code)


def bundle_root():
    """(bundle directory, the agent kinds it serves), or (None, None) when run from the skill."""
    marker = os.path.join(ROOT, "bundle.json")
    if os.path.isfile(marker) and os.path.isfile(os.path.join(ROOT, "config.json")):
        data = read_json(marker)
        return ROOT, data.get("agents") or [data.get("agent", adapters.DEFAULT)]
    return None, None


def prepare_adapter(adapter, bundle, kind):
    try:
        adapter.prepare(os.getcwd(), bundle)
    except OSError as error:
        fail(EXIT_SETUP_NEEDED, f"cannot prepare {os.getcwd()} for {kind}: {error}")


def main():
    parser = argparse.ArgumentParser(description="Start a coding agent from a agent-foreman profile.")
    parser.add_argument("profile", help="the profile to run on (config.py tier picks it)")
    parser.add_argument("--launch-id", type=uuid.UUID, help="interactive terminal launch UUID for lifecycle hooks")
    parser.add_argument("--name", help="session name")
    parser.add_argument("--session-id", help="session id (a UUID) the foreman chose, so it can find the transcript")
    parser.add_argument("--resume", metavar="UUID", help="continue that session, with its conversation")
    parser.add_argument("--project", help="OWNER/REPO whose settings apply (ignored in a bundle)")
    parser.add_argument("--print", dest="print_mode", action="store_true",
                        help="answer one prompt and exit (prompt mode)")
    parser.add_argument("--prompt-file", help="with --print: the prompt")
    parser.add_argument("--initial-prompt", help="brief instruction submitted when a new interactive agent starts")
    parser.add_argument("--out", help="with --print: where the agent's JSON result goes")
    parser.add_argument("--managed-turn", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--lock-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--no-edit", action="store_true", help="the agent edits no file (a judging role)")
    parser.add_argument("--status", metavar="FILE", help="the task's status file, for heartbeats and stage notes")
    parser.add_argument("--task-dir", metavar="DIR", help="the task folder; sets AF_TASK_DIR and its status file")
    parser.add_argument("--role", help="with --print: the loop role this agent plays, recorded for the gate")
    parser.add_argument("--lead-prompt", action="store_true", help="with --print: run a lead selected by saved triage")
    parser.add_argument("--step", help="with --role: the workflow step this run belongs to")
    parser.add_argument("--effort", choices=EFFORTS, help="reasoning/model effort level for the agent")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.launch_id and (args.print_mode or not args.task_dir):
        fail(2, "--launch-id requires an interactive task folder")
    if args.initial_prompt is not None and (args.print_mode or (args.resume and not args.launch_id) or not args.initial_prompt.strip()):
        fail(2, "--initial-prompt needs nonempty text and starts a new interactive session")
    if args.resume and ((args.print_mode and not args.managed_turn) or args.session_id):
        fail(2, "--resume continues a pane agent's session; it goes with neither --print nor --session-id")
    if args.managed_turn and not (args.task_dir and not args.role):
        fail(2, "--managed-turn needs --task-dir and runs only a lead")
    if args.lock_fd is not None and not (args.managed_turn and args.print_mode):
        fail(2, "--lock-fd is only for a managed turn in print mode")
    if args.print_mode and not (args.prompt_file and args.out):
        fail(2, "--print needs --prompt-file and --out")
    if args.print_mode:
        args.prompt_file, args.out = os.path.expanduser(args.prompt_file), os.path.expanduser(args.out)
    if args.print_mode and not os.path.isfile(args.prompt_file):
        fail(2, f"no prompt file at {args.prompt_file}")
    if args.project and not REPO.match(args.project):
        fail(2, f"--project must look like owner/name, not {args.project!r}")
    task_dir = os.path.abspath(os.path.expanduser(args.task_dir)) if args.task_dir else None
    if args.step and not args.role:
        fail(2, "--step needs --role")
    if args.lead_prompt:
        if not (args.print_mode and task_dir and args.name and args.session_id) or args.role or args.lock_fd is not None:
            fail(2, "--lead-prompt needs --print, --task-dir, --name and --session-id for a lead")
        if args.no_edit or args.status:
            fail(2, "--lead-prompt uses the task journal and an editable lead clone")
        if (os.path.dirname(os.path.abspath(args.out)) != task_dir
                or not re.fullmatch(r"lead-[1-9][0-9]*\.json", os.path.basename(args.out))):
            fail(2, "--lead-prompt needs --out <task folder>/lead-<attempt>.json")
        try:
            saved = read_json(os.path.join(task_dir, "loop.json"))
        except (OSError, ValueError) as error:
            fail(2, str(error))
        route = saved.get("triage") if isinstance(saved, dict) else None
        if (not isinstance(route, dict) or route.get("mode") != "prompt" or saved.get("difficulty") not in ("low", "mid")
                or saved.get("task") != args.name or saved.get("lead_profile") != args.profile):
            fail(2, "the saved task must select this lead and allow prompt mode")
        from clone import check as check_clone
        try:
            clone = check_clone(os.getcwd())
        except (OSError, ValueError, TypeError) as error:
            fail(2, f"cannot read the lead clone marker: {error}")
        repo = saved.get("repo")
        if (not isinstance(repo, str) or not REPO.fullmatch(repo) or not clone.get("ours")
                or (clone.get("project"), clone.get("task"), clone.get("agent"), clone.get("push"))
                != (repo.replace("/", "-"), args.name, "lead", True) or head_commit() is None):
            fail(2, "--lead-prompt must run in the task's push-enabled Foreman lead clone")
    if args.role:
        if not (args.print_mode and task_dir and args.name):
            fail(2, "--role needs --print, --task-dir and --name: a verdict counts only when it is saved in the "
                    "task folder")
        reviews = os.path.join(task_dir, "reviews")
        if os.path.dirname(os.path.abspath(args.out)) != reviews:
            fail(2, f"with --role, --out goes in {reviews}/")
        if head_commit() is None:
            fail(2, "with --role, run it in the agent's own clone; this directory is not a git checkout")

    bundle, bundle_kinds = bundle_root()
    if bundle:
        cfg = read_json(os.path.join(bundle, "config.json"))
        where = os.path.join(bundle, "config.json")
    else:
        cfg = load(args.project)
        where = user_path()
    problems = validate_launch(cfg)
    if problems:
        fail(EXIT_SETUP_NEEDED, f"settings problem ({where}): {problems[0]}")
    if args.lead_prompt and cfg["launch"]["permission"] == "default":
        fail(EXIT_SETUP_NEEDED, "this project's launch permissions require a pane; update the task triage")

    profile_name = args.profile
    profile = cfg["profiles"].get(profile_name)
    if profile is None:
        fail(EXIT_SETUP_NEEDED, f"profile {profile_name!r} does not exist")
    kind = adapters.kind_of(profile)
    if bundle and kind not in bundle_kinds:
        fail(EXIT_SETUP_NEEDED, f"profile {profile_name} runs {kind}, but this bundle serves "
                                f"{', '.join(bundle_kinds)}; push the bundle again (bundle.py push)")
    if args.managed_turn and kind != "codex":
        fail(EXIT_SETUP_NEEDED, f"{profile_name} is not a Codex profile")
    adapter = adapters.get(kind)
    managed = {"managed_dir": task_dir} if args.managed_turn or (args.lead_prompt and kind == "codex") else {}
    plugin_dirs = [os.path.join(bundle, "plugins", n) for n in cfg.get("plugins", [])] if bundle else []
    gone = [d for d in plugin_dirs if not os.path.isfile(os.path.join(d, ".claude-plugin", "plugin.json"))]
    if gone:
        fail(EXIT_SETUP_NEEDED, f"the bundle lacks the plugin at {gone[0]}; push the bundle again (bundle.py push)")
    try:
        argv, env, clear = adapter.command(cfg, profile_name, name=args.name, session_id=args.session_id,
                                           bundle=bundle, print_mode=args.print_mode, no_edit=args.no_edit,
                                           resume=args.resume, plugin_dirs=plugin_dirs, effort=args.effort, **managed)
    except ValueError as error:
        fail(EXIT_SETUP_NEEDED, str(error))
    except adapters.TokenMissing as e:
        fail(EXIT_TOKEN_MISSING, f"token variable {e.variable} is not set in this environment")
    status = args.status or (os.path.join(task_dir, "status.jsonl") if task_dir else None)
    clear = set(clear) | set(STATUS_VARS)
    if status:
        env.update(AF_STATUS_FILE=os.path.abspath(os.path.expanduser(status)), AF_AGENT=args.name or profile_name,
                   AF_LAUNCH_ID=(args.launch_id or uuid.uuid4()).hex)
        clear -= {"AF_STATUS_FILE", "AF_AGENT", "AF_LAUNCH_ID"}
    if args.launch_id:
        env["AF_TERMINAL_REPLIES"] = "1"
        clear.discard("AF_TERMINAL_REPLIES")
    if args.print_mode:
        env["AF_HEADLESS"] = "1"
        clear.discard("AF_HEADLESS")
    if task_dir:
        env["AF_TASK_DIR"] = task_dir
        clear.discard("AF_TASK_DIR")
    if args.role == "qa":
        env.update(AF_ROLE="qa", AF_ROLE_HEAD=head_commit() or "")
        clear -= {"AF_ROLE", "AF_ROLE_HEAD"}

    if args.dry_run:
        print(f"profile: {profile_name}")
        print(f"agent:   {kind}")
        print(f"gateway: {profile['gateway']}")
        print(f"set:     {' '.join(sorted(env)) or '-'}")
        print(f"clear:   {' '.join(sorted(clear)) or '-'}")
        print("command: " + " ".join(repr(a) if " " in a else a for a in argv))
        if args.initial_prompt is not None:
            print("initial prompt: set")
        return 0
    if shutil.which(adapter.EXECUTABLE) is None:
        fail(EXIT_SETUP_NEEDED, f"{adapter.EXECUTABLE} is not on PATH")
    if not args.lead_prompt:
        prepare_adapter(adapter, bundle, kind)
    child = {k: v for k, v in os.environ.items() if k not in clear}
    child.update(env)
    if not args.print_mode:
        if args.initial_prompt is not None:
            argv += ["--", args.initial_prompt]
        os.execvpe(adapter.EXECUTABLE, argv, child)
    meta = {"role": args.role, "agent": args.name or profile_name, "profile": profile_name,
            "gateway": profile["gateway"], "model": profile["model"],
            "head": env.get("AF_ROLE_HEAD") or head_commit(), "harness": kind}
    if args.effort:
        meta["effort"] = args.effort
    if args.role == "qa":
        import socket
        meta.update(launch_id=env["AF_LAUNCH_ID"], host=socket.gethostname())
    if args.lead_prompt:
        meta.update(mode="prompt", session_alias=args.session_id)
        path = os.path.join(task_dir, "lead-prompt.lock")
        with open(path, "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fail(EXIT_AGENT_ERROR, "this task already has a running prompt lead")
            if os.path.lexists(args.out) or os.path.lexists(meta_path(args.out)):
                fail(2, "this prompt attempt already has a result; inspect it before starting a new attempt")
            prepare_adapter(adapter, bundle, kind)
            return run_once(adapter, argv, child, args.prompt_file, args.out, meta, lock.fileno())
    if args.step:
        from status import active_round, check_steps, load_loop, stage_rows
        journal = child["AF_STATUS_FILE"]
        meta.update(step=args.step, round=active_round(list(stage_rows(journal)), args.step,
                                                       check_steps(load_loop(journal))))
    return run_once(adapter, argv, child, args.prompt_file, args.out, meta, args.lock_fd)


def head_commit():
    """The commit checked out where the agent runs, or None outside a git checkout."""
    r = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def now_iso():
    """UTC time to the microsecond, so two runs in one second still sort."""
    from common import utc_now
    return utc_now(microsecond=True)


def meta_path(out):
    return (out[:-5] if out.endswith(".json") else out) + ".meta.json"


def write_atomic(path, text):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".tmp.")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


CLAUDE_LIMIT = re.compile(
    r"^You['’]ve hit your (weekly|daily|monthly|session) limit"
    r"(?:\s+·\s+resets ([A-Z][a-z]{2} \d{1,2} at \d{1,2}(?::\d{2})?(?:am|pm) "
    r"\([A-Za-z0-9_+:/-]{1,48}\)))?",
    re.IGNORECASE | re.MULTILINE,
)


def role_event(env, meta, event, at, out, **fields):
    path = env.get("AF_STATUS_FILE")
    if not (path and meta and meta.get("role")):
        return
    entry = {key: meta[key] for key in ("role", "step", "round", "agent", "profile", "harness", "head") if key in meta}
    entry.update(time=at, event=event, launch_id=env.get("AF_LAUNCH_ID"),
                 evidence=f"reviews/{os.path.basename(out)}", **fields)
    try:
        append(path, entry)
    except OSError:
        pass


def _role_failure(harness, result, stderr):
    if harness == "claude":
        limit = CLAUDE_LIMIT.search(str(result or "")) or CLAUDE_LIMIT.search(stderr)
        if limit:
            fields = {"reason": "usage-limit", "limit_period": limit[1].lower()}
            if limit[2]:
                fields["resets"] = limit[2]
            return fields
    return {"reason": "role-failed"}


def run_once(adapter, argv, env, prompt_file, out, meta=None, lock_fd=None):
    """Prompt mode: run the agent once, keep its raw result and what ran it,
    print a summary."""
    started = now_iso()
    role_event(env, meta, "role-run-start", started, out)
    with open(prompt_file, "rb") as prompt:
        proc = subprocess.run(argv, stdin=prompt, capture_output=True, env=env,
                              pass_fds=() if lock_fd is None else (lock_fd,))
    text = proc.stdout.decode("utf-8", "replace")
    stderr = proc.stderr.decode("utf-8", "replace")
    write_atomic(out, adapter.answer_file(text))
    summary = adapter.parse_print(text)
    ok = summary["ok"] and proc.returncode == 0
    verdict = last_verdict(summary["result"]) if ok else ""
    ended = now_iso()
    write_atomic(meta_path(out), json.dumps({**(meta or {}), "started": started, "ended": ended, "ok": ok,
                                             "verdict": verdict, "session_id": summary["session_id"],
                                             "exit_code": proc.returncode, "stderr": stderr[-2000:]},
                                            indent=2) + "\n")
    if ok:
        error = None
    elif summary["ok"]:
        error = f"exit {proc.returncode} after a result: {stderr[-300:]}"
    else:
        error = (summary["result"] or stderr)[-300:]
    fields = {} if ok else _role_failure((meta or {}).get("harness"), summary.get("result"), stderr)
    role_event(env, meta, "role-run-end", ended, out, ok=ok, **fields)
    print(json.dumps({"ok": ok, "session_id": summary["session_id"], "cost": summary["cost"],
                      "denials": len(summary["denials"]), "out": os.path.abspath(out), "verdict": verdict,
                      "error": error}))
    return 0 if ok else EXIT_AGENT_ERROR


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Run a command on a project machine inside that machine's login shell.

Usage: remote.py MACHINE [--project OWNER/REPO] [--cwd DIR] -- COMMAND [ARG...]

MACHINE is a project's machine label or `local`. Pass --project to use that
project's SSH catalog; without it, remote labels use the Herdr catalog.
A plain `ssh <target> '<command>'` runs without the login shell's setup, so
PATH and the gateways' token variables are missing there (checked on two
Ubuntu machines with zsh on 2026-11-13). This runs
`exec "$SHELL" -lic '<command>'` on the machine instead. The command's own
output and exit code come back unchanged; a login shell may print its own
lines first, so a caller that wants one result reads the last line.

Exit codes: the command's, 255 = SSH failed, 2 = bad arguments.
"""
import argparse
import shlex
import subprocess
import sys

from config import LOCAL, REPO, machine_target, project_machines


def remote_argv(target, command, cwd=None):
    """The ssh argv that runs `command` (a list) in `target`'s login shell."""
    line = shlex.join(command)
    if cwd:
        line = f"cd {shlex.quote(cwd)} && {line}"
    return ["ssh", "-o", "BatchMode=yes", target, f'exec "$SHELL" -lic {shlex.quote(line)}']


def main(argv):
    ap = argparse.ArgumentParser(prog="remote.py", usage="remote.py MACHINE [--project OWNER/REPO] [--cwd DIR] -- COMMAND [ARG...]")
    ap.add_argument("machine")
    ap.add_argument("--cwd")
    ap.add_argument("--project", metavar="OWNER/REPO")
    if argv in (["--help"], ["-h"]):
        ap.print_help()
        return 0
    if "--" not in argv:
        ap.print_usage(file=sys.stderr)
        return 2
    split = argv.index("--")
    args = ap.parse_args(argv[:split])
    if args.project and not REPO.fullmatch(args.project):
        print("remote.py: --project must look like owner/name", file=sys.stderr)
        return 2
    command = argv[split + 1:]
    if not command:
        print("remote.py: no command after --", file=sys.stderr)
        return 2
    if args.machine == LOCAL:
        return subprocess.run(command, cwd=args.cwd).returncode
    try:
        target = machine_target(project_machines(args.project, machine=args.machine), args.machine)
    except ValueError as e:
        print(f"remote.py: {e}", file=sys.stderr)
        return 2
    return subprocess.run(remote_argv(target, command, args.cwd)).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

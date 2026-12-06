#!/usr/bin/env python3
"""Wait on one pull request until it merges, closes, or its head moves.

  pr_wait.py --repo OWNER/REPO --pr N [--head SHA] [--interval SECONDS] [--timeout SECONDS]

Run it in the background; it prints one JSON line and exits when something
changed: {"pr", "state": "merged" | "closed" | "head-changed", "head", "time"}.
`time` is GitHub's merge or close time, or when the new head was seen.
Without --head it waits from the head it reads first. A failed `gh` read is
not a change: the wait keeps going and reports nothing for it. Exit 0 on a
change, 3 on --timeout with {"state": "timeout", "error": <last gh error>},
2 on bad arguments.
"""
import argparse
import json
import subprocess
import sys
import time

from config import REPO

FIELDS = "{state: .state, merged: .merged, head: .head.sha, merged_at: .merged_at, closed_at: .closed_at}"


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def read(repo, pr):
    """The pull request's state, or (None, error) when gh fails."""
    out = subprocess.run(["gh", "api", f"repos/{repo}/pulls/{pr}", "--jq", FIELDS],
                         capture_output=True, text=True)
    if out.returncode != 0:
        return None, (out.stderr.strip() or f"gh exited {out.returncode}")[:300]
    try:
        data = json.loads(out.stdout)
    except ValueError:
        return None, "gh printed no JSON"
    if not isinstance(data, dict) or not isinstance(data.get("head"), str):
        return None, "gh printed no pull request head"
    return data, None


def change(pr, data, head):
    if data.get("merged"):
        return {"pr": pr, "state": "merged", "head": data["head"], "time": data.get("merged_at") or now()}
    if data.get("state") == "closed":
        return {"pr": pr, "state": "closed", "head": data["head"], "time": data.get("closed_at") or now()}
    if head is not None and data["head"] != head:
        return {"pr": pr, "state": "head-changed", "head": data["head"], "time": now()}
    return None


def wait(repo, pr, head, interval, timeout):
    deadline = None if timeout is None else time.monotonic() + timeout
    error = None
    while True:
        data, error = read(repo, pr)
        if data is not None:
            if head is None:
                head = data["head"]
            found = change(pr, data, head)
            if found:
                return 0, found
        if deadline is not None and time.monotonic() + interval > deadline:
            return 3, {"pr": pr, "state": "timeout", "head": head, "time": now(), "error": error}
        time.sleep(interval)


def positive(value):
    number = float(value)
    if not number > 0:
        raise argparse.ArgumentTypeError("must be more than 0")
    return number


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--pr", type=int, required=True)
    ap.add_argument("--head", help="the head SHA to wait from (default: the current head)")
    ap.add_argument("--interval", type=positive, default=60, help="seconds between reads (default 60)")
    ap.add_argument("--timeout", type=positive, help="seconds before giving up (default: wait until a change)")
    args = ap.parse_args(argv)
    if not REPO.fullmatch(args.repo) or args.pr <= 0:
        ap.error("--repo must be OWNER/REPO and --pr a positive number")
    code, result = wait(args.repo, args.pr, args.head, args.interval, args.timeout)
    print(json.dumps(result), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

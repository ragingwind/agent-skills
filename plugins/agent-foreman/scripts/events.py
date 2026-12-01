#!/usr/bin/env python3
"""Stream a task's status journal using a private FIFO per subscriber."""

import argparse
from contextlib import closing, ExitStack
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import select
import signal
import stat
import sys
import time
import uuid


def listeners(path):
    # This directory is beside task folders, so archives never copy a FIFO.
    key = hashlib.sha256(os.fsencode(path)).hexdigest()
    return path.parent.parent / ".events", key


def private(directory):
    info = directory.lstat()
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def notify(path):
    directory, key = listeners(path)
    try:
        if not private(directory):
            return
        for fifo in directory.glob(f"{key}.*"):
            try:
                fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            except OSError:
                continue
            try:
                if stat.S_ISFIFO(os.fstat(fd).st_mode):
                    os.write(fd, b"\0")
            except OSError:
                # EAGAIN means a wakeup is already pending. The journal is durable.
                pass
            finally:
                os.close(fd)
    except OSError:
        pass


def append(path, entry):
    path = Path(path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    record = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
    with path.open("ab") as journal:
        journal.write(record)
    notify(path)


def position(journal, after):
    end = journal.seek(0, os.SEEK_END)
    if after is None:
        while end:
            start = max(0, end - 4096)
            journal.seek(start)
            newline = journal.read(end - start).rfind(b"\n")
            if newline >= 0:
                return start + newline + 1
            end = start
        return 0
    if after < 0 or after > end:
        raise ValueError("cursor is outside the journal")
    if after:
        journal.seek(after - 1)
        if journal.read(1) != b"\n":
            raise ValueError("cursor must follow a complete journal line")
    return after


def entries(journal):
    end = os.fstat(journal.fileno()).st_size
    while journal.tell() < end:
        offset = journal.tell()
        line = journal.readline(end - offset)
        if not line.endswith(b"\n"):
            journal.seek(offset)
            return
        try:
            entry = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if isinstance(entry, dict):
            yield {"event": "record", "offset": journal.tell(), "entry": entry}


def watch(path, after=None, timeout=None, disconnect_fd=None, generation=None, wake_after=None):
    if timeout is not None and (not math.isfinite(timeout) or timeout < 0):
        raise ValueError("timeout must be finite and non-negative")
    path = Path(path).expanduser().resolve()
    directory, key = listeners(path)
    directory.mkdir(mode=0o700, exist_ok=True)
    if not private(directory):
        raise OSError(f"event directory must be private and owned by this user: {directory}")

    fifo = directory / f"{key}.{uuid.uuid4().hex}"
    deadline = time.monotonic() + timeout if timeout is not None else None
    with ExitStack() as resources:
        os.mkfifo(fifo, mode=0o600)
        resources.callback(fifo.unlink, missing_ok=True)
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        resources.callback(os.close, reader)
        # Keep a write descriptor open so an empty FIFO never looks like EOF.
        writer = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
        resources.callback(os.close, writer)
        ready = select.poll()
        ready.register(reader, select.POLLIN)
        if disconnect_fd is not None:
            ready.register(disconnect_fd, select.POLLHUP | select.POLLERR)
        journal = resources.enter_context(path.open("a+b"))
        stat_info = os.fstat(journal.fileno())
        identity = f"{stat_info.st_dev}:{stat_info.st_ino}"
        if generation is not None and generation != identity:
            raise ValueError("journal was replaced; take a new snapshot")
        offset = position(journal, after)
        journal.seek(offset)
        yield {"event": "subscribed", "offset": offset, "generation": identity}
        while True:
            info = path.stat()
            if (info.st_dev, info.st_ino) != (stat_info.st_dev, stat_info.st_ino) or info.st_size < journal.tell():
                raise ValueError("journal was replaced or truncated; take a new snapshot")
            yield from entries(journal)
            if wake_after is not None:
                yield {"event": "checkpoint", "offset": journal.tell()}
            remaining = None if deadline is None else max(0, deadline - time.monotonic())
            wake = wake_after() if wake_after is not None else None
            duration = min((wait for wait in (remaining, wake) if wait is not None), default=None)
            pending = ready.poll(None if duration is None else math.ceil(1000 * duration))
            if any(fd == disconnect_fd for fd, _ in pending):
                return
            if remaining == 0 or (not pending and deadline is not None and time.monotonic() >= deadline):
                # Recover an append that finished before its writer could notify.
                yield from entries(journal)
                yield {"event": "timeout", "offset": journal.tell()}
                return
            if not pending:
                continue
            try:
                os.read(reader, 65536)
            except OSError as e:
                if e.errno != errno.EAGAIN:
                    raise


def cleanup_on_signal():
    def stop(signum, _):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", help="path to the task's status.jsonl")
    parser.add_argument("--after", type=int, help="resume from a published byte offset")
    parser.add_argument("--generation", help="journal generation from the subscription being resumed")
    parser.add_argument("--timeout", type=float, help="maximum time waiting for journal records in seconds")
    parser.add_argument("--until", action="append", default=[], metavar="EVENT",
                        help="exit after the first matching record")
    parser.add_argument("--launch-id", help="match records from one launch")
    parser.add_argument("--turn-id", help="match records from one agent turn")
    args = parser.parse_args()

    cleanup_on_signal()
    try:
        code = 0
        with closing(watch(args.journal, args.after, args.timeout, sys.stdout.fileno(), args.generation)) as stream:
            for entry in stream:
                if entry["event"] == "record":
                    row = entry["entry"]
                    if args.launch_id and row.get("launch_id") != args.launch_id:
                        continue
                    if args.turn_id and row.get("turn_id") != args.turn_id:
                        continue
                    if args.until and row.get("event") not in args.until:
                        continue
                print(json.dumps(entry, ensure_ascii=False), flush=True)
                if entry["event"] == "record" and args.until:
                    break
                if entry["event"] == "timeout":
                    code = 124
        return code
    except (OSError, ValueError) as error:
        print(f"events.py: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())

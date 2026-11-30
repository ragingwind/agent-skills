import json
import os
from pathlib import Path
import select
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from helpers import SCRIPTS, run
import events


class JournalEvents(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "task", "status.jsonl")
        self.path.parent.mkdir()

    def subscribe(self, *args):
        process = subprocess.Popen([sys.executable, os.path.join(SCRIPTS, "events.py"), str(self.path),
                                    "--timeout", "5", *args], stdout=subprocess.PIPE, bufsize=0)
        self.addCleanup(process.stdout.close)
        self.addCleanup(self.stop, process)
        return process, self.receive(process)

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=5)

    def receive(self, process):
        self.assertTrue(select.select([process.stdout], [], [], 3)[0], "no event arrived")
        line = process.stdout.readline()
        self.assertTrue(line, f"subscription closed with exit {process.poll()}")
        return json.loads(line)

    def test_status_and_stop_hook_wake_each_subscriber(self):
        first, ready = self.subscribe()
        second, also_ready = self.subscribe()
        self.assertEqual((ready["event"], ready["offset"]), ("subscribed", 0))
        self.assertEqual(also_ready, ready)

        note = run("status.py", "note", "--file", str(self.path), "--stage", "build", "--event", "start")
        self.assertEqual(note.returncode, 0, note.stderr)
        start = self.receive(first)
        self.assertEqual(start["entry"]["event"], "start")
        self.assertEqual(self.receive(second), start)

        stop = run("heartbeat.py", "stop",
                   env={"AF_STATUS_FILE": str(self.path), "AF_AGENT": "lead", "AF_LAUNCH_ID": "run-2"},
                   stdin=json.dumps({"session_id": "conversation", "turn_id": "turn-1", "secret": "ignored"}))
        self.assertEqual(stop.returncode, 0, stop.stderr)
        ended = self.receive(first)
        self.assertEqual(ended["entry"]["event"], "turn-end")
        self.assertEqual(ended["entry"]["agent"], "lead")
        self.assertEqual([ended["entry"][key] for key in ("launch_id", "session_id", "turn_id")],
                         ["run-2", "conversation", "turn-1"])
        self.assertNotIn("secret", ended["entry"])
        self.assertEqual(self.receive(second), ended)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_replay_and_invalid_cursor(self):
        events.append(self.path, {"event": "start", "step": "계획"})
        cursor = self.path.stat().st_size
        events.append(self.path, {"event": "turn-end"})
        client, ready = self.subscribe("--after", str(cursor))
        self.assertEqual(ready["offset"], cursor)
        replay = self.receive(client)
        self.assertEqual(replay["entry"], {"event": "turn-end"})
        self.assertEqual(replay["offset"], self.path.stat().st_size)
        for invalid in (cursor - 1, replay["offset"] + 1):
            result = run("events.py", str(self.path), "--after", str(invalid))
            self.assertEqual(result.returncode, 2)
            self.assertIn("cursor", result.stderr)

    def test_timeout_and_partial_line(self):
        self.path.write_bytes(b'{"event":"incomplete"}')
        result = run("events.py", str(self.path), "--after", "0", "--timeout", "0.01")
        self.assertEqual(result.returncode, 124)
        self.assertEqual([(row["event"], row["offset"]) for row in map(json.loads, result.stdout.splitlines())],
                         [("subscribed", 0), ("timeout", 0)])
        client, ready = self.subscribe()
        self.assertEqual(ready["offset"], 0)
        with self.path.open("ab") as journal:
            journal.write(b"\n")
        events.append(self.path, {"event": "turn-end"})
        self.assertEqual(self.receive(client)["entry"]["event"], "incomplete")
        self.assertEqual(self.receive(client)["entry"]["event"], "turn-end")

    def test_two_fast_appends_are_both_delivered(self):
        client, _ = self.subscribe()
        events.append(self.path, {"event": "progress"})
        events.append(self.path, {"event": "turn-end"})
        self.assertEqual(self.receive(client)["entry"]["event"], "progress")
        self.assertEqual(self.receive(client)["entry"]["event"], "turn-end")

    def test_wait_ignores_other_launches_and_turns(self):
        client, _ = self.subscribe("--until", "turn-end", "--launch-id", "current", "--turn-id", "42")
        for launch, turn in (("old", "42"), ("current", "41"), ("current", "42")):
            events.append(self.path, {"event": "turn-end", "launch_id": launch, "turn_id": turn})
        self.assertEqual(self.receive(client)["entry"],
                         {"event": "turn-end", "launch_id": "current", "turn_id": "42"})
        self.assertEqual(client.wait(timeout=3), 0)

    def test_disconnect_and_termination_remove_the_fifo(self):
        directory, _ = events.listeners(self.path)
        client, _ = self.subscribe()
        self.assertEqual(len(list(directory.iterdir())), 1)
        client.stdout.close()
        self.assertEqual(client.wait(timeout=3), 0)
        self.assertEqual(list(directory.iterdir()), [])
        client, _ = self.subscribe()
        self.stop(client)
        self.assertEqual(list(directory.iterdir()), [])

    def test_replay_rejects_a_cursor_from_a_replaced_journal(self):
        events.append(self.path, {"event": "old"})
        client, ready = self.subscribe()
        self.path.rename(self.path.with_suffix(".old"))
        events.append(self.path, {"event": "new"})
        self.assertEqual(client.wait(timeout=3), 2)
        replay = run("events.py", str(self.path), "--after", str(ready["offset"]),
                     "--generation", ready["generation"])
        self.assertEqual(replay.returncode, 2)
        self.assertIn("journal was replaced", replay.stderr)

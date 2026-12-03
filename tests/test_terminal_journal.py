"""Journal correlation across managed turns and terminal failure reporting."""
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from helpers import SCRIPTS, TempHome, run

import events
import terminal


class Journal(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.folder = Path(self.home.root)
        self.journal = self.folder / "status.jsonl"
        self.ref = {"bundle": str(Path(SCRIPTS).parent), "task_dir": str(self.folder), "launch_id": "lead"}

    def event(self, event, turn_id=None, launch="lead"):
        events.append(self.journal, {"launch_id": launch, "event": event,
                                     "turn_id": turn_id, "session_id": "native-session"})

    def test_previous_turn_cannot_unlock_a_pending_submission(self):
        self.event("turn-start", "first")
        self.event("turn-end", "first")
        first = terminal.sync_worker(self.ref, "snapshot")
        self.assertEqual(first["state"], "reply")
        ref = {**self.ref, "cursor": first["offset"], "generation": first["generation"],
               "previous_turn": first["turn_id"]}
        self.event("permission-requested", "first")
        self.event("turn-start", "first")
        self.event("turn-end", "first")
        self.event("turn-start", "other", launch="different-lead")
        self.assertEqual(terminal.sync_worker(ref, "snapshot", *terminal.boundary(ref))["state"], "submitted")
        self.event("turn-start", "second")
        self.event("turn-end", "first")
        self.assertEqual(terminal.sync_worker(ref, "snapshot", *terminal.boundary(ref))["state"], "working")
        self.event("turn-end", "second")
        self.assertEqual(terminal.sync_worker(ref, "snapshot", *terminal.boundary(ref))["state"], "reply")

    def test_second_permission_request_during_a_single_turn_has_its_own_offset(self):
        self.event("turn-start", "first")
        self.event("permission-requested", "first")
        args = ["reply", str(self.folder), "lead", "--timeout", "1"]
        first = json.loads(run("terminal_wait.py", *args).stdout)
        self.assertEqual(first["state"], "blocked")
        self.event("permission-requested", "first")
        result = run("terminal_wait.py", *args, "--after", str(first["offset"]))
        self.assertEqual(result.returncode, 0, result.stderr)
        second = json.loads(result.stdout)
        self.assertEqual(second["state"], "blocked")
        self.assertGreater(second["offset"], first["offset"])

    def test_replaced_journal_does_not_report_a_terminal_disconnect(self):
        self.event("session-start")
        first = terminal.sync_worker(self.ref, "snapshot")
        self.assertTrue(first["session_started"])
        ref = {**self.ref, "cursor": first["offset"], "generation": first["generation"]}
        self.journal.rename(self.journal.with_suffix(".old"))
        self.event("session-start")
        with self.assertRaisesRegex(RuntimeError, "journal was replaced"):
            terminal.sync_worker(ref, "snapshot", *terminal.boundary(ref))

    def test_only_ssh_transport_exit_reports_disconnection(self):
        def result(code, stdout="", stderr=""):
            return subprocess.CompletedProcess([], code, stdout, stderr)

        ref = {**self.ref, "ssh_target": "testhost"}
        with patch("terminal.subprocess.run", return_value=result(255, stderr="remote connection closed")):
            with self.assertRaisesRegex(ConnectionError, "connection closed"):
                terminal.sync_worker(ref, "snapshot")
        with patch("terminal.subprocess.run", return_value=result(7, stderr="journal error")):
            with self.assertRaisesRegex(RuntimeError, "journal error"):
                terminal.sync_worker(ref, "snapshot")
        with patch("terminal.subprocess.run", return_value=result(0)):
            with self.assertRaisesRegex(RuntimeError, "no valid result"):
                terminal.sync_worker(ref, "snapshot")

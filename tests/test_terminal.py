"""Exercise the task-level interface with a real journal and deterministic terminal."""
import contextlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import helpers
import config
import events
import terminal


class Terminal(unittest.TestCase):
    def setUp(self):
        self.home = helpers.TempHome()
        self.addCleanup(self.home.close)
        root = Path(self.home.root)
        self.folder = root / "task"
        self.journal = self.folder / "status.jsonl"
        self.home.write("state/agent-foreman/projects/o-r/project.json",
                        {"repo": "o/r", "machines": {"local": str(root)},
                         "terminal": {"backend": "rex", "server": "my-rex"}})
        adapter = patch.object(terminal, "backend")
        self.adapter = adapter.start().return_value
        self.addCleanup(adapter.stop)
        self.adapter.open_terminal.return_value = {"workspace": "w", "pane": "p", "tab": "t"}
        self.adapter.inspect_terminal.return_value = {"state": "running"}
        self.adapter.exit_command.return_value = [sys.executable, "-c", "import time; time.sleep(60)"]
        self.start_args = ["--machine", "local", "--bundle", str(Path(helpers.SCRIPTS).parent),
                           "--task-dir", str(self.folder), "--cwd", str(root), "--profile", "sonnet"]
        self.ref = self.call("start", *self.start_args)
        self.launch = self.ref["launch_id"]

    def call(self, op, *args, expected=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = terminal.main([op, "--project", "o/r", "--task", "42", *args])
        self.assertEqual(code, expected, out.getvalue())
        return json.loads(out.getvalue()) if code == 0 or code == 124 else out.getvalue()

    def event(self, kind, turn, launch=None):
        events.append(self.journal, {"launch_id": launch or self.launch, "event": kind,
                                     "turn_id": turn, "session_id": "native-id"})

    def test_two_turns_reconnect_and_stale_events(self):
        self.event("turn-start", "first")
        self.event("turn-end", "first")
        self.assertEqual(self.call("wait", "--timeout", "3")["state"], "reply")
        self.call("send", "--text", "next")
        self.event("turn-end", "first")
        self.event("turn-start", "unrelated", "other-launch")
        self.event("turn-end", "unrelated", "other-launch")
        self.call("send", "--text", "duplicate", expected=2)
        self.event("turn-start", "second")
        self.event("turn-end", "first")
        self.assertEqual(self.call("inspect")["journal"]["state"], "working")
        self.event("permission-requested", "second")
        blocked = self.call("wait", "--timeout", "3")
        self.assertEqual(blocked["state"], "blocked")
        self.event("turn-end", "second")
        reply = self.call("wait", "--after", str(blocked["offset"]), "--timeout", "3")
        self.assertEqual((reply["state"], reply["turn_id"]), ("reply", "second"))
        self.assertEqual(self.call("inspect")["conversation_id"], "native-id")
        self.adapter.send.assert_called_once()

    def test_failed_submission_is_not_repeated_on_reconnect(self):
        self.event("turn-start", "first")
        self.event("turn-end", "first")
        self.adapter.send.side_effect = ConnectionError("lost acknowledgement")
        self.call("send", "--text", "go", expected=1)
        self.call("send", "--text", "go", expected=2)
        self.assertEqual(self.call("inspect")["journal"]["state"], "submitted")

    def test_timeout_close_and_resume_use_the_saved_endpoint_and_alias(self):
        self.assertEqual(self.call("wait", "--timeout", "0.15", expected=124)["state"], "timeout")
        self.call("start", *self.start_args, expected=2)
        self.call("close")
        config_path = Path(config.project_path("o/r"))
        cfg = json.loads(config_path.read_text())
        cfg["terminal"] = {"backend": "rex", "backends": {"local": "herdr"}}
        config_path.write_text(json.dumps(cfg))
        resumed = self.call("resume")
        self.assertEqual(resumed["backend"], "rex")
        self.assertEqual(resumed["server"], self.ref["server"])
        self.assertEqual(resumed["session_id"], self.ref["session_id"])
        self.assertNotEqual(resumed["launch_id"], self.launch)

    def test_start_records_the_selected_machine_backend_and_ssh_target(self):
        self.call("close")
        cfg = {"repo": "o/r", "machines": {"local": "/r", "worker": "/r"}}
        path = config.project_path("o/r")
        for local, remote in [("rex", "herdr"), ("herdr", "rex")]:
            with self.subTest(local=local, remote=remote):
                rex_machine = "local" if local == "rex" else "worker"
                config.write_json(path, {**cfg, "terminal": {"backend": remote, "backends": {"local": local},
                                                              "servers": {rex_machine: "rex-server"}},
                                         "ssh_targets": {"worker": "rex-ssh"} if remote == "rex" else {}})
                ref = self.call("start", *self.start_args)
                self.assertEqual(ref["backend"], local)
                self.assertEqual(self.adapter.open_terminal.call_args.args[0], "rex-server" if local == "rex" else "local")
                self.call("close")
                with patch.object(config, "herdr_machines", return_value={"worker": {"target": "herdr-ssh", "enabled": True}}), \
                        patch.object(terminal, "sync_worker"):
                    ref = self.call("start", *self.start_args[2:], "--machine", "worker")
                self.assertEqual((ref["backend"], ref["ssh_target"]), (remote, remote + "-ssh"))
                self.assertEqual(self.adapter.open_terminal.call_args.args[0], "rex-server" if remote == "rex" else "worker")
                self.call("close")

    def test_lost_start_acknowledgement_requires_reconciliation(self):
        self.call("close")
        self.adapter.open_terminal.side_effect = ConnectionError("lost ack")
        self.call("start", *self.start_args, expected=1)
        self.assertEqual(self.call("inspect")["state"], "opening")
        self.call("start", *self.start_args, expected=2)
        self.call("close", expected=2)
        self.assertEqual(self.call("close", "--confirm-absent")["state"], "closed")

    def test_trust_after_session_starts_is_refused(self):
        self.event("session-start", None)
        with patch("clone.trust") as trust:
            self.call("trust", expected=2)
            trust.assert_not_called()

    def test_native_process_exit_is_separate_from_turn_completion(self):
        self.adapter.exit_command.return_value = [sys.executable, "-c", "print('exit')"]
        self.adapter.decode_exit.return_value = {"state": "exited", "exit_code": 4}
        self.assertEqual(self.call("wait", "--timeout", "3"), {"state": "exited", "exit_code": 4})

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
        self.lead("sonnet")

    def lead(self, profile):
        (self.folder / "loop.json").write_text(json.dumps({"lead_profile": profile}))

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
        self.assertTrue(self.ref.get("launched_at", "").endswith("Z"))
        self.assertTrue(resumed.get("launched_at", "").endswith("Z"))

    def test_resume_follows_the_lead_profile_in_loop_json(self):
        self.call("close")
        self.lead("opus")  # a profile switch rewrote loop.json
        self.assertEqual(self.call("resume")["profile"], "opus")
        self.call("close")
        self.lead("ghost")
        self.assertIn("not a launch profile", self.call("resume", expected=2))
        (self.folder / "loop.json").unlink()
        self.assertIn("cannot read lead_profile", self.call("resume", expected=2))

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

    def test_trust_wait_returns_hook_reply_before_the_screen_repaints(self):
        def accept(*args, **kwargs):
            args[-1]()
            self.event("session-start", None)
            self.event("turn-start", "first")
            events.append(self.journal, {"launch_id": self.launch, "event": "turn-end",
                                         "turn_id": "first", "reply": "첫 응답"})
            return {"ready": False, "answered": True, "waiting": True}

        with patch("clone.trust", side_effect=accept) as trust:
            result = self.call("trust", "--wait", "--timeout", "2")
            self.assertEqual((result["state"], result["ready"], result["answered"], result["reply"]),
                             ("reply", True, True, "첫 응답"))
            self.assertFalse(result["waiting"])
            again = self.call("trust", "--wait", "--timeout", "2")
            self.assertFalse(again["answered"])
            self.assertEqual(again["reply"], "첫 응답")
            trust.assert_called_once()
        self.adapter.read.assert_not_called()

    def reply(self, turn, text):
        events.append(self.journal, {"launch_id": self.launch, "event": "turn-end", "turn_id": turn, "reply": text})

    def test_startup_wait_keeps_its_turn_when_a_later_turn_is_in_the_same_read(self):
        def accept(*args, **kwargs):
            args[-1]()
            self.event("turn-start", "startup")
            self.reply("startup", "startup reply")
            self.event("turn-start", "second")  # another controller sent before this waiter read
            self.reply("second", "second reply")
            return {"ready": False, "answered": True, "waiting": True}

        with patch("clone.trust", side_effect=accept):
            result = self.call("trust", "--wait", "--timeout", "2")
        self.assertEqual((result["state"], result["turn_id"], result["reply"]), ("reply", "startup", "startup reply"))
        self.assertEqual(self.call("inspect")["journal"]["turn_id"], "second")

    def test_wait_keeps_the_sent_turn_when_a_later_turn_is_in_the_same_read(self):
        self.event("turn-start", "first")
        self.reply("first", "one")
        self.call("send", "--text", "next")
        self.event("turn-start", "second")
        self.event("permission-requested", "second")
        self.reply("second", "two")
        self.event("turn-start", "third")
        self.reply("third", "three")
        blocked = self.call("wait", "--timeout", "2")
        self.assertEqual((blocked["state"], blocked["turn_id"]), ("blocked", "second"))
        reply = self.call("wait", "--after", str(blocked["offset"]), "--timeout", "2")
        self.assertEqual((reply["state"], reply["turn_id"], reply["reply"]), ("reply", "second", "two"))

    def test_trust_wait_reports_unrecognized_dialog_without_waiting_or_typing(self):
        with patch("clone.trust", return_value={"ready": False, "answered": False,
                                                "waiting": True, "screen": "choose a profile"}):
            result = self.call("trust", "--wait", "--timeout", "1")
        self.assertEqual((result["state"], result["screen"]), ("needs-inspection", "choose a profile"))

    def test_startup_timeout_can_be_resumed_without_repeating_trust_input(self):
        def accept(*args, **kwargs):
            args[-1]()
            return {"ready": False, "answered": True, "waiting": True}

        with patch("clone.trust", side_effect=accept) as trust:
            timed_out = self.call("trust", "--wait", "--timeout", "0.15", expected=124)
            self.assertEqual((timed_out["state"], timed_out["ready"], timed_out["answered"]),
                             ("timeout", False, True))
            self.event("turn-start", "boot")
            self.event("permission-requested", "boot")
            blocked = self.call("trust", "--wait", "--timeout", "2")
            self.assertEqual((blocked["state"], blocked["ready"], blocked["answered"]),
                             ("blocked", False, False))
            self.event("turn-end", "boot")
            reply = self.call("wait", "--after", str(blocked["offset"]), "--timeout", "2")
            self.assertEqual((reply["state"], reply["reply"]), ("reply", None))
            trust.assert_called_once()

    def test_empty_startup_prompt_waits_for_session_ready(self):
        self.call("close")
        self.launch = self.call("start", *self.start_args, "--initial-prompt", "")["launch_id"]
        self.event("session-start", None)
        with patch("clone.trust") as trust:
            result = self.call("trust", "--wait", "--timeout", "2")
            self.assertEqual((result["state"], result["ready"], result["answered"]), ("ready", True, False))
            trust.assert_not_called()

    def test_empty_startup_without_session_start_takes_its_first_instruction(self):
        self.call("close")
        self.launch = self.call("start", *self.start_args, "--initial-prompt", "")["launch_id"]
        def answer(*args, answer):  # the harness accepted the trust key but shows no input line yet
            if answer:
                args[-1]()
            return {"ready": False, "answered": answer, "waiting": True}

        with patch("clone.trust", side_effect=answer):
            self.assertEqual(self.call("trust", "--wait", "--timeout", "0.2", expected=124)["state"], "timeout")
            self.assertIn("lead is starting", self.call("send", "--text", "go", expected=2))
        self.adapter.send.assert_not_called()
        with patch("clone.trust", return_value={"ready": True, "answered": False}) as trust:
            result = self.call("trust", "--wait", "--timeout", "2")
            self.assertEqual((result["state"], result["ready"]), ("ready", True))
            self.assertEqual(self.call("send", "--text", "go"), {"state": "submitted"})
            # Trust was answered above, so both the reattached wait and send only look.
            self.assertEqual([c.kwargs["answer"] for c in trust.call_args_list], [False, False])
        self.adapter.send.assert_called_once()
        self.event("turn-start", "first")
        self.reply("first", "done")
        self.assertEqual(self.call("wait", "--timeout", "2")["reply"], "done")

    def test_codex_send_confirms_turn_started_and_retries_enter_once(self):
        self.call("close")
        config.write_json(config.providers_path(), {
            "providers": [{"id": "openai", "agent": "codex",
                           "models": [{"id": "gpt-5.5", "name": "codex-pro"}]}],
            "tiers": {"low": ["codex-pro"], "mid": ["codex-pro"], "high": ["codex-pro"]},
        })
        self.lead("codex-pro")
        codex_args = ["--machine", "local", "--bundle", str(Path(helpers.SCRIPTS).parent),
                      "--task-dir", str(self.folder), "--cwd", str(self.folder.parent), "--profile", "codex-pro"]
        self.launch = self.call("start", *codex_args)["launch_id"]
        self.event("turn-start", "boot")
        self.reply("boot", "ready")
        self.adapter.read_visible.return_value = "› next instruction\n  ? for shortcuts"

        def press_enter(ref, key_name):
            self.assertEqual(key_name, "Enter")
            self.event("turn-start", "second")

        self.adapter.key.side_effect = press_enter
        with patch.object(terminal, "CODEX_SUBMIT_WAIT", 0.05), patch.object(terminal, "CODEX_SUBMIT_POLL", 0.01):
            self.assertEqual(self.call("send", "--text", "next instruction"), {"state": "submitted"})
        self.adapter.key.assert_called_once()
        # Still unsubmitted even after retrying Enter must fail instead of returning submitted.
        self.reply("second", "done")
        self.adapter.key.reset_mock()
        self.adapter.key.side_effect = None
        with patch.object(terminal, "CODEX_SUBMIT_WAIT", 0.05), patch.object(terminal, "CODEX_SUBMIT_POLL", 0.01):
            err = self.call("send", "--text", "stuck", expected=2)
        self.assertIn("did not start the turn", err)
        self.adapter.key.assert_called_once()

    def test_native_process_exit_is_separate_from_turn_completion(self):
        self.adapter.exit_command.return_value = [sys.executable, "-c", "print('exit')"]
        self.adapter.decode_exit.return_value = {"state": "exited", "exit_code": 4}
        self.assertEqual(self.call("wait", "--timeout", "3"), {"state": "exited", "exit_code": 4})

    def test_blocked_command_event_stops_wait_as_blocked(self):
        self.event("turn-start", "first")
        events.append(self.journal, {
            "launch_id": self.launch, "event": "blocked-command", "turn_id": "first",
            "pattern": r"terraform\s+apply", "blocked": "command blocked by project never_run",
        })
        result = self.call("wait", "--timeout", "3")
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["pattern"], r"terraform\s+apply")

    def test_default_backend_follows_foreman_terminal_and_honors_overrides(self):
        self.call("close")
        path = config.project_path("o/r")
        base_cfg = {"repo": "o/r", "machines": {"local": "/r", "worker": "/r"}}
        remote_args = ["--machine", "worker", *self.start_args[2:]]
        herdr_cat = {"worker": {"target": "lablup-hkmoon-dev-001", "enabled": True}}

        # 1. Rex Foreman (REX_SERVER set) with a matching Rex host -> opens local & remote in Rex
        config.write_json(path, base_cfg)
        hosts = [{"label": "isla-hkm-dev-001", "endpoints": ["ssh://lablup-hkmoon-dev-001"]}]
        with patch.dict("os.environ", {"REX_SERVER": "unix:///tmp/local-rex.sock"}, clear=False), \
                patch.object(config, "herdr_machines", return_value=herdr_cat), \
                patch("rex_terminal.list_hosts", return_value=hosts), \
                patch.object(terminal, "sync_worker"):
            ref_local = self.call("start", *self.start_args)
            self.assertEqual((ref_local["backend"], ref_local["server"]), ("rex", "unix:///tmp/local-rex.sock"))
            self.call("close")
            ref_remote = self.call("start", *remote_args)
            self.assertEqual((ref_remote["backend"], ref_remote["server"], ref_remote["ssh_target"]),
                             ("rex", "isla-hkm-dev-001", "lablup-hkmoon-dev-001"))
            self.call("close")

        # 2. Rex Foreman with NO matching Rex host -> fails naming machine & target, never falls back to Herdr
        self.adapter.open_terminal.reset_mock()
        with patch.dict("os.environ", {"REX_SERVER": "unix:///tmp/local-rex.sock"}, clear=False), \
                patch.object(config, "herdr_machines", return_value=herdr_cat), \
                patch("rex_terminal.list_hosts", return_value=[]):
            err = self.call("start", *remote_args, expected=2)
        self.assertIn("worker", err)
        self.assertIn("lablup-hkmoon-dev-001", err)
        self.adapter.open_terminal.assert_not_called()

        # 3. Herdr Foreman (HERDR_ENV set, no REX_SERVER) -> opens in Herdr
        env_herdr = {"HERDR_ENV": "1", "REX_SERVER": ""}
        with patch.dict("os.environ", env_herdr, clear=False), \
                patch.object(config, "herdr_machines", return_value=herdr_cat), \
                patch.object(terminal, "sync_worker"):
            ref_h = self.call("start", *remote_args)
            self.assertEqual(ref_h["backend"], "herdr")
            self.call("close")

        # 4. Explicit override beats the Foreman's environment
        config.write_json(path, {**base_cfg, "terminal": {"backend": "herdr"}})
        with patch.dict("os.environ", {"REX_SERVER": "unix:///tmp/local-rex.sock"}, clear=False), \
                patch.object(config, "herdr_machines", return_value=herdr_cat), \
                patch.object(terminal, "sync_worker"):
            ref_over = self.call("start", *remote_args)
            self.assertEqual(ref_over["backend"], "herdr")
            self.call("close")

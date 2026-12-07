import json
import os
import shlex
import subprocess
import unittest
from unittest.mock import patch

from helpers import SCRIPTS  # noqa: F401 (adds scripts to sys.path)

import herdr_terminal as terminal


PANE = {"workspace_id": "w1", "tab_id": "w1:t2", "pane_id": "w1:p2", "terminal_id": "terminal-2"}
REF = {"backend": "herdr", "machine": "worker", "workspace": "w1", "tab": "w1:t2", "pane": "w1:p2",
       "terminal_id": "terminal-2", "workspace_owned": False}
PREFIX = ["herdr", "--machine=worker"]


def output(text=""):
    return subprocess.CompletedProcess([], 0, text, "")


def response(**result):
    return output(json.dumps({"result": result}))


def failure(code):
    return subprocess.CompletedProcess([], 1, "", json.dumps({"error": {"code": code, "message": code}}))


class HerdrTerminalTests(unittest.TestCase):
    def setUp(self):
        run = patch.object(terminal.subprocess, "run")
        self.run = run.start()
        self.addCleanup(run.stop)

    def commands(self):
        return [call.args[0] for call in self.run.call_args_list]

    def test_start_uses_no_focus_on_exact_remote_workspace_and_quotes_argv(self):
        self.run.side_effect = [
            response(workspaces=[{"workspace_id": "w9", "label": "other"},
                                 {"workspace_id": "w1", "label": "project"}]),
            response(tab={"tab_id": "w1:t2"}, root_pane=PANE),
            output(),
        ]
        supplied = ["launch.py", "two words", "$(false)", "x'", ""]
        self.assertEqual(terminal.open_terminal("worker", "/code two", "task name", supplied, "project"), REF)
        listing, tab, launch = self.commands()
        self.assertEqual(listing, [*PREFIX, "workspace", "list"])
        self.assertEqual(tab, [*PREFIX, "tab", "create", "--workspace", "w1", "--cwd", "/code two",
                               "--label", "task name", "--no-focus"])
        self.assertEqual(launch[:-1], [*PREFIX, "pane", "run", "w1:p2"])
        self.assertEqual(shlex.split(launch[-1]), ["exec", "/bin/sh", "-c", 'cd "$1" || exit; shift; exec "$@"',
                                                   "foreman-cwd", "/code two", *supplied])

    def test_stage_goes_to_pane_tokens_with_the_pane_id_first(self):
        self.run.return_value = output()
        terminal.report_stage(REF, "verify", 2)
        self.assertEqual(self.commands(), [[*PREFIX, "pane", "report-metadata", "w1:p2", "--source", "agent-foreman",
                                            "--token", "stage=verify", "--token", "round=2"]])
        with self.assertRaisesRegex(ValueError, "a stage"):
            terminal.report_stage(REF, "", 1)

    def test_new_workspace_saves_the_local_server_and_names_its_initial_tab(self):
        self.run.side_effect = [response(workspaces=[]),
                                response(workspace={"workspace_id": "w1"}, tab={"tab_id": "w1:t2"}, root_pane=PANE),
                                output(), output()]
        with patch.dict(os.environ, {"HERDR_SESSION": "isolated", "HERDR_SOCKET_PATH": "/ignored.sock"}):
            ref = terminal.open_terminal("local", "/cwd", "task", ["launch.py"], "project")
        self.assertEqual(ref, {**REF, "machine": "local", "session": "isolated", "workspace_owned": True})
        prefix = ["herdr", "--session=isolated"]
        self.assertEqual(self.commands()[1], [*prefix, "workspace", "create", "--cwd", "/cwd", "--label",
                                               "project", "--no-focus"])
        self.assertEqual(self.commands()[2], [*prefix, "tab", "rename", "w1:t2", "task"])

    def test_resume_uses_saved_session_even_from_another_controller(self):
        self.run.side_effect = [response(workspaces=[{"workspace_id": "w1", "label": "project"}]),
                                response(tab={"tab_id": "w1:t2"}, root_pane=PANE), output()]
        with patch.dict(os.environ, {"HERDR_SESSION": "other"}):
            ref = terminal.open_terminal("local", "/cwd", "task", ["launch.py"], "project",
                                         connection={"session": "original"})
        self.assertEqual(ref["session"], "original")
        self.assertTrue(all(argv[:2] == ["herdr", "--session=original"] for argv in self.commands()))

    def test_ambiguous_workspace_creates_nothing(self):
        self.run.return_value = response(workspaces=[{"workspace_id": "w1", "label": "project"},
                                                    {"workspace_id": "w2", "label": "project"}])
        with self.assertRaisesRegex(ValueError, "more than one Herdr workspace"):
            terminal.open_terminal("worker", "/cwd", "task", ["launch.py"], "project")
        self.assertEqual(self.commands(), [[*PREFIX, "workspace", "list"]])

    def test_send_requires_the_saved_agent_to_be_ready_and_submits_exact_text(self):
        ready = {**PANE, "agent": "claude", "agent_status": "idle", "interactive_ready": True}
        self.run.side_effect = [response(agent=ready), output()]
        terminal.send(REF, "one line\nsecond line")
        self.assertEqual(self.commands()[-1], [*PREFIX, "agent", "prompt", "w1:p2", "one line\nsecond line"])

    def test_send_can_use_a_foreground_codex_waiting_with_unknown_native_status(self):
        self.run.side_effect = [response(agent={**PANE, "agent": "codex", "agent_status": "unknown"}), output()]
        terminal.send(REF, "task journal approved this input")
        self.assertEqual(self.commands()[-1], [*PREFIX, "agent", "prompt", "w1:p2", "task journal approved this input"])
        self.run.side_effect = [failure("agent_not_found")]
        with self.assertRaisesRegex(RuntimeError, "does not detect an agent"):
            terminal.send(REF, "do not send to a shell")

    def test_send_does_not_type_into_a_working_blocked_or_loading_terminal(self):
        for extra in ({"agent_status": "working"}, {"agent_status": "blocked"},
                      {"agent_status": "idle", "interactive_ready": False},
                      {"agent_status": "idle", "launch_pending": True}):
            with self.subTest(extra=extra):
                self.run.reset_mock()
                row = {**PANE, "agent": "claude", **extra}
                self.run.side_effect = [response(agent=row)]
                with self.assertRaisesRegex(RuntimeError, "not ready"):
                    terminal.send(REF, "do not send")
                self.assertFalse(any("prompt" in command for command in self.commands()))

    def test_stale_terminal_or_moved_pane_cannot_be_targeted(self):
        for field, changed in (("terminal_id", "different-terminal"), ("tab_id", "w1:t8")):
            with self.subTest(field=field):
                self.run.reset_mock()
                self.run.return_value = response(pane={**PANE, field: changed})
                for operation, args in ((terminal.read, ()), (terminal.key, ("enter",)),
                                        (terminal.rename, ("new",)), (terminal.close, ())):
                    with self.assertRaisesRegex(ValueError, "no longer matches"):
                        operation(REF, *args)
                self.assertEqual(self.commands(), [[*PREFIX, "pane", "get", "w1:p2"]] * 4)

    def test_read_uses_saved_socket_and_keeps_raw_text(self):
        self.run.side_effect = [response(pane=PANE), output("output\n")]
        ref = {**REF, "machine": "local", "socket": "/saved.sock"}
        self.assertEqual(terminal.read(ref), "output\n")
        self.assertEqual(self.commands()[-1], ["env", "-u", "HERDR_SESSION", "HERDR_SOCKET_PATH=/saved.sock",
                                               "herdr", "pane", "read", "w1:p2", "--source", "recent-unwrapped",
                                               "--lines", "120"])

    def test_close_borrowed_workspace_requires_another_tab_or_pane(self):
        for tabs, panes in ((1, 1), (2, 1), (1, 2)):
            with self.subTest(tabs=tabs, panes=panes):
                self.run.reset_mock()
                self.run.side_effect = [response(pane=PANE), response(workspace={"workspace_id": "w1", "tab_count": tabs}),
                                        response(tab={"tab_id": "w1:t2", "workspace_id": "w1", "pane_count": panes}),
                                        output()]
                if tabs == panes == 1:
                    with self.assertRaisesRegex(RuntimeError, "borrowed Herdr workspace"):
                        terminal.close(REF)
                    self.assertEqual(len(self.commands()), 3)
                else:
                    terminal.close(REF)
                    self.assertEqual(self.commands()[-1], [*PREFIX, "pane", "close", "w1:p2"])

    def test_already_exited_close_is_idempotent_and_disconnection_is_distinct(self):
        self.run.return_value = failure("pane_not_found")
        self.assertEqual(terminal.inspect_terminal(REF), {"state": "exited"})
        terminal.close(REF)
        self.run.return_value = failure("server_not_running")
        self.assertEqual(terminal.inspect_terminal(REF), {"state": "disconnected", "error": "server_not_running"})

    def test_native_wait_uses_exact_pane_and_distinguishes_shell_exit_and_disconnect(self):
        self.run.return_value = response(pane={**PANE, "agent_status": "idle"})
        self.assertEqual(terminal.wait_command(REF), [*PREFIX, "agent", "wait", "w1:p2", "--until", "blocked"])
        blocked = response(agent={**PANE, "agent_status": "blocked"})
        self.assertEqual(terminal.decode_wait(REF, blocked), {"state": "blocked"})
        self.run.return_value = response(pane=PANE)
        self.assertEqual(terminal.decode_wait(REF, failure("agent_not_found")), {"state": "unknown"})
        self.run.return_value = failure("pane_not_found")
        self.assertEqual(terminal.decode_wait(REF, failure("agent_not_found")), {"state": "exited"})
        self.assertEqual(terminal.decode_wait(REF, failure("agent_not_running")), {"state": "exited"})
        self.assertEqual(terminal.decode_wait(REF, failure("server_not_running")),
                         {"state": "disconnected", "error": "server_not_running"})
        empty = subprocess.CompletedProcess([], 1, "", "Error: Custom { kind: Other, error: EmptyResponse }")
        self.assertEqual(terminal.decode_wait(REF, empty),
                         {"state": "disconnected", "error": "Herdr closed its connection during the request"})


if __name__ == "__main__":
    unittest.main()

import json
import subprocess
import unittest
from unittest.mock import patch

from helpers import SCRIPTS

import rex_terminal


SERVER = "unix:///tmp/foreman-test.sock"
WORKSPACE = "session:01a239b8-6414-791f-aa03-eff5dfca3097"
TAB = "window:01a239b8-6428-7509-8aa5-0d297c3545c7"
PANE = "block:01a239b8-6415-7071-b52b-3bfc96ef2ce6"
REF = {"backend": "rex", "server": SERVER, "workspace": WORKSPACE, "tab": TAB, "pane": PANE}
WINDOW = {"window_id": TAB, "block_ids": [PANE]}
BLOCK = {"session_id": WORKSPACE, "block": {"block_id": PANE, "window_id": TAB}}


def result(body=None, status=0, error=""):
    output = json.dumps(body) if isinstance(body, dict) else body or ""
    return subprocess.CompletedProcess([], status, output, error)


class RexTerminal(unittest.TestCase):
    def setUp(self):
        executable = patch("rex_terminal.shutil.which", return_value="/bin/rex")
        process = patch("rex_terminal.subprocess.run")
        self.addCleanup(executable.stop)
        self.addCleanup(process.stop)
        executable.start()
        self.run = process.start()
        self.prefix = ["/bin/rex", "--server", SERVER, "--autostart=false"]

    def commands(self):
        return [call.args[0][len(self.prefix):] for call in self.run.call_args_list]

    def test_opens_first_tab_in_a_fresh_project_session_with_exact_arguments(self):
        self.run.side_effect = [result({"sessions": []}), result({"session_id": WORKSPACE,
                                                               "initial_windows": [WINDOW]})]
        argv = ["agent", "--prompt", "a prompt with spaces; $(literal)"]
        ref = rex_terminal.open_terminal(SERVER, "/tmp/project name", "task 42", argv, workspace="Example project")
        self.assertEqual(ref, REF)
        calls = [call.args[0] for call in self.run.call_args_list]
        self.assertTrue(all(cmd[:len(self.prefix)] == self.prefix for cmd in calls))
        self.assertEqual(self.commands()[0], ["ls", "--json"])
        launch = self.commands()[1]
        separator = launch.index("--")
        options, command = launch[:separator], launch[separator:]
        self.assertEqual(options, ["new", "--cwd", "/tmp/project name", "--keep-open",
                                   "--json", "--window", "task 42", "Example project"])
        self.assertEqual(command[:3], ["--", "/bin/sh", "-c"])
        self.assertEqual(command[-4:], ["/tmp/project name", *argv])
        self.assertNotIn(argv[-1], command[3])

    def test_opens_a_window_in_the_exact_existing_project_session(self):
        self.run.side_effect = [result({"sessions": [{"session_id": WORKSPACE, "label": "Example"}]}), result(WINDOW)]
        self.assertEqual(rex_terminal.open_terminal(SERVER, "/tmp", "task 42", ["agent"], workspace="Example"), REF)
        self.assertEqual(self.commands()[1][:4], ["window", "new", "-s", WORKSPACE])
        self.assertIn("--focus=false", self.commands()[1])

    def test_rejects_an_ambiguous_workspace_or_an_unscoped_server(self):
        self.run.return_value = result({"sessions": [{"session_id": WORKSPACE, "label": "Example"}] * 2})
        with self.assertRaisesRegex(ValueError, "more than one Rex session"):
            rex_terminal.open_terminal(SERVER, "/tmp", "task 42", ["agent"], workspace="Example")
        with self.assertRaisesRegex(ValueError, "explicit server"):
            rex_terminal.open_terminal("", "/tmp", "task", ["agent"])
        self.assertEqual(self.commands(), [["ls", "--json"]])

    def test_input_checks_identity_and_process_then_passes_literal_text_or_key(self):
        running = result({"child": {"pid": 123, "cwd": "/tmp/project"}})
        self.run.side_effect = [result(BLOCK), running, result(), result(), result(BLOCK), running, result()]
        rex_terminal.send(REF, "--one; $(literal) with spaces")
        rex_terminal.key(REF, "ctrl+c")
        self.assertEqual(self.commands(), [
            ["block", "inspect", "-s", WORKSPACE, PANE, "--json"],
            ["block", "call", "-s", WORKSPACE, "-b", PANE, "process"],
            ["send", "-s", WORKSPACE, "-b", PANE, "--", "--one; $(literal) with spaces"],
            ["send-key", "-s", WORKSPACE, "-b", PANE, "--", "enter"],
            ["block", "inspect", "-s", WORKSPACE, PANE, "--json"],
            ["block", "call", "-s", WORKSPACE, "-b", PANE, "process"],
            ["send-key", "-s", WORKSPACE, "-b", PANE, "--", "ctrl+c"],
        ])

    def test_input_refuses_a_moved_or_exited_block(self):
        self.run.return_value = result({**BLOCK, "session_id": "another session"})
        with self.assertRaisesRegex(ValueError, "no longer matches"):
            rex_terminal.send(REF, "hello")
        self.run.side_effect = [result(BLOCK), result({"last_exit": {"exit_code": 23}})]
        with self.assertRaisesRegex(RuntimeError, "not accepting input"):
            rex_terminal.key(REF, "enter")
        self.assertTrue(all(cmd[0] == "block" for cmd in self.commands()))

    def test_inspection_distinguishes_cwd_exit_and_disconnection(self):
        self.run.side_effect = [result(BLOCK), result({"foreground": {"cwd": "/tmp/foreground"},
                                                      "child": {"pid": 1, "cwd": "/tmp/child"}}),
                                result(status=3, error="block not found"),
                                result(status=4, error="server went away")]
        self.assertEqual(rex_terminal.inspect_terminal(REF), {"state": "running", "cwd": "/tmp/foreground"})
        self.assertEqual(rex_terminal.inspect_terminal(REF), {"state": "exited"})
        with self.assertRaisesRegex(ConnectionError, "server went away"):
            rex_terminal.inspect_terminal(REF)

    def test_read_rename_and_close_target_only_saved_resources(self):
        self.run.side_effect = [result("screen\n"), result(), result()]
        self.assertEqual(rex_terminal.read(REF), "screen\n")
        rex_terminal.rename(REF, "--new label")
        rex_terminal.close(REF)
        self.assertEqual(self.commands(), [
            ["capture", "-s", WORKSPACE, "-b", PANE, "--trim", "--unwrap"],
            ["window", "rename", "-s", WORKSPACE, "--", TAB, "--new label"],
            ["block", "close", "-s", WORKSPACE, "--", PANE],
        ])

    def test_read_visible_keeps_blank_rows_and_ignores_scrollback(self):
        size = result({"columns": 80, "rows": 3})
        frame = result({"content": "old Trust this folder?\r\n"
                                   "\x1b[31mcurrent\x1b[1C\x1b]8;;https://fixture.invalid\x1b\\screen"
                                   "\x1b]8;;\x1b\\\x1b[0m\r\n\r\n"})
        self.run.side_effect = [size, frame, size]
        self.assertEqual(rex_terminal.read_visible(REF), "current screen\n\n")
        call = ["block", "call", "-s", WORKSPACE, "-b", PANE]
        self.assertEqual(self.commands(), [call + ["size"],
                         call + ["format", '{"format":"vt","trim":false,"unwrap":false}'], call + ["size"]])

    def test_read_visible_fails_closed_on_unsupported_or_uncertain_output(self):
        size = result({"columns": 80, "rows": 2})
        frame = result({"content": "other\r\nTrust this folder?"})
        for output in ([result(status=1, error="unknown method")],
                       [size, frame, result({"columns": 80, "rows": 3})],
                       [size, result({"content": "truncated", "id": 1}), size],
                       [size, result({"content": "incomplete"}), size],
                       [size, result({"content": "other\r\n\x1b[HTrust this folder?"}), size]):
            with self.subTest(output=output):
                self.run.side_effect = output
                self.assertEqual(rex_terminal.read_visible(REF), "")

    def test_close_is_idempotent_for_missing_targets_and_reports_disconnect(self):
        self.run.side_effect = [result(status=3, error="block missing"), result(status=4, error="server lost")]
        self.assertIsNone(rex_terminal.close(REF))
        with self.assertRaisesRegex(ConnectionError, "server lost"):
            rex_terminal.close(REF)

    def test_on_host_stage_requires_the_saved_pane_and_uses_the_native_connection(self):
        self.run.side_effect = [result(BLOCK), result(), result(), result(BLOCK), result()]
        with patch.dict("rex_terminal.os.environ", {"REX_BLOCK": PANE.removeprefix("block:")}):
            with self.assertRaisesRegex(ValueError, "not in the saved Rex pane"):
                rex_terminal.show_on_host(REF, "#7 Wrong pane", "build", 1)
            self.run.assert_not_called()
        with patch.dict("rex_terminal.os.environ", {"REX_BLOCK": PANE}):
            rex_terminal.show_on_host(REF, "#7 Fix it", "verify", 2)
            rex_terminal.show_on_host(REF, "", "build", 1)  # no new tab name; the stage still goes to the block
        prefix = ["/bin/rex", "--autostart=false"]
        self.assertEqual([call.args[0] for call in self.run.call_args_list], [
            [*prefix, "block", "inspect", "-s", WORKSPACE, PANE, "--json"],
            [*prefix, "window", "rename", "-s", WORKSPACE, "--", TAB, "#7 Fix it"],
            [*prefix, "block", "rename", "-s", WORKSPACE, "--", PANE, "verify 2"],
            [*prefix, "block", "inspect", "-s", WORKSPACE, PANE, "--json"],
            [*prefix, "block", "rename", "-s", WORKSPACE, "--", PANE, "build"],
        ])

    def test_wait_uses_native_event_to_disambiguate_a_child_status_of_four(self):
        command = rex_terminal.exit_command(REF)
        self.assertEqual(command, [*self.prefix, "wait", "-s", WORKSPACE, "--json", "--", PANE])
        self.assertEqual(rex_terminal.decode_exit(REF, result({"exit_code": 4}, 4)),
                         {"state": "exited", "exit_code": 4})
        self.assertEqual(rex_terminal.decode_exit(REF, result(status=4, error="server went away")),
                         {"state": "disconnected", "error": "server went away"})
        self.assertEqual(rex_terminal.decode_exit(REF, result({"block_id": PANE}, 1)), {"state": "exited"})
        self.assertEqual(rex_terminal.decode_exit(REF, result(status=3)), {"state": "exited"})
        with self.assertRaisesRegex(RuntimeError, "unexpected wait failure"):
            rex_terminal.decode_exit(REF, result(status=1, error="unexpected wait failure"))
        with self.assertRaisesRegex(RuntimeError, "invalid Rex wait response"):
            rex_terminal.decode_exit(REF, result({"block_id": TAB}, status=1))
        with self.assertRaisesRegex(RuntimeError, "invalid Rex wait response"):
            rex_terminal.decode_exit(REF, result("not JSON"))

import shlex
import subprocess
import unittest
from unittest.mock import patch

from helpers import TempHome, run

import config
import remote


class Remote(unittest.TestCase):
    def test_runs_in_the_login_shell_with_quoting_kept(self):
        argv = remote.remote_argv("host-1", ["python3", "launch.py", "--out", "runs/a b.json", "it's"], cwd="/w d")
        self.assertEqual(argv[:4], ["ssh", "-o", "BatchMode=yes", "host-1"])
        self.assertTrue(argv[4].startswith('exec "$SHELL" -lic '))
        # What the login shell receives as its -c argument, after the remote shell's own parsing:
        inner = shlex.split(argv[4])[-1]
        self.assertEqual(inner, "cd '/w d' && python3 launch.py --out 'runs/a b.json' 'it'\"'\"'s'")
        self.assertEqual(shlex.split(inner)[3:], ["python3", "launch.py", "--out", "runs/a b.json", "it's"])

    def test_local_runs_directly_and_passes_the_exit_code(self):
        self.assertEqual(run("remote.py", "local", "--", "sh", "-c", "exit 7").returncode, 7)

    def test_bad_arguments(self):
        self.assertEqual(run("remote.py", "local").returncode, 2)
        self.assertEqual(run("remote.py", "local", "--").returncode, 2)

    def test_rex_project_resolves_remote_login_without_herdr(self):
        home = TempHome()
        self.addCleanup(home.close)
        home.write("state/agent-foreman/projects/o-r/project.json",
                   {"repo": "o/r", "machines": {"r1": "~/src/r"}, "terminal": {"backend": "rex", "server": "worker"},
                    "ssh_targets": {"r1": "remote-r1"}})
        argv = ["r1", "--project", "o/r", "--cwd", "/src dir", "--", "python3", "-V"]
        with patch.object(config, "herdr_machines", side_effect=AssertionError("unexpected Herdr call")), \
                patch.object(remote.subprocess, "run", return_value=subprocess.CompletedProcess([], 9)) as ssh:
            self.assertEqual(remote.main(argv), 9)
        ssh.assert_called_once_with(remote.remote_argv("remote-r1", ["python3", "-V"], "/src dir"))

    def test_rex_machine_in_mixed_project_connects_even_without_herdr(self):
        home = TempHome()
        self.addCleanup(home.close)
        home.write("state/agent-foreman/projects/o-r/project.json",
                   {"machines": {"tester": "/r", "builder": "/r"},
                    "terminal": {"backends": {"tester": "rex"}, "servers": {"tester": "rex-server"}},
                    "ssh_targets": {"tester": "rex-ssh"}})
        with patch.object(config, "herdr_machines", side_effect=AssertionError("unrelated Herdr lookup")), \
                patch.object(remote.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as ssh:
            self.assertEqual(remote.main(["tester", "--project", "o/r", "--", "pwd"]), 0)
        ssh.assert_called_once_with(remote.remote_argv("rex-ssh", ["pwd"]))


if __name__ == "__main__":
    unittest.main()

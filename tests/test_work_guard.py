"""The work record cannot be bypassed: clone.py will not end an active item,
the Foreman's PreToolUse hook refuses hand edits of the record, and its Stop
hook blocks a turn's end once while work is off the DAG."""
import json
import os
import subprocess
import unittest

from helpers import TempHome, run

import config

FOREMAN = {"agent_type": "agent-foreman:agent-foreman"}


class Guard(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.repo = os.path.join(self.home.root, "api")
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", "git@github.com:o/r.git"], check=True)
        self.record = config.work_path("o/r")
        self.transcript = self.home.write("t.jsonl", "")

    def work(self, *args):
        r = run("work.py", *args, "--project", "o/r")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def hook(self, mode, stdin, env=None):
        return run("session.py", mode, stdin=json.dumps(stdin), workdir=self.repo, env=env)

    def stop(self, **fields):
        data = {"session_id": "A", "transcript_path": self.transcript, "cwd": self.repo, **FOREMAN, **fields}
        r = self.hook("stop", data)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout) if r.stdout.strip() else None

    def test_clone_refuses_to_end_an_active_item(self):
        self.work("add", "--id", "7", "--kind", "issue")
        self.work("claim", "--owner", "f")
        for command in (("archive",), ("remove",)):
            r = run("clone.py", *command, "--project", "o/r", "--task", "7")
            self.assertEqual(r.returncode, 2, command)
            self.assertIn("still active in the work record", r.stderr)
        claim = self.work("read")["claims"]["7"]["id"]
        self.work("record", "--id", "7", "--state", "done", "--claim-id", claim, "--evidence", "PR 70 merged")
        r = run("clone.py", "archive", "--project", "o/r", "--task", "7")
        self.assertNotIn("still active", r.stderr)

    def test_guard_refuses_hand_edits_of_the_record(self):
        tilde = self.record.replace(os.path.expanduser("~"), "~", 1)
        ledger = os.path.join(os.path.dirname(self.record), "ledger.md")
        refused = [{"tool_name": "Bash", "tool_input": {"command": f"echo '{{}}' > {self.record}"}},
                   {"tool_name": "Write", "tool_input": {"file_path": self.record, "content": "{}"}},
                   {"tool_name": "Edit", "tool_input": {"file_path": ledger, "old_string": "a", "new_string": "b"}}]
        if tilde != self.record:
            refused.append({"tool_name": "Bash", "tool_input": {"command": f"sed -i '' s/a/b/ {tilde}"}})
        for call in refused:
            r = self.hook("guard", {**FOREMAN, **call})
            self.assertEqual(r.returncode, 2, call)
            self.assertIn("only through work.py", r.stderr)
        allowed = [{**FOREMAN, "tool_name": "Bash", "tool_input": {"command": "python3 work.py show --project o/r"}},
                   {**FOREMAN, "tool_name": "Bash", "tool_input": {"command": f"cat {ledger}.migrated"}},
                   {**FOREMAN, "tool_name": "Write", "tool_input": {"file_path": "/repo/work.json"}},
                   {"agent_type": "Explore", "tool_name": "Write", "tool_input": {"file_path": self.record}}]
        for call in allowed:
            self.assertEqual(self.hook("guard", call).returncode, 0, call)
        codex = {"tool_name": "apply_patch", "tool_input": {"input": f"*** Update File: {self.record}"}}
        self.assertEqual(self.hook("codex-guard", codex, env={"AF_FOREMAN_CHECKOUT": self.repo}).returncode, 2)
        self.assertEqual(self.hook("codex-guard", codex, env={"AF_FOREMAN_CHECKOUT": ""}).returncode, 0)

    def test_stop_blocks_once_while_work_is_off_the_dag(self):
        self.assertIsNone(self.stop())  # no work record yet
        self.work("add", "--id", "7", "--kind", "issue")
        blocked = self.stop()
        self.assertEqual(blocked["decision"], "block")
        self.assertIn("o/r 7: ready with room in the batch, and nobody claimed it", blocked["reason"])
        self.assertIsNone(self.stop(stop_hook_active=True))
        self.assertIsNone(self.stop(agent_type="Explore"))
        self.work("claim", "--owner", "f", "--batch", "none")
        missing = self.stop()
        self.assertEqual(missing["decision"], "block")
        self.assertIn("active with no machine, clone, task_folder", missing["reason"])
        claim = self.work("read")["claims"]["7"]["id"]
        self.work("update", "--id", "7", "--claim-id", claim,
                  "--data", '{"machine": "local", "clone": "/c/7", "task_folder": "/t/7"}')
        self.assertIsNone(self.stop())


if __name__ == "__main__":
    unittest.main()

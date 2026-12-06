"""log.py compare checks what the lead can write against the foreman's log,
and log.py deferred writes reviews/deferred.md from the log."""
import json
import unittest

from helpers import TempHome, run


class Compare(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)

    def log(self, event, data, task="7"):
        r = run("log.py", "add", "--project", "o/r", "--event", event, "--task", task, "--data", json.dumps(data))
        self.assertEqual(r.returncode, 0, r.stderr)

    def compare(self, check, *args, stdin=None):
        r = run("log.py", "compare", check, "--project", "o/r", "--task", "7", *args, stdin=stdin)
        out = json.loads(r.stdout) if r.stdout.strip() else None
        return r.returncode, out["reason"] if out else r.stderr

    def status(self, *ends):
        lines = [{"stage": "plan", "step": "plan", "event": "end", "outcome": "done", "round": 1}]
        lines += [{"stage": "plan", "step": "plan-check", "event": "end", "outcome": o, "round": n} for o, n in ends]
        return self.home.write("status.jsonl", "".join(json.dumps(x) + "\n" for x in lines))

    def test_plan_check(self):
        go = self.status(("back", 1), ("go", 2))
        self.assertEqual(self.compare("plan-check", "--file", go)[0], 1)  # nothing in the log
        self.log("plan-check", {"round": 1, "outcome": "back"})
        code, reason = self.compare("plan-check", "--file", go)
        self.assertEqual(code, 1)
        self.assertIn("back for round 1", reason)
        self.log("plan-check", {"round": 2, "outcome": "go"})
        self.assertEqual(self.compare("plan-check", "--file", go)[0], 0)
        with open(go) as f:
            self.assertEqual(self.compare("plan-check", "--file", "-", stdin=f.read())[0], 0)
        self.log("plan-check", {"round": 2, "outcome": "go"}, task="8")  # another task's go does not count
        self.assertEqual(self.compare("plan-check", "--file", self.status(("go", 3)))[0], 1)
        self.assertEqual(self.compare("plan-check", "--file", self.status())[0], 1)

    def test_merge_gate(self):
        self.log("merge-gate", {"head": "aaa", "pass": False})
        self.assertEqual(self.compare("merge-gate", "--head", "aaa")[0], 1)
        self.log("merge-gate", {"head": "aaa", "pass": True})
        self.assertEqual(self.compare("merge-gate", "--head", "aaa")[0], 0)
        code, reason = self.compare("merge-gate", "--head", "bbb")
        self.assertEqual(code, 1)
        self.assertIn("did not pass your gate", reason)

    def test_deferral(self):
        self.log("deferral", {"answer": "reviews/redteam-1.md", "finding": "slow retry", "reason": "follow-up #9"})
        printed = run("log.py", "deferred", "--project", "o/r", "--task", "7").stdout
        self.assertIn("## slow retry", printed)
        self.assertIn("- Answer: reviews/redteam-1.md", printed)
        written = self.home.write("deferred.md", printed)
        self.assertEqual(self.compare("deferral", "--file", written)[0], 0)
        edited = self.home.write("edited.md", printed + "\n## another finding\n")
        self.assertEqual(self.compare("deferral", "--file", edited)[0], 1)

    def test_bad_calls(self):
        for args in (["compare"], ["compare", "merge-gate", "--task", "7"], ["compare", "plan-check", "--task", "7"],
                     ["compare", "deferral", "--file", "x"], ["tail", "plan-check"],
                     ["compare", "deferral", "--task", "7", "--file", "/missing"]):
            self.assertEqual(run("log.py", *args, "--project", "o/r").returncode, 2, args)


if __name__ == "__main__":
    unittest.main()

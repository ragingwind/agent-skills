import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from helpers import run


def step(number, do, expect, agent=""):
    return (f"### {number} · act {number}\n\nWhy.\n\n**Expect**\n\n```expect\n{expect}\n```\n\n"
            f"**Do**\n\n```bash\n{do}\n```\n\n**Agent**\n\n```\n{agent}```\n\n")


class Scenario(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        subprocess.run(["git", "init", "-q", str(self.dir)], check=True)
        subprocess.run(["git", "-C", str(self.dir), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                        "--allow-empty", "-m", "x"], check=True)
        self.head = subprocess.run(["git", "-C", str(self.dir), "rev-parse", "HEAD"], capture_output=True,
                                   text=True).stdout.strip()

    def scenario(self, *steps):
        path = self.dir / "scenario.md"
        path.write_text("# Scenario: t\n\n" + "".join(steps) + "## Closing\n\nVerdict: fail\n- Not verified: x\n")
        return path

    def run_it(self, path, *args):
        r = run("scenario.py", "run", str(path), "--dir", str(self.dir), *args)
        return r.returncode, json.loads(r.stdout) if r.stdout.strip() else r.stderr

    def test_steps_share_one_shell_and_values_that_change_match(self):
        path = self.scenario(step(1, "ID=$(uuidgen 2>/dev/null || echo 4f1c-9a)\nPORT=5433\necho \"id $ID\"",
                                  "id {*}"),
                             step(2, "echo \"listening on port $PORT in 0.03s\"\necho done",
                                  "listening on port {n} in {n}s\ndone"))
        code, out = self.run_it(path, "--write")
        self.assertEqual(code, 0, out)
        self.assertEqual([s["ok"] for s in out["steps"]], [True, True])
        self.assertEqual(out["head"], self.head)
        text = path.read_text()
        self.assertIn("listening on port 5433 in 0.03s\ndone\n```", text)
        self.assertIn(f"Verdict: pass\nRan at: {self.head}\n- Not verified: x", text)
        self.assertEqual(text.count("Ran at:"), 1)
        self.run_it(path, "--write")
        self.assertEqual(path.read_text().count("Ran at:"), 1)  # a second run replaces it

    def test_a_failing_pipeline_stops_the_run_and_names_what_is_missing(self):
        path = self.scenario(step(1, "echo ready", "ready"),
                             step(2, "false | cat\necho after", "after"),
                             step(3, "echo three", "three"),
                             step(4, "echo x", "x"))
        code, out = self.run_it(path, "--write")
        self.assertEqual(code, 1)
        self.assertEqual([(s["step"], s["ok"], s["exit"]) for s in out["steps"]],
                         [(1, True, 0), (2, False, 1), (3, False, None), (4, False, None)])
        self.assertEqual(out["steps"][1]["missing"], ["after"])
        text = path.read_text()
        self.assertIn("(exit 1)", text)
        self.assertIn("(not run: an earlier step failed)", text)
        self.assertIn("Verdict: fail", text)

    def test_expect_lines_must_come_in_order(self):
        path = self.scenario(step(1, "echo b\necho a", "a\nb"))
        code, out = self.run_it(path)
        self.assertEqual((code, out["steps"][0]["missing"]), (1, ["b"]))

    def test_a_step_a_machine_cannot_run_is_refused_before_anything_runs(self):
        marker = self.dir / "ran"
        path = self.scenario(step(1, f"touch {marker}", "x"),
                             step(2, "cd <checkout printed by step 1>", "y"),
                             "### 3 · prose\n\nSet the address by hand.\n\n")
        code, out = self.run_it(path)
        self.assertEqual(code, 2)
        self.assertEqual(out["problems"], ["step 2 has the placeholder <checkout printed by step 1> in a command",
                                           "step 3 has no bash block under **Do**",
                                           "step 3 has no expect block under **Expect**"])
        self.assertFalse(marker.exists())
        self.assertEqual(run("scenario.py", "run", str(self.dir / "none.md")).returncode, 2)

    def test_a_long_output_keeps_its_end(self):
        path = self.scenario(step(1, "seq 1 250", "250"))
        self.assertEqual(self.run_it(path, "--write")[0], 0)
        text = path.read_text()
        self.assertIn("(50 earlier lines cut)\n51\n", text)


if __name__ == "__main__":
    unittest.main()

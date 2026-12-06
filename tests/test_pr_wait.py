import json
import os
from pathlib import Path
import unittest

from helpers import TempHome, run

# A fake gh that answers each call with the next line of $PR_READS; FAIL exits 1.
GH = """#!/bin/sh
line=$(head -n 1 "$PR_READS")
tail -n +2 "$PR_READS" > "$PR_READS.rest" && mv "$PR_READS.rest" "$PR_READS"
echo "$*" >> "$PR_READS.calls"
[ "$line" = FAIL ] && { echo "HTTP 502: Bad Gateway" >&2; exit 1; }
printf '%s\\n' "$line"
"""


def pr(head="a1", state="open", merged=False, merged_at=None, closed_at=None):
    return json.dumps({"state": state, "merged": merged, "head": head, "merged_at": merged_at,
                       "closed_at": closed_at})


class PullRequestWait(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        gh = self.home.write("bin/gh", GH)
        Path(gh).chmod(0o755)
        self.path = str(Path(gh).parent) + os.pathsep + os.environ["PATH"]
        self.reads = self.home.write("reads", "")

    def wait(self, *reads, args=()):
        Path(self.reads).write_text("".join(r + "\n" for r in reads))
        result = run("pr_wait.py", "--repo", "o/r", "--pr", "7", "--interval", "0.01", *args,
                     env={"PATH": self.path, "PR_READS": self.reads})
        return result, json.loads(result.stdout) if result.stdout.strip() else None

    def test_merge_reports_githubs_time_and_head(self):
        result, out = self.wait(pr(), pr(), pr("b2", "closed", True, "2026-12-05T12:26:00Z", "2026-12-05T12:26:00Z"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(out, {"pr": 7, "state": "merged", "head": "b2", "time": "2026-12-05T12:26:00Z"})
        self.assertIn("repos/o/r/pulls/7", Path(self.reads + ".calls").read_text())

    def test_close_without_merge(self):
        result, out = self.wait(pr(), pr(state="closed", closed_at="2026-12-06T01:00:00Z"))
        self.assertEqual((result.returncode, out["state"], out["time"]), (0, "closed", "2026-12-06T01:00:00Z"))

    def test_head_change_from_the_given_or_first_seen_head(self):
        result, out = self.wait(pr("a1"), args=("--head", "a0"))
        self.assertEqual((out["state"], out["head"]), ("head-changed", "a1"))
        result, out = self.wait(pr("a1"), pr("a1"), pr("c3"))
        self.assertEqual((result.returncode, out["state"], out["head"]), (0, "head-changed", "c3"))

    def test_gh_failures_are_not_changes(self):
        result, out = self.wait("FAIL", "not json", pr("a1"), "FAIL", pr("a1"), pr("a2"))
        self.assertEqual((result.returncode, out["state"], out["head"]), (0, "head-changed", "a2"))
        result, out = self.wait(*["FAIL"] * 50, args=("--timeout", "0.05"))
        self.assertEqual((result.returncode, out["state"], out["head"]), (3, "timeout", None))
        self.assertIn("HTTP 502", out["error"])

    def test_bad_arguments(self):
        for args in (("--repo", "nope", "--pr", "7"), ("--repo", "o/r", "--pr", "0"),
                     ("--repo", "o/r", "--pr", "7", "--interval", "0")):
            self.assertEqual(run("pr_wait.py", *args).returncode, 2, args)


if __name__ == "__main__":
    unittest.main()

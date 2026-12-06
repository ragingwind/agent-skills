from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import unittest

from helpers import TempHome, run


M5 = "M5 Observability and Monitoring"
M7 = "M7 External channels"


class IssueGraph(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.data = {
            "repo": "o/r", "guide": "docs/work-guide.md", "priority_milestones": [M5, M7],
            "issues": [
                {"issue": 30, "milestone": None, "depends_on": []},
                {"issue": 11, "milestone": None, "depends_on": []},
                {"issue": 20, "milestone": M7, "depends_on": [11]},
                {"issue": 21, "milestone": M7, "depends_on": []},
                {"issue": 10, "milestone": M5, "depends_on": [5]},
                {"issue": 5, "milestone": M5, "depends_on": []},
            ],
            "states": {"5": {"state": "done", "evidence": "PR 50 merged to main"}},
        }
        self.graph = self.home.write("issue-graph.json", self.data)

    def cli(self, command, *args):
        if command == "claim" and "--owner" not in args:
            args = (*args, "--owner", "first-foreman")
        return run("issue_graph.py", command, "--file", self.graph, *args)

    def call(self, command, *args):
        result = self.cli(command, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def record(self, issue, state):
        current = self.call("read")["claims"].get(str(issue))
        token = ("--claim-id", current["claim_id"]) if current else ()
        return self.call("record", "--issue", str(issue), "--state", state,
                         "--evidence", f"verified source for #{issue}", *token)

    def test_guide_order_and_dependencies_control_serial_dispatch(self):
        initial = self.call("read")
        self.assertEqual(initial["guide"], "docs/work-guide.md")
        self.assertEqual(initial["remaining_order"], [10, 11, 20, 21, 30])
        for issue in (10, 11, 20, 21, 30):
            self.assertEqual(self.call("claim")["claimed"]["issue"], issue)
            resumed = self.call("read")
            self.assertEqual(resumed["active"], [issue])
            self.assertIsNone(resumed["next"])
            self.assertIsNone(self.call("claim")["claimed"])
            after = self.record(issue, "done")
        self.assertTrue(after["complete"])
        self.assertEqual(after["remaining_order"], [])

    def test_blocked_priority_leaves_other_eligible_work_available(self):
        result = self.record(10, "blocked")
        self.assertEqual(result["next"]["issue"], 11)
        self.assertIn({"issue": 10, "depends_on": [], "evidence": "verified source for #10"}, result["waiting"])
        self.assertEqual(self.record(11, "blocked")["next"]["issue"], 21)
        self.assertEqual(self.record(10, "pending")["next"]["issue"], 10)

    def test_invalid_graphs_leave_state_intact(self):
        for needs, error in (([44], "unknown dependencies"), ([20], "dependency cycle")):
            self.data["issues"][1]["depends_on"] = needs
            self.home.write("issue-graph.json", self.data)
            original = Path(self.graph).read_bytes()
            result = self.cli("claim")
            self.assertEqual(result.returncode, 2)
            self.assertIn(error, result.stderr)
            self.assertEqual(Path(self.graph).read_bytes(), original)

    def test_parallel_claims_select_only_one_issue(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = [pool.submit(self.call, "claim") for _ in range(2)]
            results = [claim.result()["claimed"] for claim in claims]
        self.assertEqual([row["issue"] for row in results if row], [10])

    def test_reclaim_rotates_the_token_and_rejects_stale_updates(self):
        first = self.call("claim")["claims"]["10"]
        current = self.call("claim", "--reclaim", first["claim_id"], "--owner", "new-foreman")
        self.assertEqual(current["claimed"]["issue"], 10)
        self.assertEqual(current["claims"]["10"]["owner"], "new-foreman")
        self.assertNotEqual(current["claims"]["10"]["claim_id"], first["claim_id"])
        stale = self.cli("claim", "--reclaim", first["claim_id"])
        self.assertEqual(stale.returncode, 2)
        stale = self.cli("record", "--issue", "10", "--state", "done", "--evidence", "old evidence",
                         "--claim-id", first["claim_id"])
        self.assertEqual(stale.returncode, 2)
        self.assertEqual(self.record(10, "blocked")["next"]["issue"], 11)

    def test_batch_claims_up_to_the_limit(self):
        self.assertEqual([self.call("claim", "--batch", "2")["claimed"]["issue"] for _ in range(2)], [10, 11])
        original = Path(self.graph).read_bytes()
        full = self.call("claim", "--batch", "2")
        self.assertIsNone(full["claimed"])
        self.assertIsNone(self.call("read", "--batch", "2")["next"])
        self.assertEqual(Path(self.graph).read_bytes(), original)
        self.assertEqual(self.call("read")["next"], None)  # the default limit is one
        self.assertEqual(self.call("read", "--batch", "3")["next"]["issue"], 21)
        rest = [self.call("claim", "--batch", "none")["claimed"]["issue"] for _ in range(2)]
        self.assertEqual(rest, [21, 30])
        self.assertIsNone(self.call("claim", "--batch", "none")["claimed"])
        for bad in ("0", "-1", "two"):
            self.assertEqual(self.cli("read", "--batch", bad).returncode, 2, bad)

    def test_reclaim_takes_one_of_several_claims(self):
        claims = [self.call("claim", "--batch", "none") for _ in range(3)]
        second = claims[-1]["claims"]["21"]["claim_id"]
        taken = self.call("claim", "--reclaim", second, "--owner", "new-foreman")
        self.assertEqual(taken["claimed"]["issue"], 21)
        self.assertEqual((taken["claims"]["21"]["owner"], sorted(taken["active"])), ("new-foreman", [10, 11, 21]))
        self.assertIn("no active issue holds", self.cli("claim", "--reclaim", second).stderr)

    def test_overlap_releases_the_claim_and_links_in_one_command(self):
        self.call("claim", "--batch", "2")
        claim = self.call("claim", "--batch", "2")["claims"]["11"]["claim_id"]
        released = self.call("record", "--issue", "11", "--state", "pending", "--depends-on", "10",
                             "--claim-id", claim, "--evidence", "edits the relay list PR 79 changes")
        self.assertEqual(released["active"], [10])
        self.assertIn({"issue": 11, "depends_on": [10], "evidence": None}, released["waiting"])
        row = next(r for r in json.loads(Path(self.graph).read_text())["issues"] if r["issue"] == 11)
        self.assertEqual(row["link_evidence"], {"10": "edits the relay list PR 79 changes"})
        refused = self.cli("record", "--issue", "10", "--state", "done", "--depends-on", "11", "--evidence", "x")
        self.assertIn("only with --state pending", refused.stderr)

    def test_a_task_running_outside_a_claim_is_never_claimed(self):
        ledger = lambda *a: run("ledger.py", *a, "--project", "o/r")
        self.assertEqual(ledger("init").returncode, 0)
        for task, state in (("11", "working"), ("21", "done"), ("ops-sync", "working")):
            self.assertEqual(ledger("upsert", "--task", task, "--data", json.dumps({"state": state})).returncode, 0)
        seen = self.call("read")
        self.assertEqual((seen["untracked"], seen["ready"], seen["next"]), ([11], [10, 21, 30], None))
        self.assertNotIn(11, [w["issue"] for w in seen["waiting"]])
        claimed = [self.call("claim", "--batch", "none")["claimed"]["issue"] for _ in range(3)]
        self.assertEqual(claimed, [10, 21, 30])
        self.assertIsNone(self.call("claim", "--batch", "none")["claimed"])

    def test_link_orders_work_and_keeps_its_evidence(self):
        self.assertEqual(self.call("read")["ready"], [10, 11, 21, 30])
        linked = self.call("link", "--issue", "21", "--depends-on", "11", "--evidence", "PR 60 defers labels to #21")
        self.assertNotIn(21, linked["ready"])
        self.assertIn({"issue": 21, "depends_on": [11], "evidence": None}, linked["waiting"])
        row = next(r for r in json.loads(Path(self.graph).read_text())["issues"] if r["issue"] == 21)
        self.assertEqual((row["depends_on"], row["link_evidence"]), ([11], {"11": "PR 60 defers labels to #21"}))
        original = Path(self.graph).read_bytes()
        self.assertEqual(self.call("link", "--issue", "21", "--depends-on", "11", "--evidence", "again"), linked)
        self.assertEqual(Path(self.graph).read_bytes(), original)
        self.assertIn(21, self.record(11, "done")["ready"])  # the merge of #11 releases #21

    def test_link_refuses_cycles_unknown_issues_and_bad_arguments(self):
        original = Path(self.graph).read_bytes()
        for args, error in ((("--issue", "11", "--depends-on", "20"), "dependency cycle"),
                            (("--issue", "11", "--depends-on", "11"), "dependency cycle"),
                            (("--issue", "11", "--depends-on", "44"), "#44 not in the issue graph"),
                            (("--issue", "11", "--depends-on", "20", "--state", "done"), "only for record"),
                            (("--issue", "11"), "link needs")):
            result = self.cli("link", *args, "--evidence", "why")
            self.assertEqual(result.returncode, 2, args)
            self.assertIn(error, result.stderr)
            self.assertEqual(Path(self.graph).read_bytes(), original)
        self.assertIn("only for record and link", self.cli("read", "--depends-on", "5").stderr)
        self.data["issues"][2]["link_evidence"] = {"21": "not a dependency"}
        self.home.write("issue-graph.json", self.data)
        self.assertIn("link_evidence", self.cli("read").stderr)

    def test_stood_down_work_does_not_promote_its_prerequisites(self):
        self.record(10, "done")
        result = self.record(20, "blocked")
        self.assertEqual(result["next"]["issue"], 21)
        self.data["issues"][4]["depends_on"] = [5, 11, 30]
        self.home.write("issue-graph.json", self.data)
        self.assertEqual(self.record(30, "blocked")["next"]["issue"], 11)  # #11 still enables #20 in M7
        self.record(20, "blocked")
        self.assertEqual(self.call("read")["next"]["issue"], 21)

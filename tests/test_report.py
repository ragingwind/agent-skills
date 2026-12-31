"""report.py saves what a status report showed and says what changed since."""
import asyncio
import json
import os
import subprocess
import unittest
from unittest.mock import AsyncMock, patch

from helpers import TempHome, run
import config
import log
import project_watch
import report
import work


def pull(number, head="a1", mergeable="MERGEABLE", state="OPEN", results=("SUCCESS",)):
    return {"number": number, "title": f"PR {number}", "url": f"https://x/{number}", "state": state, "isDraft": True,
            "headRefOid": head, "baseRefName": "main", "mergeable": mergeable,
            "statusCheckRollup": [{"status": "COMPLETED", "conclusion": r} if r else {"status": "IN_PROGRESS", "conclusion": ""}
                                  for r in results]}


class Report(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.open, self.closed = [pull(1)], {}
        self.item = dict(id="7", kind="chore", state="active", evidence="started", claim=dict(id="c", owner="me"),
                         run=dict(machine="local", task_folder=os.path.join(self.home.root, "t"), pr=1))
        self.save_work()
        patcher = patch.object(report, "gh", self.gh)
        patcher.start()
        self.addCleanup(patcher.stop)

    def gh(self, *args):
        return self.open if args[1] == "list" else self.closed[args[2]]

    def save_work(self):
        config.write_json(config.work_path("o/r"), dict(repo="o/r", items=[self.item]))

    def run_saved(self):
        self.assertEqual(report.main(["--project", "o/r", "--save"]), 0)

    def fields(self):
        return {(c["kind"], c["id"], c["field"]): (c["before"], c["after"]) for c in report.build("o/r")["changes"]}

    def test_first_report_then_no_change(self):
        self.assertIsNone(report.build("o/r")["changes"])
        self.run_saved()
        self.assertEqual(report.build("o/r")["changes"], [])
        self.assertEqual(len(log.tail("o/r", event="status-report")), 1)

    def test_a_read_does_not_move_the_baseline(self):
        self.run_saved()
        self.open = [pull(1, head="b2")]
        report.build("o/r")
        self.assertEqual(self.fields()[("pulls", "1", "head")], ("a1", "b2"))

    def test_merge_new_pull_and_lead(self):
        self.run_saved()
        self.open, self.closed = [pull(2, results=("SUCCESS", ""))], {"1": pull(1, state="MERGED", mergeable="UNKNOWN")}
        self.home.write("t/status.jsonl", '{"event":"turn-start","agent":"7"}\nnot json\n')
        changes = self.fields()
        self.assertEqual(changes[("pulls", "1", "state")], ("OPEN", "MERGED"))
        self.assertEqual(changes[("pulls", "2", None)], (None, "listed"))
        self.assertEqual(changes[("tasks", "7", "lead")], (None, "working"))
        self.run_saved()
        self.open = []
        self.closed = {"2": pull(2, state="CLOSED")}  # a merged pull request is not asked for again
        self.assertIn(("pulls", "1", None), self.fields())

    def test_unknown_mergeable_keeps_the_known_conflict(self):
        self.open = [pull(1, mergeable="CONFLICTING")]
        self.run_saved()
        self.open = [pull(1, mergeable="UNKNOWN")]
        now = report.build("o/r")
        self.assertEqual(now["changes"], [])
        self.assertEqual([p["reason"] for p in now["problems"]], ["conflict"])

    def test_problems_name_the_task_and_ignore_running_checks(self):
        self.item["run"].update(pr=1, prs=[2])
        self.save_work()
        self.open = [pull(1, mergeable="CONFLICTING", results=("",)), pull(2, results=("SUCCESS", "FAILURE")), pull(3, mergeable="CONFLICTING")]
        found = [(p["pr"], p["reason"], p["task"]) for p in report.build("o/r")["problems"]]
        self.assertEqual(found, [(1, "conflict", "7"), (2, "checks-failed", "7"), (3, "conflict", None)])

    def test_the_work_record_keeps_a_list_of_pull_requests(self):
        def update(prs):
            return run("work.py", "update", "--project", "o/r", "--id", "7", "--claim-id", "c", "--data", json.dumps({"prs": prs}))
        self.assertEqual(update([1, 2]).returncode, 0)
        self.assertEqual(work.item_of(work.load("o/r"), "7")["run"]["prs"], [1, 2])
        for wrong in ("2", ["2"], [True], 2):
            self.assertNotEqual(update(wrong).returncode, 0)

    def test_hold_shows_unless_the_lead_works(self):
        rows = '{"event":"turn-end","agent":"7"}\n{"event":"hold","reason":"waits"}\n'
        self.home.write("t/status.jsonl", rows)
        self.assertEqual(report.lead_of(self.item), "held: waits")
        self.home.write("t/status.jsonl", rows + '{"event":"turn-start","agent":"7"}\n')
        self.assertEqual(report.lead_of(self.item), "working")

    def test_a_failed_read_saves_nothing(self):
        for error in (RuntimeError("offline"), subprocess.TimeoutExpired("gh", 1)):
            with patch.object(report, "gh", side_effect=error):
                self.assertEqual(report.main(["--project", "o/r", "--save"]), 1)
        self.assertFalse(os.path.exists(report.report_path("o/r")))
        self.assertEqual(log.tail("o/r", event="status-report"), [])


class Watch(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        config.write_json(config.work_path("o/r"), dict(repo="o/r", items=[]))

    async def watch(self, seconds, **execute):
        with patch.object(project_watch, "execute", AsyncMock(**execute)), patch.object(project_watch, "DISCOVERY_SECONDS", 0.01):
            return await project_watch.watch("o/r", 30, seconds, pull_seconds=0.02)

    async def test_alerts_once_per_head(self):
        def found(head):
            return {"return_value": [json.dumps([dict(pr=1, reason="conflict", task="7", head=head, base="main", url="u")])]}
        alert, = await self.watch(5, **found("a1"))
        self.assertEqual((alert["reason"], alert["task"], alert["project"]), ("pull-conflict", "7", "o/r"))
        self.assertEqual([a["reason"] for a in await self.watch(0.1, **found("a1"))], ["project-check"])
        self.assertEqual((await self.watch(5, **found("b2")))[0]["head"], "b2")

    async def test_a_failed_check_is_reported_and_does_not_stop_the_watch(self):
        check, = await self.watch(0.1, side_effect=RuntimeError("offline"))
        self.assertEqual((check["reason"], check["pull_check_error"]), ("project-check", "offline"))


if __name__ == "__main__":
    unittest.main()

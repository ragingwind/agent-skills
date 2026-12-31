import unittest

import helpers  # Registers the plugin scripts on sys.path.
from timing import Timing, stamp


class Followup(unittest.TestCase):
    def setUp(self):
        self.watch = Timing(task="sdk", launched_at=1)

    def add(self, event, at, turn="a", **fields):
        self.watch.add(dict(time=stamp(at), event=event, agent="sdk",
                            launch_id="L", turn_id=turn) | fields)

    def alerts(self, now=20000, ignore=()):
        return [a for due, a in self.watch.attention(1800, now, ignore, start_seconds=300,
                budget_seconds=10800, turn_idle_seconds=300) if due <= now]

    def test_hook_only_reply_needs_disposition_not_startup_or_running_budget(self):
        self.add("turn-start", 100)
        self.add("permission-requested", 110)
        self.add("turn-end", 120)
        self.assertEqual(self.alerts(419), [])
        alert, = self.alerts()
        self.assertEqual((alert["reason"], alert["state"], alert["elapsed_seconds"]),
                         ("idle-after-turn", "idle", 20))
        self.assertEqual(self.alerts(ignore=[alert["alert_id"]]), [])
        self.add("turn-start", 20001, "b")
        self.add("turn-end", 20002, "a")
        self.assertEqual([a["reason"] for a in self.alerts(20003)], ["over-budget"])
        self.add("turn-end", 20010, "b")
        self.assertEqual([a["reason"] for a in self.alerts(20310, [alert["alert_id"]])],
                         ["idle-after-turn"])

    def test_previous_launch_or_duplicate_start_cannot_reopen_a_turn(self):
        self.watch = Timing(task="sdk", launched_at=90)
        self.add("turn-start", 10, "old")
        self.add("turn-end", 30, "old")
        self.assertEqual([a["reason"] for a in self.alerts(400)], ["silent-start"])
        self.add("turn-start", 100)
        self.add("turn-end", 110)
        self.add("turn-start", 115)
        self.assertEqual([a["reason"] for a in self.alerts(411)], ["idle-after-turn"])

    def test_explicit_input_needed_survives_end_until_new_turn(self):
        self.add("turn-start", 10)
        self.add("input-needed", 20)
        self.add("turn-end", 30)
        self.assertEqual([a["reason"] for a in self.alerts()], ["input-needed"])
        self.add("turn-start", 900, "b")
        self.assertEqual(self.alerts(910), [])

    def test_live_turn_has_stall_detection_and_no_false_startup(self):
        self.add("turn-start", 10)
        self.add("heartbeat", 500)
        self.assertEqual(self.alerts(900), [])
        self.assertEqual([a["reason"] for a in self.alerts(2301)], ["stalled"])

    def test_explicit_hold_or_stop_owns_the_wait(self):
        self.add("turn-start", 30)
        self.add("turn-end", 40)
        self.add("hold", 50, reason="owner testing")
        self.assertEqual(self.alerts(), [])
        self.add("stop", 60, actor="lead", stage="verify", step="verify", done="REPORT: ready")
        self.assertEqual([a["reason"] for a in self.alerts()], ["reported"])

    def test_permission_then_end_in_tracked_step(self):
        self.add("start", 10, stage="build", step="build", actor="lead")
        self.add("permission-requested", 20)
        self.add("turn-end", 30)
        self.assertEqual([a["reason"] for a in self.alerts(340)], ["idle-after-turn"])

    def test_no_lead_turn_still_warns(self):
        self.add("turn-end", 20, agent="pair-1")
        self.assertEqual([a["reason"] for a in self.alerts(350)], ["silent-start"])


class HandoffAudit(unittest.TestCase):
    def test_project_check_revisits_acked_reply_without_disclosing_text(self):
        import json
        import tempfile
        from pathlib import Path
        import project_watch
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "status.jsonl"
            path.with_name("terminal.json").write_text(json.dumps(dict(state="open", launch_id="L")))
            def add(event, turn="a", launch="L", agent="sdk"):
                with path.open("a") as f:
                    print(json.dumps(dict(event=event, time=stamp(100), agent=agent,
                                          turn_id=turn, launch_id=launch, reply="secret")), file=f)
            def check():
                return project_watch.project_check("o/r", {"sdk": ("local", str(path))})
            clean = dict(project="o/r", reason="project-check")
            add("turn-end", launch="old")
            self.assertEqual(check(), clean)
            add("turn-start")
            add("turn-end")
            add("turn-start", agent="reviewer")
            result = check()
            self.assertEqual(result["followups"][0]["turn_id"], "a")
            self.assertNotIn("secret", str(result))
            self.assertEqual(check(), result)
            add("hold")
            self.assertEqual(check(), clean)
            add("unhold")
            self.assertEqual(check(), result)
            add("turn-start", "b")
            add("turn-end", "a")
            self.assertEqual(check(), clean)
            add("turn-end", "b")
            self.assertEqual(check()["followups"][0]["turn_id"], "b")
            self.assertEqual(project_watch.project_check("o/r", {}), clean)

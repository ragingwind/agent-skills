import copy
from pathlib import Path
import subprocess
import unittest

import test_walk
from helpers import task_loop

import config
import gate
import loop


class BuilderRoutes(unittest.TestCase):
    def setUp(self):
        self.w = test_walk.Walk()
        self.w.setUp()
        self.addCleanup(self.w.tearDown)
        self.w.brief("--lead", "sonnet")
        self.w.records()

    def test_approved_pair_then_scenario_only_retry(self):
        w = self.w
        for step in ("plan", "build", "verify"):
            w.note(step, "start")
            w.note(step, "end", "done")
        w.note("review", "start")
        self.assertEqual(w.role("review", "approved"), "approved")
        self.assertEqual(w.note("review", "end", "approved"), "finalize")
        self.assertEqual(w.gate("--before-ready"), (0, []))

        w.note("test", "start", lead=False)
        w.role("test", "fail", lead=False)
        self.assertEqual(w.note("test", "end", "script", lead=False), "verify")
        scenario = Path(w.task, "scenario.md")
        w.note("verify", "start", round=2)
        end = {"step": "verify", "event": "end", "outcome": "scenario-fixed", "round": 2, "done": "replayed"}
        self.assertFalse(gate.record_checks(w.loop, "verify", w.task, w.repo, pending=end)["ok"])
        corrected = scenario.read_text().replace("Why.", "Use the corrected scenario.")
        scenario.write_text(corrected.replace("Verdict: pass", "Verdict: fail"))
        self.assertFalse(gate.record_checks(w.loop, "verify", w.task, w.repo, pending=end)["ok"])
        scenario.write_text(corrected)
        self.assertEqual(w.note("verify", "end", "scenario-fixed", round=2), "finalize")
        self.assertEqual(len(list(Path(w.task, "reviews").glob("pair-*.meta.json"))), 1)
        self.assertIn("verdict:qa", w.gate()[1])

        Path(w.repo, "untracked.txt").write_text("not part of the head")
        self.assertTrue(gate.record_checks(w.loop, "verify", w.task, w.repo)["ok"])
        Path(w.repo, "a.txt").write_text("additional product change")
        self.assertFalse(gate.record_checks(w.loop, "verify", w.task, w.repo)["ok"])
        w.commit("new product head")
        self.assertIn("steps", w.gate("--before-ready")[1])

    def test_review_shortcut_survives_a_clean_rebase(self):
        w = self.w
        git = lambda *a: subprocess.run(test_walk.G + ["-C", w.repo, *a], check=True, capture_output=True,
                                        text=True).stdout.strip()
        git("update-ref", "refs/remotes/origin/main", "HEAD")
        w.commit("product change")
        for step in ("plan", "build", "verify"):
            w.note(step, "start")
            w.note(step, "end", "done")
        w.note("review", "start")
        w.role("review", "approved")
        self.assertEqual(w.note("review", "end", "approved"), "finalize")
        git("checkout", "-q", "-b", "upstream", "origin/main")
        Path(w.repo, "other.txt").write_text("upstream")
        git("add", "-A")
        git("commit", "-q", "-m", "upstream")
        git("update-ref", "refs/remotes/origin/main", "HEAD")
        git("checkout", "-q", "main")
        git("rebase", "-q", "upstream")
        w.head = git("rev-parse", "HEAD")
        w.pr()
        self.assertNotIn("steps", w.gate("--before-ready")[1])

    def test_fresh_pair_and_qa_return_are_required(self):
        w = self.w
        w.note("review", "start")
        w.role("review", "changes")
        end = {"step": "review", "event": "end", "outcome": "approved", "round": 1, "done": "Pair result"}
        self.assertFalse(gate.record_checks(w.loop, "review", w.task, w.repo, pending=end)["ok"])
        w.role("review", "approved")
        end["round"] = 2
        self.assertFalse(gate.record_checks(w.loop, "review", w.task, w.repo, pending=end)["ok"])
        end.update(step="verify", outcome="scenario-fixed")
        self.assertFalse(gate.record_checks(w.loop, "verify", w.task, w.repo, pending=end)["ok"])
        end.update(step="recheck", outcome="approved", done="see reviews/pair-1-2.json")
        self.assertTrue(gate.record_checks(w.loop, "recheck", w.task, w.repo, pending=end)["ok"])
        end.update(done="uncited old answer")
        self.assertFalse(gate.record_checks(w.loop, "recheck", w.task, w.repo, pending=end)["ok"])
        w.commit("different head")
        end.update(done="see reviews/pair-1-2.json")
        self.assertFalse(gate.record_checks(w.loop, "recheck", w.task, w.repo, pending=end)["ok"])

    def test_recheck_ignores_untracked_files_and_rejects_tracked_edits(self):
        w = self.w
        w.note("review", "start")
        w.role("review", "changes")
        w.note("recheck", "start")
        w.role("recheck", "changes")
        end = {"step": "recheck", "event": "end", "outcome": "changes", "round": 1, "done": "Pair result"}
        Path(w.repo, "coverage.xml").write_text("<coverage/>")
        self.assertTrue(gate.record_checks(w.loop, "recheck", w.task, w.repo, pending=end)["ok"])
        Path(w.repo, "a.txt").write_text("uncommitted edit")
        result = gate.record_checks(w.loop, "recheck", w.task, w.repo, pending=end)
        self.assertFalse(result["ok"])
        self.assertIn("uncommitted changes to tracked files",
                      next(c for c in result["checks"] if c["check"] == "recheck")["evidence"])

    def test_checkout_checks_need_the_lead_clone(self):
        end = {"step": "recheck", "event": "end", "outcome": "changes", "round": 1, "done": "Pair result"}
        result = gate.record_checks(self.w.loop, "recheck", self.w.task, None, pending=end)
        self.assertIn("needs --cwd", next(c for c in result["checks"] if c["check"] == "recheck")["evidence"])

    def test_recheck_reuse_names_the_answer_to_cite(self):
        w = self.w
        w.note("review", "start")
        w.role("review", "approved")
        end = {"step": "recheck", "event": "end", "outcome": "approved", "round": 2, "done": "pair-1-1.json"}
        result = gate.record_checks(w.loop, "recheck", w.task, w.repo, pending=end)
        self.assertIn("cite reviews/pair-1-1.json in --done",
                      next(c for c in result["checks"] if c["check"] == "recheck")["evidence"])

    def test_plan_check_runs_only_for_pane_below_high(self):
        workflow = copy.deepcopy(config.standard()["loop"])
        for pane in (False, True):
            ids = [s["id"] for s in loop.plan(workflow, "mid", pane=pane)]
            self.assertEqual("plan-check" in ids, pane)
        # a saved workflow or project that set plan-check to never still pauses a pane task
        next(s for s in workflow["work"] if s["id"] == "plan-check")["run"] = dict.fromkeys(loop.LEVELS, "never")
        steps = loop.plan(workflow, "mid", pane=True)
        loop.check_plan_route(steps, {"dag_required": False, "mode": "pane"})
        self.assertIn("plan-check", [s["id"] for s in steps])

    def test_custom_recheck_retains_its_full_path(self):
        workflow = copy.deepcopy(config.standard()["loop"])
        next(step for step in workflow["work"] if step["id"] == "recheck")["does"] = "Run release review."
        work = {s["id"]: s for s in loop.plan(workflow, "mid")}
        self.assertNotIn("approved", work["review"]["next"])
        self.assertNotIn("scenario-fixed", work["verify"]["next"])
        workflow = copy.deepcopy(config.standard()["loop"])
        next(step for step in workflow["work"] if step["id"] == "finalize")["run"] = {"mid": "never"}
        work = {s["id"]: s for s in loop.plan(workflow, "mid")}
        self.assertNotIn("approved", work["review"]["next"])
        self.assertNotIn("scenario-fixed", work["verify"]["next"])

    def test_trivial_verify_requires_focused_output_only(self):
        task = task_loop(trivial=True)
        end = {"step": "verify", "event": "end", "outcome": "done", "round": 1, "done": "checked docs"}
        plan = Path(self.w.task, "plan.md")
        plan.write_text("## Checks\n### Tests near the change: docs\nverified the rendered example\n")
        self.assertTrue(gate.record_checks(task, "verify", self.w.task, pending=end)["ok"])
        plan.write_text("## Checks\n### Tests near the change: docs\n")
        self.assertFalse(gate.record_checks(task, "verify", self.w.task, pending=end)["ok"])
        self.assertTrue(gate._checks_entry_problems("## Checks\n### Smoke: command\n```text\n```\n", "Smoke"))

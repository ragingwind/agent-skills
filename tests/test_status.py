import json
import os
import subprocess
import time
import unittest
from unittest.mock import patch

from helpers import TempHome, run

import config
import log
import loop
import status
from timing import Timing


def lines(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f]


class Heartbeat(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.file = os.path.join(self.home.root, "runs", "o-r", "7", "status.jsonl")
        self.env = {"AF_STATUS_FILE": self.file, "AF_AGENT": "issue-7"}

    def tearDown(self):
        self.home.close()

    def beat(self, kind, stdin='{"tool_name": "Bash"}', **env):
        return run("heartbeat.py", kind, env={**self.env, **env}, stdin=stdin)

    def test_writes_at_most_one_heartbeat_a_minute_and_every_turn_end(self):
        self.assertEqual(self.beat("post").returncode, 0)
        self.assertEqual(self.beat("post").returncode, 0)  # within the quiet minute
        self.assertEqual(self.beat("stop", stdin="{}").returncode, 0)
        rows = lines(self.file)
        self.assertEqual([(r["event"], r["agent"], r["tool"]) for r in rows],
                         [("heartbeat", "issue-7", "Bash"), ("turn-end", "issue-7", None)])
        old = time.time() - 120
        os.utime(self.file, (old, old))
        self.beat("post")
        self.assertEqual(len(lines(self.file)), 3)

    def test_silent_without_a_status_file_or_on_any_error(self):
        r = self.beat("post", AF_STATUS_FILE="")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertFalse(os.path.exists(self.file))
        r = self.beat("post", stdin="not json")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        blocker = self.home.write("plain-file", "x")
        r = self.beat("stop", AF_STATUS_FILE=os.path.join(blocker, "status.jsonl"))
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_parallel_launches_each_keep_their_own_heartbeat(self):
        self.beat("post", AF_AGENT="qa-1", AF_LAUNCH_ID="qa")
        self.beat("post", AF_AGENT="redteam-1", AF_LAUNCH_ID="redteam")
        self.beat("post", AF_AGENT="qa-1", AF_LAUNCH_ID="qa")
        self.beat("post", AF_AGENT="qa-2", AF_LAUNCH_ID="qa-fallback")
        self.assertEqual([r["launch_id"] for r in lines(self.file)], ["qa", "redteam", "qa-fallback"])


class Note(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.file = os.path.join(self.home.root, "status.jsonl")

    def tearDown(self):
        self.home.close()

    def test_note_appends_a_stage_line(self):
        r = run("status.py", "note", "--stage", "review", "--step", "recheck", "--event", "end", "--round", "2",
                "--outcome", "approved", "--done", "리뷰 통과", env={"AF_STATUS_FILE": self.file})
        self.assertEqual(r.returncode, 0, r.stderr)
        row = lines(self.file)[0]
        self.assertEqual((row["stage"], row["step"], row["event"], row["round"], row["done"], row["outcome"]),
                         ("review", "recheck", "end", 2, "리뷰 통과", "approved"))
        self.assertNotIn("runs", row)

    def test_a_check_step_takes_the_round_of_the_build_session_that_ended(self):
        self.home.write("loop.json", {
            "work": [{"id": "publish", "stage": "finalize", "actor": "lead", "does": "x", "next": {"done": "stop"}}],
            "check": [{"id": "test", "stage": "test", "actor": "qa", "does": "x", "next": {"pass": "stop"}}]})
        with open(self.file, "w") as f:
            f.write(json.dumps({"time": "2026-12-07T09:00:00Z", "event": "end", "stage": "finalize",
                                "step": "publish", "round": 7, "to": "stop", "outcome": "done"}) + "\n")
        r = run("status.py", "note", "--file", self.file, "--stage", "test", "--step", "test", "--event", "start")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(lines(self.file)[-1]["round"], 7)  # the pass the check verifies, as watch counts it
        rows = lines(self.file)
        self.assertEqual(status.active_round(rows, "test", {"test"}), 7)
        self.assertIsNone(status.active_round(rows[:1], "publish", {"test"}))  # a work step: no handoff to it

    def test_plan_handoff_keeps_the_latest_round(self):
        self.home.write("loop.json", {"work": [
            {"id": "plan", "stage": "plan", "actor": "lead", "does": "Plan",
             "next": {"done": "plan-check"}},
            {"id": "plan-check", "stage": "plan", "actor": "foreman", "does": "Read",
             "next": {"go": "build", "back": "plan"}},
        ]})
        for step, args in (
            ("plan", ("--event", "start", "--round", "2")),
            ("plan", ("--event", "end", "--outcome", "done", "--done", "Plan written")),
            ("plan-check", ("--event", "stop", "--done", "waiting: plan check")),
        ):
            r = run("status.py", "note", "--file", self.file, "--stage", "plan", "--step", step, *args)
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([row["round"] for row in lines(self.file)], [2, 2, 2])

    def test_bad_notes_are_refused(self):
        for args, env in ((["--event", "end"], {"AF_STATUS_FILE": self.file}),
                          (["--stage", "x", "--event", "end"], {"AF_STATUS_FILE": ""}),
                          (["--stage", "x", "--event", "start", "--outcome", "done"], {"AF_STATUS_FILE": self.file}),
                          (["--stage", "x", "--event", "end", "--runs", "[]"], {"AF_STATUS_FILE": self.file}),
                          (["--stage", "x", "--event", "end", "--next", "y"], {"AF_STATUS_FILE": self.file})):
            self.assertEqual(run("status.py", "note", *args, env=env).returncode, 2, args)
        self.assertNotEqual(run("status.py", "note", "--stage", "x", "--event", "done",
                                env={"AF_STATUS_FILE": self.file}).returncode, 0)
        self.assertFalse(os.path.exists(self.file))

    def test_path_is_for_the_machine_to_expand(self):
        r = run("status.py", "path", "--project", "o/r", "--task", "issue-7")
        self.assertEqual(r.stdout.strip(), "~/.local/state/agent-foreman/tasks/o-r/issue-7/status.jsonl")
        r = run("status.py", "dir", "--project", "o/r", "--task", "issue-7")
        self.assertEqual(r.stdout.strip(), "~/.local/state/agent-foreman/tasks/o-r/issue-7")
        for args in (["--project", "o/r", "--task", "../x"], ["--project", "bad", "--task", "t"], ["--project", "o/r"]):
            self.assertEqual(run("status.py", "path", *args).returncode, 2, args)

    def test_a_must_fix_that_outlives_a_fix_needs_its_root_cause_then_the_person(self):
        self.home.write("loop.json", {"work": [
            {"id": "build", "stage": "build", "label": "7 build", "actor": "lead", "does": "Build it.",
             "skills": [], "next": {"done": "stop"}}], "check": []})
        env = {"AF_STATUS_FILE": self.file, "HERDR_TAB_ID": ""}
        start = lambda: run("status.py", "note", "--stage", "build", "--event", "start", env=env)

        def answer(role, n, head, text):
            self.home.write(f"reviews/{role}-1-{n}.json", {"result": text + "\nVerdict: changes"})
            self.home.write(f"reviews/{role}-1-{n}.meta.json", {"role": role, "agent": f"{role}-1", "head": head,
                                                               "ended": f"2026-12-13T0{n}:00:00Z", "ok": True})

        answer("pair", 1, "aaa", "- must-fix [F1]: drops a frame\n- must-fix [F2]: races stop")
        answer("pair", 2, "aaa", "- must-fix [F1]: drops a frame")  # a second profile at the same head
        answer("redteam", 3, "aaa", "- must-fix [F1]: its own F1")
        self.assertEqual(start().returncode, 0, start().stderr)  # nothing outlived a fix yet
        answer("pair", 4, "bbb", "- **must-fix** [f1]: still drops a frame\n- must-fix [F3]: new")
        r = start()
        self.assertEqual(r.returncode, 2)
        self.assertIn("pair F1 stood at 2 heads: write reviews/rootcause-pair-F1.md with Cause:, Correction:, "
                      "Regression test: lines", r.stderr)
        self.assertNotIn("F2", r.stderr)
        self.assertNotIn("redteam", r.stderr)
        self.home.write("reviews/rootcause-pair-F1.md", "Cause: the drain timeout\nCorrection: frame-aligned "
                                                         "read\nRegression test: test_half_frame\n")
        self.assertEqual(start().returncode, 0)
        answer("pair", 5, "ccc", "- must-fix [F1]: still")
        r = start()
        self.assertIn("stood at 3 heads", r.stderr)
        self.assertIn("the person's decision (Person:)", r.stderr)
        with open(os.path.join(self.home.root, "reviews/rootcause-pair-F1.md"), "a") as f:
            f.write("Person: accept the bounded loss; follow-up #9\n")
        self.assertEqual(start().returncode, 0)

    def test_note_follows_the_task_loop(self):
        task_loop = {"work": [
            {"id": "build", "stage": "build", "label": "7 build", "actor": "lead", "does": "Build it.",
             "skills": ["foreman-kit:unit"], "next": {"done": "verify"}},
            {"id": "verify", "stage": "verify", "label": "7 verify <N>", "actor": "lead", "does": "Check it.",
             "skills": [], "next": {"fail": "build", "done": "stop"}}],
            "check": [{"id": "test", "stage": "test", "label": "7 test", "actor": "qa", "does": "Test it.",
                       "skills": [], "next": {"script": "verify", "pass": "stop"}}]}
        self.home.write("loop.json", task_loop)
        env = {"AF_STATUS_FILE": self.file, "HERDR_TAB_ID": ""}
        r = run("status.py", "note", "--stage", "implement", "--event", "start", env=env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("stage 'implement' is not in this task's loop; its stages are build, verify, test", r.stderr)
        r = run("status.py", "note", "--stage", "build", "--step", "verify", "--event", "start", env=env)
        self.assertIn("step 'verify' is not in stage build", r.stderr)
        self.assertFalse(os.path.exists(self.file))
        r = run("status.py", "note", "--stage", "build", "--event", "start", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("now: build (build, lead): Build it. Skills: foreman-kit:unit.", r.stdout)
        self.assertEqual(lines(self.file)[0]["step"], "build")  # filled in from the loop
        r = run("status.py", "note", "--stage", "verify", "--event", "end", "--outcome", "done", env=env)
        self.assertEqual(r.returncode, 2)  # an end line carries its evidence
        self.assertIn("needs --done, the step's evidence", r.stderr)
        for outcome in (None, "pass"):  # an end line names one of the step's own outcomes
            r = run("status.py", "note", "--stage", "verify", "--event", "end", "--done", "unit: Checks",
                    *(["--outcome", outcome] if outcome else []), env=env)
            self.assertEqual(r.returncode, 2, outcome)
            self.assertIn("needs --outcome, one of fail, done (step verify)", r.stderr)
        r = run("status.py", "note", "--stage", "verify", "--event", "end", "--outcome", "fail", "--done", "x", env=env)
        self.assertEqual(r.stdout.strip(), "next: build (build, lead): Build it. Skills: foreman-kit:unit.")
        self.assertEqual((lines(self.file)[-1]["outcome"], lines(self.file)[-1]["to"]), ("fail", "build"))
        r = run("status.py", "note", "--stage", "verify", "--event", "end", "--outcome", "done", "--done", "x", env=env)
        self.assertIn("next: stop: no step follows", r.stdout)
        r = run("status.py", "note", "--file", self.file, "--stage", "test", "--event", "end", "--outcome", "script",
                "--done", "qa-1: mismatch (script) only; reviews/qa-1-1.json",
                env={"AF_STATUS_FILE": ""})  # the foreman, for a check step
        self.assertIn("next: verify (verify, lead): Check it.", r.stdout)

    def test_recheck_cap_stops_on_third_changes_per_round(self):
        task_loop = {
            "lead_profile": "sonnet",
            "work": [
                {"id": "fix", "stage": "review", "label": "7 review", "actor": "lead", "does": "Fix it.",
                 "skills": [], "next": {"done": "recheck"}},
                {"id": "recheck", "stage": "review", "label": "7 review", "actor": "pair", "does": "Recheck it.",
                 "skills": [], "next": {"changes": "fix", "approved": "stop"}},
            ],
            "check": [{"id": "redteam-review", "stage": "test", "label": "7 test", "actor": "redteam",
                       "does": "Break it.", "skills": [], "next": {"changes": "fix", "approved": "stop"}}],
        }
        self.home.write("loop.json", task_loop)
        checkout = os.path.join(self.home.root, "checkout")
        os.makedirs(checkout)
        for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
                                      "-m", "x"]):
            subprocess.run(["git", *args], cwd=checkout, check=True)
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=checkout, capture_output=True, text=True).stdout.strip()

        def save_pair(idx, rnd):
            self.home.write(f"reviews/pair-{idx}.json", {"result": "- must-fix [F1]: still broken\n\nVerdict: changes"})
            self.home.write(f"reviews/pair-{idx}.meta.json",
                            {"role": "pair", "agent": f"pair-{idx}", "profile": "opus", "head": head, "ok": True,
                             "step": "recheck", "round": rnd, "ended": f"2026-12-14T00:0{idx}:00Z"})

        env = {"AF_STATUS_FILE": self.file, "HERDR_TAB_ID": ""}
        for attempt in (1, 2):
            save_pair(attempt, 1)
            r = run("status.py", "note", "--stage", "review", "--step", "recheck", "--event", "end",
                    "--outcome", "changes", "--round", "1", "--done", f"pair recheck #{attempt}",
                    env=env, workdir=checkout)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("next: fix", r.stdout)
            self.assertEqual(lines(self.file)[-1]["to"], "fix")
            self.assertNotIn("cap_reached", lines(self.file)[-1])
        save_pair(3, 1)
        r = run("status.py", "note", "--stage", "review", "--step", "recheck", "--event", "end",
                "--outcome", "changes", "--round", "1", "--done", "pair recheck #3", env=env, workdir=checkout)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("next: stop: recheck reached the 3-attempt cap", r.stdout)
        third = lines(self.file)[-1]
        self.assertEqual((third["to"], third["cap_reached"]), ("stop", "recheck"))
        # Timing treats a capped work stop as an escalation report, not verify-ready.
        with open(self.file, encoding="utf-8") as f:
            summary = status.summarize(f.read().splitlines(), 30, task_loop=task_loop, task="7")
        reasons = [a["reason"] for a in summary["attention"]]
        self.assertIn("reported", reasons)
        self.assertNotIn("verify-ready", reasons)
        # Round 2 resets the per-round recheck count.
        save_pair(4, 2)
        r = run("status.py", "note", "--stage", "review", "--step", "recheck", "--event", "end",
                "--outcome", "changes", "--round", "2", "--done", "round 2 recheck #1", env=env, workdir=checkout)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("next: fix", r.stdout)
        self.assertEqual(lines(self.file)[-1]["to"], "fix")

    def test_verification_round_cap_stops_at_round_three(self):
        task_loop = {
            "work": [{"id": "build", "stage": "build", "label": "7 build", "actor": "lead", "does": "Build it.",
                      "skills": [], "next": {"done": "stop"}}],
            "check": [{"id": "redteam-review", "stage": "test", "label": "7 test", "actor": "redteam",
                       "does": "Break it.", "skills": [], "next": {"changes": "build", "approved": "stop"}}],
        }
        self.home.write("loop.json", task_loop)
        env = {"AF_STATUS_FILE": ""}
        for rnd in (1, 2):
            r = run("status.py", "note", "--file", self.file, "--stage", "test", "--step", "redteam-review",
                    "--event", "end", "--outcome", "changes", "--round", str(rnd), "--done", f"findings r{rnd}", env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("next: build", r.stdout)
            self.assertEqual(lines(self.file)[-1]["to"], "build")
        r = run("status.py", "note", "--file", self.file, "--stage", "test", "--step", "redteam-review",
                "--event", "end", "--outcome", "changes", "--round", "3", "--done", "findings r3", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("next: stop: verification reached the 3-round cap", r.stdout)
        capped = lines(self.file)[-1]
        self.assertEqual((capped["to"], capped["cap_reached"]), ("stop", "rounds"))
        # Timing must not treat a capped check failure as merge-ready.
        with open(self.file, encoding="utf-8") as f:
            summary = status.summarize(f.read().splitlines(), 30, task_loop=task_loop, task="7")
        reasons = [a["reason"] for a in summary["attention"]]
        self.assertIn("reported", reasons)
        self.assertNotIn("merge-ready", reasons)

    def test_only_the_foreman_ends_its_own_step(self):
        self.home.write("loop.json", {"work": [
            {"id": "plan", "stage": "plan", "label": "7 plan", "actor": "lead", "does": "Plan it.", "skills": [],
             "next": {"done": "plan-check"}},
            {"id": "plan-check", "stage": "plan", "label": "7 plan-check", "actor": "foreman", "does": "Check it.",
             "skills": [], "next": {"back": "plan", "go": "stop"}}]})
        lead = {"AF_STATUS_FILE": self.file, "HERDR_TAB_ID": ""}
        r = run("status.py", "note", "--stage", "plan", "--step", "plan-check", "--event", "end", "--outcome", "go",
                "--round", "1", "--done", "self-approved", env=lead)
        self.assertEqual(r.returncode, 2)
        self.assertIn("step plan-check is the foreman's, and the foreman writes its end line", r.stderr)
        self.assertFalse(os.path.exists(self.file))
        r = run("status.py", "note", "--stage", "plan", "--step", "plan-check", "--event", "stop",
                "--done", "waiting: plan-check round 1", env=lead)
        self.assertEqual(r.returncode, 0, r.stderr)  # the lead's wait is a stop line on the step
        r = run("status.py", "note", "--file", self.file, "--stage", "plan", "--step", "plan-check", "--event", "end",
                "--outcome", "go", "--round", "1", "--done", "plan.md 4 rows match task.md",
                env={"AF_STATUS_FILE": ""})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([(x["event"], x.get("outcome")) for x in lines(self.file)], [("stop", None), ("end", "go")])

    def test_the_leads_end_line_records_the_commit_it_hands_on(self):
        self.home.write("loop.json", {"work": [{"id": "publish", "stage": "finalize", "actor": "lead", "does": "x",
                                                "skills": [], "next": {"done": "stop"}}]})
        checkout = os.path.join(self.home.root, "checkout")
        os.makedirs(checkout)
        for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
                                      "-m", "x"]):
            subprocess.run(["git", *args], cwd=checkout, check=True)
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=checkout, capture_output=True, text=True).stdout.strip()
        r = run("status.py", "note", "--stage", "finalize", "--step", "publish", "--event", "end", "--outcome", "done",
                "--done", "posted", env={"AF_STATUS_FILE": self.file, "HERDR_TAB_ID": ""}, workdir=checkout)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = run("status.py", "note", "--file", self.file, "--stage", "finalize", "--step", "publish", "--event", "end",
                "--outcome", "done", "--done", "foreman", env={"AF_STATUS_FILE": ""}, workdir=checkout)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([x.get("head") for x in lines(self.file)], [head, None])

    def test_only_the_agents_own_note_renames_its_tab(self):
        self.home.write("loop.json", {"work": [{"id": "verify", "stage": "verify", "label": "7 verify <N>",
                                                "actor": "lead", "does": "x", "skills": [], "next": {"done": "stop"}}]})
        bindir = os.path.join(self.home.root, "bin")
        os.makedirs(bindir)
        calls = os.path.join(self.home.root, "herdr-calls")
        with open(os.path.join(bindir, "herdr"), "w") as f:
            f.write(f"#!/bin/sh\necho \"$@\" >> {calls}\n")
        os.chmod(os.path.join(bindir, "herdr"), 0o755)
        env = {"PATH": bindir + os.pathsep + os.environ["PATH"], "HERDR_TAB_ID": "wA:t2"}
        run("status.py", "note", "--stage", "verify", "--event", "start", "--round", "2",
            env={**env, "AF_STATUS_FILE": self.file})
        run("status.py", "note", "--file", self.file, "--stage", "verify", "--event", "start", env=env)
        with open(calls) as f:
            self.assertEqual(f.read().splitlines(), ["tab rename wA:t2 7 verify 2"])

    def test_stage_renames_the_tab_from_a_saved_rex_reference(self):
        self.home.write("loop.json", {"work": [{"id": "verify", "stage": "verify", "label": "7 verify <N>",
                                                "actor": "lead", "does": "x", "skills": [], "next": {"done": "stop"}}]})
        ref = {"launch_id": "test-launch", "backend": "rex", "server": "worker", "machine": "r1", "tab": "window:7", "pane": "block:8"}
        self.home.write("terminal.json", ref)
        with patch.dict(os.environ, {"AF_STATUS_FILE": self.file, "HERDR_TAB_ID": "wrong", "REX_BLOCK": ref["pane"], "AF_LAUNCH_ID": ref["launch_id"]}), \
                patch("terminal.backend") as get_backend, \
                patch.object(status.subprocess, "run", side_effect=AssertionError("legacy Herdr call")):
            self.assertEqual(status.main(["note", "--stage", "verify", "--event", "start", "--round", "2"]), 0)
            get_backend.assert_called_once_with(ref)
            get_backend.return_value.show_on_host.assert_called_once_with(ref, "7 verify 2", "verify 2")
            get_backend.return_value.rename.assert_not_called()

    def test_stage_goes_to_the_herdr_pane_label_even_without_a_new_tab_name(self):
        self.home.write("loop.json", {"work": [{"id": "build", "stage": "build", "label": "",
                                                "actor": "lead", "does": "x", "skills": [], "next": {"done": "stop"}}]})
        ref = {"launch_id": "test-launch", "backend": "herdr", "machine": "r1", "tab": "w1:t2", "pane": "w1:p3"}
        self.home.write("terminal.json", ref)
        with patch.dict(os.environ, {"AF_STATUS_FILE": self.file, "HERDR_TAB_ID": ref["tab"], "AF_LAUNCH_ID": ref["launch_id"]}), \
                patch("terminal.backend") as get_backend:
            self.assertEqual(status.main(["note", "--stage", "build", "--event", "start"]), 0)
        herdr = get_backend.return_value
        herdr.rename.assert_not_called()
        local, pane_label = herdr.label_pane.call_args.args
        self.assertEqual((local["machine"], local["pane"], pane_label), ("local", "w1:p3", "build"))


def row(minutes_ago, now, **fields):
    t = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - minutes_ago * 60))
    return json.dumps({"time": t, **fields})


class Summarize(unittest.TestCase):
    NOW = 1_800_000_000
    LOOP = {"work": [{"id": step, "stage": stage, "actor": actor, "does": "x", "next": {}}
                     for step, stage, actor in (("plan", "plan", "lead"), ("plan-check", "plan", "foreman"),
                                                ("build", "build", "lead"), ("fix", "review", "lead"),
                                                ("recheck", "review", "pair"), ("finalize", "finalize", "lead"))],
            "check": [{"id": step, "stage": "test", "actor": actor, "does": "x", "next": {}}
                      for step, actor in (("redteam-review", "redteam"), ("test", "qa"))]}

    def test_a_step_the_lead_left_behind_does_not_stall(self):
        rows = [row(300, self.NOW, event="start", stage="review", step="fix", actor="lead", round=4),
                row(290, self.NOW, event="end", stage="review", step="fix", actor="lead", round=4,
                    outcome="done", to="recheck"),
                row(280, self.NOW, event="start", stage="finalize", step="finalize", actor="lead", round=1),
                row(270, self.NOW, event="stop", stage="finalize", step="finalize", round=1,
                    done="waiting: Redteam, then QA")]
        report = status.summarize(rows, 30, self.NOW, self.LOOP)
        self.assertEqual([(s["step"], s["state"]) for s in report["step_timings"]],
                         [("fix", "finished"), ("recheck", "superseded"), ("finalize", "waiting")])
        self.assertEqual([(a["step"], a["reason"], a["done"]) for a in report["attention"]],
                         [("finalize", "reported", "waiting: Redteam, then QA")])

    def test_a_work_end_without_a_start_also_closes_a_handoff_not_taken(self):
        rows = [row(300, self.NOW, event="end", stage="test", step="redteam-review", actor="redteam", round=1,
                    outcome="changes", to="build"),
                row(290, self.NOW, event="end", stage="finalize", step="finalize", actor="lead", round=7, to="stop")]
        report = status.summarize(rows, 30, self.NOW, self.LOOP)
        states = {s["step"]: s["state"] for s in report["step_timings"]}
        self.assertEqual((states["build"], states["finalize"]), ("superseded", "finished"))

    def test_a_check_start_closes_work_handoffs_the_lead_never_recorded(self):
        rows = [row(300, self.NOW, event="end", stage="finalize", step="finalize", actor="lead", round=1, to="publish"),
                row(290, self.NOW, event="end", stage="test", step="redteam-review", actor="redteam", round=1,
                    outcome="changes", to="build"),
                row(280, self.NOW, event="end", stage="finalize", step="finalize", actor="lead", round=2, to="stop"),
                row(279, self.NOW, event="end", stage="test", step="test", actor="qa", round=2, to="build"),
                row(200, self.NOW, event="start", stage="test", step="redteam-review", actor="redteam", round=1)]
        report = status.summarize(rows, 30, self.NOW, self.LOOP)
        states = {s["step"]: s["state"] for s in report["step_timings"] if s["ended_at"] is None or s["state"] != "finished"}
        self.assertEqual(states, {"publish": "superseded", "build": "superseded", "redteam-review": "running"})

    def test_a_check_passed_at_the_head_the_work_loop_hands_on_stays_closed(self):
        def run_rows(minutes, step, actor, head):
            return [row(minutes, self.NOW, event="role-run-start", step=step, role=actor, round=3, launch_id=step,
                        head=head),
                    row(minutes - 1, self.NOW, event="role-run-end", step=step, role=actor, round=3, launch_id=step,
                        head=head, ok=True)]
        rows = [row(400, self.NOW, event="end", stage="finalize", step="finalize", actor="lead", round=3, to="stop",
                    head="aaa"),
                *run_rows(390, "redteam-review", "redteam", "aaa"),
                row(380, self.NOW, event="end", stage="test", step="redteam-review", actor="redteam", round=3,
                    outcome="approved", to="stop"),
                *run_rows(370, "test", "qa", "aaa"),
                row(300, self.NOW, event="end", stage="test", step="test", actor="qa", round=3, outcome="fail",
                    to="recheck"),
                row(299, self.NOW, event="start", stage="review", step="recheck", actor="pair", round=3),
                row(290, self.NOW, event="end", stage="review", step="recheck", actor="pair", round=3, to="finalize"),
                row(280, self.NOW, event="end", stage="finalize", step="finalize", actor="lead", round=3, to="stop",
                    head="aaa")]
        report = status.summarize(rows, 30, self.NOW, self.LOOP)
        self.assertEqual([(a["step"], a["reason"]) for a in report["attention"]], [("test", "verify-ready")])
        rows[-1] = json.dumps({**json.loads(rows[-1]), "head": "bbb"})  # a new head needs every check again
        report = status.summarize(rows, 30, self.NOW, self.LOOP)
        self.assertEqual(sorted(a["step"] for a in report["attention"]), ["redteam-review", "test"])
        # Rows written before heads were recorded open every check, as before.
        rows = [json.dumps({k: v for k, v in json.loads(r).items() if k != "head"}) for r in rows]
        report = status.summarize(rows, 30, self.NOW, self.LOOP)
        self.assertEqual(sorted(a["step"] for a in report["attention"]), ["redteam-review", "test"])

    def test_a_pending_plan_check_closes_when_the_lead_starts_build_and_running_checks_stay(self):
        rows = [row(300, self.NOW, event="end", stage="plan", step="plan", actor="lead", round=1, to="plan-check"),
                row(290, self.NOW, event="start", stage="test", step="redteam-review", actor="redteam", round=1),
                row(280, self.NOW, event="start", stage="build", step="build", actor="lead", round=1)]
        report = status.summarize(rows, 30, self.NOW, self.LOOP)
        states = {s["step"]: s["state"] for s in report["step_timings"]}
        self.assertEqual(states["plan-check"], "superseded")
        self.assertEqual(states["redteam-review"], "running")  # started: still watched
        self.assertEqual({a["step"] for a in report["attention"]}, {"redteam-review", "build"})

    def test_a_check_run_recorded_under_the_old_round_rule_still_counts(self):
        rows = [row(300, self.NOW, event="end", stage="finalize", step="finalize", actor="lead", round=4, to="stop"),
                row(290, self.NOW, event="start", stage="test", step="redteam-review", actor="redteam", round=1),
                row(280, self.NOW, event="end", stage="test", step="redteam-review", actor="redteam", round=1,
                    outcome="approved", to="stop"),
                row(270, self.NOW, event="start", stage="test", step="test", actor="qa", round=1)]
        report = status.summarize(rows, 30, self.NOW, self.LOOP)
        self.assertEqual({s["step"]: (s["state"], s["round"]) for s in report["step_timings"]},
                         {"finalize": ("finished", 4), "redteam-review": ("finished", 1), "test": ("running", 1)})

    def test_a_stop_after_a_handoff_holds_the_next_step(self):
        rows = [row(300, self.NOW, event="end", stage="plan", step="plan-check", actor="foreman", round=1, to="build"),
                row(299, self.NOW, event="stop", stage="plan", step="plan-check", actor="foreman", round=1,
                    done="waiting: person accepts ADR 0058")]
        report = status.summarize(rows, 30, self.NOW, self.LOOP)
        self.assertEqual([(s["step"], s["state"]) for s in report["step_timings"]],
                         [("plan-check", "finished"), ("build", "waiting"), ("plan-check", "waiting")])
        reported, = report["attention"]  # the report, on the step it names
        self.assertEqual((reported["step"], reported["reason"], reported["seconds_since_update"]),
                         ("plan-check", "reported", 299 * 60))
        idle = rows + [row(200, self.NOW, event="turn-start", agent="issue-7"),
                       row(199, self.NOW, event="turn-end", agent="issue-7")]
        later = status.summarize(idle, 30, self.NOW, self.LOOP, task="issue-7")
        self.assertEqual([a["alert_id"] for a in later["attention"]], [reported["alert_id"]])  # a turn is no answer
        rows.append(row(10, self.NOW, event="start", stage="build", step="build", actor="lead", round=1))
        report = status.summarize(rows, 5, self.NOW, self.LOOP)
        self.assertEqual([(a["step"], a["reason"]) for a in report["attention"]], [("build", "stalled")])

    def test_check_steps_follow_the_round_their_rows_record(self):
        rows = [row(300, self.NOW, event="end", stage="finalize", step="finalize", actor="lead", round=7, to="stop"),
                row(290, self.NOW, event="start", stage="test", step="test", actor="qa", round=7),
                row(280, self.NOW, event="end", stage="test", step="test", actor="qa", round=7, outcome="pass",
                    to="stop"),
                row(270, self.NOW, event="start", stage="test", step="redteam-review", actor="redteam", round=7),
                row(260, self.NOW, event="end", stage="test", step="redteam-review", actor="redteam", round=7,
                    outcome="approved", to="stop")]
        report = status.summarize(rows, 30, self.NOW, self.LOOP)
        self.assertEqual({s["step"]: s["state"] for s in report["step_timings"]},
                         {"finalize": "finished", "test": "finished", "redteam-review": "finished"})
        ready, = report["attention"]  # every check passed: the merge, at once
        self.assertEqual((ready["reason"], ready["step"]), ("merge-ready", "redteam-review"))

    def test_handoffs_alert_once_at_once_until_the_foreman_acts(self):
        def at(minutes, **fields):
            return row(minutes, self.NOW, **fields)

        def alerts(rows, ignore=()):
            timing = status.Timing(status.workflow_steps(self.LOOP), "7")
            for r in rows:
                timing.add(json.loads(r))
            return [(a["step"], a["reason"]) for due, a in timing.attention(10**6, self.NOW, ignore) if due <= self.NOW]

        rows = [at(100, event="end", stage="finalize", step="finalize", actor="lead", round=1, to="stop")]
        self.assertEqual(sorted(alerts(rows)), [("redteam-review", "verify-ready"), ("test", "verify-ready")])
        timing = status.Timing(status.workflow_steps(self.LOOP), "7")
        timing.add(json.loads(rows[0]))
        handled = [a["alert_id"] for _, a in timing.attention(10**6, self.NOW)]
        self.assertEqual(len(set(handled)), 2)
        self.assertEqual(len(alerts(rows, handled[:1])), 1)
        self.assertEqual(alerts(rows, handled), [])  # a rearmed watch does not repeat them
        rows.append(at(99, event="start", stage="test", step="redteam-review", actor="redteam", round=1))
        self.assertEqual(alerts(rows), [("test", "verify-ready")])  # a start answers its own
        rows.append(at(98, event="start", stage="test", step="test", actor="qa", round=1))
        rows.append(at(90, event="end", stage="test", step="test", actor="qa", round=1, outcome="pass", to="stop"))
        self.assertEqual(alerts(rows), [])  # the red team still runs: no merge yet
        rows.append(at(80, event="end", stage="test", step="redteam-review", actor="redteam", round=1,
                        outcome="changes", to="build"))
        self.assertEqual(alerts(rows), [("build", "sent-back")])
        rows.append(at(79, event="start", stage="build", step="build", actor="lead", round=2))
        self.assertEqual(alerts(rows), [])
        rows.append(at(60, event="end", stage="finalize", step="finalize", actor="lead", round=2, to="stop"))
        rows.append(at(59, event="start", stage="test", step="redteam-review", actor="redteam", round=2))
        rows.append(at(58, event="start", stage="test", step="test", actor="qa", round=2))
        rows.append(at(50, event="end", stage="test", step="test", actor="qa", round=2, outcome="pass", to="stop"))
        rows.append(at(40, event="end", stage="test", step="redteam-review", actor="redteam", round=2,
                        outcome="approved", to="stop"))
        self.assertEqual(alerts(rows), [("redteam-review", "merge-ready")])
        rows.append(at(30, event="start", stage="build", step="build", actor="lead", round=3))
        self.assertEqual(alerts(rows), [])  # the task reopened: no merge
        rows = rows[:-1] + [at(30, event="task-cancelled")]
        self.assertEqual(alerts(rows), [])

    def test_stage_beat_and_stall(self):
        rows = [row(50, self.NOW, stage="build", step="implement", event="start", round=None),
                row(40, self.NOW, event="heartbeat", agent="issue-7", tool="Bash"),
                "not json",
                row(35, self.NOW, event="heartbeat", agent="issue-7-code-reviewer-1", tool="Read")]
        s = status.summarize(rows, 30, now=self.NOW)
        self.assertEqual((s["stage"], s["step"], s["stage_event"], s["last_beat_agent"], s["minutes_since"], s["stalled"]),
                         ("build", "implement", "start", "issue-7-code-reviewer-1", 35.0, True))
        self.assertFalse(status.summarize(rows, 40, now=self.NOW)["stalled"])

    def test_a_stop_point_is_not_a_stall(self):
        rows = [row(90, self.NOW, stage="plan", event="stop", done="REPORT: decision — which format"),
                row(89, self.NOW, event="turn-end", agent="issue-7")]
        s = status.summarize(rows, 30, now=self.NOW)
        self.assertEqual((s["stopped"], s["stalled"], s["done"]), (True, False, "REPORT: decision — which format"))
        rows = [row(90, self.NOW, stage="finalize", step="finalize", event="end", outcome="done", to="stop",
                    done="REPORT: ready — #12")]
        s = status.summarize(rows, 30, now=self.NOW)
        self.assertEqual((s["stopped"], s["stalled"], s["outcome"], s["to"]), (True, False, "done", "stop"))
        rows = [row(90, self.NOW, stage="test", step="test", event="end", outcome="fail", to="build")]
        self.assertTrue(status.summarize(rows, 30, now=self.NOW)["stalled"])  # sent back: the lead must move

    def test_no_lines_is_a_stall(self):
        self.assertTrue(status.summarize([], 30, now=self.NOW)["stalled"])

    def test_silent_start_in_summarize(self):
        fresh = status.summarize([], 30, now=self.NOW, launched_at=self.NOW - 120, start_minutes=5)
        self.assertEqual((fresh["stalled"], fresh["attention"], fresh["minutes_since"]), (False, [], 2.0))
        stuck = status.summarize([], 30, now=self.NOW, launched_at=self.NOW - 360, start_minutes=5)
        self.assertTrue(stuck["stalled"])
        self.assertEqual(stuck["minutes_since"], 6.0)
        self.assertEqual([(a["reason"], a["step"], a["actor"]) for a in stuck["attention"]],
                         [("silent-start", "launch", "lead")])

    def test_parallel_check_times_overlap_and_qa_remains_running(self):
        rows = [
            row(12, self.NOW, event="start", stage="test", step="redteam-review", actor="redteam", round=2),
            row(10, self.NOW, event="start", stage="test", step="test", actor="qa", round=2),
            row(6, self.NOW, event="end", stage="test", step="redteam-review", actor="redteam", round=2, to="stop"),
        ]
        report = status.summarize(rows, 9, self.NOW)
        self.assertFalse(report["stopped"])
        self.assertEqual(report["stage_timings"], {"test": 720})
        self.assertEqual([step["elapsed_seconds"] for step in report["step_timings"]], [360, 600])
        self.assertEqual([(item["step"], item["actor"], item["seconds_since_update"])
                          for item in report["attention"]], [("test", "qa", 600)])
        self.assertEqual(report["seconds_since_update"], 360)

    def test_fallback_replaces_failure_and_rejects_stale_role_events(self):
        timing = Timing()
        def add(minutes, event, **entry):
            timing.add(json.loads(row(minutes, self.NOW, event=event, **entry)))

        add(10, "start", stage="review", step="review", actor="pair", round=2)
        add(9, "role-run-start", step="review", role="pair", launch_id="old")
        add(8, "role-run-end", step="review", launch_id="old", ok=False, reason="usage-limit",
            harness="claude", profile="sonnet")
        first, = timing.report(self.NOW, 600)["attention"]
        self.assertEqual((first["actor"], first["step"], first["harness"], first["profile"], first["reason"]),
                         ("pair", "review", "claude", "sonnet", "usage-limit"))
        add(5, "role-run-start", step="review", role="pair", launch_id="next", agent="pair-2", round=2)
        add(4, "role-run-start", step="review", role="pair", launch_id="old", agent="pair-1", round=1)
        add(4, "role-run-end", step="review", launch_id="old", ok=False, reason="usage-limit")
        add(3, "heartbeat", launch_id="old", agent="pair-1")
        add(2, "heartbeat", launch_id="qa", agent="qa-1")
        report = timing.report(self.NOW, 600)
        self.assertEqual(report["attention"], [])
        self.assertEqual(report["step_timings"][0]["seconds_since_update"], 300)
        self.assertEqual(report["step_timings"][0]["state"], "running")

    def test_runner_cancellation_leaves_other_steps_live_and_task_cancellation_closes_them(self):
        rows = [
            row(12, self.NOW, event="start", stage="test", step="redteam-review", actor="redteam"),
            row(11, self.NOW, event="role-run-start", step="redteam-review", role="redteam",
                launch_id="redteam", agent="redteam-1"),
            row(10, self.NOW, event="start", stage="test", step="test", actor="qa"),
            row(9, self.NOW, event="cancelled", agent="redteam-1"),
        ]
        report = status.summarize(rows, 30, self.NOW)
        self.assertFalse(report["cancelled"])
        self.assertEqual([(s["step"], s["state"]) for s in report["step_timings"]],
                         [("redteam-review", "blocked"), ("test", "running")])
        self.assertEqual(report["attention"][0]["reason"], "agent-cancelled")
        rows.append(row(8, self.NOW, event="cancelled"))
        report = status.summarize(rows, 3, self.NOW)
        self.assertTrue(report["stopped"])
        self.assertFalse(report["stalled"])
        self.assertEqual(report["attention"], [])

    def test_progress_resolves_an_explicit_stop_and_resumes_the_silence_clock(self):
        step = {"stage": "build", "step": "build", "actor": "lead"}
        rows = [row(30, self.NOW, event="start", **step),
                row(28, self.NOW, event="stop", done="REPORT: blocked — disk space", **step)]
        self.assertEqual(status.summarize(rows, 10, self.NOW)["attention"][0]["reason"], "blocked")
        rows.append(row(4, self.NOW, event="progress", done="Disk released, building again", **step))
        report = status.summarize(rows, 10, self.NOW)
        self.assertEqual(report["step_timings"][0]["state"], "running")
        self.assertEqual(report["attention"], [])
        later = status.summarize(rows, 10, self.NOW + 400)
        self.assertEqual(later["attention"][0]["reason"], "stalled")

    def test_handoff_watches_for_enabled_checks_and_reports_a_planned_wait_once(self):
        def event(minutes, **fields):
            return row(minutes, self.NOW, **fields)

        work = [{"id": "publish", "stage": "finalize", "actor": "lead"}]
        check = [{"id": "test", "stage": "test", "actor": "qa"}]
        ready = [event(30, event="end", stage="finalize", step="publish", to="stop", round=1)]
        report = status.summarize(ready, 10, self.NOW, {"work": work, "check": check})
        self.assertTrue(report["stopped"])
        pending, = report["attention"]  # the handoff, at once
        self.assertEqual((pending["step"], pending["reason"], pending["elapsed_seconds"]), ("test", "verify-ready", None))
        no_checks = {"work": work}
        report = status.summarize(ready, 10, self.NOW, no_checks)
        self.assertEqual([(a["step"], a["reason"]) for a in report["attention"]], [("publish", "reported")])
        explicit = event(29, event="stop", stage="finalize", step="publish", done="waiting")
        reported, = status.summarize(ready + [explicit], 10, self.NOW, no_checks)["attention"]
        self.assertEqual((reported["reason"], reported["done"]), ("reported", "waiting"))
        reopened = event(28, event="start", stage="finalize", step="publish", round=2)
        self.assertEqual(status.summarize(ready + [reopened], 60, self.NOW, no_checks)["attention"], [])
        waiting = [event(30, event="stop", stage="plan", step="plan-check", done="REPORT: waiting — approval")]
        reported, = status.summarize(waiting, 10, self.NOW)["attention"]  # the report itself, at once
        self.assertEqual((reported["reason"], reported["done"]), ("reported", "REPORT: waiting — approval"))
        later = status.summarize(waiting, 10, self.NOW + 3600)["attention"]
        self.assertEqual([a["alert_id"] for a in later], [reported["alert_id"]])  # never a second alert, no stall
        waiting.append(event(20, event="turn-start", agent="issue-7"))
        waiting.append(event(19, event="progress", stage="plan", step="plan-check", done="going on"))
        self.assertEqual([a["reason"] for a in status.summarize(waiting, 30, self.NOW)["attention"]], [])
        stuck = [event(30, event="end", stage="plan", step="plan", to="build")]
        self.assertEqual(status.summarize(stuck, 10, self.NOW)["attention"][0]["step"], "build")


class Read(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.env = {"HOME": self.home.root}
        self.home.write("state/agent-foreman/projects/o-r/project.json", {"repo": "o/r", "machines": {"local": "/src/r"}})

    def tearDown(self):
        self.home.close()

    def test_reads_every_task_on_a_local_machine(self):
        now = time.time()
        self.home.write(".local/state/agent-foreman/tasks/o-r/issue-7/status.jsonl",
                        row(1, now, stage="test", event="start") + "\n")
        self.home.write(".local/state/agent-foreman/tasks/o-r/issue-8/status.jsonl",
                        row(45, now, stage="implement", event="progress") + "\n")
        r = run("status.py", "read", "--project", "o/r", env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["stall_minutes"], 30)
        self.assertEqual(set(out["disk"]), {"local"})
        self.assertGreater(out["disk"]["local"]["free_gb"], 0)
        self.assertEqual(out["disk"]["local"]["low"], out["disk"]["local"]["free_gb"] < 20)
        self.assertEqual({t: (v["machine"], v["stage"], v["stalled"]) for t, v in out["tasks"].items()},
                         {"issue-7": ("local", "test", False), "issue-8": ("local", "implement", True)})
        r = run("status.py", "read", "--project", "o/r", "--stall", "60", env=self.env)
        self.assertFalse(json.loads(r.stdout)["tasks"]["issue-8"]["stalled"])

    def test_a_reply_with_unicode_line_separators_is_one_record(self):
        now = time.time()
        reply = json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 60)), "event": "turn-end",
                            "agent": "9", "reply": "first\u2028second\u2029third"}, ensure_ascii=False)
        self.assertIn("\u2028", reply)  # written as the character itself, as events.append writes UTF-8
        self.home.write(".local/state/agent-foreman/tasks/o-r/issue-9/status.jsonl",
                        row(45, now, stage="implement", event="start") + "\n" + reply + "\n")
        r = run("status.py", "read", "--project", "o/r", env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(json.loads(r.stdout)["tasks"]["issue-9"]["stalled"])  # the turn's end is a heartbeat

    def test_pending_testers_survive_cleanup_and_discard_stale_results(self):
        def event(pr, kind, head, **fields):
            data = {"pr": pr, "environment": "staging", "pr_head": head, **fields}
            log.add("o/r", "tester-" + kind, str(pr), data=data)
        event(1, "handoff", "old")
        event(1, "handoff", "new")
        event(1, "handoff", "old")
        event(1, "result", "new", verdict="pass")
        for pr in range(2, 33):
            event(pr, "handoff", "head")
            event(pr, "start", "head", deployed_sha="deploy")
            event(pr, "result", "head", deployed_sha="deploy", verdict="pass")
        result = run("status.py", "read", "--project", "o/r", env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("pending_testers", json.loads(result.stdout))
        pending = json.loads(run("log.py", "pending-testers", "--project", "o/r").stdout)
        self.assertEqual([(p["pr_head"], p["state"]) for p in pending], [("new", "pending")])
        event(1, "start", "new", deployed_sha="first")
        event(1, "start", "new", deployed_sha="second")
        event(1, "start", "new", deployed_sha="first")
        event(1, "result", "new", deployed_sha="first", verdict="pass")
        self.assertEqual(log.pending_testers("o/r")[0]["state"], "running")
        event(1, "result", "new", deployed_sha="second", verdict="blocked")
        self.assertEqual(log.pending_testers("o/r")[0]["state"], "blocked")
        event(1, "result", "new", deployed_sha="second", verdict="fail")
        self.assertEqual(log.pending_testers("o/r")[0]["state"], "fail")
        event(1, "result", "new", deployed_sha="second", verdict="fail", issue_url="https://example.org/issues/8")
        self.assertEqual(json.loads(run("log.py", "pending-testers", "--project", "o/r").stdout), [])

    def test_pending_testers_match_task_rows_and_skip_malformed_rows(self):
        log.add("o/r", "tester-handoff", "1229", data={"pr": 8, "environment": "staging", "pr_head": "h"})
        log.add("o/r", "tester-start", "1229", data={"environment": "staging", "pr_head": "h", "deployed_sha": "d"})
        self.assertEqual([p["state"] for p in log.pending_testers("o/r")], ["running"])
        for data in ("not an object", {"pr": 8, "environment": 3, "pr_head": "h", "verdict": "pass"},
                     {"pr": 8, "environment": "staging", "pr_head": 4, "verdict": "pass"}):
            log.add("o/r", "tester-result", "1229", data=data)
        self.assertEqual([p["state"] for p in log.pending_testers("o/r")], ["running"])
        log.add("o/r", "tester-result", "1229",
                data={"environment": "staging", "pr_head": "h", "deployed_sha": "d", "verdict": "pass"})
        self.assertEqual(log.pending_testers("o/r"), [])

    def test_unknown_machine_is_reported(self):
        out = {"stall_minutes": 30, "tasks": {}, "unreadable": []}
        with self.assertRaises(ValueError):
            status.read_machine("ghost", "o/r", {})
        r = run("status.py", "read", "--project", "o/r", env=self.env)
        got = json.loads(r.stdout)
        self.assertEqual({k: got[k] for k in out}, out)  # no runs yet
        self.assertEqual(run("status.py", "read", env=self.env).returncode, 2)

    def test_read_reports_silent_start_from_terminal_json_without_status_file(self):
        now = time.time()
        old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 10 * 60))
        fresh = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 60))
        self.home.write(".local/state/agent-foreman/tasks/o-r/issue-10/terminal.json",
                        {"backend": "rex", "state": "open", "launched_at": old})
        self.home.write(".local/state/agent-foreman/tasks/o-r/issue-11/terminal.json",
                        {"backend": "rex", "state": "open", "launched_at": fresh})
        r = run("status.py", "read", "--project", "o/r", env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["start_minutes"], 5)
        self.assertTrue(out["tasks"]["issue-10"]["stalled"])
        self.assertEqual([a["reason"] for a in out["tasks"]["issue-10"]["attention"]], ["silent-start"])
        self.assertFalse(out["tasks"]["issue-11"]["stalled"])
        self.assertEqual(out["tasks"]["issue-11"]["attention"], [])


class Settings(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()

    def tearDown(self):
        self.home.close()

    def test_disk_floor(self):
        cfg = config.load()
        self.assertEqual(cfg["ops"]["disk_min_free_gb"], 20)
        for bad in (-1, "20", True):
            self.assertTrue(any("disk_min_free_gb" in p for p in config.validate(config.merge(cfg, {"ops": {"disk_min_free_gb": bad}}))), bad)
        home = os.path.join(self.home.root, "h")
        os.makedirs(home)
        self.home.write("state/agent-foreman/projects/o-r/project.json",
                        {"repo": "o/r", "machines": {"local": "/src/r"}, "ops": {"disk_min_free_gb": 10 ** 9}})
        r = run("status.py", "read", "--project", "o/r", env={"HOME": home})
        self.assertTrue(json.loads(r.stdout)["disk"]["local"]["low"])

    def test_report_and_stall_minutes(self):
        cfg = config.load()
        self.assertEqual((cfg["ops"]["report_minutes"], cfg["ops"]["stall_minutes"], cfg["ops"]["start_minutes"]),
                         (15, 30, 5))
        self.assertEqual([p for p in config.validate(cfg) if "minutes" in p], [])
        for over, words in (({"report_minutes": 0}, "report_minutes must be"),
                            ({"stall_minutes": "30"}, "stall_minutes must be"),
                            ({"start_minutes": 0}, "start_minutes must be"),
                            ({"stall_minutes": 15}, "must be more than report_minutes")):
            bad = config.merge(cfg, {"ops": over})
            self.assertTrue(any(words in p for p in config.validate(bad)), over)

    def test_the_brief_says_how_often(self):
        cfg = config.merge(config.load(), {"ops": {"report_minutes": 10, "stall_minutes": 25}})
        text = loop.render(cfg, "issue-7", "low", False, loop.resolve_all(cfg["loop"], [], {}), {}, lambda src, v: v,
                           machine="linux-box")
        self.assertIn("at least every 10 minutes in a long step; 25 minutes without a line counts as a stall", text)
        self.assertIn("run only on `linux-box`. Use no other machine, VM or container host", text)
        self.assertIn("report any test that cannot run there as `not run`", text)

    def test_refused_step_end_does_not_alert_as_blocked(self):
        task_loop = {"work": [
            {"id": "verify", "stage": "verify", "actor": "lead", "does": "Check",
             "records": ["focused-tests"], "next": {"done": "stop"}}]}
        self.home.write("task/loop.json", task_loop)
        journal = os.path.join(self.home.root, "task", "status.jsonl")
        self.assertEqual(run("status.py", "note", "--file", journal, "--stage", "verify", "--event", "start").returncode, 0)
        refused = run("status.py", "note", "--file", journal, "--stage", "verify", "--event", "end",
                      "--outcome", "done", "--done", "ran", workdir=self.home.root)
        self.assertEqual(refused.returncode, 6)
        with open(journal, encoding="utf-8") as f:
            rows = f.read().splitlines()
        last = json.loads(rows[-1])
        self.assertIn("refused", last)
        self.assertNotIn("blocked", last)
        summary = status.summarize(rows, 30, task_loop=task_loop, task="7")
        self.assertEqual([a["reason"] for a in summary["attention"]], [])
        self.assertEqual(run("status.py", "note", "--file", journal, "--stage", "verify", "--event", "stop",
                             "--done", "REPORT: blocked — disk full", "--blocked", "disk full").returncode, 0)
        with open(journal, encoding="utf-8") as f:
            rows = f.read().splitlines()
        self.assertEqual([a["reason"] for a in status.summarize(rows, 30, task_loop=task_loop, task="7")["attention"]],
                         ["blocked"])


class Log(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()

    def tearDown(self):
        self.home.close()

    def test_add_and_tail(self):
        for event, task in (("brief", "issue-7"), ("launch", "issue-7"), ("brief", "issue-8")):
            r = run("log.py", "add", "--project", "o/r", "--event", event, "--task", task, "--text", "x",
                    "--data", '{"profile": "opus"}')
            self.assertEqual(r.returncode, 0, r.stderr)
        r = run("log.py", "tail", "--project", "o/r", "--event", "brief")
        self.assertEqual([json.loads(x)["task"] for x in r.stdout.splitlines()], ["issue-7", "issue-8"])
        r = run("log.py", "tail", "--project", "o/r", "--task", "issue-7", "-n", "1")
        self.assertEqual([json.loads(x)["event"] for x in r.stdout.splitlines()], ["launch"])
        self.assertTrue(os.path.isfile(config.log_path("o/r")))

    def test_bad_arguments(self):
        for args in (["add", "--project", "bad", "--event", "x"], ["add", "--project", "o/r"],
                     ["add", "--project", "o/r", "--event", "x", "--data", "{oops"]):
            self.assertEqual(run("log.py", *args).returncode, 2, args)
        self.assertEqual(run("log.py", "tail", "--project", "o/r").stdout, "")

    def test_report_interval_ignores_other_events_and_handles_clock_rollback(self):
        with patch.object(log.time, "gmtime", return_value=time.gmtime(1_800_000_000)):
            first = log.add("o/r", "status-report")
        log.add("o/r", "stall")
        with patch.object(log.time, "gmtime", return_value=time.gmtime(1_800_000_200)):
            second = log.add("o/r", "status-report")
        with patch.object(log.time, "gmtime", return_value=time.gmtime(1_800_000_190)):
            third = log.add("o/r", "status-report")
        self.assertIsNone(first["data"]["seconds_since_previous"])
        self.assertEqual(second["data"], {"previous_at": first["time"], "seconds_since_previous": 200})
        self.assertEqual(third["data"]["seconds_since_previous"], 0)


if __name__ == "__main__":
    unittest.main()

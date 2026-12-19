from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import unittest

from helpers import TempHome, run

import config

M5 = "M5 Observability and Monitoring"
M7 = "M7 External channels"


class WorkRecord(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.path = Path(config.work_path("o/r"))
        self.add("30")
        self.add("11")
        self.add("20", "--milestone", M7, "--depends-on", "11", "--evidence", "guide order")
        self.add("21", "--milestone", M7)
        self.add("5", "--milestone", M5, "--priority", M5, "--priority", M7, "--guide", "docs/work-guide.md")
        self.add("10", "--milestone", M5, "--depends-on", "5", "--evidence", "guide order")
        self.done("5")

    def cli(self, command, *args, env=None):
        return run("work.py", command, "--project", "o/r", *args, env=env)

    def call(self, command, *args):
        result = self.cli(command, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def add(self, key, *args, kind="issue"):
        return self.call("add", "--id", key, "--kind", kind, *args)

    def claim(self, *args):
        return self.call("claim", "--owner", "foreman-1", *args)

    def claim_id(self, key):
        return self.call("read")["claims"][key]["id"]

    def done(self, key):
        token = ("--claim-id", self.claim_id(key)) if key in self.call("read")["claims"] else ()
        return self.call("record", "--id", key, "--state", "done", "--evidence", f"PR for {key} merged", *token)

    def item(self, key):
        return next(i for i in json.loads(self.path.read_text())["items"] if i["id"] == key)

    def test_priority_and_dependencies_order_serial_claims(self):
        plan = self.call("read")
        self.assertEqual((plan["guide"], plan["remaining_order"]), ("docs/work-guide.md", ["10", "11", "20", "21", "30"]))
        for key in ("10", "11", "20", "21", "30"):
            self.assertEqual(self.claim()["claimed"]["id"], key)
            self.assertIsNone(self.claim()["claimed"])
            after = self.done(key)
        self.assertTrue(after["complete"])

    def test_batch_claims_and_a_named_claim(self):
        self.assertEqual([self.claim("--batch", "2")["claimed"]["id"] for _ in range(2)], ["10", "11"])
        before = self.path.read_bytes()
        self.assertIsNone(self.claim("--batch", "2")["claimed"])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.claim("--batch", "none", "--id", "30")["claimed"]["id"], "30")
        refused = self.cli("claim", "--owner", "f", "--batch", "none", "--id", "20")
        self.assertIn("20 is not ready", refused.stderr)
        for bad in ("0", "two"):
            self.assertEqual(self.cli("read", "--batch", bad).returncode, 2)

    def test_reclaim_one_of_several(self):
        for _ in range(3):
            self.claim("--batch", "none")
        held = self.claim_id("21")
        taken = self.call("claim", "--owner", "foreman-2", "--reclaim", held)
        self.assertEqual((taken["claimed"]["id"], taken["claims"]["21"]["owner"]), ("21", "foreman-2"))
        self.assertIn("no item holds", self.cli("claim", "--owner", "f", "--reclaim", held).stderr)

    def test_run_fields_notes_and_the_claim_guard(self):
        self.claim()
        key = self.claim_id("10")
        data = {"machine": "isla-001", "pr": 1683, "task_folder": "/t/10", "waits_on": "the person"}
        self.call("update", "--id", "10", "--claim-id", key, "--data", json.dumps(data))
        item = self.item("10")
        self.assertEqual((item["run"], item["waits_on"]), ({"machine": "isla-001", "pr": 1683, "task_folder": "/t/10"},
                                                            "the person"))
        self.assertIn("current --claim-id", self.cli("update", "--id", "10", "--claim-id", "old",
                                                     "--data", "{}").stderr)
        self.assertIn("may set", self.cli("update", "--id", "10", "--claim-id", key,
                                          "--data", '{"stage": "build"}').stderr)
        self.assertIn("only an active item", self.cli("update", "--id", "30", "--data", '{"pr": 1}').stderr)
        done = self.done("10")
        self.assertNotIn("run", self.item("10"))
        self.assertNotIn("waits_on", self.item("10"))
        self.assertIn("11", done["ready"])

    def test_read_returns_only_recorded_run_fields_by_id(self):
        self.claim()
        key = self.claim_id("10")
        self.assertEqual(self.call("read")["runs"], {})
        run = {"machine": "isla-001", "clone": "/c/10", "task_folder": "/t/10", "base": "main",
               "pr": 1683, "gate_hash": "a" * 64}
        self.call("update", "--id", "10", "--claim-id", key, "--data", json.dumps({**run, "waits_on": "review"}))
        self.assertEqual(self.call("read")["runs"], {"10": run})
        self.call("update", "--id", "10", "--claim-id", key, "--data", '{"gate_hash": null}')
        del run["gate_hash"]
        self.assertEqual(self.call("read")["runs"], {"10": run})
        self.done("10")
        self.assertEqual(self.call("read")["runs"], {})

    def test_after_merge_qa_holds_dependents_until_done(self):
        self.claim()
        self.claim("--batch", "2")
        self.call("record", "--id", "11", "--state", "verifying", "--claim-id", self.claim_id("11"),
                  "--evidence", "PR 9 merged; staging QA pending")
        plan = self.call("read", "--batch", "2")
        self.assertEqual((plan["verifying"], "20" in plan["ready"]), (["11"], False))
        self.assertEqual(plan["next"]["id"], "21")  # verifying work does not hold a batch slot
        self.done("11")
        self.assertIn("20", self.call("read")["ready"])

    def test_chores_and_split_issues(self):
        self.add("promo-1015", kind="chore")
        self.add("1093-console", "--issue", "1093")
        self.add("932", "--issue", "932", "--issue", "928")
        self.assertEqual(self.item("932")["issues"], [932, 928])
        self.assertEqual(self.claim("--batch", "none", "--id", "promo-1015")["claimed"]["kind"], "chore")
        self.assertIn("needs --issue", self.cli("add", "--id", "adr-1574", "--kind", "issue").stderr)
        self.assertIn("already in", self.cli("add", "--id", "30", "--kind", "issue").stderr)

    def test_link_and_release_on_overlap(self):
        linked = self.call("link", "--id", "21", "--depends-on", "11", "--evidence", "PR 60 defers labels")
        self.assertNotIn("21", linked["ready"])
        self.assertEqual(self.item("21")["link_evidence"], {"11": "PR 60 defers labels"})
        before = self.path.read_bytes()
        for args, error in ((("--id", "11", "--depends-on", "20"), "dependency cycle"),
                            (("--id", "11", "--depends-on", "44"), "44 is not in"),
                            (("--id", "11", "--depends-on", "11"), "dependency cycle")):
            r = self.cli("link", *args, "--evidence", "x")
            self.assertEqual(r.returncode, 2)
            self.assertIn(error, r.stderr)
            self.assertEqual(self.path.read_bytes(), before)
        self.claim("--batch", "2")
        self.claim("--batch", "2")
        released = self.call("record", "--id", "11", "--state", "pending", "--depends-on", "10",
                             "--claim-id", self.claim_id("11"), "--evidence", "edits the relay list PR 79 changes")
        self.assertEqual((released["active"], self.item("11")["depends_on"]), (["10"], ["10"]))
        self.assertIn("only with --state pending",
                      self.cli("record", "--id", "10", "--state", "done", "--depends-on", "11", "--evidence", "x").stderr)

    def test_adopt_brings_a_running_lead_into_the_record(self):
        adopted = self.call("adopt", "--id", "20", "--owner", "foreman-1", "--evidence", "lead started by hand")
        self.assertEqual(adopted["claimed"]["state"], "active")
        self.assertIn("only pending or blocked", self.cli("adopt", "--id", "20", "--owner", "f", "--evidence", "x").stderr)

    def test_check_reports_work_off_the_dag(self):
        self.assertEqual(json.loads(self.cli("check", "--batch", "1").stdout)["violations"],
                         [{"id": "10", "problem": "ready with room in the batch, and nobody claimed it",
                           "fix": "work.py claim, or tell the person why it waits"}])
        self.call("adopt", "--id", "20", "--owner", "f", "--evidence", "started early")
        self.call("update", "--id", "20", "--claim-id", self.claim_id("20"),
                  "--data", '{"machine": "local", "clone": "/c/20", "task_folder": "/t/20"}')
        self.home.write(f"state/agent-foreman/projects/o-r/terminals/99.json", {"task": "99", "state": "open"})
        r = self.cli("check")
        self.assertEqual(r.returncode, 1)
        problems = {(v["id"], v["problem"]) for v in json.loads(r.stdout)["violations"]}
        self.assertEqual(problems, {("20", "runs before 11 is done"), ("99", "a lead runs outside the work record")})

    def test_check_flags_active_task_without_location(self):
        self.claim()
        claim = self.claim_id("10")
        r = self.cli("check")
        self.assertEqual(r.returncode, 1)
        problems = {(v["id"], v["problem"]) for v in json.loads(r.stdout)["violations"]}
        self.assertIn(("10", "active with no machine, clone, task_folder in its run record"), problems)
        self.call("update", "--id", "10", "--claim-id", claim, "--data", '{"machine": "local"}')
        problems = {(v["id"], v["problem"]) for v in json.loads(self.cli("check").stdout)["violations"]}
        self.assertIn(("10", "active with no clone, task_folder in its run record"), problems)
        self.call("update", "--id", "10", "--claim-id", claim,
                  "--data", '{"clone": "/c/10", "task_folder": "/t/10"}')
        self.assertEqual(self.cli("check").returncode, 0)

    def test_check_asks_github_about_merged_pull_requests(self):
        self.claim()
        self.call("update", "--id", "10", "--claim-id", self.claim_id("10"), "--data", '{"pr": 7}')
        gh = self.home.write("bin/gh", "#!/bin/sh\necho true\n")
        Path(gh).chmod(0o755)
        r = self.cli("check", "--gh", env={"PATH": str(Path(gh).parent) + os.pathsep + os.environ["PATH"]})
        self.assertIn(("10", "pull request #7 merged but the item is still active"),
                      {(v["id"], v["problem"]) for v in json.loads(r.stdout)["violations"]})

    def test_within_a_priority_the_head_of_the_longest_chain_goes_first(self):
        self.add("50", "--milestone", M7)
        self.add("51", "--milestone", M7)
        self.add("52", "--milestone", M7, "--depends-on", "51", "--evidence", "chain")
        self.add("53", "--milestone", M7, "--depends-on", "52", "--evidence", "chain")
        ready = self.call("read")["ready"]
        self.assertLess(ready.index("51"), ready.index("50"))  # 51 unblocks two items; 50 none
        self.assertLess(ready.index("11"), ready.index("21"))  # 11 unblocks 20
        self.assertEqual(ready[0], "10")  # an earlier priority milestone still comes first

    def test_a_promotion_collects_what_its_epic_children_left_to_it(self):
        self.add("40", "--promotes", "epic/40", "--depends-on", "11", "--evidence", "into epic/40")
        self.assertIn("promotion item", self.cli("add", "--id", "42", "--kind", "chore", "--defer",
                                                 "full-test").stderr)
        self.assertIn("on a promotion item only", self.cli("defer", "--id", "30", "--defer", "full-test").stderr)
        self.call("defer", "--id", "40", "--defer", "full-test")
        self.assertEqual(json.loads(self.path.read_text())["items"][-1]["defer"], ["full-test"])
        self.assertIn("same branch", self.cli("add", "--id", "41", "--kind", "issue", "--promotes",
                                              "epic/40").stderr)
        self.assertIn("does not take --promotes", self.cli("link", "--id", "40", "--depends-on", "30",
                                                           "--evidence", "x", "--promotes", "b").stderr)
        tasks = "state/agent-foreman/projects/o-r/tasks"
        self.home.write(f"{tasks}/11/loop.json", {"deferred": ["full-test", "user-scenario"],
                                                  "triage": {"kinds": ["ui", "api-contract"]}})
        read = self.call("read")
        self.assertEqual(read["promotions"], {"40": {"branch": "epic/40", "children": ["11"],
                                                     "deferred": ["full-test", "user-scenario"],
                                                     "kinds": ["api-contract", "ui"], "unread": []}})
        self.assertNotIn("40", read["ready"])  # it waits for its children
        self.call("adopt", "--id", "30", "--owner", "f", "--evidence", "started")
        self.call("update", "--id", "30", "--claim-id", self.claim_id("30"), "--data", '{"base": "epic/40"}')
        gh = self.home.write("bin/gh", "#!/bin/sh\necho 1\n")
        Path(gh).chmod(0o755)
        env = {"PATH": str(Path(gh).parent) + os.pathsep + os.environ["PATH"]}
        problems = {(v["id"], v["problem"]) for v in json.loads(self.cli("check", "--gh", env=env).stdout)["violations"]}
        self.assertIn(("30", "goes into epic/40, but its promotion 40 does not depend on it"), problems)
        self.assertIn(("40", "epic/40 merged into main before its promotion ran the deferred checks"), problems)
        self.call("link", "--id", "40", "--depends-on", "30", "--evidence", "base epic/40")
        read = self.call("read")["promotions"]["40"]
        self.assertEqual((read["children"], read["unread"]), (["11", "30"], ["30"]))
        problems = {v["problem"] for v in json.loads(self.cli("check").stdout)["violations"]}
        self.assertFalse(any("goes into" in p for p in problems))

    def test_check_finds_a_finished_item_with_no_cleanup(self):
        self.claim()
        claim = self.claim_id("10")
        self.call("record", "--id", "10", "--claim-id", claim, "--state", "done", "--evidence", "PR 70 merged")
        log = lambda event: run("log.py", "add", "--project", "o/r", "--event", event, "--task", "10")
        no_cleanup = ("10", "done after a lead ran, but the log has no cleanup")
        problems = lambda: {(v["id"], v["problem"]) for v in json.loads(self.cli("check").stdout)["violations"]}
        self.assertNotIn(no_cleanup, problems())  # no lead ran: done by the guide's rule
        log("launch")
        self.assertIn(no_cleanup, problems())
        log("cleanup")
        self.assertNotIn(no_cleanup, problems())

    def test_add_from_issue_links_its_depends_on_lines(self):
        self.add("1093-console", "--issue", "1093")
        bodies = self.home.write("bodies.json", {
            "40": "## Scope\n- **Depends on**: #11, #1093 (the console part), #99. Its PR #77 adds a flag, after "
                  "lablup/lablup-console#557.\n- **Depends on**: M12 Agent tools.\n",
            "41": "- **Depends on**: nothing.\n",
            "43": "- **Depends on**: nothing for the local stage. The online stage depends on the one below.\n"})
        gh = self.home.write("bin/gh", "#!/usr/bin/env python3\nimport json, os, sys\n"
                                       "body = json.load(open(os.environ['BODIES'])).get(sys.argv[3])\n"
                                       "sys.exit(1) if body is None else print(body)\n")
        Path(gh).chmod(0o755)
        env = {"PATH": str(Path(gh).parent) + os.pathsep + os.environ["PATH"], "BODIES": bodies}
        r = self.cli("add", "--id", "40", "--kind", "issue", "--from-issue", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        found = json.loads(r.stdout)["from_issue"]
        self.assertEqual(found, {"edges": ["11", "1093-console"], "missing": [99],
                                 "external": ["lablup/lablup-console#557"],
                                 "unread": ["- **Depends on**: M12 Agent tools."]})
        item = next(i for i in json.loads(self.path.read_text())["items"] if i["id"] == "40")
        self.assertEqual(item["depends_on"], ["11", "1093-console"])
        self.assertTrue(item["link_evidence"]["11"].startswith("#40: - **Depends on**: #11"))
        none = json.loads(self.cli("add", "--id", "41", "--kind", "issue", "--from-issue", env=env).stdout)
        self.assertEqual(none["from_issue"], {"edges": [], "missing": [], "external": [], "unread": []})
        later = json.loads(self.cli("add", "--id", "43", "--kind", "issue", "--from-issue", env=env).stdout)
        self.assertEqual(later["from_issue"]["unread"], [
            "- **Depends on**: nothing for the local stage. The online stage depends on the one below."])
        before = self.path.read_bytes()
        r = self.cli("add", "--id", "42", "--kind", "issue", "--from-issue", env=env)  # gh cannot read it
        self.assertEqual(r.returncode, 2)
        self.assertIn("cannot read issue #42", r.stderr)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.cli("add", "--id", "c", "--kind", "chore", "--from-issue").returncode, 2)

    def test_followups_must_wait_on_the_task_that_deferred_them(self):
        self.claim()
        claim = self.claim_id("10")
        self.call("update", "--id", "10", "--claim-id", claim, "--data", '{"pr": 70}')
        handoff = self.home.write("handoff.md", "## Summary\nOwner kinds wait until #21 lands; see #20.\n"
                                  "## Follow-ups\n- https://github.com/o/r/issues/30 — label and owner\n"
                                  "- Follow-ups from #70: https://github.com/o/r/issues/99\n"
                                  "- PR #11 touches the same list; other/repo#5\n## Tests\n- none\n")
        r = self.cli("followups", "--id", "10", "--file", handoff)
        self.assertEqual(r.returncode, 1)
        out = json.loads(r.stdout)
        self.assertEqual(([v["id"] for v in out["violations"]], out["outside"]), (["21", "30"], [99]))
        fix = out["violations"][1]["fix"]
        self.assertTrue(fix.startswith("work.py link --id 30 --depends-on 10 --evidence "))
        for key in ("21", "30"):
            self.call("link", "--id", key, "--depends-on", "10", "--evidence", "deferred by PR 70")
        self.assertEqual(self.cli("followups", "--id", "10", "--file", handoff).returncode, 0)

        bodies = self.home.write("bodies.json", {"21": "Owner kinds, deferred from #10.", "30": "Labels."})
        gh = self.home.write("bin/gh", "#!/usr/bin/env python3\nimport json, os, sys\n"
                                       "print(json.load(open(os.environ['BODIES']))[sys.argv[3]])\n")
        Path(gh).chmod(0o755)
        env = {"PATH": str(Path(gh).parent) + os.pathsep + os.environ["PATH"], "BODIES": bodies}
        r = self.cli("followups", "--id", "10", "--file", handoff, "--gh", env=env)
        self.assertEqual(r.returncode, 1)
        self.assertEqual([(v["id"], v["problem"]) for v in json.loads(r.stdout)["violations"]],
                         [("30", "issue #30's body does not name the work deferred from #10, #70")])

        self.call("record", "--id", "10", "--claim-id", claim, "--state", "done", "--evidence", "PR 70 merged")
        self.assertIn("30", self.call("read")["ready"])  # the merge released the deferred work
        self.assertEqual(self.cli("followups", "--id", "nope", "--file", handoff).returncode, 2)
        self.assertEqual(self.cli("followups", "--id", "10").returncode, 2)

    def test_invalid_records_and_arguments_leave_the_file(self):
        before = self.path.read_bytes()
        data = json.loads(before)
        data["items"][0].update(state="active", evidence="started")
        self.path.write_text(json.dumps(data))
        self.assertIn("holds a claim", self.cli("read").stderr)
        self.path.write_bytes(before)
        for args in (("record", "--id", "10", "--state", "done"), ("link", "--id", "10", "--depends-on", "11"),
                     ("read", "--owner", "x"), ("add", "--id", "bad id", "--kind", "chore")):
            self.assertEqual(self.cli(*args).returncode, 2, args)
        self.assertEqual(self.path.read_bytes(), before)

    def test_parallel_claims_take_one_item(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [f.result() for f in [pool.submit(self.claim) for _ in range(2)]]
        self.assertEqual([r["claimed"]["id"] for r in results if r["claimed"]], ["10"])

    def test_show_prints_the_running_table(self):
        self.claim()
        self.call("update", "--id", "10", "--claim-id", self.claim_id("10"),
                  "--data", '{"machine": "isla-001", "pr": 12, "next_action": "read QA"}')
        out = self.cli("show").stdout
        self.assertIn("| 10 | issue | #10 | active | isla-001 | #12 |  | read QA |", out)
        self.assertIn("| 11 | issue | #11 | ready |", out)
        self.assertIn("1 done.", out)

    def test_digest_prints_epics_groups_urls_branch_and_running_step(self):
        # Add an epic promotion item depending on #10 (done on epic) and #11 (active)
        self.call("add", "--id", "epic-auth", "--kind", "chore", "--milestone", "Auth",
                  "--promotes", "epic/auth", "--depends-on", "10", "--depends-on", "11",
                  "--evidence", "epic branch")
        self.call("add", "--id", "12", "--kind", "issue", "--milestone", "Auth")
        self.call("add", "--id", "13", "--kind", "issue", "--milestone", "Auth")
        # Claim and finish #10 with PR #21 (still only on epic/auth)
        self.claim("--batch", "none", "--id", "10")
        self.call("update", "--id", "10", "--claim-id", self.claim_id("10"),
                  "--data", '{"machine": "local", "base": "epic/auth", "pr": 21}')
        self.call("record", "--id", "10", "--state", "done", "--claim-id", self.claim_id("10"),
                  "--evidence", "merged PR #21 into epic/auth")
        # Claim #11 as active on local with a task folder containing loop.json and status.jsonl
        self.claim("--batch", "none", "--id", "11")
        task11 = os.path.join(self.home.root, "task-11")
        self.home.write("task-11/loop.json", {"task": "11", "base": "epic/auth", "machine": "m1",
                                              "triage": {"title": "Add token refresh"}})
        self.home.write("task-11/status.jsonl",
                        json.dumps({"event": "start", "stage": "build", "step": "build", "round": 1}) + "\n")
        self.call("update", "--id", "11", "--claim-id", self.claim_id("11"),
                  "--data", json.dumps({"machine": "local", "task_folder": task11, "base": "epic/auth"}))
        # Claim #12 and mark verifying with PR #22
        self.claim("--batch", "none", "--id", "12")
        self.call("update", "--id", "12", "--claim-id", self.claim_id("12"),
                  "--data", '{"machine": "m2", "pr": 22}')
        self.call("record", "--id", "12", "--state", "verifying", "--claim-id", self.claim_id("12"),
                  "--evidence", "merged PR #22, waiting on staging QA")
        # Block #13
        self.call("record", "--id", "13", "--state", "blocked", "--evidence", "needs API key")
        # Run digest in English
        r = self.cli("digest")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout
        self.assertIn("## Epics", out)
        self.assertIn("**Auth** (`epic/auth`): 1/2 done", out)
        self.assertIn("## Done", out)
        self.assertIn("https://github.com/o/r/issues/10", out)
        self.assertIn("PR #21 (https://github.com/o/r/pull/21)", out)
        self.assertIn("on `epic/auth` only", out)
        self.assertIn("https://github.com/o/r/issues/5", out)
        self.assertIn("on main", out)
        self.assertIn("## Built", out)
        self.assertIn("https://github.com/o/r/issues/12", out)
        self.assertIn("PR #22 (https://github.com/o/r/pull/22)", out)
        self.assertIn("## Building", out)
        self.assertIn("Add token refresh", out)
        self.assertIn("machine: local", out)
        self.assertIn("step: build", out)
        self.assertIn("## Waiting", out)
        self.assertIn("https://github.com/o/r/issues/13", out)
        self.assertIn("blocked: needs API key", out)

        # Verify Korean report language support
        self.home.write("state/agent-foreman/projects/o-r/project.json",
                        {"repo": "o/r", "report": {"language": "ko"}})
        r_ko = self.cli("digest")
        self.assertEqual(r_ko.returncode, 0, r_ko.stderr)
        self.assertIn("## 에픽", r_ko.stdout)
        self.assertIn("## 완료", r_ko.stdout)
        self.assertIn("`epic/auth`에만 반영", r_ko.stdout)
        self.assertIn("main 반영됨", r_ko.stdout)


class Migration(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        base = "state/agent-foreman/projects/o-r"
        self.home.write(f"{base}/issue-graph.json", {
            "repo": "o/r", "guide": "g.md", "priority_milestones": ["M1"],
            "issues": [{"issue": 1, "milestone": "M1", "depends_on": []},
                       {"issue": 2, "milestone": "M1", "depends_on": [1]},
                       {"issue": 3, "milestone": None, "depends_on": []}],
            "states": {"1": {"state": "active", "evidence": "lead started by hand"},
                       "3": {"state": "done", "evidence": "PR 30 merged"}}})
        cols = "| Task | Difficulty | PR | Machine | Tab | Pane | Profile | Model shown | Session | Clone | Task folder | " \
               "Gate hash | Stage · step | Round | State | Waits on | Next action |"
        sep = "|" + " --- |" * 17
        row = lambda task, pr, state: f"| {task} | mid | {pr} | 001 |  |  |  |  |  | /c/{task} | /t/{task} | h |  |  | {state} |  | go |"
        self.home.write(f"{base}/ledger.md", "\n".join(["# o/r", "", "## Tasks", "", cols, sep, row("1", "#41", "working"),
                                                         row("3", "#30", "working"), row("ops-sync", "-", "working"),
                                                         row("old", "#9", "done"), "", "## Notes", "text"]) + "\n")
        self.base = Path(self.home.root) / base

    def migrate(self, *args):
        r = run("work.py", "migrate", "--project", "o/r", *args)
        return r, json.loads(r.stdout) if r.stdout.strip() else None

    def test_conflicts_block_the_write_until_resolved(self):
        r, out = self.migrate("--write")
        self.assertEqual(r.returncode, 2)
        self.assertEqual({c["id"] for c in out["conflicts"]}, {"3", "ops-sync"})
        self.assertFalse(Path(config.work_path("o/r")).exists())
        r, out = self.migrate("--resolve", "3=graph", "--resolve", "ops-sync=keep", "--write")
        self.assertEqual(r.returncode, 0, r.stderr)
        items = {i["id"]: i for i in out["record"]["items"]}
        self.assertEqual(items["1"]["run"], {"machine": "001", "clone": "/c/1", "task_folder": "/t/1", "gate_hash": "h",
                                             "pr": 41})
        self.assertEqual((items["1"]["claim"]["owner"], items["3"]["state"], items["ops-sync"]["kind"]),
                         ("migrated", "done", "chore"))
        self.assertNotIn("old", items)
        self.assertTrue((self.base / "ledger.md.migrated").exists())
        self.assertFalse((self.base / "issue-graph.json").exists())
        self.assertEqual(run("work.py", "read", "--project", "o/r").returncode, 0)
        self.assertIn("already exists", self.migrate()[0].stderr)


if __name__ == "__main__":
    unittest.main()

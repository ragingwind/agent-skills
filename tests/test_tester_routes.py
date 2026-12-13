import json
import os
import unittest
from pathlib import Path

from helpers import TempHome, run
from test_gate import HEAD, git_repo, pr

import config
import gate
import loop


class TesterRoutes(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.project = {"repo": "o/r", "machines": {"local": self.home.root}, "post_answers": True,
                        "tests": {"full": "make test", "full_mode": "qa-replay"},
                        "ops": {"qa": {"default": "before-merge", "staging_environment": "dev-staging"}}}
        gh = Path(self.home.write("bin/gh", "#!/usr/bin/env python3\n"
                                  "import os, sys\n"
                                  "endpoint = sys.argv[4]\n"
                                  "if sys.argv[1] == 'issue':\n"
                                  "    print('{\"title\": \"t\", \"labels\": []}')\n"
                                  "elif endpoint.endswith('/statuses'):\n"
                                  "    print('[{\"state\":\"success\",\"environment_url\":\"https://qa.example.test\"}]')\n"
                                  "elif os.getenv('NO_STAGE'):\n"
                                  "    print('[]')\n"
                                  "else:\n"
                                  f"    print('[{{\"id\": 42,\"sha\": \"{HEAD}\"}}]')\n"))
        gh.chmod(0o700)
        self.env = {"PATH": f"{gh.parent}{os.pathsep}{os.environ['PATH']}"}
        self.write_project()

    def write_project(self):
        self.home.write("state/agent-foreman/projects/o-r/project.json", self.project)

    def estimate(self, *options):
        # By default kinds whose checks keep the red team and QA at every level.
        kinds = [] if "--kind" in options else ["--kind", "identity", "--kind", "cli"]
        result = run("score.py", "estimate", "--project", "o/r", "--issue", "7", *kinds, *options, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.home.write("triage.json", json.loads(result.stdout))

    def render(self, triage=None, base="main", difficulty="mid", previous=None):
        options = ["--from-task", previous] if previous else ["--machine", "local"]
        if triage:
            options += ["--triage", triage]
        elif not previous:
            options.append("--chore")
        result = run("loop.py", "render", "--project", "o/r", "--task", "7", "--difficulty", difficulty,
                     "--base", base, "--json", *options)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def checks(self, task):
        return {gate.check_name(spec): spec for spec in gate.template(task)["checks"]}

    def test_before_and_after_routes_leave_ci_redteam_and_handoff_in_place(self):
        before = self.render(self.estimate())
        after = self.render(self.estimate("--qa-timing", "after-merge", "--qa-reason", "verified staging"))
        self.assertEqual(before["qa"]["timing"], "before-merge")
        self.assertEqual(after["qa"]["environment"], "dev-staging")
        self.assertEqual(after["qa"]["timing"], "after-merge")
        self.assertEqual(after["qa"]["deployment"]["sha"], HEAD)
        self.assertTrue(after["qa"]["profiles"])
        self.assertEqual(after["tests_full"], "make test")
        self.assertNotIn("tests_full_mode", after)
        before_checks, after_checks = self.checks(before), self.checks(after)
        self.assertEqual(before_checks["command"]["replay"], "qa")
        self.assertTrue(before_checks["verdict:qa"]["posted"])
        self.assertEqual(set(before_checks) - set(after_checks), {"verdict:qa"})
        self.assertEqual(after_checks["command"]["at"], "merge")
        self.assertNotIn("replay", after_checks["command"])
        self.assertIn("ci", after_checks)
        for name in ("verdict:redteam", "qa-handoff", "base-fresh"):
            self.assertEqual(before_checks[name], after_checks[name])

    def test_staging_source_suite_runs_only_at_merge_on_the_clean_pr_head(self):
        work, git = git_repo(self.home)
        head = git("rev-parse", "HEAD")
        self.project["tests"]["full"] = 'echo ran >> "$AF_TASK_DIR/runs" && test -f passes'
        self.project["ops"]["disk_min_free_gb"] = 0
        self.write_project()
        after = self.render(self.estimate("--qa-timing", "after-merge"))
        gate_file = {"repo": "o/r", "pr": 7, "checks": [self.checks(after)["command"]]}
        def check(revision=head, **phase):
            return gate.evaluate(pr(headRefOid=revision), gate_file, cwd=work, task_dir=self.home.root, **phase)

        counter = Path(self.home.root, "runs")
        self.assertEqual(check(before_ready=True)["checks"], [])
        self.assertFalse(counter.exists())
        self.assertEqual(check("a" * 40)["blocked"], ["command"])
        Path(work, "a.txt").write_text("different from the PR\n")
        self.assertEqual(check()["blocked"], ["command"])
        self.assertFalse(counter.exists())
        git("restore", "a.txt")
        self.assertEqual(check()["blocked"], ["command"])
        self.assertEqual(counter.read_text().splitlines(), ["ran"])
        Path(work, "passes").touch()  # an untracked file is not in the PR and could make the suite pass
        self.assertEqual(check()["blocked"], ["command"])
        self.assertEqual(counter.read_text().splitlines(), ["ran"])
        git("add", "passes")
        git("commit", "-qm", "add passing input")
        self.assertTrue(check(git("rev-parse", "HEAD"))["pass"])
        self.assertEqual(counter.read_text().splitlines(), ["ran", "ran"])

    def test_a_retargeted_pull_request_needs_triage_again(self):
        after = self.render(self.estimate("--qa-timing", "after-merge"))
        target = self.checks(after)["target"]
        self.assertEqual(target, {"check": "target", "base": "main"})
        g = {"repo": "o/r", "pr": 7, "checks": [target]}
        self.assertTrue(gate.evaluate(pr(), g)["pass"])  # still on main
        report = gate.evaluate(pr(baseRefName="release"), g)  # the staging-only route no longer holds
        self.assertEqual(report["blocked"], ["target"])
        self.assertIn("targets release, but the task was triaged and briefed for main", report["checks"][0]["evidence"])
        self.assertIn("target check 1 needs base", gate.validate_gate({"repo": "o/r", "checks": [{"check": "target"}]})[0])

    def test_plan_check_keeps_the_after_merge_route(self):
        after = self.render(self.estimate("--plan-check", "--qa-timing", "after-merge"))
        self.assertEqual(after["triage"]["mode"], "pane")
        self.assertEqual(after["qa"]["timing"], "after-merge")
        self.assertIn("plan-check", [s["id"] for s in after["work"]])

    def test_before_merge_can_start_qa_while_ci_runs_but_cannot_pass_ready(self):
        before = self.checks(self.render(self.estimate()))
        spec = {"repo": "o/r", "pr": 7, "checks": [before["ci"], before["command"]]}
        pending = pr(isDraft=True, statusCheckRollup=[{"name": "ci", "status": "IN_PROGRESS"}])
        self.assertTrue(gate.evaluate(pending, spec, before_qa=True)["pass"])
        self.assertIn("ci", gate.evaluate(pending, spec, before_ready=True)["blocked"])
        self.assertIn("ci", gate.evaluate(pending, spec)["blocked"])
        self.assertFalse(gate.check_ci(pr(statusCheckRollup=[]), before["ci"], {})[0])

    def test_new_risk_escalates_and_a_saved_premerge_route_cannot_be_lowered(self):
        triage = self.estimate("--qa-timing", "after-merge")
        after = self.render(triage)
        path = self.home.write("old-loop.json", after)
        self.project["ops"].pop("qa")
        self.write_project()  # --from-task still uses the saved project policy and full command
        raised = self.render(difficulty="high", previous=path)
        self.assertEqual(raised["qa"]["timing"], "before-merge")
        self.assertEqual(raised["triage"]["qa"]["timing"], "before-merge")
        self.assertEqual(self.checks(raised)["command"]["replay"], "qa")
        self.project["ops"]["qa"] = {"staging_environment": "dev-staging"}
        self.write_project()
        before = self.render(self.estimate())
        attempt = self.render(triage, previous=self.home.write("before.json", before))
        self.assertEqual(attempt["qa"]["timing"], "before-merge")
        self.assertEqual(self.render(triage, base="epic/7")["qa"]["timing"], "before-merge")

    def test_the_kinds_of_change_pick_the_checks_and_the_scenario_evidence(self):
        ui = self.render(self.estimate("--kind", "ui"))
        self.assertEqual(ui["triage"]["kinds"], ["ui"])
        self.assertEqual(self.checks(ui)["verdict:qa"]["scenario"], ["step-results", "screenshots"])
        self.assertNotIn("verdict:redteam", self.checks(ui))  # ui has no deep review below high
        both = self.render(self.estimate("--kind", "cli", "--kind", "identity"))
        self.assertEqual(self.checks(both)["verdict:qa"]["scenario"], ["step-results"])
        self.assertIn("verdict:redteam", self.checks(both))  # identity: attack surface from low
        self.assertNotIn("scenario", self.checks(dict(ui, trivial=True))["verdict:qa"])  # no scenario to run
        docs = self.render(self.estimate("--kind", "docs"))
        self.assertEqual([s["actor"] for s in docs["check"]], [])
        self.assertNotIn("verdict:qa", self.checks(docs))
        self.assertNotIn("replay", self.checks(docs)["command"])  # no QA to replay it: the gate runs the full test
        for bad in (["--kind", "video"], []):
            r = run("score.py", "estimate", "--project", "o/r", *bad, env=self.env)
            self.assertEqual(r.returncode, 2, bad)
            self.assertIn("--kind", r.stderr)
        self.assertEqual(run("score.py", "diff", "--kind", "ui", env=self.env).returncode, 2)

    def test_an_epic_child_leaves_the_deferred_stages_to_the_promotion(self):
        self.project["loop"] = {"epic": {"branch": "epic/*", "defer": ["deep-review", "user-scenario",
                                                                      "full-test"]}}
        self.write_project()
        triage = self.estimate()
        child = self.render(triage, base="epic/issue-7")
        self.assertEqual(child["deferred"], ["deep-review", "full-test", "user-scenario"])
        self.assertEqual(child["check"], [])
        self.assertIsNone(child["tests_full"])
        self.assertNotIn("tests_full_mode", child)
        names = self.checks(child)
        self.assertFalse({"verdict:qa", "verdict:redteam", "command"} & set(names), names)
        self.assertIn("verdict:pair", names)  # the build session's own review stays
        for base in ("main", "feature/epic/x"):
            task = self.render(triage, base=base)
            self.assertNotIn("deferred", task)
            self.assertEqual([s["actor"] for s in task["check"]], ["redteam", "qa"])
            self.assertEqual(self.checks(task)["command"]["replay"], "qa")
        self.project["loop"]["epic"]["defer"] = ["user-scenario"]  # QA waits; the gate runs the full test
        self.write_project()
        child = self.render(triage, base="epic/issue-7")
        self.assertEqual([s["actor"] for s in child["check"]], ["redteam"])
        self.assertNotIn("replay", self.checks(child)["command"])
        work = lambda *a: run("work.py", *a, "--project", "o/r")
        self.assertEqual(work("add", "--id", "p7", "--kind", "chore", "--promotes", "epic/issue-7",
                              "--defer", "none").returncode, 0)
        child = self.render(triage, base="epic/issue-7")  # this epic chose to defer nothing
        self.assertNotIn("deferred", child)
        self.assertEqual([s["actor"] for s in child["check"]], ["redteam", "qa"])
        self.assertEqual(work("defer", "--id", "p7", "--defer", "deep-review").returncode, 0)
        child = self.render(triage, base="epic/issue-7")
        self.assertEqual((child["deferred"], [s["actor"] for s in child["check"]]), (["deep-review"], ["qa"]))
        saved = self.home.write("saved.json", child)
        self.assertEqual(work("defer", "--id", "p7", "--defer", "none").returncode, 0)
        again = self.render(previous=saved, base="epic/issue-7")  # a started task keeps what it deferred
        self.assertEqual(again["deferred"], ["deep-review"])
        self.assertNotEqual(work("defer", "--id", "p7", "--defer", "review").returncode, 0)
        self.assertNotEqual(work("defer", "--id", "p7", "--defer", "none", "--defer", "full-test").returncode, 0)
        for bad in ({"branch": "epic/*", "defer": ["review"]}, {"branch": "", "defer": []},
                    {"branch": "epic/*"}, {"branch": "epic/*", "defer": ["full-test", "full-test"]}):
            self.assertTrue(any("loop: epic" in p for p in loop.validate_loop({"epic": bad})), bad)
        import score
        cfg = config.load()
        before = score.rules_version(cfg)
        cfg["loop"]["epic"] = {"branch": "epic/*", "defer": ["full-test"]}
        self.assertNotEqual(score.rules_version(cfg), before)

    def test_unconfigured_staging_does_not_remove_premerge_checks(self):
        self.project["ops"]["qa"] = {"default": "after-merge", "staging_environment": "dev-staging"}
        self.write_project()
        self.assertEqual(self.render(self.estimate())["qa"]["timing"], "before-merge")
        result = run("score.py", "estimate", "--project", "o/r", "--kind", "cli", "--qa-timing", "after-merge",
                     env={**self.env, "NO_STAGE": "1"})
        self.assertEqual(result.returncode, 2)
        self.assertIn("needs a successful deployment", result.stderr)
        self.project["ops"]["qa"] = {"default": "before-merge"}
        self.write_project()
        result = run("score.py", "estimate", "--project", "o/r", "--kind", "cli", "--qa-timing", "after-merge")
        self.assertEqual(result.returncode, 2)
        self.assertIn("qa.staging_environment", result.stderr)
        self.assertIn("verdict:qa", self.checks(self.render()))
        self.project["ops"].pop("qa")
        self.write_project()
        legacy = self.render()
        self.assertNotIn("qa", legacy)
        self.assertNotIn("qa-handoff", self.checks(legacy))
        self.assertIn("verdict:qa", self.checks(legacy))

    def test_final_gate_needs_a_test_handoff_for_the_live_head(self):
        spec = self.checks(self.render())["qa-handoff"]
        review = {"repo": "o/r", "pr": 7, "checks": [spec]}
        handoff = (f"## How to test\n\n- Head: `{HEAD}`\n- Steps: Start a run in Preview.\n"
                   "- Expected: The run completes.\n- Evidence: https://example.test/pr/7#manual\n")
        self.assertTrue(gate.evaluate(pr(body=handoff), review)["pass"])
        for body in ("", handoff.replace(HEAD, "a" * 40), handoff.replace("Start a run in Preview.", "<steps>"),
                     handoff.replace("https://example.test/pr/7#manual", "local log")):
            self.assertEqual(gate.evaluate(pr(body=body), review)["blocked"], ["qa-handoff"])
        trivial = handoff.replace("Start a run in Preview.", "Not applicable. Typo in docs.")
        trivial = trivial.replace("https://example.test/pr/7#manual", "None. Documentation only.")
        self.assertTrue(gate.check_qa_handoff(pr(body=trivial), {"trivial": True}, {})[0])

    def test_preview_applies_to_the_qa_scenario_and_keeps_the_full_command(self):
        task = self.render()
        where = str(Path(self.home.root) / "task")
        preview = ("https://preview.example.test", HEAD)
        text = loop.role_run(task, where, "test", None, HEAD, "/launch.py", preview)["text"]
        self.assertIn("https://preview.example.test", text)
        self.assertIn(HEAD, text)
        self.assertIn("--record-qa", text)
        with self.assertRaisesRegex(ValueError, "--qa-preview"):
            loop.role_run(task, where, "review", None, HEAD, "/launch.py", preview)
        with self.assertRaisesRegex(ValueError, "SHA must match"):
            loop.role_run(task, where, "test", None, HEAD, "/launch.py", (preview[0], "a" * 40))

    def test_after_merge_default_requires_a_staging_environment(self):
        cfg = config.load("o/r")
        self.assertEqual(config.validate(cfg, project=True), [])
        cfg["ops"]["qa"] = {"default": "after-merge"}
        self.assertIn("project: after-merge QA needs ops.qa.staging_environment", config.validate(cfg, project=True))

    def test_inline_opt_in_cannot_skip_the_before_merge_tester(self):
        cfg = config.load("o/r")
        cfg["tests"]["full_mode"] = "inline"
        cfg["loop"]["check"] = [step for step in cfg["loop"]["check"] if step["actor"] != "qa"]
        self.assertIn("project: ops.qa needs one prompt QA step for every task variant",
                      config.validate(cfg, project=True))

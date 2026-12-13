import json
import os
from pathlib import Path
import unittest

from helpers import TempHome, run

import config
import gate
import loop


class Triage(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.issue = self.home.write("bin/gh", "#!/bin/sh\n[ \"$FAIL_ISSUE\" = 1 ] && exit 1\nprintf '%s\\n' \"$ISSUE\"\n")
        Path(self.issue).chmod(0o755)
        self.checkout = self.home.write("repo/.claude/skills/graph-skill/SKILL.md",
                                        "---\nname: graph-skill\ndescription: Plan work dependencies.\n---\n")
        self.home.write("state/agent-foreman/projects/o-r/project.json", {
            "repo": "o/r", "machines": {"local": str(Path(self.checkout).parents[3])},
            "loop": {"work": [{"id": "implementation-graph", "skills": ["graph-skill"]}]},
        })

    def estimate(self, *labels, extra=(), fail=False):
        return run("score.py", "estimate", "--project", "o/r", "--issue", "1228", "--kind", "cli", "--paths", "app.py", *extra,
                   env={"PATH": str(Path(self.issue).parent) + os.pathsep + os.environ["PATH"],
                        "ISSUE": json.dumps({"title": "A task", "labels": [{"name": l} for l in labels]}),
                        "FAIL_ISSUE": "1" if fail else "0"})

    def rendered(self, estimate, *options):
        self.assertEqual(estimate.returncode, 0, estimate.stderr)
        data = json.loads(estimate.stdout)
        policy = self.home.write("task/triage.json", data)
        rendered = run("loop.py", "render", "--project", "o/r", "--task", "1228", "--machine", "local",
                       "--difficulty", data["difficulty"], "--base", "main", "--triage", policy, "--json", *options)
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        return json.loads(rendered.stdout)

    def test_issue_labels_carry_importance_and_choose_approval_even_with_bug_flag(self):
        task_loop = self.rendered(self.estimate("P3", "Priority: Critical", "database", extra=("--bug",)))
        route = task_loop["triage"]
        self.assertEqual((route["importance"], route["mode"], task_loop["difficulty"]), ("critical", "pane", "high"))
        self.assertIn("issue label: database", route["approval_reasons"])
        self.assertEqual([s["id"] for s in task_loop["work"]][:3], ["plan", "plan-check", "build"])
        self.assertEqual(self.estimate("p1", extra=("--bug",), fail=True).returncode, 1)
        safe = self.rendered(self.estimate("enhancement"))
        self.assertEqual(safe["triage"]["title"], "A task")
        self.assertEqual({s["label"] for s in safe["work"]}, {"#1228 A task"})  # the tab name; the stage goes apart
        self.assertEqual((safe["triage"]["importance"], safe["triage"]["mode"]), ("normal", "prompt"))
        self.assertEqual(safe["work"][0]["next"], {"done": "build"})

    def test_a_triage_applies_only_to_its_own_issue(self):
        """Issue 8's prompt-mode triage cannot brief issue 1228, a database change that needs a plan review."""
        estimate = self.estimate("database")
        self.assertEqual(estimate.returncode, 0, estimate.stderr)
        data = json.loads(estimate.stdout)
        self.assertEqual((data["triage"]["repo"], data["triage"]["issue"]), ("o/r", 1228))

        def render(triage, task="1228", project="o/r"):
            path = self.home.write("task/other.json", triage)
            return run("loop.py", "render", "--project", project, "--task", task, "--machine", "local",
                       "--difficulty", "high", "--base", "main", "--triage", path, "--json")

        route = data["triage"]
        for wrong, words in (({**route, "issue": 8}, "is for o/r issue 8, not o/r issue 1228"),
                             ({**route, "repo": "other/r"}, "is for other/r issue 1228, not o/r issue 1228"),
                             ({**route, "issue": None}, "is for o/r issue None, not o/r issue 1228"),
                             ({k: v for k, v in route.items() if k != "repo"}, "names no repository")):
            result = render({**data, "triage": wrong})
            self.assertEqual(result.returncode, 2, wrong)
            self.assertIn(words, result.stderr)
            self.assertIn("run score.py estimate --project o/r --issue 1228 again", result.stderr)
        self.assertEqual(render(data).returncode, 0)
        chore = run("loop.py", "render", "--project", "o/r", "--task", "cleanup", "--machine", "local",
                    "--difficulty", "mid", "--base", "main", "--chore", "--json")
        self.assertEqual(chore.returncode, 0, chore.stderr)  # work with no issue has no triage to bind

    def test_requested_plan_pause_keeps_the_docs_workflow_and_merge_authority(self):
        estimate = self.estimate(extra=("--paths", "README.md", "--plan-check"))
        task = self.rendered(estimate, "--trivial")
        self.assertEqual((task["difficulty"], task["trivial"], task["triage"]["mode"]), ("low", True, "pane"))
        self.assertFalse(json.loads(estimate.stdout)["person_approves_merge"])
        self.assertEqual([step["id"] for step in task["work"]], ["plan", "plan-check", "build", "verify", "finalize"])
        self.assertEqual(gate.planning_problems({}, task["triage"], [{"event": "end", "step": "plan", "round": 1}]),
                         ["complete plan-check for the current plan before implementation"])
        risk = self.estimate(extra=("--paths", "README.md", "--approval-reason", "production database change"))
        escalated = self.rendered(risk, "--trivial")
        self.assertEqual((escalated["difficulty"], escalated["trivial"]), ("high", False))
        self.assertTrue(json.loads(risk.stdout)["person_approves_merge"])

    def test_rebrief_drops_trivial_unless_repeated_and_preserves_saved_workflow(self):
        initial = self.rendered(self.estimate(extra=("--paths", "README.md")), "--trivial")
        saved = self.home.write("task/loop.json", initial)
        args = ("loop.py", "render", "--project", "o/r", "--task", "1228", "--from-task", saved,
                "--difficulty", "mid", "--json")
        policy = self.home.write("task/updated.json", json.loads(self.estimate().stdout))
        result = run(*args, "--trivial", "--triage", policy)
        self.assertEqual(result.returncode, 2)
        self.assertIn("trivial candidate", result.stderr)
        for extra in (("--triage", policy), ()):
            result = run(*args, *extra)
            self.assertEqual(result.returncode, 0, result.stderr)
            revised = json.loads(result.stdout)
            self.assertFalse(revised["trivial"])
            self.assertIn("review", [s["id"] for s in revised["work"]])
            self.assertEqual(revised["workflow"]["loop"], initial["workflow"]["loop"])
        self.home.write("task/loop.json", revised)
        result = run(*args, "--trivial")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--trivial cannot return", result.stderr)

    def test_rebrief_cannot_downgrade_an_existing_high_risk_approval(self):
        initial = self.rendered(self.estimate("database"))
        saved = self.home.write("task/loop.json", initial)
        result = run("loop.py", "render", "--project", "o/r", "--task", "1228", "--from-task", saved,
                     "--difficulty", "mid", "--json")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("difficulty", result.stderr)

    def test_complex_prompt_task_uses_bound_graph_skill_and_requires_graph_before_build(self):
        task_loop = self.rendered(self.estimate("p2", extra=("--lines", "600")))
        self.assertEqual((task_loop["triage"]["mode"], task_loop["triage"]["dag_required"]), ("prompt", True))
        self.assertEqual(task_loop["work"][1]["skills"], ["graph-skill"])
        snapshot = self.home.write("task/loop.json", task_loop)
        self.home.write("task/plan.md", "## Work breakdown\n\n| ID | Test | Status | Commit |\n"
                        "| --- | --- | --- | --- |\n| W1 | tests | todo | |\n| W2 | tests | todo | |\n")
        self.home.write("task/scenario.md", "### 1 · Submit the change\n\n**Expect**\n\n```expect\nlisted\n```\n\n"
                        "**Do**\n\n```bash\nsubmit\n```\n")
        status_path = str(Path(snapshot).with_name("status.jsonl"))

        def note(stage, step, event, *args):
            return run("status.py", "note", "--stage", stage, "--step", step, "--event", event, *args,
                       env={"AF_STATUS_FILE": status_path})

        self.assertEqual(note("plan", "plan", "end", "--outcome", "done", "--done", "plan.md").returncode, 0)
        self.assertIn("complete implementation-graph", note("build", "build", "start").stderr)
        graph = [{"id": "W1", "depends_on": []}, {"id": "W2", "depends_on": ["W1"]}]
        self.home.write("task/implementation-graph.json", graph)
        self.assertEqual(note("plan", "implementation-graph", "end", "--outcome", "done",
                              "--done", "implementation-graph.json").returncode, 0)
        self.assertEqual(note("build", "build", "start").returncode, 0)
        graph[0]["depends_on"] = ["W2"]
        self.home.write("task/implementation-graph.json", graph)
        self.assertIn("has a cycle", note("build", "build", "start").stderr)
        spec = next(check for check in gate.template(task_loop)["checks"] if check["check"] == "steps")
        self.assertEqual(spec["triage"], {"mode": "prompt", "dag_required": True})

    def test_rebrief_keeps_the_graph_and_upgrades_to_a_pane(self):
        task_loop = self.rendered(self.estimate("p2", extra=("--complex",)))
        snapshot = self.home.write("task/loop.json", task_loop)
        rendered = run("loop.py", "render", "--project", "o/r", "--task", "1228", "--from-task", snapshot,
                       "--difficulty", "high", "--json")
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        revised = json.loads(rendered.stdout)
        self.assertEqual((revised["triage"]["mode"], revised["triage"]["dag_required"]), ("pane", True))
        self.assertEqual([s["id"] for s in revised["work"]][:4], ["plan", "implementation-graph", "plan-check", "build"])

    def test_another_workflow_outcome_cannot_bypass_the_required_graph(self):
        cfg = config.standard()["loop"]
        cfg["work"][0]["next"]["bypass"] = "build"
        steps = loop.plan(cfg, "mid", complex_task=True)
        with self.assertRaisesRegex(ValueError, "reaches build before implementation-graph"):
            loop.check_plan_route(steps, {"dag_required": True, "mode": "prompt"})

    def test_required_graph_cannot_be_unreachable_or_follow_build_inside_plan(self):
        for target, error in (("stop", "success path skips"), ("build", "reaches build before")):
            cfg = config.standard()["loop"]
            tentative = loop.plan(cfg, "mid", complex_task=True)
            tentative[0]["next"] = {"done": target}
            next(step for step in tentative if step["id"] == "build")["stage"] = "plan"
            with self.assertRaisesRegex(ValueError, error):
                loop.check_plan_route(tentative, {"dag_required": True, "mode": "prompt"})

    def test_a_project_with_interactive_launch_permissions_keeps_the_pane(self):
        self.home.write("config/agent-foreman/config.json", {"launch": {"permission": "default"}})
        estimate = self.estimate("p2")
        task_loop = self.rendered(estimate)
        self.assertEqual((task_loop["triage"]["mode"], task_loop["difficulty"]), ("pane", "mid"))
        self.assertFalse(json.loads(estimate.stdout)["person_approves_merge"])
        self.assertIn("require a pane", task_loop["triage"]["approval_reasons"][0])

    def test_pane_plan_check_must_approve_the_latest_plan(self):
        ctx = {"task_dir": self.home.root}
        route = {"mode": "pane", "dag_required": False}
        first = {"step": "plan", "event": "end", "round": 1}
        approval = {"step": "plan-check", "event": "end", "round": 1, "outcome": "go"}
        self.assertEqual(gate.planning_problems(ctx, route, [first, approval]), [])
        self.assertTrue(gate.planning_problems(ctx, route, [first, {**approval, "outcome": "back"}]))
        self.assertTrue(gate.planning_problems(ctx, route, [first, approval, {**first, "round": 2}]))

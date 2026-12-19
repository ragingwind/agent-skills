import copy
import json
import os
import re
import shutil
import subprocess
import unittest
from unittest import mock

from helpers import SCRIPTS, TempHome, run, task_loop

import config
import loop

WORK = ["plan", "plan-check", "build", "verify", "review", "simplify", "fix", "recheck", "finalize"]
STAGES = ["plan", "build", "verify", "review", "finalize"]
CHECK = ["redteam-review", "test"]


def stage(id, actor="lead", nxt=None, **kw):
    s = {"id": id, "actor": actor, "does": f"do {id}", "skills": [], "next": nxt or {"done": "stop"}}
    s.update(kw)
    return s


class Validate(unittest.TestCase):
    def test_standard_loops_are_valid(self):
        std = config.standard()["loop"]
        self.assertEqual(loop.validate_loop(std), [])
        self.assertEqual(loop.step_ids(std), ["plan", "implementation-graph", *WORK[1:]])
        self.assertEqual(loop.stage_ids(std), STAGES)
        self.assertEqual(loop.step_ids(std, "check"), CHECK)
        self.assertEqual(loop.stage_ids(std, "check"), ["test"])
        self.assertEqual(loop.stage_ids(std, "manage"), loop.step_ids(std, "manage"))

    def test_defaults_have_no_skill_bindings(self):
        std = config.standard()["loop"]
        used = {n for w in loop.LOOPS for s in std.get(w, []) for n in s.get("skills", [])}
        self.assertEqual(used, set())
        self.assertEqual(std["work"][0]["records"], ["work-breakdown", "scenario-plan"])

    def test_check_steps_may_send_the_task_back_to_a_work_step(self):
        base = {"roles": {"r": {"mode": "prompt"}}, "prompts": {}, "work": [stage("build")]}
        ok = dict(base, check=[stage("x", actor="r", nxt={"changes": "build", "pass": "stop"})])
        self.assertEqual(loop.validate_loop(ok), [])
        bad = dict(base, check=[stage("x", actor="r", nxt={"changes": "nowhere"})])
        self.assertIn("goes to 'nowhere'", "\n".join(loop.validate_loop(bad)))
        back = dict(base, work=[stage("a", nxt={"done": "x"})], check=[stage("x", actor="r")])
        self.assertIn("goes to 'x'", "\n".join(loop.validate_loop(back)))  # a work step cannot jump into the check loop

    def test_stage_problems(self):
        base = {"roles": {}, "prompts": {}}
        apart = dict(base, work=[stage("a", stage="s1", nxt={"done": "b"}), stage("b", stage="s2", nxt={"done": "c"}),
                                 stage("c", stage="s1")])
        self.assertIn("loop: work stage s1: its steps must come one after another", loop.validate_loop(apart))
        clash = dict(base, work=[stage("a", stage="b", nxt={"done": "b"}), stage("b", stage="s2")])
        self.assertIn("loop: work stage b has the name of step b, which is in stage s2", loop.validate_loop(clash))
        own = dict(base, work=[stage("a", stage="a", nxt={"done": "b"}), stage("b")])
        self.assertEqual(loop.validate_loop(own), [])
        bad = dict(base, work=[stage("a", stage="no spaces")])
        self.assertTrue(any("stage must be a name" in p for p in loop.validate_loop(bad)))

    def test_success_path_must_reach_stop(self):
        base = {"roles": {"r": {"mode": "prompt"}}, "prompts": {}}
        loops = dict(base, work=[stage("a", nxt={"done": "b"}), stage("b", nxt={"fail": "a", "done": "a"})])
        self.assertIn("loop: work: the success path from a (each step's last outcome) does not reach stop",
                      loop.validate_loop(loops))
        back = dict(base, work=[stage("a")], check=[stage("x", actor="r", nxt={"pass": "a"})])
        self.assertIn("loop: check: the success path from x (each step's last outcome) does not reach stop",
                      loop.validate_loop(back))
        self.assertEqual(loop.success_problems(config.standard()["loop"]), [])

    def test_verdict_words_are_outcomes(self):
        """What a judging role may answer is an outcome of each step it runs,
        and its passing verdict is the step's success path."""
        std = config.standard()["loop"]
        for which in ("work", "check"):
            for s in std[which]:
                role = std["roles"].get(s["actor"])
                if not role:
                    continue
                words = set(re.findall(r"`Verdict: (\w+)`", std["prompts"][role["prompt"]]))
                if s["id"] == "review":  # the first pair review goes on to simplify whatever it says
                    self.assertEqual(list(s["next"]), ["done"])
                    continue
                self.assertEqual(set(s["next"]) & words, words, s["id"])
                self.assertEqual(list(s["next"])[-1], role["accept"][0], s["id"])

    def test_problems(self):
        bad = {"roles": {"lead": {"mode": "tab"}, "r": {"mode": "prompt", "prompt": "none", "deny_tools": ["Edit"]},
                         "q": {"mode": "prompt", "no_edit": "yes"}},
               "prompts": {"x": " "},
               "work": [stage("a", nxt={"done": "nowhere"}), stage("a", actor="ghost"),
                        stage("b", run={"huge": "always", "mid": "if-user-visible"}),
                        {"id": "c", "actor": "lead", "does": "", "skills": "x", "next": {}}]}
        p = "\n".join(loop.validate_loop(bad))
        for words in ("prompt x is empty", "role name 'lead' is not allowed", "mode must be one of",
                      "prompt 'none' does not exist", "role r: deny_tools is replaced by no_edit",
                      "role q: no_edit must be true or false", "goes to 'nowhere'",
                      "step a appears twice", "actor 'ghost'", "names 'huge'", "run for mid",
                      "says nothing", "skills must be a list", "next must name"):
            self.assertIn(words, p)


class Plan(unittest.TestCase):
    def setUp(self):
        self.loop = config.standard()["loop"]

    def ids(self, difficulty, trivial=False, which="work"):
        return [s["id"] for s in loop.plan(self.loop, difficulty, trivial, which)]

    def test_every_difficulty_runs_the_whole_build_session(self):
        for level in loop.LEVELS:  # the foreman checks the plan before build at high only
            self.assertEqual(self.ids(level), WORK if level == "high" else [s for s in WORK if s != "plan-check"])
            self.assertEqual(self.ids(level, which="check"), CHECK)
        plan = {s["id"]: s for s in loop.plan(self.loop, "mid")}["plan"]
        self.assertEqual(plan["next"], {"done": "build"})  # past the skipped check
        high = {s["id"]: s for s in loop.plan(self.loop, "high")}
        self.assertEqual((high["plan"]["next"], high["plan-check"]["actor"], high["plan-check"]["next"]),
                         ({"done": "plan-check"}, "foreman", {"back": "plan", "go": "build"}))

    def test_trivial_task_skips_the_review_stage(self):
        trivial = {s["id"]: s for s in loop.plan(self.loop, "mid", trivial=True)}
        self.assertEqual(list(trivial), ["plan", "build", "verify", "finalize"])
        self.assertEqual(trivial["verify"]["next"], {"fail": "build", "done": "finalize"})
        self.assertEqual(self.ids("mid", True, "check"), CHECK)  # QA always runs

    def test_review_stage_repeats_and_check_goes_back_to_work(self):
        mid = {s["id"]: s for s in loop.plan(self.loop, "mid")}
        self.assertEqual(mid["recheck"]["next"], {"changes": "fix", "approved": "finalize"})
        steps = loop.plan(self.loop, "mid")
        self.assertTrue(loop.has_rounds(steps, "review"))
        self.assertFalse(loop.has_rounds(steps, "plan"))
        check = {s["id"]: s for s in loop.plan(self.loop, "mid", which="check")}
        self.assertEqual(check["test"]["next"], {"fail": "build", "script": "verify", "pass": "stop"})

    def test_steps_carry_their_stage_and_an_empty_stage_drops(self):
        self.assertEqual([(s["stage"], s["id"]) for s in loop.plan(self.loop, "mid")][3:5],
                         [("review", "review"), ("review", "simplify")])
        l = {"roles": {}, "prompts": {}, "work": [stage("a", stage="s1", nxt={"done": "b"}),
                                                    stage("b", stage="s2", nxt={"done": "c"}, run={"low": "never"}),
                                                    stage("c", stage="s3")]}
        self.assertEqual([s["stage"] for s in loop.plan(l, "low")], ["s1", "s3"])

    def test_chained_skips(self):
        l = {"roles": {}, "prompts": {}, "work": [stage("a", nxt={"done": "b"}), stage("b", nxt={"done": "c"}, run={"low": "never"}),
                                                    stage("c", nxt={"done": "d"}, run={"low": "never"}), stage("d")]}
        self.assertEqual([(s["id"], s["next"]["done"]) for s in loop.plan(l, "low")], [("a", "d"), ("d", "stop")])


class Skills(unittest.TestCase):
    LOCAL = {"local-skills:tidy": "/a", "pstack:how": "/b", "x:how": "/c", "scenario": "/d"}

    def test_project_first(self):
        self.assertEqual(loop.resolve_skill("scenario", ["scenario"], self.LOCAL), ("project", "scenario"))
        self.assertEqual(loop.resolve_skill("tidy", [], self.LOCAL), ("bundle", "local-skills:tidy"))
        self.assertEqual(loop.resolve_skill("local-skills:tidy", ["tidy"], self.LOCAL), ("bundle", "local-skills:tidy"))

    def test_ambiguous_and_missing(self):
        self.assertEqual(loop.resolve_skill("how", [], self.LOCAL)[0], "missing")
        self.assertIn("pstack:how", loop.resolve_skill("how", [], self.LOCAL)[1])
        self.assertEqual(loop.resolve_skill("ghost", [], self.LOCAL)[0], "missing")

    def test_a_qualified_name_takes_only_its_plugin(self):
        self.assertEqual(loop.resolve_skill("pstack:how", [], self.LOCAL), ("bundle", "pstack:how"))
        self.assertEqual(loop.resolve_skill("flowkit:tidy", [], self.LOCAL),
                         ("missing", "flowkit:tidy is neither a project skill there nor a skill on this machine"))
        self.assertEqual(loop.resolve_skill("flowkit:scenario", ["scenario"], self.LOCAL)[0], "missing")

    def test_a_plugin_dir_skill_goes_with_its_plugin(self):
        local = {**self.LOCAL, "flow:impl": "/p/skills/impl", "flow:pr": "/p/skills/pr"}
        self.assertEqual(loop.resolve_skill("impl", [], local, whole={"flow"}), ("plugin", "flow:impl"))
        self.assertEqual(loop.resolve_skill("impl", [], local), ("bundle", "flow:impl"))  # not loaded whole: copied
        self.assertEqual(loop.resolve_skill("impl", ["impl"], local, whole={"flow"}), ("project", "impl"))
        self.assertEqual(loop.resolve_skill("tidy", [], local, whole={"flow"}), ("bundle", "local-skills:tidy"))
        resolved = loop.resolve_all({"work": [{"skills": ["pr", "impl"]}]}, [], local,
                                    whole={"flow"})
        self.assertEqual(resolved, {"pr": ("plugin", "flow:pr"), "impl": ("plugin", "flow:impl")})
        name = lambda src, v: v if src in ("project", "plugin") else "foreman-kit:" + v
        self.assertEqual(loop.shown_skills({"skills": ["pr", "impl"]}, resolved, name), ["flow:pr", "flow:impl"])

    def test_project_skill_names_local(self):
        home = TempHome()
        try:
            home.write("repo/.claude/skills/scenario/SKILL.md", "x")
            home.write("repo/.claude/skills/notes/README.md", "x")
            self.assertEqual(loop.project_skill_names("local", os.path.join(home.root, "repo")), ["scenario"])
            home.write("repo/.claude/commands/impl.md", "x")  # a project command is called by its name too
            home.write("repo/.claude/commands/notes.txt", "x")
            home.write("repo/.claude/commands/scenario.md", "x")
            self.assertEqual(loop.project_skill_names("local", os.path.join(home.root, "repo")), ["impl", "scenario"])
            self.assertEqual(loop.project_skill_names("local", os.path.join(home.root, "none")), [])
        finally:
            home.close()

    def test_project_skill_names_includes_codex(self):
        home = TempHome()
        self.addCleanup(home.close)
        home.write("repo/.agents/skills/native/SKILL.md", "---\nname: native\n---\n")
        self.assertEqual(loop.project_skill_names("local", os.path.join(home.root, "repo")), ["native"])

    def test_project_skill_names_remote_under_a_zsh_login_shell(self):
        zsh = shutil.which("zsh")
        if not zsh:
            self.skipTest("no zsh here")
        home = TempHome()
        try:
            home.write("repo/.claude/skills/scenario/SKILL.md", "x")  # skills, and no commands folder
            home.write("other/.claude/commands/my cmd.md", "x")  # commands only, a name with a space
            real = subprocess.run

            def over_ssh(argv, **kw):  # a login shell that is zsh, where a glob with no match is an error
                return real([zsh, "-c", argv[-1]], env={**os.environ, "HOME": home.root}, **kw)

            with mock.patch.object(loop.subprocess, "run", over_ssh):
                self.assertEqual(loop.project_skill_names("m", "~/repo", {"m": {"target": "host"}}), ["scenario"])
                self.assertEqual(loop.project_skill_names("m", "~/other", {"m": {"target": "host"}}), ["my cmd"])
        finally:
            home.close()

    def test_project_skill_names_remote_expands_home(self):
        home = TempHome()
        try:
            home.write("repo/.claude/skills/scenario/SKILL.md", "x")
            home.write("a b/.claude/skills/notes/SKILL.md", "x")
            home.write("a b/.claude/commands/impl.md", "x")
            home.write("a b/.claude/commands/notes.md", "x")
            home.write("native repo/.agents/skills/native/SKILL.md", "x")
            home.write("native repo/.agents/skills/agent-foreman/SKILL.md", "x")
            home.write("native repo/.agents/skills/empty/README.md", "x")
            real = subprocess.run

            def over_ssh(argv, **kw):  # the remote shell, played by sh with HOME at the temporary folder
                return real(["sh", "-c", argv[-1]], env={**os.environ, "HOME": home.root}, **kw)

            saved = {"m": {"target": "host"}}
            with mock.patch.object(loop.subprocess, "run", over_ssh):
                for path, want in [("~/repo", ["scenario"]), ("~/a b", ["impl", "notes"]),
                                   (os.path.join(home.root, "repo"), ["scenario"]), ("~/none", [])]:
                    self.assertEqual(loop.project_skill_names("m", path, saved), want, path)
                self.assertEqual(loop.project_skill_names("m", "~/native repo", saved), ["native"])
        finally:
            home.close()


def kit_name(src, v):
    return v if src == "project" else "foreman-kit:" + v.split(":")[-1]


def triaged(title):
    return {"repo": "o/r", "issue": 634, "title": title, "labels": [], "importance": "normal", "mode": "prompt",
            "approval_reasons": [], "dag_required": False, "dag_reasons": []}


class Render(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.cfg = copy.deepcopy(config.load("o/r"))
        self.resolved = {"tidy": ("bundle", "local-skills:tidy")}
        next(s for s in self.cfg["loop"]["work"] if s["id"] == "simplify")["skills"] = ["tidy"]
        self.profiles = {"pair": ["sonnet", "opus"], "redteam": ["opus", "sonnet"], "qa": ["opus"]}

    def tearDown(self):
        self.home.close()

    def render(self, difficulty, trivial=False, which="work", profiles=None):
        return loop.render(self.cfg, "634", difficulty, trivial, self.resolved, profiles or self.profiles, kit_name,
                           which)

    def test_mid_task(self):
        self.cfg["triage"] = triaged("Fix the login redirect")
        out = self.render("mid")
        self.assertIn("| 1 | plan | `#634 Fix the login redirect` | plan | lead |", out)
        self.assertIn("| - | done → build (build) |", out)
        self.assertIn("| 4 | review | `#634 Fix the login redirect` | review | pair |", out)
        self.assertIn("| foreman-kit:tidy | done → fix |", out)
        self.assertIn("changes → fix; approved → finalize (finalize)", out)
        self.assertIn("| pair | prompt | sonnet | opus |", out)
        self.assertIn("`loop.py prompt --step <step>`", out)
        self.assertNotIn("Missing skills", out)

    def test_trivial_task(self):
        out = self.render("mid", trivial=True)
        self.assertIn("(difficulty mid, trivial)", out)
        self.assertNotIn("| recheck |", out)
        self.assertIn("done → finalize (finalize)", out)
        self.assertNotIn("| pair |", out)

    def test_check_loop_for_the_foreman(self):
        out = self.render("high", which="check")
        self.assertIn("# Verification session for 634", out)
        self.assertIn("| 1 | test | - | redteam-review | redteam |", out)  # no issue: the tab keeps its name
        self.assertIn("| 2 |  |  | test | qa |", out)
        self.assertIn("changes → build (build session); approved → stop", out)
        self.assertIn("script → verify (build session)", out)
        self.assertIn("| qa | prompt | opus |", out)

    def test_a_missing_skill_keeps_the_step_prompt_and_records(self):
        self.cfg["loop"]["work"][-1]["skills"] = ["pr-gone"]
        self.cfg["loop"]["work"][-1]["does"] = "Use the release checklist before opening the draft."
        self.resolved["pr-gone"] = ("missing", "pr-gone is neither a project skill there nor a skill on this machine")
        data = loop.as_data(self.cfg, "634", "mid", False, self.resolved, kit_name, "o/r", "main", "sonnet",
                            self.profiles)
        finalize = next(s for s in data["work"] if s["id"] == "finalize")
        self.assertEqual((finalize["skills"], finalize["records"]), ([], ["handoff"]))
        out = self.render("mid")
        self.assertIn("Use the release checklist before opening the draft.", out)
        self.assertIn("- pr-gone is neither a project skill", out)  # still named as missing

    def test_as_data_carries_the_project_gate_and_the_contracts(self):
        self.cfg["gate"] = [{"check": "command", "name": "pr-body", "run": "x"}]
        data = loop.as_data(self.cfg, "634", "mid", False, self.resolved, kit_name, "o/r", "main", "sonnet",
                            self.profiles)
        self.assertEqual(data["gate"], [{"check": "command", "name": "pr-body", "run": "x"}])
        simplify = next(s for s in data["work"] if s["id"] == "simplify")
        self.assertEqual(simplify["skills"], ["foreman-kit:tidy"])
        del self.cfg["gate"]
        self.assertEqual(loop.as_data(self.cfg, "634", "mid", False, self.resolved, kit_name, "o/r", "main", "sonnet",
                                      self.profiles)["gate"], [])

    def test_an_issue_names_the_tab_with_its_title_cut_at_40_characters(self):
        self.assertEqual(loop.issue_label({"issue": 634, "title": "Fix  the\nlogin redirect"}), "#634 Fix the login redirect")
        long = loop.issue_label({"issue": 7, "title": "a" * 39 + " bcdef"})
        self.assertEqual(long, "#7 " + "a" * 39 + "…")
        self.assertEqual(loop.issue_label({"issue": 7, "title": ""}), "")
        self.assertEqual(loop.issue_label(None), "")
        self.cfg["triage"] = triaged("Fix the login redirect")
        self.cfg["labels"] = {"default": "{issue} {stage}", "events": {}}
        data = loop.as_data(self.cfg, "634", "mid", False, self.resolved, kit_name, "o/r", "main", "sonnet",
                            self.profiles)
        self.assertEqual(next(s for s in data["work"] if s["id"] == "recheck")["label"],
                         "#634 Fix the login redirect review <N>")

    def test_as_data(self):
        data = loop.as_data(self.cfg, "634", "mid", False, self.resolved, kit_name, "o/r", "main", "sonnet",
                            self.profiles)
        self.assertEqual([s["id"] for s in data["work"]], [s for s in WORK if s != "plan-check"])  # high only
        self.assertEqual([s["id"] for s in data["check"]], CHECK)
        self.assertEqual((data["repo"], data["base"], data["lead_profile"], data["max_lines"]), ("o/r", "main", "sonnet", 400))
        recheck = next(s for s in data["work"] if s["id"] == "recheck")
        self.assertEqual((recheck["stage"], recheck["label"], recheck["actor"], recheck["skills"], recheck["next"]),
                         ("review", "", "pair", [],
                          {"changes": "fix", "approved": "finalize"}))
        self.assertTrue(all(s["does"] for s in data["work"] + data["check"]))
        self.assertEqual(set(data["roles"]), {"pair", "redteam", "qa"})
        self.assertEqual((data["roles"]["qa"]["accept"], data["roles"]["qa"]["profiles"]), (["pass"], ["opus"]))
        self.assertIn("<full test command>", data["roles"]["qa"]["prompt"])
        trivial = loop.as_data(self.cfg, "634", "mid", True, self.resolved, kit_name, "o/r", "main", "sonnet",
                               self.profiles)
        self.assertEqual([s["id"] for s in trivial["work"]], ["plan", "build", "verify", "finalize"])
        self.assertEqual(next(s for s in trivial["work"] if s["id"] == "verify")["next"]["done"], "finalize")
        self.assertEqual(set(trivial["roles"]), {"redteam", "qa"})


class Cli(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()

    def tearDown(self):
        self.home.close()

    def test_show_and_bad_arguments(self):
        r = run("loop.py", "show")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("| review | recheck | pair |", r.stdout)
        self.assertIn("if-not-trivial | if-not-trivial | if-not-trivial", r.stdout)
        import config
        for s in config.standard()["loop"]["work"]:
            self.assertIn(s["does"].replace("|", r"\|"), r.stdout)
        r = run("loop.py", "show", "--loop", "check")
        self.assertIn("| test | test | qa |", r.stdout)
        self.assertEqual(run("loop.py", "render").returncode, 2)
        self.assertEqual(run("loop.py", "show", "--project", "bad").returncode, 2)

    def test_render_local_machine(self):
        repo = os.path.join(self.home.root, "repo")
        self.home.write("repo/.claude/skills/scenario/SKILL.md", "x")
        self.home.write("state/agent-foreman/projects/o-r/project.json",
                        {"repo": "o/r", "machines": {"local": repo}, "skills": {"cross-check": "scenario"},
                         "loop": {"work": [{"id": "build", "does": "Run make focused | tee report.txt."}]}})
        r = run("loop.py", "render", "--project", "o/r", "--task", "9", "--difficulty", "high", "--machine", "local")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("| scenario |", r.stdout)
        self.assertIn(r"Run make focused \| tee report.txt.", r.stdout)
        self.assertIn("| pair | prompt | sonnet | - |", r.stdout)  # high: never the lead's opus
        self.assertNotIn("opus |", r.stdout.split("| Role |")[1])
        r = run("loop.py", "render", "--project", "o/r", "--task", "9", "--difficulty", "high", "--machine", "local",
                "--lead", "sonnet")  # the lead fell back to sonnet
        self.assertIn("| pair | prompt | opus | - |", r.stdout)
        args = ["loop.py", "render", "--project", "o/r", "--task", "9", "--difficulty", "low", "--machine", "local",
                "--json"]
        self.assertEqual(run(*args).returncode, 2)  # needs --base
        data = json.loads(run(*args, "--base", "main", "--trivial", "--chore").stdout)
        self.assertEqual(([s["id"] for s in data["check"]], data["trivial"], data["base"], data["lead_profile"]),
                         (CHECK, True, "main", "haiku"))
        plan, build = data["work"][:2]
        self.assertEqual((plan["skills"], plan["records"]), (["scenario"], ["work-breakdown", "scenario-plan"]))
        self.assertEqual((build["skills"], build["does"], build["records"]),
                         ([], "Run make focused | tee report.txt.", ["commits"]))
        self.assertEqual(run(*args, "--base", "main", "--lead", "ghost").returncode, 2)
        r = run("loop.py", "render", "--project", "o/r", "--task", "9", "--difficulty", "low", "--machine", "ghost")
        self.assertEqual(r.returncode, 3)

    def test_rebrief_uses_saved_prompts_for_newly_enabled_steps(self):
        project = "state/agent-foreman/projects/o-r/project.json"
        repo_path = os.path.join(self.home.root, "repo")
        os.makedirs(repo_path)
        settings = {"repo": "o/r", "machines": {"local": repo_path}, "loop": {"work": [
            {"id": "plan-check", "does": "Check the approved release conditions."}]}}
        self.home.write(project, settings)
        args = ["loop.py", "render", "--project", "o/r", "--task", "9", "--machine", "local", "--json"]
        r = run(*args, "--difficulty", "mid", "--base", "main", "--trivial")
        self.assertEqual(r.returncode, 2)
        self.assertIn("needs --triage", r.stderr)
        r = run(*args, "--difficulty", "mid", "--base", "main", "--trivial", "--chore", "--triage", "t.json")
        self.assertEqual(r.returncode, 2)
        r = run(*args, "--difficulty", "mid", "--base", "main", "--trivial", "--chore")
        self.assertEqual(r.returncode, 0, r.stderr)
        original = json.loads(r.stdout)
        self.assertNotIn("plan-check", [s["id"] for s in original["work"]])
        snapshot = self.home.write("task/loop.json", original)
        settings["loop"]["work"][0]["does"] = "Check the new release conditions."
        settings["machines"] = {"renamed": repo_path}
        self.home.write(project, settings)
        self.home.write("config/agent-foreman/providers.json",
                        {"providers": [{"id": "anthropic", "models": [{"id": "new-profile"}]}]})
        r = run(*args, "--from-task", snapshot, "--difficulty", "high", "--lead", "sonnet")
        self.assertEqual(r.returncode, 0, r.stderr)
        revised = json.loads(r.stdout)
        step = next(s for s in revised["work"] if s["id"] == "plan-check")
        self.assertEqual(step["does"], "Check the approved release conditions.")
        self.assertEqual((revised["base"], revised["trivial"], revised["lead_profile"]), ("main", False, "sonnet"))
        self.assertIn("review", [s["id"] for s in revised["work"]])
        self.assertEqual(revised["roles"]["qa"]["profiles"], ["opus"])
        r = run(*args, "--from-task", snapshot, "--difficulty", "high", "--lead", "new-profile")
        self.assertEqual(r.returncode, 2)
        self.assertIn("is not a profile", r.stderr)
        del original["workflow"]
        self.home.write("task/loop.json", original)
        r = run(*args, "--from-task", snapshot, "--difficulty", "high")
        self.assertEqual(r.returncode, 2)
        self.assertIn("use the release that started it", r.stderr)


def git_clone(home, name="clone"):
    path = os.path.join(home.root, name)
    subprocess.run(["git", "init", "-q", path], check=True)
    subprocess.run(["git", "-C", path, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q",
                    "--allow-empty", "-m", "x"], check=True)
    return path, subprocess.run(["git", "-C", path, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


POST_GH = """#!/usr/bin/env python3
import json, os, sys
state = os.environ["FAKE_GH_COMMENTS"]
comments = json.load(open(state)) if os.path.exists(state) else []
args = sys.argv[1:]
if os.environ.get("FAKE_GH_FAIL"):
    sys.exit("gh: HTTP 403")
if args[0] == "api" and args[-1] == "repos/o/r/issues/7/comments?per_page=100":
    print(json.dumps(comments[:1]))
    print(json.dumps(comments[1:]))  # gh prints one array per page
elif args[:3] == ["pr", "comment", "7"] and args[3:5] == ["--repo", "o/r"] and args[5] == "--body-file":
    comments.append({"body": open(args[6]).read()})
    json.dump(comments, open(state, "w"))
    print(f"https://github.com/o/r/pull/7#issuecomment-{len(comments)}")
else:
    sys.exit(1)
"""


class Post(unittest.TestCase):
    """loop.py post: the foreman posts a saved answer on the pull request, whole."""

    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.task = os.path.join(self.home.root, "task")
        self.home.write("task/loop.json", task_loop(difficulty="mid", lead="sonnet"))
        bindir = os.path.join(self.home.root, "bin")
        os.makedirs(bindir)
        with open(os.path.join(bindir, "gh"), "w") as f:
            f.write(POST_GH)
        os.chmod(os.path.join(bindir, "gh"), 0o755)
        self.state = os.path.join(self.home.root, "comments.json")
        self.home.write("comments.json", [{"body": "## Manual test for #12"}])
        self.env = {"PATH": bindir + os.pathsep + os.environ["PATH"], "FAKE_GH_COMMENTS": self.state}
        self.meta = {"role": "redteam", "agent": "redteam-1", "profile": "opus", "model": "opus", "head": "a" * 40,
                     "ended": "2026-11-16T02:00:00.000000Z", "ok": True, "session_id": "s-1"}
        self.answer("must-fix: none\nVerdict: approved")

    def answer(self, text, n=1, **meta):
        self.home.write(f"task/reviews/redteam-1-{n}.json", {"result": text})
        self.home.write(f"task/reviews/redteam-1-{n}.meta.json", {**self.meta, **meta})

    def post(self, *args, **env):
        return run("loop.py", "post", "--task-dir", self.task, "--pr", "7", *args, env={**self.env, **env})

    def comments(self):
        with open(self.state) as f:
            return [c["body"] for c in json.load(f)]

    def test_posts_the_saved_answer_once(self):
        r = self.post("--step", "redteam-review")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["status"], out["agent"], out["verdict"], out["url"]),
                         ("posted", "redteam-1", "approved", "https://github.com/o/r/pull/7#issuecomment-2"))
        import gate
        body = gate.answer_comment("redteam", "redteam-1", 7, self.meta, "must-fix: none\nVerdict: approved")
        self.assertEqual(self.comments()[1], body)
        r = self.post("--step", "redteam-review")
        self.assertEqual(json.loads(r.stdout)["status"], "posted before")  # found on the second page
        self.assertEqual(len(self.comments()), 2)
        self.answer("must-fix: x\nVerdict: changes", n=2, ended="2026-11-16T03:00:00.000000Z", head="b" * 40)
        r = self.post("--step", "redteam-review")
        self.assertEqual((json.loads(r.stdout)["status"], json.loads(r.stdout)["verdict"]), ("posted", "changes"))
        self.assertIn("must-fix: x", self.comments()[2])  # the latest run of the role

    def test_refusals(self):
        for args, code, words in (
                (["--step", "build"], 2, "build is not a step of a role agent"),
                (["--step", "test"], 1, "no saved qa answer"),
                (["--step", "redteam-review", "--agent", "redteam-2"], 1, "no saved redteam answer"),
                (["--pr", "7"], 2, "post needs --step")):
            r = self.post(*args)
            self.assertEqual(r.returncode, code, args)
            self.assertIn(words, r.stderr)
        self.assertEqual(self.post("--step", "redteam-review", FAKE_GH_FAIL="1").returncode, 1)
        self.answer("Verdict: approved", ok=False)
        r = self.post("--step", "redteam-review")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the last run of redteam-1 failed", r.stderr)
        self.answer("x" * 70000 + "\nVerdict: approved")
        r = self.post("--step", "redteam-review")
        self.assertEqual(r.returncode, 1)
        self.assertIn("one comment holds 65536", r.stderr)
        self.assertEqual(len(self.comments()), 1)  # nothing was posted


class Prompt(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.task = os.path.join(self.home.root, "task")
        self.home.write("task/loop.json", task_loop(difficulty="mid", lead="sonnet"))
        self.clone, self.head = git_clone(self.home)
        self.git("update-ref", "refs/remotes/origin/main", self.head)

    def tearDown(self):
        self.home.close()

    def prompt(self, *args, env=None, workdir=None):
        return run("loop.py", "prompt", *args, env=env, workdir=workdir or self.clone)

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", self.clone, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
            check=True, capture_output=True, text=True,
        ).stdout.strip()

    def commit(self, filename, text):
        with open(os.path.join(self.clone, filename), "w", encoding="utf-8") as f:
            f.write(text)
        self.git("add", "--", filename)
        self.git("commit", "-qm", filename)
        return self.git("rev-parse", "HEAD")

    def answer(self, role, agent, attempt, head, result, **metadata):
        relative_path = f"task/reviews/{agent}-{attempt}"
        self.home.write(f"{relative_path}.meta.json", {
            "role": role, "agent": agent, "head": head, "ok": True,
            "ended": "2026-11-14T01:00:00.000000Z", **metadata,
        })
        if result is not None:
            return self.home.write(f"{relative_path}.json", {"result": result})
        return os.path.join(self.home.root, f"{relative_path}.json")

    def filled_prompt(self, step, *args):
        result = self.prompt("--step", step, "--task-dir", self.task, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(json.loads(result.stdout)["prompt"], encoding="utf-8") as f:
            return f.read()

    def assert_carries_findings(self, prompt, answer):
        self.assertIn(answer, prompt)
        self.assertRegex(prompt, r"(?i)(unresolved|still open) must-fix")

    def test_a_role_reads_skill_names_without_the_lead_s_notation(self):
        data = task_loop(difficulty="mid", lead="sonnet")
        review = next(s for s in data["work"] if s["id"] == "review")
        del review["records"]
        data["roles"]["pair"]["prompt"] = "Review as the skill <skill> says."
        review["skills"] = ["code-check (flow and record: foreman-kit:review)"]
        found = loop.role_run(data, self.task, "review", None, self.head, "launch.py")
        self.assertIn("the skill code-check says", found["text"])
        self.assertNotIn("flow and record", found["text"])

    def test_writes_the_filled_prompt_and_prints_the_commands(self):
        r = self.prompt("--step", "review", env={"AF_TASK_DIR": self.task})
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["agent"], out["prompt"], out["out"]),
                         ("pair-1", os.path.join(self.task, "reviews", "pair-1-1.prompt.md"),
                          os.path.join(self.task, "reviews", "pair-1-1.json")))
        with open(out["prompt"]) as f:
            text = f.read()
        self.assertNotRegex(text, r"<[a-z ]+>")  # every placeholder is filled in
        for words in ("task 7 of o/r", "Step instructions:", f"Your clone is at {self.head}",
                      f"The task folder is {self.task}", "Review the diff from origin/main to HEAD"):
            self.assertIn(words, text)
        launch = os.path.join(SCRIPTS, "launch.py")
        self.assertEqual(out["commands"][0].split(), [
            "python3", launch, "opus", "--print", "--role", "pair", "--step", "review",
            "--name", "pair-1", "--task-dir", self.task,
            "--prompt-file", out["prompt"], "--out", out["out"], "--no-edit"])
        self.assertEqual(len(out["commands"]), 1)  # the mid and high tiers hold sonnet and opus; sonnet is the lead
        again = json.loads(self.prompt("--step", "review", "--task-dir", self.task).stdout)
        self.assertEqual(os.path.basename(again["prompt"]), "pair-1-2.prompt.md")  # never over an earlier run

    def test_a_loop_json_from_before_no_edit_still_denies_edits(self):
        data = task_loop(difficulty="mid", lead="sonnet")
        for role in data["roles"].values():
            del role["no_edit"]
        data["roles"]["pair"]["deny_tools"] = ["Edit", "Write", "NotebookEdit"]
        found = loop.role_run(data, self.task, "review", None, self.head, "launch.py")
        self.assertTrue(found["commands"][0].endswith(" --no-edit"), found["commands"][0])
        del data["roles"]["pair"]["deny_tools"]
        found = loop.role_run(data, self.task, "review", None, self.head, "launch.py")
        self.assertNotIn("--no-edit", found["commands"][0])

    def test_recheck_reviews_only_what_changed_since_the_last_answer(self):
        r = self.prompt("--step", "recheck", "--task-dir", self.task)
        self.assertEqual(r.returncode, 2)
        self.assertIn("pair-1 has no earlier answer to check against; run step review first", r.stderr)
        reviewed = self.commit("feature.txt", "bad value\n")
        answer = self.answer("pair", "pair-1", 1, reviewed,
                             "- must-fix: incorrect result in feature.txt\n\nVerdict: changes")
        head = self.commit("feature.txt", "corrected value\n")
        text = self.filled_prompt("recheck")
        self.assertIn(f"git diff {reviewed}..{head}", text)
        self.assert_carries_findings(text, answer)

    def test_pair_anchors_to_latest_eligible_answer_by_role_and_agent(self):
        oldest = self.commit("base-feature.txt", "first implementation\n")
        old_answer = self.answer("pair", "pair-1", 2, oldest, "Verdict: approved")
        reviewed = self.commit("feature.txt", "latest reviewed implementation\n")
        own_answer = self.answer("pair", "pair-1", 10, reviewed, "Verdict: approved")
        newer = "2026-11-14T01:00:02.000000Z"
        wrong_agent = self.answer("pair", "pair-2", 11, reviewed, "Verdict: approved", ended=newer)
        wrong_role = self.answer("redteam", "pair-1", 11, reviewed, "Verdict: approved", ended=newer)
        failed = self.answer("pair", "pair-1", 12, reviewed, "Verdict: approved", ok=False, ended=newer)
        missing = self.answer("pair", "pair-1", 13, reviewed, None, verdict="approved", ended=newer)
        incomplete = self.answer("pair", "pair-1", 14, reviewed, "Review interrupted", verdict="approved", ended=newer)
        head = self.commit("additional.txt", "change after approval\n")

        text = self.filled_prompt("review")
        self.assertIn(f"git diff {reviewed}..{head}", text)
        self.assertIn(own_answer, text)
        for invalid_answer in (old_answer, wrong_agent, wrong_role, failed, missing, incomplete):
            self.assertNotIn(invalid_answer, text)

    def test_latest_pair_changes_uses_full_review_outside_recheck(self):
        approved = self.commit("approved.txt", "approved\n")
        self.answer("pair", "pair-1", 1, approved, "Verdict: approved")
        reviewed = self.commit("feature.txt", "bad value\n")
        answer = self.answer("pair", "pair-1", 2, reviewed,
                             "- must-fix: incorrect result in feature.txt\n\nVerdict: changes",
                             verdict="approved")
        head = self.commit("additional.txt", "an unrelated change\n")

        text = self.filled_prompt("review")
        self.assertIn("from origin/main to HEAD", text)
        self.assertNotIn(f"git diff {approved}..{head}", text)
        self.assertNotIn(f"git diff {reviewed}..{head}", text)
        self.assert_carries_findings(text, answer)

    def test_redteam_uses_incremental_review_after_a_changes_verdict(self):
        reviewed = self.commit("feature.txt", "bad value\n")
        self.assertIn("from origin/main to HEAD", self.filled_prompt("redteam-review"))
        answer = self.answer("redteam", "redteam-1", 1, reviewed,
                             "- must-fix: incorrect result in feature.txt\n\nVerdict: changes")
        head = self.commit("patch.txt", "different part of the implementation\n")
        text = self.filled_prompt("redteam-review")
        self.assertIn(f"git diff {reviewed}..{head}", text)
        self.assert_carries_findings(text, answer)

    def test_rebased_review_compares_verified_ranges_and_upstream_delta(self):
        reviewed = self.commit("feature.txt", "first implementation\n")
        answer = self.answer("redteam", "redteam-1", 1, reviewed,
                             "- must-fix: missing validation in feature.txt\n\nVerdict: changes")
        self.git("checkout", "-q", "--detach", self.head)
        new_base = self.commit("upstream.txt", "changed upstream behavior\n")
        self.git("update-ref", "refs/remotes/origin/main", new_base)
        self.git("checkout", "-q", "--detach", reviewed)
        self.git("rebase", new_base)
        head = self.git("rev-parse", "HEAD")

        text = self.filled_prompt("redteam-review")
        self.assertIn(f"git range-diff --no-color {self.head}..{reviewed} {new_base}..{head}", text)
        self.assertIn(f"git diff {self.head}..{new_base}", text)
        self.assert_carries_findings(text, answer)

        self.git("update-ref", "-d", "refs/remotes/origin/main")
        text = self.filled_prompt("redteam-review")
        self.assertIn("from origin/main to HEAD", text)
        self.assertNotIn("git range-diff", text)
        self.assert_carries_findings(text, answer)

    def test_unverifiable_redteam_heads_keep_full_diff_and_prior_findings(self):
        head = self.commit("feature.txt", "current feature\n")
        self.git("checkout", "--orphan", "unrelated", self.head)
        orphan_root = self.commit("root.txt", "an unrelated root\n")
        unrelated = self.commit("other.txt", "change from that root\n")
        self.git("checkout", "-q", "--detach", head)
        target = self.git("commit-tree", f"{self.head}^{{tree}}", "-p", self.head, "-p", orphan_root,
                          "-m", "target includes both roots")
        self.git("update-ref", "refs/remotes/origin/main", target)
        self.git("branch", "deadbee", self.head)
        result = "- must-fix: verify the incorrect result\n\nVerdict: changes"
        for reviewed in (head, "a" * 40, "deadbee", unrelated):
            with self.subTest(reviewed=reviewed):
                answer = self.answer("redteam", "redteam-1", 1, reviewed, result)
                text = self.filled_prompt("redteam-review")
                self.assertIn("from origin/main to HEAD", text)
                self.assertNotIn(f"git diff {reviewed}..{head}", text)
                self.assertNotIn("git range-diff", text)
                self.assert_carries_findings(text, answer)

    def test_rebased_range_with_merge_commit_uses_full_review(self):
        first = self.commit("feature.txt", "first branch\n")
        self.git("checkout", "-qb", "side", self.head)
        side = self.commit("side.txt", "second branch\n")
        self.git("checkout", "-q", "--detach", first)
        self.git("merge", "-q", "--no-ff", "-m", "merge for review", side)
        reviewed = self.git("rev-parse", "HEAD")
        answer = self.answer("redteam", "redteam-1", 1, reviewed,
                             "- must-fix: merge missed evidence\n\nVerdict: changes")
        self.git("checkout", "-q", "--detach", self.head)
        self.commit("replacement.txt", "rewritten linear implementation\n")

        text = self.filled_prompt("redteam-review")
        self.assertIn("from origin/main to HEAD", text)
        self.assertNotIn("git range-diff", text)
        self.assert_carries_findings(text, answer)

    def test_custom_qa_and_saved_whole_pair_step_remain_unscoped(self):
        data = task_loop(difficulty="mid", lead="sonnet")
        data["roles"]["qa"]["prompt"] = "Review the diff <diff>."
        data["roles"]["pair"]["prompt"] = "Review <diff>. Request changes only for a must-fix."
        review_step = next(step for step in data["work"] if step["id"] == "review")
        review_step["does"] = "Review the whole diff against task.md."
        self.home.write("task/loop.json", data)
        reviewed = self.commit("feature.txt", "reviewed implementation\n")
        for role, verdict in (("qa", "pass"), ("pair", "approved")):
            self.answer(role, f"{role}-1", 1, reviewed, f"Verdict: {verdict}")
        head = self.commit("more.txt", "change after review\n")
        for step in ("test", "review"):
            with self.subTest(step=step):
                text = self.filled_prompt(step)
                self.assertIn("from origin/main to HEAD", text)
                self.assertNotIn(f"git diff {reviewed}..{head}", text)
        self.assertIn("Request changes only for a must-fix.", text)
        self.assertNotIn("approved deferral", text)

    def test_default_review_policy_requires_fixes_or_approved_deferrals(self):
        for step in ("review", "redteam-review"):
            with self.subTest(step=step):
                prompt = self.filled_prompt(step)
                for criterion in (
                    "done-when", "behavior bug", "isolation hole", "lost data",
                    "weakened test", "explicit project rule", "`outside the goal:`",
                    "specific regression risk or a substantial maintenance cost introduced by the pull request",
                    "State what is affected and how",
                    "Use could for optional improvements",
                    "`reviews/deferred.md`",
                    "A deferral applies only to a should-fix",
                    "the person's approval and reason",
                    "Give `Verdict: changes` for any open must-fix or should-fix without an approved deferral",
                ):
                    self.assertIn(criterion, prompt)

    def test_default_review_policy_keeps_should_fix_outside_the_incremental_diff(self):
        reviewed = self.commit("feature.txt", "implementation without regression coverage\n")
        prior = "- should-fix: no coverage for the failure response in feature.txt\n\nVerdict: changes"
        head = self.commit("other.txt", "unrelated cleanup\n")

        for role, step in (("pair", "recheck"), ("redteam", "redteam-review")):
            with self.subTest(step=step):
                answer = self.answer(role, f"{role}-1", 1, reviewed, prior)
                prompt = self.filled_prompt(step)
                self.assertIn(f"git diff {reviewed}..{head}", prompt)
                self.assert_carries_findings(prompt, answer)
                self.assertIn("check earlier unresolved should-fix findings at the current head "
                              "even outside the selected diff", prompt)
                self.assertIn("Repeat each still-open finding and cite its original saved answer", prompt)
                self.assertIn("Cite the matching decision for any deferred finding", prompt)
                if role == "pair":
                    self.assertIn("Check that cleanup preserved behavior", prompt)

    def test_round_two_review_limits_scope_and_third_redteam_requires_person_decision(self):
        reviewed = self.commit("feature.txt", "v1\n")
        self.answer("pair", "pair-1", 1, reviewed, "- must-fix [F1]: fix bug\n\nVerdict: changes")
        head = self.commit("feature.txt", "v2\n")
        recheck_prompt = self.filled_prompt("recheck")
        self.assertIn(f"last reviewed head `{reviewed}`", recheck_prompt)
        self.assertIn("put any new problem outside those lines under `could` for a follow-up issue", recheck_prompt)
        # Third red-team round requires a recorded person decision.
        self.answer("redteam", "redteam-1", 1, reviewed, "- must-fix [F1]: r1\n\nVerdict: changes")
        r2_prompt = self.filled_prompt("redteam-review")
        self.assertIn(f"last reviewed head `{reviewed}`", r2_prompt)
        self.assertIn("put any new problem outside those lines under `could` for a follow-up issue", r2_prompt)
        self.answer("redteam", "redteam-1", 2, head, "- must-fix [F1]: r2\n\nVerdict: changes",
                    ended="2026-11-14T02:00:00.000000Z")
        self.commit("feature.txt", "v3\n")
        blocked = self.prompt("--step", "redteam-review", "--task-dir", self.task)
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("third red-team round needs a recorded person decision", blocked.stderr)
        self.home.write("task/reviews/redteam-decision.md", "Person: run round 3 after targeted fix\n")
        allowed = self.prompt("--step", "redteam-review", "--task-dir", self.task)
        self.assertEqual(allowed.returncode, 0, allowed.stderr)

    def test_default_verify_runs_scenario_in_round_one_and_finalize_runs_at_final_head(self):
        std = config.standard()["loop"]["work"]
        verify = next(s for s in std if s["id"] == "verify")["does"]
        finalize = next(s for s in std if s["id"] == "finalize")["does"]
        self.assertIn("In round 1", verify)
        self.assertIn("In round 2+", verify)
        self.assertIn("run scenario.md once at the final head", finalize)

    def test_check_roles_and_a_second_agent(self):
        out = json.loads(self.prompt("--step", "test", "--task-dir", self.task).stdout)
        with open(out["prompt"]) as f:
            text = f.read()
        self.assertIn("full tests: none is set; write `not run: no full test command`", text)
        data = task_loop(config.merge(config.load(), {"tests": {"full": "make test"}}), difficulty="mid", lead="sonnet")
        self.home.write("task/loop.json", data)
        out = json.loads(self.prompt("--step", "test", "--task-dir", self.task).stdout)
        with open(out["prompt"]) as f:
            filled = f.read()
        self.assertIn(f"full tests: python3 {os.path.join(SCRIPTS, 'fulltest.py')} --min-free-gb 20 -- 'make test'.",
                      filled)
        self.home.write("task/loop.json", task_loop(difficulty="mid", lead="sonnet"))
        self.assertIn("Trivial task: no.", text)
        self.assertIn("Step instructions: Run the project's full test command", text)
        self.assertIn("and the base branch is main.", text)  # the full skill compares failures with the base
        self.assertNotIn("<", text.split("Verdict:")[0].replace("<head>", ""))  # every placeholder filled
        self.home.write("task/loop.json", task_loop(difficulty="low"))  # redteam and qa: sonnet, then opus
        out = json.loads(self.prompt("--step", "redteam-review", "--task-dir", self.task, "--agent", "redteam-2").stdout)
        self.assertEqual([c.split()[2] for c in out["commands"]], ["opus", "sonnet"])  # agent 2 starts on the next

    def test_the_qa_prompt_asks_for_what_the_kinds_of_change_need_observed(self):
        data = task_loop(difficulty="mid", lead="sonnet")
        data["triage"] = {"kinds": ["ui", "execution"]}
        self.home.write("task/loop.json", data)
        text = self.filled_prompt("test")
        self.assertIn("`- step N: pass`", text)
        self.assertIn("Record what each step shows of: screen, request response, trace.", text)
        self.assertIn(f"save its screen in `{os.path.join(self.task, 'reviews', 'qa-1-1')}/` as `step-N`", text)
        data["triage"]["kinds"] = ["cli"]
        self.home.write("task/loop.json", data)
        text = self.filled_prompt("test")
        self.assertIn("Record what each step shows of: terminal.", text)
        self.assertNotIn("save its", text)
        for triage, trivial in (({}, False), ({"kinds": ["cli"]}, True)):
            self.home.write("task/loop.json", dict(data, triage=triage, trivial=trivial))
            self.assertNotIn("`- step N: pass`", self.filled_prompt("test"))

    def test_the_red_team_is_told_its_focus(self):
        data = task_loop(difficulty="high", lead="sonnet")
        data["triage"] = {"kinds": ["api-contract"]}
        self.home.write("task/loop.json", data)
        self.assertIn("Focus on correctness and attack surface.", self.filled_prompt("redteam-review"))
        data["triage"] = {"kinds": ["identity"]}
        data["difficulty"] = "low"
        self.home.write("task/loop.json", data)
        self.assertIn("Focus on attack surface.", self.filled_prompt("redteam-review"))
        data["triage"] = {}
        self.home.write("task/loop.json", data)
        self.assertNotIn("Focus on", self.filled_prompt("redteam-review"))

    def test_the_kinds_of_change_pick_the_verification_roles(self):
        cfg = config.load()
        def actors(kinds, difficulty):
            return [s["actor"] for s in loop.plan(cfg["loop"], difficulty, which="check", kinds=kinds)]
        self.assertEqual(actors((), "low"), ["redteam", "qa"])  # no kinds: the loop's own rules
        self.assertEqual(actors(["docs"], "high"), [])
        self.assertEqual(actors(["ui"], "low"), ["qa"])
        self.assertEqual(actors(["identity"], "low"), ["redteam"])
        self.assertEqual(actors(["ui", "identity"], "mid"), ["redteam", "qa"])
        self.assertEqual(actors(["ui"], "high"), ["redteam", "qa"])

    def test_saved_loop_without_trivial_renders_qa_prompt(self):
        data = task_loop(difficulty="mid", lead="sonnet")
        del data["trivial"]
        self.home.write("task/loop.json", data)
        self.assertIn("Trivial task: no.", self.filled_prompt("test"))

    def test_refusals(self):
        for args, words in ((["--step", "build"], "done by the lead, not by a role agent"),
                            (["--step", "nope"], "step 'nope' is not in this task's loop"),
                            (["--step", "review", "--agent", "../x"], "--agent may hold"),
                            (["--step", "review", "--task-dir", os.path.join(self.home.root, "none")], "no readable loop.json"),
                            (["--step", "review", "--task-dir", ""], "needs --step and a task folder")):
            r = self.prompt(*args, **({} if "--task-dir" in args else {"env": {"AF_TASK_DIR": self.task}}))
            self.assertEqual(r.returncode, 2, args)
            self.assertIn(words, r.stderr)
        r = self.prompt("--step", "review", "--task-dir", self.task, workdir=self.home.root)
        self.assertIn("not a git checkout", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.task, "reviews")))


class RunCheck(unittest.TestCase):
    def setUp(self):
        from test_launch import FAKE_CLAUDE
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.clone, self.head = git_clone(self.home)
        self.task = os.path.join(self.home.root, "task")
        self.data = task_loop(difficulty="mid", lead="sonnet")
        self.data["roles"]["redteam"]["profiles"] = ["opus", "haiku"]
        self.home.write("task/loop.json", self.data)
        fake = self.home.write("bin/claude", FAKE_CLAUDE.replace(
            'mode = os.environ.get("FAKE_MODE", "ok")',
            'mode = os.environ.get("FAKE_MODE", "ok") if "opus" in sys.argv else "ok"'))
        os.chmod(fake, 0o700)
        self.path = os.path.dirname(fake) + os.pathsep + os.environ["PATH"]

    def check(self, text, step="redteam-review", mode="ok"):
        return run("loop.py", "run", "--step", step, "--task-dir", self.task, workdir=self.clone,
                   env={"PATH": self.path, "FAKE_RESULT": text, "FAKE_MODE": mode})

    def rows(self):
        with open(os.path.join(self.task, "status.jsonl")) as f:
            return [json.loads(line) for line in f]

    def test_fallback_records_findings_once(self):
        result = self.check("Verdict: changes", mode="error")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["to"], "build")
        rows = self.rows()
        self.assertEqual([r["profile"] for r in rows if r["event"] == "role-run-start"], ["opus", "haiku"])
        self.assertEqual(rows[-1]["outcome"], "changes")
        self.assertEqual(self.check("Verdict: approved").returncode, 6)
        self.assertEqual(self.rows(), rows)

    def test_saved_verdict_without_end_requires_reconciliation(self):
        result = self.check("Verdict: approved")
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = self.rows()[:-1]
        self.home.write("task/status.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
        retry = self.check("Verdict: changes")
        self.assertEqual(retry.returncode, 6, retry.stderr)
        self.assertIn("saved verdict", retry.stderr)
        self.assertEqual(self.rows(), rows)

    def test_qa_script_only_return(self):
        result = self.check("- mismatch (script): step 1 — wrong path\nVerdict: fail", "test")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["outcome"], "script")
        self.assertEqual(self.rows()[-1]["to"], "verify")

    def test_disk_or_bad_verdict_stops_without_a_fallback(self):
        for text in ("fulltest.py: not run", "Verdict: unclear", "Verdict missing"):
            result = self.check(text)
            self.assertEqual(result.returncode, 6, result.stderr)
            self.assertTrue(self.rows()[-1]["blocked"])
        rows = self.rows()
        self.assertFalse(any(r["event"] == "end" for r in rows))
        self.assertEqual(sum(r["event"] == "role-run-start" for r in rows), 3)

    def test_exhaustion_blocks_without_fabricating_a_verdict(self):
        result = self.check("unfinished")
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertEqual(sum(r["event"] == "role-run-start" for r in self.rows()), 2)
        self.assertTrue(self.rows()[-1]["blocked"])

    def test_rejects_work_step_and_concurrent_role_before_prompt(self):
        import fcntl
        self.assertEqual(self.check("unused", "review").returncode, 2)
        with open(os.path.join(self.task, ".redteam.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.check("unused").returncode, 6)
        self.assertFalse(os.path.exists(os.path.join(self.task, "reviews")))

    def test_qa_mixed_findings_go_to_build_and_environment_needs_review(self):
        qa = {"actor": "qa", "next": {"script": "verify", "fail": "build"}}
        self.assertEqual(loop.check_outcome(qa, "fail", "mismatch (script): x"), "script")
        self.assertEqual(loop.check_outcome(qa, "fail", "- mismatch (script): x\n- mismatch (product): y"), "fail")
        with self.assertRaises(ValueError):
            loop.check_outcome(qa, "fail", "- mismatch (environment): z")

    def test_new_handoff_allows_new_run(self):
        first = self.check("Verdict: approved")
        self.assertEqual(first.returncode, 0, first.stderr)
        with open(os.path.join(self.task, "status.jsonl"), "a") as journal:
            journal.write(json.dumps({"event": "end", "step": "publish", "to": "stop", "round": 2}) + "\n")
        result = self.check("Verdict: approved")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.rows()[-1]["round"], 2)


class SummaryAndEffort(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)

    def test_summary_reads_plan_status_verdicts_must_fix_and_gate(self):
        task = os.path.join(self.home.root, "task")
        self.home.write("task/loop.json", {
            "task": "42", "repo": "o/r", "difficulty": "mid", "base": "main", "max_lines": 400,
        })
        self.home.write("task/plan.md", "\n".join([
            "# Plan",
            "",
            "## Work breakdown",
            "| ID | Scope | Lines | Status |",
            "| --- | --- | --- | --- |",
            "| W1 | Parser | 120 | done |",
            "| W2 | CLI | 80 | pending |",
        ]) + "\n")
        self.home.write("task/status.jsonl", "\n".join([
            json.dumps({"event": "start", "stage": "test", "step": "redteam-review", "round": 1}),
            json.dumps({"event": "end", "stage": "test", "step": "redteam-review", "round": 1, "outcome": "changes"}),
        ]) + "\n")
        self.home.write("task/reviews/pair-1-1.meta.json", {
            "role": "pair", "agent": "pair-1", "head": "aaa111", "ok": True,
            "verdict": "approved", "ended": "2026-04-12T10:00:00Z",
        })
        self.home.write("task/reviews/pair-1-1.json", {"result": "Looks good.\n\nVerdict: approved"})
        self.home.write("task/reviews/redteam-1-1.meta.json", {
            "role": "redteam", "agent": "redteam-1", "head": "aaa111", "ok": True,
            "verdict": "changes", "ended": "2026-04-12T10:05:00Z",
        })
        self.home.write("task/reviews/redteam-1-1.json", {
            "result": "- must-fix [F1]: Missing bounds check in parser.py:12\n"
                      "- must-fix [F2]: Unhandled empty input in cli.py:44\n"
                      "- could: Rename helper\n\nVerdict: changes",
        })
        self.home.write("task/gates.jsonl", json.dumps({
            "time": "2026-04-12T10:06:00Z", "head": "aaa111", "before_ready": False,
            "pass": False, "blocked": ["verdict:redteam"], "warned": ["tests-weakened"],
        }) + "\n")

        r = run("loop.py", "summary", "--task-dir", task)
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual((data["task"], data["repo"], data["estimated_lines"], data["max_lines"]),
                         ("42", "o/r", 200, 400))
        self.assertEqual(data["work_items"], [
            {"id": "W1", "lines": 120, "status": "done"},
            {"id": "W2", "lines": 80, "status": "pending"},
        ])
        self.assertEqual(data["status"]["step"], "redteam-review")
        self.assertEqual(data["status"]["outcome"], "changes")
        self.assertEqual(data["verdicts"]["pair"]["verdict"], "approved")
        self.assertEqual(data["verdicts"]["redteam"]["verdict"], "changes")
        self.assertEqual(data["open_must_fix"]["count"], 2)
        self.assertEqual([f["id"] for f in data["open_must_fix"]["findings"]], ["F1", "F2"])
        self.assertIn("Missing bounds check", data["open_must_fix"]["findings"][0]["title"])
        self.assertEqual(data["gate_blocked"], ["verdict:redteam"])
        self.assertEqual(data["gate"]["warned"], ["tests-weakened"])

    def test_role_run_passes_effort_only_when_tier_effort_configured(self):
        cfg = config.load()
        data_plain = task_loop(cfg, difficulty="mid", lead="sonnet")
        self.assertNotIn("lead_effort", data_plain)
        self.assertNotIn("effort", data_plain["roles"]["redteam"])
        clone, head = git_clone(self.home)
        task = os.path.join(self.home.root, "task-effort")
        os.makedirs(task, exist_ok=True)
        run_plain = loop.role_run(data_plain, task, "redteam-review", None, head, "/b/launch.py", argv=True)
        self.assertNotIn("--effort", run_plain["commands"][0])

        cfg_eff = {**cfg, "tier_effort": {"mid": "medium", "high": "high"}}
        data_eff = task_loop(cfg_eff, difficulty="mid", lead="sonnet")
        self.assertEqual(data_eff["lead_effort"], "medium")
        self.assertEqual(data_eff["roles"]["pair"]["effort"], "medium")
        self.assertEqual(data_eff["roles"]["redteam"]["effort"], "high")
        run_eff = loop.role_run(data_eff, task, "redteam-review", None, head, "/b/launch.py", argv=True)
        self.assertIn("--effort", run_eff["commands"][0])
        self.assertEqual(run_eff["commands"][0][run_eff["commands"][0].index("--effort") + 1], "high")


if __name__ == "__main__":
    unittest.main()

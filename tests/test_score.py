import json
import os
import subprocess
import unittest

from helpers import TempHome, run

import config
import score

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]


class Repo:
    """A throwaway repository with a `main` branch and a feature branch."""

    def __init__(self, home):
        self.dir = os.path.join(home.root, "repo")
        os.makedirs(self.dir)
        self.git("init", "-q", "-b", "main")
        self.write("README.md", "hello\n")
        self.write("src/app.py", "x = 1\n")
        self.commit("init")
        self.git("checkout", "-q", "-b", "feature")

    def git(self, *args):
        return subprocess.run(GIT + ["-C", self.dir, *args], capture_output=True, text=True, check=True).stdout

    def write(self, rel, text):
        path = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def score(self, *extra):
        r = run("score.py", "diff", "--base", "main", "--cwd", self.dir, *extra)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)


class Pure(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.cfg = config.load()["difficulty"]

    def tearDown(self):
        self.home.close()

    def test_globs_match_at_the_top_too(self):
        self.assertTrue(score.matches("auth/login.py", "**/auth/**"))
        self.assertTrue(score.matches("src/auth/login.py", "**/auth/**"))
        self.assertTrue(score.matches("README.md", "**/*.md"))
        self.assertFalse(score.matches("src/author.py", "**/auth/**"))

    def test_impact(self):
        self.assertEqual(score.impact(["src/auth/x.py", "README.md"], self.cfg)[0], 3)
        self.assertEqual(score.impact(["src/api/routes.py"], self.cfg)[0], 2)
        self.assertEqual(score.impact(["src/app.py"], self.cfg)[0], 1)
        level, reasons, docs_only = score.impact(["README.md", "tests/test_app.py"], self.cfg)
        self.assertEqual((level, docs_only), (0, False))
        self.assertTrue(score.impact(["docs/guide.md", "README.md"], self.cfg)[2])

    def test_level_rule(self):
        r = score.result(1, [], 2, [], False, None, {}, [])
        self.assertEqual((r["level"], r["difficulty"]), (2, "high"))
        r = score.result(2, [], 1, [], False, None, {}, [])
        self.assertEqual((r["level"], r["difficulty"], r["person_approves_merge"]), (2, "high", True))
        r = score.result(3, [], 3, [], False, None, {}, [])
        self.assertEqual(r["level"], 3)
        r = score.result(0, [], 0, [], True, None, {}, [])
        self.assertEqual((r["difficulty"], r["trivial_candidate"]), ("low", True))

    def test_never_goes_down(self):
        r = score.result(0, [], 1, [], False, "high", {}, [])
        self.assertEqual(r["difficulty"], "high")
        self.assertIn("kept high", r["judge"][-1])


class Diff(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.repo = Repo(self.home)

    def tearDown(self):
        self.home.close()

    def test_small_runtime_change_is_mid(self):
        self.repo.write("src/app.py", "x = 2\n")
        self.repo.commit("change x")
        r = self.repo.score()
        self.assertEqual((r["likelihood"], r["impact"], r["difficulty"]), (0, 1, "mid"))
        self.assertEqual(r["metrics"]["lines"], 2)

    def test_docs_only_change_is_a_trivial_candidate(self):
        self.repo.write("README.md", "hello there\n")
        self.repo.commit("reword readme")
        r = self.repo.score()
        self.assertEqual((r["difficulty"], r["trivial_candidate"]), ("low", True))

    def test_large_spread_fix_on_critical_path_is_high(self):
        for i in range(12):
            self.repo.write(f"pkg{i % 4}/m{i}.py", "\n".join(f"v{j} = {j}" for j in range(40)) + "\n")
        self.repo.write("src/auth/token.py", "secret = 1\n")
        self.repo.commit("fix login token refresh")
        r = self.repo.score()
        self.assertEqual(r["likelihood"], 3)
        self.assertEqual(r["impact"], 3)
        self.assertEqual((r["level"], r["difficulty"]), (3, "high"))
        self.assertTrue(any("a bug fix" in x for x in r["likelihood_reasons"]))

    def test_recent_fix_on_touched_file_counts(self):
        self.repo.git("checkout", "-q", "main")
        self.repo.write("src/app.py", "x = 3\n")
        self.repo.commit("fix x overflow")
        self.repo.git("checkout", "-q", "feature")
        self.repo.git("rebase", "-q", "main")
        self.repo.write("src/app.py", "x = 4\n")
        self.repo.commit("tune x")
        r = self.repo.score()
        self.assertEqual(len(r["metrics"]["recent_fixes"]), 1)
        self.assertEqual(r["likelihood"], 1)

    def test_previous_and_bad_base(self):
        self.repo.write("README.md", "hi\n")
        self.repo.commit("docs")
        self.assertEqual(self.repo.score("--previous", "mid")["difficulty"], "mid")
        r = run("score.py", "diff", "--base", "nope", "--cwd", self.repo.dir)
        self.assertEqual(r.returncode, 1)
        r = run("score.py", "diff", "--base", "main", "--cwd", self.repo.dir, "--plan-check")
        self.assertEqual(r.returncode, 2)
        self.assertIn("only for estimate", r.stderr)


class Estimate(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()

    def tearDown(self):
        self.home.close()

    def test_estimate_from_paths_and_size(self):
        r = run("score.py", "estimate", "--project", "o/r", "--kind", "cli", "--paths", "src/api/routes.py,src/app.py",
                "--lines", "600", "--bug")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["likelihood"], out["impact"], out["level"], out["difficulty"]), (2, 2, 3, "high"))
        self.assertIn("estimate mode", out["judge"][-1])

    def test_estimate_needs_project(self):
        self.assertEqual(run("score.py", "estimate").returncode, 2)

    def test_estimate_names_the_rules_version(self):
        out = json.loads(run("score.py", "estimate", "--project", "o/r", "--kind", "cli", "--paths", "src/app.py").stdout)
        self.assertEqual(out["rules"], score.rules_version(config.load("o/r")))
        self.assertRegex(out["rules"], r"^[0-9a-f]{12}$")


class RulesVersion(unittest.TestCase):
    """The hash of the settings that decide a task's steps."""

    def setUp(self):
        self.home = TempHome()
        self.cfg = config.load()
        self.base = score.rules_version(self.cfg)

    def tearDown(self):
        self.home.close()

    def changed(self, edit):
        cfg = json.loads(json.dumps(self.cfg))
        edit(cfg)
        return score.rules_version(cfg)

    def test_the_same_rules_in_another_form_keep_the_version(self):
        reordered = {k: self.cfg[k] for k in reversed(list(self.cfg))}
        self.assertEqual(score.rules_version(reordered), self.base)
        build = lambda cfg: next(s for s in cfg["loop"]["work"] if s["id"] == "build")
        self.assertEqual(self.changed(lambda cfg: build(cfg).update(run={"low": "always"})), self.base)
        self.assertEqual(self.changed(lambda cfg: build(cfg).update(does="other words")), self.base)
        self.assertEqual(self.changed(lambda cfg: cfg["loop"]["roles"]["pair"].update(mode="pane")), self.base)

    def test_a_rule_that_decides_steps_changes_the_version(self):
        simplify = lambda cfg: next(s for s in cfg["loop"]["work"] if s["id"] == "simplify")
        edits = [lambda cfg: simplify(cfg)["run"].update(low="never"),
                 lambda cfg: simplify(cfg).update(actor="pair"),
                 lambda cfg: cfg["loop"]["check"].pop(),
                 lambda cfg: cfg["difficulty"].update(lines=401),
                 lambda cfg: cfg["ops"].update(qa={"default": "before-merge"})]
        versions = [self.changed(edit) for edit in edits]
        self.assertNotIn(self.base, versions)
        self.assertEqual(len(set(versions)), len(edits))


class Rescore(unittest.TestCase):
    """A saved estimate scored again: the same answer under the same settings."""

    def setUp(self):
        self.home = TempHome()
        self.cfg = config.load()

    def tearDown(self):
        self.home.close()

    def test_same_settings_same_result_and_given_reasons_stay(self):
        metrics = {"paths": ["src/app.py"], "lines": 50, "files": 1, "dirs": 1, "bug": False}
        saved = score.assess(metrics, ["priority:high", "database"], self.cfg["difficulty"], "o/r", 7,
                             ["changes what a caller sees"])
        saved["triage"]["approval_reasons"].append(score.PLAN_CHECK_REASON)
        again = score.rescore(saved, self.cfg)
        self.assertEqual(again["difficulty"], "high")
        self.assertEqual(sorted(again["triage"]["approval_reasons"]), sorted(saved["triage"]["approval_reasons"]))
        plain = score.assess(metrics, [], self.cfg["difficulty"], "o/r", 8)
        self.assertEqual((score.rescore(plain, self.cfg)["difficulty"], plain["difficulty"]), ("mid", "mid"))
        looser = json.loads(json.dumps(self.cfg))
        looser["difficulty"]["docs_tests"].append("**/*.py")
        self.assertEqual(score.rescore(plain, looser)["difficulty"], "low")
        with self.assertRaises(KeyError):
            score.rescore({"triage": plain["triage"]}, self.cfg)


if __name__ == "__main__":
    unittest.main()


# The kinds × levels table the person reviewed, cell by cell: S2 area, S3 full,
# S5 deep review with its focus (c correctness, a attack surface), S6 user
# scenario with what it observes, S7 contract, S8 migration, S9 deploy, S10
# supply. S1, S4 and, at high, S11 are in every cell.
REVIEWED = {
    "docs": ("", "", ""),
    "tests": ("", "", "S3"),
    "refactor": ("S2", "S3", "S3 S5c"),
    "ui": ("S2 S6:screen", "S2 S6:screen", "S3 S6:screen+recording S5c"),
    "cli": ("S2 S6:terminal", "S2 S6:terminal", "S3 S6:terminal S5c"),
    "api-contract": ("S2 S7", "S2 S7 S6:request-response+artifact S5c", "S3 S7 S6:request-response+artifact S5ca"),
    "data-schema": ("S2 S8", "S3 S8 S6:data-state", "S3 S8 S6:data-state S5c"),
    "data-access": ("S2", "S2 S6:data-state S5c", "S3 S6:data-state S5ca"),
    "identity": ("S2 S5a", "S2 S6:request-response S5a", "S3 S6:request-response S5ca"),
    "network": ("S2 S5a", "S2 S6:request-response+trace S5a", "S3 S6:request-response+trace+side-effect S5ca"),
    "execution": ("S2", "S2 S6:request-response+trace S5c", "S3 S6:request-response+trace S5ca"),
    "performance": ("S2 S6:measurement", "S2 S6:measurement S5c", "S3 S6:measurement S5c"),
    "config": ("S2 S9", "S2 S9", "S3 S9"),
    "deploy": ("S9", "S9", "S3 S9"),
    "ci": ("", "", "S5a"),
    "dependency": ("S2 S10", "S3 S10", "S3 S10 S5a"),
}
CELL = {"S2": "area-test", "S3": "full-test", "S5": "deep-review", "S6": "user-scenario", "S7": "contract-check",
        "S8": "migration-check", "S9": "deploy-check", "S10": "supply-check"}


def cell(stages):
    """checks() output written the way REVIEWED writes a cell."""
    out = set()
    for item in stages:
        short = next((k for k, v in CELL.items() if v == item["stage"]), None)
        if short == "S5":
            short += "".join(f[0] for f in item["focus"])
        if short == "S6":
            short += ":" + "+".join(item["evidence"])
        if short:
            out.add(short)
    return out


class Checks(unittest.TestCase):
    def test_every_cell_matches_the_reviewed_table(self):
        self.assertEqual(set(REVIEWED), set(score.CHECKS))
        for kind, row in REVIEWED.items():
            for level, expected in zip(score.LEVELS, row):
                stages = score.checks([kind], level)
                names = [s["stage"] for s in stages]
                self.assertEqual(cell(stages), set(expected.split()), (kind, level))
                self.assertEqual(names[:1] + [n for n in names if n == "review"], ["focused-test", "review"])
                self.assertEqual("person-approval" in names, level == "high", (kind, level))

    def test_a_higher_level_never_drops_a_check(self):
        for kind in score.CHECKS:
            for lower, higher in zip(score.LEVELS, score.LEVELS[1:]):
                below = {s["stage"]: s for s in score.checks([kind], lower)}
                above = {s["stage"]: s for s in score.checks([kind], higher)}
                if "area-test" in below and "full-test" in above:
                    below.pop("area-test")  # the full test runs every area's tests
                self.assertLessEqual(below.keys(), above.keys(), (kind, lower))
                for key in ("focus", "evidence", "files"):
                    for stage, item in below.items():
                        self.assertLessEqual(set(item.get(key, [])), set(above[stage].get(key, [])), (kind, key))

    def test_several_kinds_get_the_union_and_full_test_replaces_area_test(self):
        self.assertEqual(score.checks(["ui", "api-contract"], "mid"), [
            {"stage": "focused-test"}, {"stage": "area-test"}, {"stage": "review"},
            {"stage": "deep-review", "focus": ["correctness"]},
            {"stage": "user-scenario", "evidence": ["screen", "request-response", "artifact"],
             "files": ["screen", "artifact"]},
            {"stage": "contract-check"}])
        names = [s["stage"] for s in score.checks(["ui", "data-schema"], "mid")]
        self.assertIn("full-test", names)
        self.assertNotIn("area-test", names)
        self.assertEqual(score.checks(["docs", "docs"], "low"), score.checks(["docs"], "low"))

    def test_files_name_the_evidence_a_gate_can_look_for(self):
        for kind in score.CHECKS:
            for level in score.LEVELS:
                for item in score.checks([kind], level):
                    if item["stage"] == "user-scenario":
                        self.assertEqual(item["files"], [e for e in item["evidence"]
                                                         if e in ("screen", "recording", "artifact")])
        self.assertLessEqual(set(score.FILE_EVIDENCE), set(score.EVIDENCE))
        used = {e for rule in score.CHECKS.values() for e in rule.get("scenario", {})}
        self.assertEqual(used, set(score.EVIDENCE))

    def test_the_command_prints_the_stages_and_refuses_unknown_input(self):
        r = run("score.py", "checks", "--level", "low", "--kind", "identity")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), score.checks(["identity"], "low"))
        for bad in (["--level", "low", "--kind", "nope"], ["--level", "huge", "--kind", "ui"], ["--level", "low"]):
            r = run("score.py", "checks", *bad)
            self.assertEqual(r.returncode, 2, bad)
            self.assertEqual(r.stdout, "")
        for kinds, level in (([], "low"), (["nope"], "low"), (["ui"], "huge")):
            with self.assertRaises(ValueError):
                score.checks(kinds, level)

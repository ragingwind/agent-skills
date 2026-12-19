import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from helpers import TempHome, run, task_loop

import config
import gate

HEAD = "a1b2c3d4e5f6a7b8c9d0a1b2c3d4e5f6a7b8c9d0"
BASE = "b0b1b2b3b4b5b6b7b8b9b0b1b2b3b4b5b6b7b8b9"


def pr(**over):
    data = {"number": 7, "state": "OPEN", "isDraft": False, "baseRefName": "main", "baseRefOid": BASE, "headRefOid": HEAD,
            "additions": 30, "deletions": 5, "behind_by": 0,
            "statusCheckRollup": [{"name": "ci", "status": "COMPLETED", "conclusion": "SUCCESS"}],
            "files": [{"filename": "src/x.py", "status": "modified", "patch": "@@\n-a = 1\n+a = 2"}]}
    data.update(over)
    return data


PLAN = ("# Plan: x\n\n## Work breakdown\n\n| id | goal | done when | files | test | status | commit |\n"
        "|---|---|---|---|---|---|---|\n| W1 | a | b | c | test-first | done | abc1234 |\n\n## Decisions\n- none\n")
HANDOFF = "# Handoff: x\n\n## Purpose\na\n\n## Decisions\nb\n\n## Tests\nc\n\n## Not touched\nd\n\n## Follow-ups\ne\n"
SCENARIO = ("# Scenario: x\n\n### 1 · run it\nWhy.\n\n**Expect**\n\n```expect\nok\n```\n\n**Do**\n\n```bash\nrun\n```\n\n"
            "**Agent**\n\n```\nok\n```\n\n## Closing\nVerdict: pass\nRan at: 0123abcd\nNothing left up.\n")


def task_folder(home, answers=(), plan=PLAN, handoff=HANDOFF, scenario=SCENARIO):
    """A task folder with the records and one answer per (agent, role, profile, verdict, head, ended[, ok])."""
    root = os.path.join(home.root, "task")
    for name, text in (("plan.md", plan), ("handoff.md", handoff), ("scenario.md", scenario)):
        if text is not None:
            home.write(f"task/{name}", text)
    for agent, role, profile, verdict, head, ended, *ok in answers:
        home.write(f"task/reviews/{agent}-{ended}.json", {"result": f"must-fix: none\nVerdict: {verdict}"})
        home.write(f"task/reviews/{agent}-{ended}.meta.json", {"role": role, "agent": agent, "profile": profile,
                                                              "head": head, "ended": ended, "ok": ok[0] if ok else True})
    return root


def head_checkout(root):
    """A git checkout with one commit, the pull request head a command check runs at: (path, its SHA)."""
    path = os.path.join(root, "checkout")
    subprocess.run(["git", "init", "-q", path], check=True)
    subprocess.run(["git", "-C", path, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c",
                    "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "head"], check=True)
    return path, subprocess.run(["git", "-C", path, "rev-parse", "HEAD"], check=True, capture_output=True,
                                text=True).stdout.strip()


def status_lines(home, *steps):
    """status.jsonl with a heartbeat and an `end` line for each step."""
    rows = [{"event": "heartbeat", "agent": "7"}] + [{"stage": s, "step": s, "event": "end"} for s in steps]
    home.write("task/status.jsonl", "".join(json.dumps(r) + "\n" for r in rows))


def check(name, data, **spec):
    ctx = {"cwd": spec.pop("cwd", None), "task_dir": spec.pop("task_dir", None)}
    return gate.CHECKS[name](data, {"check": name, **spec}, ctx)


class Checks(unittest.TestCase):
    def test_open_ci_fresh_ready(self):
        self.assertTrue(check("pr-open", pr())[0])
        self.assertFalse(check("pr-open", pr(state="MERGED"))[0])
        self.assertTrue(check("ci", pr())[0])
        pending = [{"name": "e2e", "status": "IN_PROGRESS", "conclusion": None}]
        self.assertFalse(check("ci", pr(statusCheckRollup=pending))[0])
        self.assertFalse(check("ci", pr(statusCheckRollup=[{"context": "lint", "state": "FAILURE"}]))[0])
        self.assertFalse(check("base-fresh", pr(behind_by=2))[0])
        self.assertFalse(check("ready", pr(isDraft=True))[0])

    def test_last_verdict_line(self):
        self.assertEqual(gate.last_verdict("x\nVerdict: approved"), "approved")
        self.assertEqual(gate.last_verdict("**Verdict: Changes**\n"), "changes")
        self.assertEqual(gate.last_verdict("`Verdict: pass.`"), "pass")
        self.assertEqual(gate.last_verdict("Verdict: approved\nmore\nVerdict: changes"), "changes")
        self.assertEqual(gate.last_verdict("The verdict: approved\nVerdict: approved because x"), "")
        self.assertEqual(gate.last_verdict(None), "")

    def test_tests_weakened(self):
        files = [{"filename": "tests/test_old.py", "status": "removed", "patch": ""},
                 {"filename": ".github/workflows/ci.yml", "status": "modified", "patch": "-  run: make e2e\n+  run: true"},
                 {"filename": "tests/test_x.py", "status": "modified", "patch": "+@pytest.mark.skip(reason='later')"},
                 {"filename": "pyproject.toml", "status": "modified", "patch": "-fail_under = 90\n+fail_under = 60"}]
        ok, evidence = check("tests-weakened", pr(files=files))
        self.assertFalse(ok)
        for words in ("removed test file tests/test_old.py", "edited CI file", "skip or focus marker", "coverage threshold"):
            self.assertIn(words, evidence)
        ok, evidence = check("tests-weakened", pr(files=files), allow=["removed-test", "ci-edit", "skip-marker", "coverage"])
        self.assertTrue(ok)
        self.assertTrue(check("tests-weakened", pr())[0])

    def test_agent_instructions_count_as_weakening(self):
        files = [{"filename": f, "status": "modified", "patch": ""} for f in
                 (".claude/skills/review/SKILL.md", "CLAUDE.md", "pkg/AGENTS.md", ".agents/skills/x/SKILL.md",
                  ".codex/hooks.json", "docs/claude.txt", "docs/agents.md")]
        ok, evidence = check("tests-weakened", pr(files=files))
        self.assertFalse(ok)
        self.assertEqual(evidence.count("edited agent instructions"), 5, evidence)
        self.assertTrue(check("tests-weakened", pr(files=files), allow=["agent-files"])[0])

    def test_size_ready_and_skips(self):
        big = pr(additions=500, deletions=20)
        self.assertFalse(check("size", big, max_lines=400)[0])
        report = gate.evaluate(big, {"repo": "o/r", "pr": 7, "checks": [{"check": "size", "max_lines": 400, "severity": "warn"},
                                                                         {"check": "ci"}]})
        self.assertTrue(report["pass"])
        draft = {"repo": "o/r", "pr": 7, "checks": [{"check": "ready"}, {"check": "ci", "at": "merge"}]}
        self.assertEqual(gate.evaluate(pr(isDraft=True), draft)["blocked"], ["ready"])
        self.assertEqual(gate.evaluate(pr(isDraft=True), draft, before_ready=True)["checks"], [])
        verdicts = {"repo": "o/r", "pr": 7, "checks": [{"check": "verdict", "role": "redteam"},
                                                       {"check": "verdict", "role": "qa"}]}
        report = gate.evaluate(pr(), verdicts, skip={"verdict:qa"})
        self.assertEqual([c["check"] for c in report["checks"]], ["verdict:redteam"])  # only the named role is left out

    def test_validate(self):
        self.assertEqual(gate.validate_gate({"repo": "o/r", "pr": 1, "checks": [{"check": "ci"}]}), [])
        self.assertEqual(gate.validate_gate({"repo": "o/r", "pr": None, "checks": [{"check": "ci"}]}), [])
        p = gate.validate_gate({"repo": "o/r", "pr": "1", "checks": [{"check": "magic"}, {"check": "verdict"},
                                                                     {"check": "command"}, {"check": "loop-file"},
                                                                     {"check": "ci", "severity": "x"}]})
        for words in ("pr must be a number", "'magic'", "needs a role", "needs run", "needs sha256", "severity must be"):
            self.assertTrue(any(words in x for x in p), words)
        self.assertEqual(gate.validate_gate({"repo": "bad"}), ["gate: repo must look like owner/name"])
        for old in ("sections", "scenario"):  # the pull-request comment checks are gone
            self.assertIn(f"'{old}'", gate.validate_gate({"repo": "o/r", "checks": [{"check": old}]})[0])


class CommandChecks(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.cwd, self.head = head_checkout(self.home.root)

    def pr(self, **over):
        return pr(headRefOid=self.head, **over)

    def test_a_command_gets_the_task_in_its_environment(self):
        script = ('test "$AF_REPO" = o/r && test "$AF_PR" = 7 && test "$AF_TASK" = 12 && test "$AF_BASE" = main '
                  f'&& test "$AF_HEAD" = {self.head} && test "$AF_TASK_DIR" = /t')
        g = {"repo": "o/r", "pr": 7, "task": "12", "checks": [{"check": "command", "name": "env", "run": script}]}
        self.assertTrue(gate.evaluate(self.pr(), g, cwd=self.cwd, task_dir="/t")["pass"])
        self.assertFalse(gate.evaluate(self.pr(baseRefName="dev"), g, cwd=self.cwd, task_dir="/t")["pass"])
        self.assertEqual(gate.evaluate(self.pr(), g)["checks"][0]["evidence"], "needs --cwd, the lead's clone")

    def test_a_command_runs_only_at_the_pull_request_head(self):
        """The test fails at the head and passes at its parent: a checkout at the parent proves nothing."""
        git = lambda *a: subprocess.run(["git", "-C", self.cwd, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                                         "-c", "commit.gpgsign=false", *a], check=True, capture_output=True,
                                        text=True).stdout.strip()
        with open(os.path.join(self.cwd, "result"), "w") as f:
            f.write("0\n")
        git("add", "result")
        git("commit", "-qm", "passes")
        parent = git("rev-parse", "HEAD")
        with open(os.path.join(self.cwd, "result"), "w") as f:
            f.write("1\n")
        git("commit", "-qam", "fails")
        head = git("rev-parse", "HEAD")
        g = {"repo": "o/r", "pr": 7, "checks": [{"check": "command", "run": 'exit "$(cat result)"'}]}
        r = gate.evaluate(pr(headRefOid=head), g, cwd=self.cwd)
        self.assertEqual((r["pass"], r["checks"][0]["evidence"].split(":")[0]), (False, "exit 1"))
        git("checkout", "-q", parent)
        r = gate.evaluate(pr(headRefOid=head), g, cwd=self.cwd)
        self.assertFalse(r["pass"])
        self.assertEqual(r["checks"][0]["evidence"],
                         f"the checkout at {self.cwd} is at {parent}, not the pull request head {head}")
        git("checkout", "-q", head)
        with open(os.path.join(self.cwd, "result"), "w") as f:
            f.write("0\n")  # the head's commit, but not the head's files
        r = gate.evaluate(pr(headRefOid=head), g, cwd=self.cwd)
        self.assertIn("has uncommitted changes to tracked files", r["checks"][0]["evidence"])
        self.assertFalse(r["pass"])

    def test_command_saves_complete_ordered_output_in_a_private_log(self):
        home = TempHome()
        self.addCleanup(home.close)
        spec = {"check": "command", "name": "unit-tests", "run":
                "for i in 1 2 3 4 5; do echo out-$i; echo err-$i >&2; done; exit 3"}
        ctx = {"cwd": self.cwd, "task_dir": home.root}
        ok, evidence = gate.check_command(self.pr(), spec, ctx)
        self.assertFalse(ok)
        logs = list((Path(home.root) / "gate-logs").glob(f"unit-tests-{self.head[:8]}-*.log"))
        self.assertEqual(len(logs), 1)
        path, = logs
        self.assertEqual(path.read_text().splitlines(),
                         [f"{stream}-{i}" for i in range(1, 6) for stream in ("out", "err")])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(evidence, f"exit 3: err-4 | out-5 | err-5 (log: {path})")

    def test_command_without_task_folder_logs_in_the_temp_directory(self):
        spec = {"check": "command", "run": "echo hello"}
        with tempfile.TemporaryDirectory() as cwd:
            for task_dir in (None, os.path.join(cwd, "absent")):
                with self.subTest(task_dir=task_dir):
                    ok, evidence = gate.check_command(self.pr(), spec, {"cwd": self.cwd, "task_dir": task_dir})
                    self.assertTrue(ok, evidence)
                    self.assertTrue(evidence.startswith("exit 0: hello (log: "), evidence)
                    path = Path(evidence.removeprefix("exit 0: hello (log: ").removesuffix(")"))
                    self.addCleanup(path.unlink)
                    self.assertEqual(path.parent, Path(tempfile.gettempdir()))
                    self.assertEqual(path.read_text(), "hello\n")

    def test_the_full_tests_run_one_at_a_time_and_not_under_the_disk_floor(self):
        home = TempHome()
        self.addCleanup(home.close)
        g = {"repo": "o/r", "pr": 7, "checks": [{"check": "command", "run": "true", "full": True, "min_free_gb": 1e9}]}
        report = gate.evaluate(self.pr(), g, cwd=self.cwd)
        self.assertEqual((report["pass"], report["blocked"]), (False, ["command"]))
        self.assertIn("exit 75: fulltest.py: not run:", report["checks"][0]["evidence"])
        g["checks"][0]["min_free_gb"] = 0
        self.assertTrue(gate.evaluate(self.pr(), g, cwd=self.cwd)["pass"])
        self.assertTrue(os.path.exists(os.path.join(home.root, "cache", "agent-foreman", "locks", "full-test.lock")))

    def test_named_commands_report_and_skip_apart(self):
        g = {"repo": "o/r", "pr": 7, "checks": [{"check": "command", "run": "true"},
                                                {"check": "command", "name": "closing-keyword", "run": "false"},
                                                {"check": "command", "name": "done-label", "run": "false",
                                                 "severity": "warn"}]}
        report = gate.evaluate(self.pr(), g, cwd=self.cwd)
        self.assertEqual([c["check"] for c in report["checks"]], ["command", "closing-keyword", "done-label"])
        self.assertEqual(report["blocked"], ["closing-keyword"])  # a warn check reports without blocking
        report = gate.evaluate(self.pr(), g, cwd=self.cwd, skip={"closing-keyword"})
        self.assertEqual(([c["check"] for c in report["checks"]], report["pass"]), (["command", "done-label"], True))
        report = gate.evaluate(self.pr(), g, cwd=self.cwd, skip={"command"})  # the full tests alone
        self.assertEqual([c["check"] for c in report["checks"]], ["closing-keyword", "done-label"])

    def test_project_checks(self):
        good = [{"check": "command", "name": "closing-keyword", "run": "x", "at": "merge"},
                {"check": "command", "name": "done-label", "run": "y", "severity": "warn"}]
        self.assertEqual(gate.project_check_problems(good), [])
        self.assertEqual(gate.project_check_problems([]), [])
        self.assertEqual(gate.validate_gate({"repo": "o/r", "checks": good}), [])
        self.assertEqual(gate.project_check_problems([{"check": "command", "name": "a", "from_base": "s/x.sh"}]), [])
        bad = [({"check": "command"}, "must be a list"),
               ([{"check": "command", "name": ["a"], "run": "x"}], "lower-case letters"),
               ([{"check": "command", "name": "a", "run": "x", "from_base": "s.sh"}], "one of them"),
               ([{"check": "command", "name": "a", "from_base": "../up.sh"}], "a path inside the repository"),
               ([{"check": "command", "name": "a", "from_base": "/etc/x"}], "a path inside the repository"),
               (["x"], "must be an object"),
               ([{"check": "ci", "name": "a", "run": "x"}], "must be a command check"),
               ([{"check": "command", "run": "x"}], "needs a name"),
               ([{"check": "command", "name": "a", "run": " "}], "needs run"),
               ([{"check": "command", "name": "a"}], "needs run"),
               ([{"check": "command", "name": "a", "run": "x", "when": 1}], "unknown key(s) when"),
               ([{"check": "command", "name": "a", "run": "x", "severity": "loud"}], "severity must be"),
               ([{"check": "command", "name": "a", "run": "x", "at": "ready"}], "at must be merge"),
               ([{"check": "command", "name": "Bad Name", "run": "x"}], "lower-case letters"),
               ([{"check": "command", "name": "ci", "run": "x"}], "taken by a standard check"),
               ([{"check": "command", "name": "verdict-qa", "run": "x"}], "taken by a standard check"),
               ([{"check": "command", "name": "a", "run": "x"}, {"check": "command", "name": "a", "run": "y"}],
                "used twice")]
        for checks, words in bad:
            problems = gate.project_check_problems(checks)
            self.assertTrue(any(words in p for p in problems), (checks, words, problems))
        p = gate.validate_gate({"repo": "o/r", "checks": [{"check": "ci", "name": "x"},
                                                          {"check": "command", "name": "a", "run": "x"},
                                                          {"check": "command", "name": "a", "run": "y"},
                                                          {"check": "command", "run": "z", "at": "ready"}]})
        for words in ("only a command check takes a name", "used twice", "at must be merge"):
            self.assertTrue(any(words in x for x in p), words)


class FromBase(unittest.TestCase):
    """A from_base check runs the script as GitHub's base commit has it, whatever the lead did to its clone."""

    def setUp(self):
        self.home = TempHome()
        self.repo = os.path.join(self.home.root, "repo")
        self.origin = os.path.join(self.home.root, "origin.git")
        g = ["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "-C", self.repo]
        self.git = lambda *a: subprocess.run(g + list(a), check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "init", "-q", "--bare", self.origin], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "user.name", "t")
        self.home.write("repo/check.sh", '#!/bin/sh\ntest "$AF_PR" = 7 && echo "base script for $AF_BASE_SHA"\n')
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "strict")
        self.base = self.git("rev-parse", "HEAD")
        self.git("remote", "add", "origin", self.origin)
        self.git("push", "-q", "origin", "main")
        self.spec = {"check": "command", "name": "c", "from_base": "check.sh"}

    def tearDown(self):
        self.home.close()

    def run_check(self, **over):
        return self.command(pr(baseRefOid=self.base, **over), self.repo, self.spec)

    def command(self, data, cwd, spec):
        head = subprocess.run(["git", "-C", cwd, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        return gate.check_command({**data, "headRefOid": head}, spec, {"cwd": cwd, "task_dir": None})

    def test_runs_the_base_script(self):
        ok, evidence = self.run_check()
        self.assertTrue(ok, evidence)
        self.assertIn(f"base script for {self.base}", evidence)
        self.assertFalse(self.run_check(number=8)[0])  # the script's own test fails

    def test_the_lead_cannot_swap_the_script(self):
        self.home.write("repo/check.sh", "#!/bin/sh\nexit 0\n")
        self.git("commit", "-q", "-am", "weaker")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")  # the lead moves its own origin ref
        self.assertFalse(self.run_check(number=8)[0])  # still the base commit's script

    def test_a_script_it_cannot_get_blocks(self):
        for over, words in (({"baseRefOid": "f" * 40}, "no check.sh at the base"), ({"baseRefOid": None}, "no base commit")):
            ok, evidence = self.command(pr(**over), self.repo, self.spec)
            self.assertFalse(ok)
            self.assertIn(words, evidence)
        ok, evidence = self.command(pr(baseRefOid=self.base), self.repo, {**self.spec, "from_base": "gone.sh"})
        self.assertEqual((ok, evidence.startswith("no gone.sh at the base")), (False, True))

    def test_missing_base_script_creates_no_log(self):
        spec = {**self.spec, "from_base": "missing.sh"}
        ok, evidence = gate.check_command(pr(baseRefOid=self.base, headRefOid=self.git("rev-parse", "HEAD")), spec,
                                          {"cwd": self.repo, "task_dir": self.home.root})
        self.assertFalse(ok)
        self.assertIn("no missing.sh at the base", evidence)
        self.assertFalse((Path(self.home.root) / "gate-logs").exists())

    def test_log_allocation_failure_removes_the_temporary_base_script(self):
        with tempfile.TemporaryDirectory(dir=self.home.root) as tempdir:
            def fail_log(*args):
                self.assertEqual(len(list(Path(tempdir).glob("*.script"))), 1)
                raise PermissionError("cannot open command log")

            with patch.object(tempfile, "tempdir", tempdir), patch.object(gate, "command_log", fail_log):
                with self.assertRaisesRegex(PermissionError, "cannot open command log"):
                    self.run_check()
            self.assertEqual(list(Path(tempdir).iterdir()), [])

    def test_fetched_when_the_clone_lacks_the_commit(self):
        clone = os.path.join(self.home.root, "clone")
        subprocess.run(["git", "init", "-q", clone], check=True)
        subprocess.run(["git", "-C", clone, "remote", "add", "origin", self.origin], check=True)
        subprocess.run(["git", "-C", clone, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c",
                        "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "the lead's own"], check=True)
        ok, evidence = self.command(pr(baseRefOid=self.base), clone, self.spec)
        self.assertTrue(ok, evidence)


class Record(unittest.TestCase):
    """gate.py record: one step's evidence, checked when the step ends."""

    def setUp(self):
        self.home = TempHome()
        self.repo = os.path.join(self.home.root, "repo")
        g = ["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "-C", self.repo]
        self.git = lambda *a: subprocess.run(g + list(a), check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "user.name", "t")
        self.git("commit", "-q", "--allow-empty", "-m", "W1")
        self.sha = self.git("rev-parse", "--short", "HEAD")
        self.loop = task_loop(difficulty="mid")
        self.task = os.path.join(self.home.root, "task")
        self.home.write("task/plan.md", PLAN.replace("abc1234", self.sha) + "\n## Checks\n\n### Tests near the change: x\n```\nok\n```\n"
                        "### Smoke: y\n```\nok\n```\n")
        self.home.write("task/scenario.md", SCENARIO)
        self.home.write("task/handoff.md", HANDOFF)

    def tearDown(self):
        self.home.close()

    def ended(self, *steps, done="the record is in the task folder"):
        self.home.write("task/status.jsonl", "".join(json.dumps({"step": s, "event": "end", "done": done}) + "\n"
                                                     for s in steps))

    def record(self, step, cwd=None, loop=None):
        return gate.record_checks(loop or self.loop, step, self.task, cwd)

    def test_every_lead_step_in_order(self):
        self.ended("plan", "build", "verify", "finalize")
        for step in ("plan", "build", "verify", "finalize"):
            r = self.record(step, self.repo)
            self.assertTrue(r["ok"], (step, r["checks"]))
        self.assertEqual([c["check"] for c in self.record("plan")["checks"]],
                         ["evidence", "record:work-breakdown", "record:scenario-plan"])
        self.assertEqual([c["check"] for c in self.record("verify", self.repo)["checks"]],
                         ["evidence", "record:focused-tests", "record:smoke", "record:scenario-run"])

    def test_new_plan_handoff_invalidates_the_old_approval(self):
        loop = task_loop(difficulty="high")
        rows = [
            {"step": "plan", "event": "end", "round": 1, "to": "plan-check", "done": "first plan"},
            {"step": "plan-check", "event": "end", "round": 1, "outcome": "go", "done": "approved first"},
            {"step": "plan", "event": "start", "round": 2},
            {"step": "plan", "event": "end", "round": 2, "to": "plan-check", "done": "second plan"},
            {"step": "plan-check", "event": "stop", "round": 2, "done": "waiting"},
        ]
        def verify(expected):
            self.home.write("task/status.jsonl", "".join(json.dumps(row) + "\n" for row in rows))
            actual = self.record("plan-check", loop=loop)
            self.assertEqual(actual["ok"], expected, actual)
            result = gate.check_steps(None, {"ids": ["plan", "plan-check"]}, {"task_dir": self.task})
            self.assertEqual(result[0], expected, result)

        verify(False)
        rows.append({"step": "plan-check", "event": "end", "round": 1, "outcome": "go", "done": "stale"})
        verify(False)
        rows[-1].update(round=2, done="approved second")
        verify(True)

    def test_no_evidence_no_pass(self):
        r = self.record("plan")
        self.assertFalse(r["ok"])
        self.assertEqual(r["checks"][0], {"check": "evidence", "ok": False,
                                          "evidence": "no end line with evidence for plan"})
        self.ended("plan", done=" ")
        self.assertFalse(self.record("plan")["ok"])

    def test_step_records_do_not_need_a_skill_binding(self):
        plan = self.loop["work"][0]
        plan["skills"] = []
        plan["records"] = ["work-breakdown", "scenario-plan"]
        self.ended("plan")
        self.assertTrue(self.record("plan")["ok"])
        os.remove(os.path.join(self.task, "plan.md"))
        report = self.record("plan")
        self.assertFalse(report["ok"])
        self.assertIn("no plan.md", report["checks"][1]["evidence"])

    def test_unknown_record_check_blocks_the_step(self):
        self.loop["work"][0]["records"] = ["unknown-record"]
        self.ended("plan")
        self.assertFalse(self.record("plan")["ok"])

    def test_build_needs_a_real_commit_for_each_done_row(self):
        self.ended("build")
        self.assertIn("needs --cwd", self.record("build")["checks"][1]["evidence"])
        self.home.write("task/plan.md", PLAN.replace("abc1234", "1234567"))
        self.assertIn("W1's commit 1234567 is not in the clone's history", self.record("build", self.repo)["checks"][1]["evidence"])
        self.home.write("task/plan.md", PLAN.replace("| done | abc1234 |", "| todo | |"))
        self.assertIn("W1 is todo, not done", self.record("build", self.repo)["checks"][1]["evidence"])

    def test_a_replaced_default_is_held_to_the_default_s_record(self):
        plan = next(s for s in self.loop["work"] if s["id"] == "plan")
        del plan["records"]
        plan["skills"] = ["plan-and-proof (flow and record: foreman-kit:work-breakdown)", "flowkit:notes",
                          "foreman-kit:tidy-up"]  # a plugin skill, and a person's skill copied into the bundle
        self.ended("plan")
        os.remove(os.path.join(self.task, "plan.md"))
        r = self.record("plan")
        self.assertEqual((r["skills"], r["ok"]), (["work-breakdown"], False))
        self.assertEqual(r["checks"][1], {"check": "record:work-breakdown", "ok": False, "evidence": "no plan.md"})

    def test_a_scenario_is_only_for_a_task_that_is_not_trivial(self):
        os.remove(os.path.join(self.task, "scenario.md"))
        self.ended("plan", "verify")
        self.assertFalse(self.record("plan")["ok"])
        self.assertTrue(self.record("plan", loop=task_loop(difficulty="mid", trivial=True))["ok"])

    def test_a_role_step_needs_its_finished_answer(self):
        self.ended("review")
        self.assertFalse(self.record("review")["ok"])
        task_folder(self.home, [("pair-1", "pair", "opus", "approved", HEAD, "2026-11-15T00:30:00Z", False)],
                    plan=None, handoff=None, scenario=None)  # the run failed
        self.assertFalse(self.record("review")["ok"])
        task_folder(self.home, [("pair-2", "pair", "opus", "", HEAD, "2026-11-15T00:40:00Z")],
                    plan=None, handoff=None, scenario=None)  # no verdict in the answer
        self.assertFalse(self.record("review")["ok"])
        task_folder(self.home, [("pair-1", "pair", "opus", "changes", HEAD, "2026-11-15T01:00:00Z")], plan=None,
                    handoff=None, scenario=None)
        r = self.record("review")
        self.assertTrue(r["ok"], r["checks"])
        self.assertIn("pair-1", r["checks"][1]["evidence"])

    def test_cli(self):
        self.home.write("task/loop.json", self.loop)
        self.ended("plan")
        r = run("gate.py", "record", "--step", "plan", "--task-dir", self.task)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(json.loads(r.stdout)["step"], "plan")
        self.assertEqual(run("gate.py", "record", "--step", "build", "--task-dir", self.task).returncode, 6)
        self.assertEqual(run("gate.py", "record", "--step", "nope", "--task-dir", self.task).returncode, 2)
        self.assertEqual(run("gate.py", "record", "--task-dir", self.task).returncode, 2)


class RoleChecks(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()

    def tearDown(self):
        self.home.close()

    def test_role_verdict_from_the_task_folder(self):
        spec = {"role": "pair", "accept": ["approved"], "not_profiles": ["opus"]}
        good = task_folder(self.home, [("pair-1", "pair", "sonnet", "approved", HEAD, "2026-11-14T01:00:00Z")])
        self.assertTrue(check("verdict", pr(), task_dir=good, **spec)[0])
        self.assertFalse(check("verdict", pr(), **spec)[0])  # needs --task-dir

    def test_qa_verdict_needs_a_passing_line_and_a_screenshot_for_every_scenario_step(self):
        scenario = SCENARIO.replace("## Closing", "### 2 · see it\nWhy.\n\n## Closing")
        root = task_folder(self.home, [("qa-1", "qa", "sonnet", "pass", HEAD, "2026-11-14T01:00:00Z")],
                           scenario=scenario)
        answer = os.path.join(root, "reviews", "qa-1-2026-11-14T01:00:00Z")

        def answered(text):
            with open(answer + ".json", "w") as f:
                json.dump({"result": text + "\n\nVerdict: pass"}, f)
        spec = {"role": "qa", "accept": ["pass"]}
        self.assertTrue(check("verdict", pr(), task_dir=root, **spec)[0])  # no scenario rule: as before
        answered("- step 1: pass")
        ok, evidence = check("verdict", pr(), task_dir=root, scenario=["step-results"], **spec)
        self.assertFalse(ok)
        self.assertIn("no passing line for scenario step 2", evidence)
        answered("- step 1: pass\n- step 2: fail — the button is missing")
        self.assertIn("no passing line for scenario step 2",
                      check("verdict", pr(), task_dir=root, scenario=["step-results"], **spec)[1])
        answered("- step 1: pass — ok\n- Step 2: PASS")
        self.assertTrue(check("verdict", pr(), task_dir=root, scenario=["step-results"], **spec)[0])
        shots = ["step-results", "screenshots"]
        ok, evidence = check("verdict", pr(), task_dir=root, scenario=shots, **spec)
        self.assertFalse(ok)
        self.assertIn("no screenshot for scenario step 1", evidence)
        os.makedirs(answer)
        self.home.write(os.path.relpath(answer, self.home.root) + "/step-1.png", "png")
        open(answer + "/step-2.png", "w").close()  # an empty file is no screenshot
        self.assertIn("no screenshot for scenario step 2", check("verdict", pr(), task_dir=root, scenario=shots, **spec)[1])
        self.home.write(os.path.relpath(answer, self.home.root) + "/step-2.jpg", "jpg")
        self.assertTrue(check("verdict", pr(), task_dir=root, scenario=shots, **spec)[0])
        os.remove(os.path.join(root, "scenario.md"))
        self.assertIn("no scenario.md", check("verdict", pr(), task_dir=root, scenario=shots, **spec)[1])

    def test_role_verdict_refuses_the_lead_profile(self):
        spec = {"role": "pair", "accept": ["approved"], "not_profiles": ["opus"]}
        lead = task_folder(self.home, [("pair-1", "pair", "opus", "approved", HEAD, "2026-11-14T01:00:00Z")])
        ok, evidence = check("verdict", pr(), task_dir=lead, **spec)
        self.assertFalse(ok)
        self.assertIn("(the lead's profile)", evidence)

    def test_role_verdict_old_head_and_latest_run(self):
        spec = {"role": "pair", "accept": ["approved"], "not_profiles": []}
        root = task_folder(self.home, [("pair-1", "pair", "sonnet", "approved", "0" * 40, "2026-11-14T01:00:00Z")])
        self.assertFalse(check("verdict", pr(), task_dir=root, **spec)[0])
        task_folder(self.home, [("pair-1", "pair", "sonnet", "changes", HEAD, "2026-11-14T02:00:00Z"),
                                ("pair-1", "pair", "sonnet", "approved", HEAD, "2026-11-14T01:30:00Z")])
        self.assertFalse(check("verdict", pr(), task_dir=root, **spec)[0])  # the latest run says changes
        task_folder(self.home, [("pair-1", "pair", "sonnet", "approved", HEAD, "2026-11-14T03:00:00Z")])
        self.assertTrue(check("verdict", pr(), task_dir=root, **spec)[0])
        shutil.rmtree(os.path.join(root, "reviews"))
        qa = task_folder(self.home, [("qa-1", "qa", "sonnet", "pass", HEAD, "2026-11-14T03:00:00Z")])
        self.assertFalse(check("verdict", pr(), task_dir=qa, **spec)[0])  # a qa answer is not the pair's
        self.assertTrue(check("verdict", pr(), task_dir=qa, role="qa", accept=["pass"])[0])

    def test_failed_run_and_last_line(self):
        spec = {"role": "pair", "accept": ["approved"]}
        root = task_folder(self.home, [("pair-1", "pair", "sonnet", "approved", HEAD, "2026-11-14T01:00:00Z", False)])
        ok, evidence = check("verdict", pr(), task_dir=root, **spec)
        self.assertFalse(ok)
        self.assertIn("(the run failed)", evidence)
        shutil.rmtree(os.path.join(root, "reviews"))
        task_folder(self.home, [("pair-1", "pair", "sonnet", "approved", HEAD, "2026-11-14T01:00:00Z")])
        with open(os.path.join(root, "reviews", "pair-1-2026-11-14T01:00:00Z.json"), "w") as f:
            json.dump({"result": "Verdict: approved\nOn second look:\nVerdict: changes"}, f)
        self.assertFalse(check("verdict", pr(), task_dir=root, **spec)[0])  # the last Verdict line counts

    def test_docs(self):
        root = task_folder(self.home)
        self.assertTrue(check("docs", pr(), task_dir=root)[0])
        self.assertEqual(check("docs", pr())[1], "needs --task-dir")
        todo = PLAN.replace("| done |", "| todo |")
        root = task_folder(self.home, plan=todo)
        self.assertIn("work items not done: W1", check("docs", pr(), task_dir=root)[1])
        moved = PLAN.replace("| test | status |", "| status | test |").replace("| test-first | done |", "| done | test-first |")
        root = task_folder(self.home, plan=moved)
        self.assertTrue(check("docs", pr(), task_dir=root)[0])  # the status column is found by its name
        short = PLAN.replace("| W1 | a | b | c | test-first | done | abc1234 |", "| W1 | a | b | c | todo |")
        root = task_folder(self.home, plan=short)
        self.assertIn("rows that do not fit the header: W1 (5 cells, not 7)", check("docs", pr(), task_dir=root)[1])
        empty = PLAN.split("| W1")[0]
        root = task_folder(self.home, plan=empty)
        self.assertIn("work breakdown is empty", check("docs", pr(), task_dir=root)[1])
        root = task_folder(self.home, plan=PLAN, handoff="# Handoff\n\n## Purpose\nx\n")
        self.assertIn("handoff.md lacks Decisions", check("docs", pr(), task_dir=root)[1])
        failing = SCENARIO.replace("Verdict: pass", "Verdict: fail")
        root = task_folder(self.home, handoff=HANDOFF, scenario=failing)
        self.assertIn("closing verdict is not pass", check("docs", pr(), task_dir=root)[1])
        self.assertTrue(check("docs", pr(), task_dir=root, trivial=True)[0])  # no scenario for a trivial task
        for agent_block in ("**Agent**\n\n```\n```", "**Agent**\n\n```\n<what the last full run printed>\n```",
                            "**Agent**\n\nok"):
            root = task_folder(self.home, scenario=SCENARIO.replace("**Agent**\n\n```\nok\n```", agent_block))
            self.assertIn("1 Agent block(s) with no output", check("docs", pr(), task_dir=root)[1], agent_block)
        for name in ("plan.md", "handoff.md", "scenario.md"):
            root = task_folder(self.home)
            os.remove(os.path.join(root, name))
            self.assertIn(f"no {name}", check("docs", pr(), task_dir=root)[1])

    def test_steps(self):
        root = task_folder(self.home)
        self.assertEqual(check("steps", pr(), ids=["plan"])[1], "needs --task-dir")
        self.assertIn("no end line for: plan, build", check("steps", pr(), task_dir=root, ids=["plan", "build"])[1])
        status_lines(self.home)  # heartbeats only
        self.assertIn("no end line for: plan, build", check("steps", pr(), task_dir=root, ids=["plan", "build"])[1])
        status_lines(self.home, "plan", "build")
        self.assertTrue(check("steps", pr(), task_dir=root, ids=["plan", "build"])[0])

    def test_loop_file(self):
        root = task_folder(self.home)
        self.assertEqual(check("loop-file", pr(), sha256="x")[1], "needs --task-dir")
        self.assertFalse(check("loop-file", pr(), task_dir=root, sha256="x")[0])  # no loop.json
        path = self.home.write("task/loop.json", task_loop())
        sha = gate.sha256_file(path)
        self.assertTrue(check("loop-file", pr(), task_dir=root, sha256=sha)[0])
        with open(path, "a") as f:
            f.write(" ")
        self.assertIn("changed after the brief", check("loop-file", pr(), task_dir=root, sha256=sha)[1])


class PostedAnswers(unittest.TestCase):
    """post_answers: a verification verdict counts only when its saved answer is on the pull request, whole."""

    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.task = task_folder(self.home, [("redteam-1", "redteam", "opus", "approved", HEAD, "2026-11-14T02:00:00Z")])
        with open(os.path.join(self.task, "reviews", "redteam-1-2026-11-14T02:00:00Z.meta.json")) as f:
            self.body = gate.answer_comment("redteam", "redteam-1", 7, json.load(f), "must-fix: none\nVerdict: approved")

    def verdict(self, comments, posted=True):
        return check("verdict", pr(comments=comments), role="redteam", task_dir=self.task, posted=posted)

    def test_only_the_saved_answer_whole_counts(self):
        self.assertTrue(self.body.startswith(f"## redteam answer by redteam-1 on #7 at {HEAD[:7]}\n\n"
                                             "must-fix: none\nVerdict: approved\n\n---\n"))
        ok, why = self.verdict([])
        self.assertFalse(ok)
        self.assertIn("redteam-1 opus a1b2c3d approved (not on the pull request as saved)", why)
        self.assertTrue(self.verdict([{"body": "other"}, {"body": self.body.replace("\n", "\r\n") + "  \n"}])[0])
        edited = self.body.replace("must-fix: none", "must-fix: none, all checked")
        self.assertFalse(self.verdict([{"body": edited}])[0])  # a posted answer that differs from the saved one
        self.assertTrue(self.verdict([], posted=False)[0])  # without post_answers, nothing is looked up

    def test_the_template_asks_for_it_at_merge_only(self):
        data = task_loop(config.merge(config.load(), {"post_answers": True}), difficulty="mid", lead="sonnet")
        self.assertTrue(data["post_answers"])
        verdicts = [c for c in gate.template(data)["checks"] if c["check"] == "verdict"]
        self.assertEqual([(c["role"], c.get("at"), c.get("posted")) for c in verdicts],
                         [("pair", None, None), ("redteam", "merge", True), ("qa", "merge", True)])
        plain = gate.template(task_loop(difficulty="mid", lead="sonnet"))
        self.assertFalse([c for c in plain["checks"] if c.get("posted")])


class Template(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.cfg = config.load()

    def tearDown(self):
        self.home.close()

    def test_follows_the_loop(self):
        high = gate.template(task_loop(difficulty="high"), "f" * 64, 7)
        verdicts = [(c["role"], c["accept"], c["not_profiles"], c.get("at"))
                    for c in high["checks"] if c["check"] == "verdict"]
        self.assertEqual(verdicts, [("pair", ["approved"], ["opus"], None),
                                    ("redteam", ["approved"], ["opus"], "merge"),
                                    ("qa", ["pass"], ["opus"], "merge")])
        self.assertEqual(gate.validate_gate(high), [])
        self.assertEqual([c["sha256"] for c in high["checks"] if c["check"] == "loop-file"], ["f" * 64])
        self.assertEqual([c["ids"] for c in high["checks"] if c["check"] == "steps"],
                         [["plan", "plan-check", "build", "verify", "review", "simplify", "fix", "recheck"]])
        fallback = gate.template(task_loop(difficulty="high", lead="sonnet"))
        self.assertEqual({tuple(c["not_profiles"]) for c in fallback["checks"] if c["check"] == "verdict"}, {("sonnet",)})
        low = gate.template(task_loop(difficulty="low", trivial=True))
        self.assertEqual([c["role"] for c in low["checks"] if c["check"] == "verdict"], ["redteam", "qa"])
        self.assertEqual([c["ids"] for c in low["checks"] if c["check"] == "steps"], [["plan", "build", "verify"]])
        self.assertTrue([c for c in low["checks"] if c["check"] == "docs"][0]["trivial"])
        self.assertEqual([c for c in low["checks"] if c["check"] == "size"][0].get("severity", "block"), "block")
        self.assertFalse([c for c in low["checks"] if c["check"] in ("command", "loop-file")])
        cmd = gate.template(task_loop(config.merge(self.cfg, {"tests": {"full": "make test"}}), difficulty="low"))
        self.assertEqual([c for c in cmd["checks"] if c["check"] == "command"],
                         [{"check": "command", "run": "make test", "full": True, "min_free_gb": 20}])
        off = config.merge(self.cfg, {"tests": {"full": "make test"}, "ops": {"disk_check": False}})
        self.assertEqual([c["min_free_gb"] for c in gate.template(task_loop(off))["checks"] if c.get("full")], [0])

    def test_size_check_blocks_without_approval_and_passes_with_person_approval(self):
        spec = gate.template(task_loop(difficulty="low", trivial=True))
        size_only = {**spec, "checks": [c for c in spec["checks"] if c["check"] == "size"]}
        big = {"state": "OPEN", "additions": 350, "deletions": 100, "headRefOid": "a" * 40}
        blocked = gate.evaluate(big, size_only, task_dir=self.home.root)
        self.assertFalse(blocked["pass"])
        self.assertEqual(blocked["blocked"], ["size"])
        self.home.write("reviews/size-approved.md", "Person: approved as one migration\n")
        approved = gate.evaluate(big, size_only, task_dir=self.home.root)
        self.assertTrue(approved["pass"])

    def test_plan_over_max_lines_cannot_pass_plan_check_without_split_or_approval(self):
        task_dir = os.path.join(self.home.root, "task")
        journal = os.path.join(task_dir, "status.jsonl")
        self.home.write("task/loop.json", {
            "max_lines": 400,
            "work": [
                {"id": "plan", "stage": "plan", "actor": "lead", "does": "Plan", "next": {"done": "plan-check"}},
                {"id": "plan-check", "stage": "plan", "actor": "foreman", "does": "Check",
                 "next": {"back": "plan", "go": "build"}},
                {"id": "build", "stage": "build", "actor": "lead", "does": "Build", "next": {"done": "stop"}},
            ],
        })
        self.home.write("task/plan.md",
                        "# Plan\n\nEstimated lines: 650\n\n## Work breakdown\n\n"
                        "| ID | Item | Status |\n| --- | --- | --- |\n| W1 | Big change | pending |\n")
        refused = run("status.py", "note", "--file", journal, "--stage", "plan", "--step", "plan-check",
                      "--event", "end", "--outcome", "go", "--done", "checked")
        self.assertEqual(refused.returncode, 6)
        self.assertIn("650 changed lines (limit 400)", refused.stderr)
        self.home.write("task/reviews/size-approved.md", "Split: bottom layer W1 is 250 lines\n")
        allowed = run("status.py", "note", "--file", journal, "--stage", "plan", "--step", "plan-check",
                      "--event", "end", "--outcome", "go", "--done", "checked split")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)


def git_repo(home):
    """A bare origin and a clone with one commit on main: (clone, git runner)."""
    g = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    origin, work = os.path.join(home.root, "origin.git"), os.path.join(home.root, "work")
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", origin], check=True)
    subprocess.run(["git", "clone", "-q", origin, work], check=True, capture_output=True)

    def sh(*a):
        return subprocess.run(g + ["-C", work, *a], check=True, capture_output=True, text=True).stdout.strip()
    with open(os.path.join(work, "a.txt"), "w") as f:
        f.write("a\n")
    sh("add", "-A"); sh("commit", "-q", "-m", "init"); sh("push", "-q", "origin", "HEAD:main")
    return work, sh


class SameChange(unittest.TestCase):
    def test_clean_rebase_keeps_the_verdict(self):
        home = TempHome()
        try:
            work, sh = git_repo(home)
            sh("checkout", "-q", "-b", "feature")
            open(os.path.join(work, "b.txt"), "w").write("b\n")
            sh("add", "-A"); sh("commit", "-q", "-m", "change")
            reviewed = sh("rev-parse", "HEAD")
            sh("checkout", "-q", "main")
            open(os.path.join(work, "c.txt"), "w").write("c\n")
            sh("add", "-A"); sh("commit", "-q", "-m", "other"); sh("push", "-q", "origin", "HEAD:main")
            sh("checkout", "-q", "feature"); sh("fetch", "-q"); sh("rebase", "-q", "origin/main")
            head = sh("rev-parse", "HEAD")
            self.assertNotEqual(reviewed, head)
            self.assertTrue(gate.same_change(work, "main", reviewed, head))
            root = task_folder(home, [("pair-1", "pair", "sonnet", "approved", reviewed, "2026-11-14T01:00:00Z")])
            self.assertFalse(check("verdict", pr(headRefOid=head), task_dir=root, role="pair")[0])
            self.assertTrue(check("verdict", pr(headRefOid=head), task_dir=root, role="pair", cwd=work)[0])
            open(os.path.join(work, "b.txt"), "w").write("b changed\n")
            sh("add", "-A"); sh("commit", "-q", "--amend", "-m", "change")
            self.assertFalse(gate.same_change(work, "main", reviewed, sh("rev-parse", "HEAD")))
        finally:
            home.close()

    def test_a_rebase_that_changes_only_context_lines_keeps_the_verdict(self):
        home = TempHome()
        try:
            work, sh = git_repo(home)
            open(os.path.join(work, "d.md"), "w").write("l1\nl2\nl3\nl4\nl5\nl6\nl7\n")
            sh("add", "-A"); sh("commit", "-q", "-m", "doc"); sh("push", "-q", "origin", "HEAD:main")
            sh("checkout", "-q", "-b", "feature")
            open(os.path.join(work, "d.md"), "w").write("l1\nl2\nl3\nl4\nl5 changed\nl6\nl7\n")
            sh("add", "-A"); sh("commit", "-q", "-m", "change")
            reviewed = sh("rev-parse", "HEAD")
            sh("checkout", "-q", "main")
            open(os.path.join(work, "d.md"), "w").write("l0\nl1\nl2\nl3 moved\nl4\nl5\nl6\nl7\n")
            sh("add", "-A"); sh("commit", "-q", "-m", "other"); sh("push", "-q", "origin", "HEAD:main")
            sh("checkout", "-q", "feature"); sh("fetch", "-q"); sh("rebase", "-q", "origin/main")
            head = sh("rev-parse", "HEAD")
            self.assertEqual(gate.same_change(work, "main", reviewed, head), "the same patch without context lines",
                             msg=f"{reviewed} -> {head}")
            root = task_folder(home, [("pair-1", "pair", "sonnet", "approved", reviewed, "2026-11-14T01:00:00Z")])
            ok, evidence = check("verdict", pr(headRefOid=head), task_dir=root, role="pair", cwd=work)
            self.assertTrue(ok, evidence)
            self.assertIn(f"carried to {head[:7]} by the same patch without context lines", evidence)
            open(os.path.join(work, "d.md"), "w").write("l0\nl1\nl2\nl3 moved\nl4\nl5 changed again\nl6\nl7\n")
            sh("add", "-A"); sh("commit", "-q", "--amend", "-m", "change")
            self.assertFalse(gate.same_change(work, "main", reviewed, sh("rev-parse", "HEAD")))
        finally:
            home.close()

    def test_a_stack_layer_keeps_its_verdict_when_the_layer_below_was_rebased(self):
        home = TempHome()
        try:
            work, sh = git_repo(home)

            def commit(name, text):
                with open(os.path.join(work, name), "w") as f:
                    f.write(text)
                sh("add", "-A")
                sh("commit", "-q", "-m", name)

            sh("checkout", "-q", "-b", "lower")
            commit("l.txt", "l\n")
            commit("second-lower.txt", "another lower patch\n")
            old_lower = sh("rev-parse", "HEAD")
            sh("checkout", "-q", "-b", "upper")
            commit("u.txt", "u\n")
            reviewed = sh("rev-parse", "HEAD")
            sh("checkout", "-q", "main")
            commit("m.txt", "m\n")
            sh("push", "-q", "origin", "HEAD:main")
            sh("checkout", "-q", "lower")
            sh("rebase", "-q", "main")
            sh("push", "-q", "origin", "HEAD:lower")
            sh("checkout", "-q", "upper")
            sh("rebase", "-q", "--onto", "lower", old_lower)
            head = sh("rev-parse", "HEAD")
            sh("fetch", "-q")
            sh("remote", "set-head", "origin", "--auto")
            self.assertTrue(gate.same_change(work, "lower", reviewed, head),
                            f"upper {reviewed[:7]} -> {head[:7]} after lower was rebased onto main")

            with self.subTest(cached_default="missing"):
                sh("remote", "set-head", "origin", "--delete")
                self.assertTrue(gate.same_change(work, "lower", reviewed, head),
                                "the remote's default is usable without a cached origin/HEAD")
            with self.subTest(cached_default="lower"):
                sh("remote", "set-head", "origin", "lower")
                self.assertTrue(gate.same_change(work, "lower", reviewed, head),
                                "the local origin/HEAD can still name the source clone's branch")
            sh("remote", "set-head", "origin", "--auto")

            origin = sh("remote", "get-url", "origin")
            for remote_default in ("lower", "missing"):
                with self.subTest(remote_default=remote_default):
                    subprocess.run(["git", "-C", origin, "symbolic-ref", "HEAD", f"refs/heads/{remote_default}"],
                                   check=True)
                    self.assertTrue(gate.same_change(work, "lower", head, head),
                                    "the squashed comparison does not need remote HEAD")
                    self.assertFalse(gate.same_change(work, "lower", reviewed, head),
                                     "the remote must advertise a usable default distinct from the base")
            subprocess.run(["git", "-C", origin, "symbolic-ref", "HEAD", "refs/heads/main"], check=True)

            with open(os.path.join(work, "u.txt"), "w") as f:
                f.write("u changed in a merge\n")
            sh("add", "u.txt")
            merged = sh("commit-tree", sh("write-tree"), "-p", head, "-p", sh("rev-parse", "origin/lower"),
                        "-m", "merge changes the upper layer")
            sh("reset", "-q", "--hard", head)
            for a, b in ((reviewed, merged), (merged, reviewed)):
                with self.subTest(reviewed=a, head=b):
                    self.assertFalse(gate.same_change(work, "lower", a, b),
                                     "an unreviewed resolution is not in the ordinary commit patch list")

            commit("u.txt", "u changed\n")
            self.assertFalse(gate.same_change(work, "lower", reviewed, sh("rev-parse", "HEAD")),
                             "a layer with a new commit on top is not the same change")
            sh("reset", "-q", "--hard", head)
            sh("checkout", "-q", "lower")
            rebased_lower = sh("rev-parse", "HEAD")
            sh("checkout", "-q", "-b", "extended-lower")
            commit("late-lower.txt", "unreviewed lower change\n")
            sh("push", "-q", "origin", "HEAD:lower")
            sh("checkout", "-q", "-b", "extended-upper", head)
            sh("rebase", "-q", "--onto", "extended-lower", rebased_lower)
            sh("fetch", "-q")
            self.assertFalse(gate.same_change(work, "lower", reviewed, sh("rev-parse", "HEAD")),
                             "a lower-layer patch match earlier in history does not cover a later change")

            sh("checkout", "-q", "-b", "prefixed-lower", "main")
            commit("early-lower.txt", "unreviewed lower change\n")
            sh("cherry-pick", f"{rebased_lower}~1", rebased_lower)
            sh("push", "-q", "-f", "origin", "HEAD:lower")
            sh("checkout", "-q", "-b", "prefixed-upper", head)
            sh("rebase", "-q", "--onto", "prefixed-lower", rebased_lower)
            sh("fetch", "-q")
            self.assertFalse(gate.same_change(work, "lower", reviewed, sh("rev-parse", "HEAD")),
                             "an unreviewed commit before the matching lower-layer patches also needs review")

            sh("checkout", "-q", "-b", "whitespace-lower", "main")
            commit("l.txt", "  l\n")
            sh("cherry-pick", rebased_lower)
            sh("push", "-q", "-f", "origin", "HEAD:lower")
            sh("checkout", "-q", "-b", "whitespace-upper", head)
            sh("rebase", "-q", "--onto", "whitespace-lower", rebased_lower)
            sh("fetch", "-q")
            self.assertFalse(gate.same_change(work, "lower", reviewed, sh("rev-parse", "HEAD")),
                             "whitespace changes in the lower layer need review")

            sh("checkout", "-q", "lower")
            with open(os.path.join(work, "l.txt"), "w") as f:
                f.write("l changed\n")
            sh("add", "-A")
            sh("commit", "-q", "--amend", "-m", "l.txt")
            sh("push", "-q", "-f", "origin", "HEAD:lower")
            sh("checkout", "-q", "upper")
            sh("rebase", "-q", "--onto", "lower", rebased_lower)
            sh("fetch", "-q")
            # Kept on the safe side: the old layer's own commits now hold the lower one's old commit.
            self.assertFalse(gate.same_change(work, "lower", reviewed, sh("rev-parse", "HEAD")),
                             "a lower layer whose commit was amended leaves the old commit's own commits different")
        finally:
            home.close()


FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
data = json.load(open(os.environ["FAKE_GH_DATA"]))
args = sys.argv[1:]
if args[:2] == ["pr", "view"]:
    print(json.dumps(data["view"]))
elif args[0] == "api" and "/files" in args[-1]:
    print(json.dumps(data["files"]))
elif args[0] == "api" and "/compare/" in args[-1]:
    print(json.dumps({"behind_by": data["behind_by"]}))
else:
    sys.exit(1)
"""


def fake_gh(home, view):
    """A `gh` on PATH that answers from a file: (env, data file)."""
    bindir = os.path.join(home.root, "bin")
    os.makedirs(bindir, exist_ok=True)
    path = os.path.join(bindir, "gh")
    with open(path, "w") as f:
        f.write(FAKE_GH)
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
    data = home.write("gh.json", {"view": {k: v for k, v in view.items() if k not in ("files", "behind_by")},
                                  "files": view["files"], "behind_by": view["behind_by"]})
    return {"PATH": bindir + os.pathsep + os.environ["PATH"], "FAKE_GH_DATA": data}, data


class Cli(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.env, _ = fake_gh(self.home, pr())
        self.task = task_folder(self.home, [("pair-1", "pair", "sonnet", "approved", HEAD, "2026-11-14T01:00:00Z")])
        self.loop = self.home.write("task/loop.json", task_loop(difficulty="low"))
        status_lines(self.home, "plan", "build", "verify", "review", "simplify", "fix", "recheck")

    def tearDown(self):
        self.home.close()

    def template(self, *args):
        r = run("gate.py", "template", "--loop", self.loop, *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.home.write("gate.json", r.stdout)

    def test_run_passes_and_blocks(self):
        g = self.template("--pr", "7")
        r = run("gate.py", "run", g, "--task-dir", self.task, "--before-ready", env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(json.loads(r.stdout)["pass"])  # the verification session's verdicts wait for the merge gate
        r = run("gate.py", "run", g, "--task-dir", self.task, env=self.env)
        self.assertEqual(r.returncode, 6)
        self.assertEqual(json.loads(r.stdout)["blocked"], ["verdict:redteam", "verdict:qa"])
        r = run("gate.py", "run", g, "--task-dir", self.task, "--skip", "verdict", env=self.env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("verdict:qa", r.stderr)
        r = run("gate.py", "run", g, "--task-dir", self.task, "--skip", "verdict:qa", env=self.env)
        self.assertEqual(json.loads(r.stdout)["blocked"], ["verdict:redteam"])
        task_folder(self.home, [("redteam-1", "redteam", "opus", "approved", HEAD, "2026-11-14T02:00:00Z"),
                                ("qa-1", "qa", "opus", "pass", HEAD, "2026-11-14T02:00:00Z")])
        r = run("gate.py", "run", g, "--task-dir", self.task, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_gate_and_loop_files_must_be_the_briefs(self):
        g = self.template("--pr", "7")
        sha = run("gate.py", "hash", g).stdout.strip()
        self.assertEqual(sha, gate.sha256_file(g))
        r = run("gate.py", "run", g, "--task-dir", self.task, "--before-ready", "--sha", sha, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(g) as f:
            weaker = json.load(f)
        weaker["checks"] = [c for c in weaker["checks"] if c["check"] != "verdict"]
        with open(g, "w") as f:
            json.dump(weaker, f)
        r = run("gate.py", "run", g, "--task-dir", self.task, "--sha", sha, env=self.env)
        self.assertEqual(r.returncode, 6)
        self.assertEqual(json.loads(r.stdout)["blocked"], ["gate-file"])
        g = self.template("--pr", "7")
        with open(self.loop, "a") as f:
            f.write("\n")
        r = run("gate.py", "run", g, "--task-dir", self.task, "--before-ready", env=self.env)
        self.assertEqual(json.loads(r.stdout)["blocked"], ["loop-file"])

    def test_pull_request_named_at_run_time(self):
        g = self.template()
        self.assertEqual(run("gate.py", "run", g, "--before-ready", env=self.env).returncode, 2)  # no PR yet
        r = run("gate.py", "run", g, "--pr", "7", "--task-dir", self.task, "--before-ready", env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        named = self.template("--pr", "7")
        r = run("gate.py", "run", named, "--pr", "8", env=self.env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("for #7, not #8", r.stderr)

    def test_paths_with_a_tilde(self):
        g = self.template("--pr", "7")
        rel = "~/" + os.path.relpath(g, self.home.root)
        task = "~/" + os.path.relpath(self.task, self.home.root)
        r = run("gate.py", "run", rel, "--task-dir", task, "--before-ready", env={**self.env, "HOME": self.home.root})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_project_checks_join_the_gate_and_runs_are_recorded(self):
        data = task_loop(difficulty="low")
        data["gate"] = [{"check": "command", "name": "pr-body", "run": 'test "$AF_PR" = 7'},
                        {"check": "command", "name": "epic-tests", "run": "false", "at": "merge"}]
        self.loop = self.home.write("task/loop.json", data)
        checkout, head = head_checkout(self.home.root)  # the lead's clone at the pull request head
        self.env, _ = fake_gh(self.home, pr(headRefOid=head))
        task_folder(self.home, [("pair-1", "pair", "sonnet", "approved", head, "2026-11-14T01:00:00Z")])
        g = self.template("--pr", "7")
        with open(g) as f:
            names = [gate.check_name(c) for c in json.load(f)["checks"]]
        self.assertEqual(names[names.index("verdict:qa") + 1:], ["pr-body", "epic-tests", "tests-weakened", "size",
                                                                "ready"])
        r = run("gate.py", "run", g, "--task-dir", self.task, "--cwd", checkout, "--before-ready", env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # epic-tests waits for the merge gate
        self.assertIn("pr-body", [c["check"] for c in json.loads(r.stdout)["checks"]])
        r = run("gate.py", "run", g, "--task-dir", self.task, "--cwd", checkout, env=self.env)
        self.assertEqual(json.loads(r.stdout)["blocked"], ["verdict:redteam", "verdict:qa", "epic-tests"])
        with open(os.path.join(self.task, "gates.jsonl")) as f:
            rows = [json.loads(line) for line in f]
        self.assertEqual([(r["before_ready"], r["pass"], r["blocked"]) for r in rows],
                         [(True, True, []), (False, False, ["verdict:redteam", "verdict:qa", "epic-tests"])])
        self.assertEqual(rows[0]["head"], head)

    def test_template_and_bad_arguments(self):
        self.assertEqual(json.loads(run("gate.py", "template", "--loop", self.loop).stdout)["pr"], None)
        self.assertEqual(run("gate.py", "template").returncode, 2)
        bad_loop = self.home.write("bad-loop.json", {"task": "7"})
        self.assertEqual(run("gate.py", "template", "--loop", bad_loop).returncode, 2)
        self.assertEqual(run("gate.py", "run").returncode, 2)
        bad = self.home.write("bad.json", {"repo": "o/r", "pr": 7, "checks": [{"check": "magic"}]})
        self.assertEqual(run("gate.py", "run", bad, env=self.env).returncode, 2)


if __name__ == "__main__":
    unittest.main()

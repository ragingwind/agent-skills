import fcntl
import io
import json
import os
from pathlib import Path
import select
import shlex
import socket
import stat
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from helpers import SCRIPTS, TempHome, run, task_loop
from test_gate import pr

import config
import clone
import fulltest
import gate
import loop


class QAReplay(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.checkout = Path(self.home.root) / "clone"
        self.checkout.mkdir()
        self.git("init", "-q")
        (self.checkout / "AGENTS.md").write_text("base instructions\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        base = self.git("rev-parse", "HEAD")
        (self.checkout / "AGENTS.md").write_text("new instructions\n")
        (self.checkout / "check-input").write_text("committed content\n")
        (self.checkout / ".claude").mkdir()
        (self.checkout / ".claude/new.md").write_text("new agent instructions\n")
        self.git("add", ".")
        self.git("commit", "-qm", "head")
        self.head = self.git("rev-parse", "HEAD")
        clone.restore_instructions(self.checkout, base)
        self.pr = pr(isDraft=True, baseRefOid=base, headRefOid=self.head)
        self.task = Path(self.home.root) / "task"
        self.records = self.task / fulltest.QA_RESULTS
        self.counter = Path(self.home.root) / "full-test-executions"
        self.command = ('test "$AF_REPO" = o/r && test "$AF_TASK" = 7 && test "$AF_PR" = 7'
                        f' && test "$AF_BASE" = main && test "$AF_BASE_SHA" = {base}'
                        ' && test "$AF_HEAD" = "$(git rev-parse HEAD)"'
                        f' && echo output && echo ran >> {shlex.quote(str(self.counter))}')
        self.gate = {"repo": "o/r", "pr": 7, "task": "7",
                     "checks": [{"check": "pr-open"},
                                {"check": "verdict", "role": "qa", "accept": ["pass"], "at": "merge"},
                                {"check": "command", "name": "extra", "run": "echo project-check"},
                                {"check": "command", "run": self.command, "full": True, "replay": "qa"},
                                {"check": "ready"}]}

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                                        "-c", "commit.gpgsign=false", *args], cwd=self.checkout, text=True).strip()

    def lead_clone(self):
        """The lead's clone, where the gate runs: at the PR head, with the head's own instructions. The QA
        clone (self.checkout) has the base's instructions put back."""
        lead = Path(self.home.root) / "lead"
        if lead.exists():
            self.git("-C", str(lead), "checkout", "-q", "--detach", self.pr["headRefOid"])
        else:
            self.git("worktree", "add", "-q", "--detach", str(lead), self.pr["headRefOid"])
        return lead

    def check(self, *opts, blocked=()):
        path = self.home.write("task/gate.json", self.gate)
        output = io.StringIO()
        with patch.object(gate, "fetch", return_value=self.pr), redirect_stdout(output):
            code = gate.main(["run", path, "--cwd", str(self.lead_clone()), "--task-dir", str(self.task),
                              "--sha", gate.sha256_file(path), *opts])
        report = json.loads(output.getvalue())
        self.assertEqual(code, gate.EXIT_GATE_FAILED if blocked else 0, report)
        self.assertEqual(report["blocked"], list(blocked), report)
        return {entry["check"]: entry["evidence"] for entry in report["checks"]}

    def record(self, launch, *opts, **env):
        return run("fulltest.py", "--record-qa", *opts, "--", self.gate["checks"][3]["run"], workdir=self.checkout,
                   env={"AF_TASK_DIR": str(self.task), "AF_ROLE": "qa", "AF_ROLE_HEAD": self.head,
                        "AF_LAUNCH_ID": launch, "AF_AGENT": "qa-1", **env})

    def answer(self, launch, attempt=1, **overrides):
        meta = {"role": "qa", "agent": "qa-1", "launch_id": launch, "head": self.head, "profile": "opus",
                "started": "2000-01-01T00:00:00.000000Z", "ended": f"2099-01-01T00:00:0{attempt}.000000Z",
                "host": socket.gethostname(), "ok": True, **overrides}
        self.home.write(f"task/reviews/qa-1-{attempt}.meta.json", meta)
        self.home.write(f"task/reviews/qa-1-{attempt}.json", {"result": "Verdict: pass"})
        return meta

    def test_draft_to_ready_and_merge_runs_the_full_suite_once(self):
        self.gate["checks"][1]["posted"] = True
        report = self.check("--before-qa")
        self.assertIn("project-check", report["extra"])
        self.assertNotIn("verdict:qa", report)
        self.assertNotIn("command", report)
        self.assertFalse(self.counter.exists())
        request = json.loads((self.records / "request.json").read_text())
        self.assertEqual(request["head"], self.head)
        self.assertEqual(request["command_sha256"], fulltest.command_digest(self.command))
        self.check("--before-ready", blocked=("verdict:qa", "command"))
        self.assertFalse(self.counter.exists())

        cfg = config.merge(config.load(), {"tests": {"full": self.command, "full_mode": "qa-replay"},
                                          "loop": {"prompts": {"qa": "<full test command>"}}})
        cfg["tiers"]["high"] = ["opus", "haiku"]
        snapshot = task_loop(cfg)
        self.home.write("task/loop.json", snapshot)
        prompt = run("loop.py", "prompt", "--step", "test", "--task-dir", str(self.task), workdir=self.checkout)
        self.assertEqual(prompt.returncode, 0, prompt.stderr)
        commands = json.loads(prompt.stdout)
        assistant = Path(self.home.write("bin/claude", "#!/usr/bin/env python3\n"
                                         "import json, os, subprocess, sys\n"
                                         "result = subprocess.run(sys.stdin.readline(), shell=True, capture_output=True)\n"
                                         "if result.returncode: sys.exit(result.returncode)\n"
                                         "print(json.dumps(dict(type='result', subtype='success',\n"
                                         "                      result=os.environ.get('QA_ANSWER', 'No verdict yet'))))\n"))
        assistant.chmod(0o700)
        path = f"{assistant.parent}:{os.environ['PATH']}"
        first, second = [shlex.split(command) for command in commands["commands"][:2]]
        result = run("launch.py", *first[2:], env={"PATH": path}, workdir=self.checkout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        _, producer, _ = gate.latest_answers(self.task, "qa")[0]
        result = run("launch.py", *second[2:], env={"PATH": path, "QA_ANSWER": "Verdict: pass"},
                     workdir=self.checkout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        agent, meta, answer = gate.latest_answers(self.task, "qa")[0]
        attempt = json.loads((self.records / f"{meta['launch_id']}.json").read_text())
        self.assertEqual(attempt["source"], producer["launch_id"])
        self.assertTrue(meta["ok"])
        self.assertEqual(attempt["scope"]["head"], meta["head"])
        self.assertEqual(attempt["host"], meta["host"])
        log = self.records / attempt["log"]
        self.assertEqual(log.read_text(), "output\n")
        self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)
        self.check("--before-ready", blocked=("verdict:qa",))
        self.pr["comments"] = [{"body": gate.answer_comment("qa", agent, 7, meta, answer)}]
        self.assertIn("reused QA full tests", self.check("--before-ready")["command"])
        self.pr["isDraft"] = False
        self.assertIn("reused QA full tests", self.check()["command"])
        self.check("--before-qa", blocked=("draft-before-qa",))
        self.assertEqual(self.counter.read_text(), "ran\n")

    def test_new_head_and_invalid_evidence_block_without_running_the_command(self):
        self.check("--before-qa")
        launch = "1" * 32
        result = self.record(launch)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.answer(launch, host="different-host")
        self.check("--before-ready", blocked=("verdict:qa", "command"))
        self.answer(launch)
        self.check("--before-ready")
        self.git("commit", "--allow-empty", "--only", "-qm", "new head with identical tree")
        self.head = self.pr["headRefOid"] = self.git("rev-parse", "HEAD")
        self.check("--before-ready", blocked=("verdict:qa", "command"))
        result = self.record("2" * 32)
        self.assertIn("passing --before-qa request", result.stderr)
        self.assertEqual(self.counter.read_text(), "ran\n")
        self.check("--before-qa")
        result = self.record("2" * 32)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.answer("2" * 32, attempt=2)
        self.check("--before-ready")
        log = self.records / f"{'2' * 32}.log"
        log.write_text("altered")
        self.check("--before-ready", blocked=("verdict:qa", "command"))
        log.unlink()
        self.check("--before-ready", blocked=("verdict:qa", "command"))
        self.assertEqual(self.counter.read_text(), "ran\nran\n")

    def test_dirty_tracked_files_cannot_produce_a_result_for_the_committed_head(self):
        self.check("--before-qa")
        tracked = self.checkout / "check-input"
        tracked.write_text("different content\n")
        result = self.record("1" * 32)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("PR head's tracked files", result.stderr)
        self.assertFalse(self.counter.exists())
        self.git("restore", "check-input")
        self.gate["checks"][3]["run"] += " && echo changed > check-input"
        self.check("--before-qa")
        result = self.record("1" * 32)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(self.counter.read_text(), "ran\n")
        self.assertFalse((self.records / f"{'1' * 32}.json").exists())

    def test_new_qa_answer_needs_its_own_receipt_for_a_previously_passed_suite(self):
        self.check("--before-qa")
        first, second = "1" * 32, "2" * 32
        result = self.record(first)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.answer(first)
        self.answer(second, attempt=2)  # a passing answer that did not run the wrapper
        self.check("--before-ready", blocked=("verdict:qa",))
        self.answer(second, attempt=2, launch_id=["bad"])
        self.check("--before-ready", blocked=("verdict:qa",))
        result = self.record(second)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("reused QA full tests", result.stdout)
        self.answer(second, attempt=2)
        self.check("--before-ready")
        self.answer(first, ok=False)
        self.check("--before-ready", blocked=("verdict:qa", "command"))
        self.assertEqual(self.counter.read_text(), "ran\n")

    def test_valid_evidence_bypasses_a_busy_machine_lock(self):
        self.check("--before-qa")
        source, retry = "1" * 32, "2" * 32
        self.assertEqual(self.record(source).returncode, 0)
        self.answer(source)
        env = {**os.environ, "AF_TASK_DIR": str(self.task), "AF_ROLE": "qa", "AF_AGENT": "qa-1",
               "AF_ROLE_HEAD": self.head, "AF_LAUNCH_ID": retry}
        with (self.task / "busy.lock").open("w") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            result = subprocess.run([sys.executable, str(Path(SCRIPTS) / "fulltest.py"), "--record-qa",
                                     "--lock", holder.name, "--", self.command], cwd=self.checkout, env=env,
                                    capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("reused QA full tests", result.stdout)
        self.assertEqual(json.loads((self.records / f"{retry}.json").read_text())["source"], source)
        self.answer(retry, attempt=2)
        self.check("--before-ready")
        self.assertEqual(self.counter.read_text(), "ran\n")

    def test_waiter_rechecks_evidence_after_the_prior_qa_answer_arrives(self):
        self.check("--before-qa")
        source, retry = "1" * 32, "2" * 32
        self.assertEqual(self.record(source).returncode, 0)
        env = {**os.environ, "AF_TASK_DIR": str(self.task), "AF_ROLE": "qa", "AF_AGENT": "qa-1",
               "AF_ROLE_HEAD": self.head, "AF_LAUNCH_ID": retry}
        with (self.task / "busy.lock").open("w") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            with subprocess.Popen([sys.executable, str(Path(SCRIPTS) / "fulltest.py"), "--record-qa",
                                   "--lock", holder.name, "--", self.command], cwd=self.checkout, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
                try:
                    self.assertTrue(select.select([process.stderr], [], [], 10)[0])
                    self.assertIn("waiting for the full-test lock", process.stderr.readline())
                    self.answer(source)
                finally:
                    fcntl.flock(holder, fcntl.LOCK_UN)
                stdout, stderr = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertIn("reused QA full tests", stdout)
        self.assertEqual(self.counter.read_text(), "ran\n")

    def rebase(self, *base_files, extra=None):
        """Main gains a commit with `base_files`, and the PR head is rebased onto it (with `extra` added to it)."""
        base, old = self.pr["baseRefOid"], self.head
        tree = Path(self.home.root) / f"rebase-{len(base_files)}-{bool(extra)}"
        self.git("worktree", "add", "-q", "--detach", str(tree), base)
        git = lambda *args: subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                                                      "-c", "commit.gpgsign=false", *args], cwd=tree, text=True).strip()
        for name in base_files:
            (tree / name).write_text("main moved on\n")
        git("add", ".")
        git("commit", "-qm", "main moves on")
        new_base = git("rev-parse", "HEAD")
        git("cherry-pick", "--allow-empty", old)
        if extra:
            (tree / extra).write_text("more\n")
            git("add", ".")
            git("commit", "-q", "--amend", "--no-edit")
        self.git("update-ref", "refs/remotes/origin/main", new_base)
        self.head = self.pr["headRefOid"] = git("rev-parse", "HEAD")
        self.pr["baseRefOid"] = new_base
        return old

    def passed_qa(self):
        self.git("update-ref", "refs/remotes/origin/main", self.pr["baseRefOid"])
        self.check("--before-qa")
        launch = "1" * 32
        self.assertEqual(self.record(launch).returncode, 0)
        self.answer(launch)
        self.check("--before-ready")

    def test_a_clean_rebase_keeps_the_qa_result(self):
        self.passed_qa()
        self.gate["checks"][1]["posted"] = True  # the answer posted at the old head still counts
        agent, meta, answer = gate.latest_answers(self.task, "qa")[0]
        self.pr["comments"] = [{"body": gate.answer_comment("qa", agent, 7, meta, answer)}]
        old = self.rebase("unrelated.txt")
        report = self.check("--before-ready")
        carried = f"QA at {old[:7]}, head {self.head[:7]}: carried"
        self.assertIn(carried, report["command"])
        self.assertIn(carried, report["verdict:qa"])
        self.assertEqual(self.counter.read_text(), "ran\n")  # QA's full tests ran once

    def test_a_changed_patch_needs_a_new_qa_run(self):
        self.passed_qa()
        old = self.rebase("unrelated.txt", extra="more.txt")
        report = self.check("--before-ready", blocked=("verdict:qa", "command"))
        refused = f"QA at {old[:7]}, head {self.head[:7]}: not carried, not the change QA tested"
        self.assertIn(refused, report["command"])
        self.assertIn(refused, report["verdict:qa"])
        del self.gate["checks"][1]  # without --cwd the gate cannot compare the heads
        path = self.home.write("task/gate.json", self.gate)
        output = io.StringIO()
        with patch.object(gate, "fetch", return_value=self.pr), redirect_stdout(output):
            gate.main(["run", path, "--task-dir", str(self.task), "--sha", gate.sha256_file(path), "--before-ready"])
        self.assertIn("not carried, needs --cwd", output.getvalue())

    def test_real_exit_75_is_distinct_from_disk_refusal(self):
        self.gate["checks"][3]["run"] = "exit 75"
        self.check("--before-qa")
        launch = "1" * 32
        refusal = self.record(launch, "--min-free-gb", "1e9")
        self.assertEqual(refusal.returncode, 75)
        self.assertIn("not run:", refusal.stderr)
        receipt = self.records / f"{launch}.json"
        self.assertFalse(receipt.exists())
        failed = self.record(launch)
        self.assertEqual(failed.returncode, 75)
        self.assertIn("QA full test exit 75", failed.stdout)
        self.assertNotIn("not run:", failed.stderr)
        self.assertEqual(json.loads(receipt.read_text())["exit_code"], 75)
        self.answer(launch)
        self.check("--before-ready", blocked=("verdict:qa", "command"))


class RebaseKeepsQA(unittest.TestCase):
    """The base commits a clean rebase brings in must leave the pull request's files alone."""
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.repo = self.home.root

        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                                            "-c", "commit.gpgsign=false", *args], cwd=self.repo, text=True).strip()
        self.git = git
        git("init", "-q", "-b", "main")
        self.write("app.py", [f"line {i}" for i in range(20)])
        self.write("other.py", ["x"])
        self.commit("base")
        git("switch", "-q", "-c", "pr")
        self.write("app.py", ["changed"] + [f"line {i}" for i in range(1, 20)])
        self.old = self.commit("pr")
        git("switch", "-q", "main")

    def write(self, name, lines):
        with open(os.path.join(self.repo, name), "w") as f:
            f.write("\n".join(lines) + "\n")

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def moved(self, name, lines):
        self.write(name, lines)
        self.commit("main moves on")
        self.git("update-ref", "refs/remotes/origin/main", "main")
        self.git("switch", "-q", "--detach", self.old)
        self.git("rebase", "-q", "main")
        new = self.git("rev-parse", "HEAD")
        self.git("switch", "-q", "main")
        return gate.rebase_keeps_qa(self.repo, "main", self.old, new)

    def test_other_files_keep_it(self):
        self.assertIsNone(self.moved("other.py", ["y"]))

    def test_a_pull_request_file_loses_it(self):
        self.assertEqual(self.moved("app.py", [f"line {i}" for i in range(19)] + ["last changed"]),
                         "base commits gained since QA touch app.py")

    def test_a_missing_head_loses_it(self):
        self.git("update-ref", "refs/remotes/origin/main", "main")
        self.assertIn("or that head is missing", gate.rebase_keeps_qa(self.repo, "main", "0" * 40, self.old))


class ReplaySettings(unittest.TestCase):
    def test_opt_in_is_validated_and_saved_with_the_task(self):
        home = TempHome()
        self.addCleanup(home.close)
        base = config.merge(config.load(), {"repo": "o/r", "workspace": "r", "machines": {"local": home.root}})
        settings = config.merge(base, {"tests": {"full": "true", "full_mode": "qa-replay"}})
        self.assertEqual(config.validate(settings, project=True), [])
        for override, reason in (({"tests": {"full_mode": "always"}}, "tests.full_mode"),
                                 ({"tests": {"full": None}}, "tests.full must be a command"),
                                 ({"loop": {"prompts": {"qa": "Write a verdict."}}}, "<full test command>"),
                                 ({"loop": {"check": [{"id": "test", "remove": True}]}}, "one prompt QA step")):
            self.assertTrue(any(reason in p for p in config.validate(config.merge(settings, override), project=True)),
                            override)
        original = task_loop(settings)
        default = task_loop(config.merge(base, {"tests": {"full": "true"}}))
        self.assertEqual(original["tests_full_mode"], "qa-replay")
        self.assertNotIn("tests_full_mode", default)
        self.assertEqual(gate.qa_replay_check(gate.template(original))["run"], "true")
        self.assertIsNone(gate.qa_replay_check(gate.template(default)))
        self.assertIn("--record-qa", loop.full_test_command(original, "qa"))
        self.assertNotIn("--record-qa", loop.full_test_command(default, "qa"))
        saved = home.write("loop.json", original)
        rebrief = run("loop.py", "render", "--project", "o/r", "--task", "7", "--difficulty", "mid", "--json",
                      "--from-task", saved)
        self.assertEqual(rebrief.returncode, 0, rebrief.stderr)
        self.assertEqual(json.loads(rebrief.stdout)["tests_full_mode"], "qa-replay")

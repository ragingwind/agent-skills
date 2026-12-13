"""Exercise the native controller and local lead CLI from isolated checkouts."""

from contextlib import closing
import datetime
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import sys
import time
import unittest
import uuid

from helpers import ROOT, TempHome, providers, run, task_loop
from test_clone import git

from adapters.codex import alias_path
import config
import events
import session

PROJECT = "o/r"
THREAD = "019a0000-1234-7000-8000-000000000001"
OTHER = "019a0000-1234-7000-8000-000000000002"
FAKE = r"""
import json, os, sys
args = sys.argv[1:]
if args[0] == "queue":
    with open(os.environ["TEST_QUEUE_LOG"], "a") as log:
        log.write(json.dumps(args) + "\n")
    if os.environ.get("TEST_QUEUE_FAIL"):
        sys.exit("queue refused")
    sys.exit()
if args[0] != "exec":
    print(json.dumps({"argv": args, "marker": os.environ["AF_FOREMAN_CHECKOUT"]}))
    sys.exit()
if os.environ.get("AF_FOREMAN_CHECKOUT"):
    sys.exit("worker inherited controller identity")
prompt = sys.stdin.read().strip()
assert 'default_permissions="agent-foreman-lead"' in args, args
assert 'approval_policy="on-request"' in args, args
assert 'approvals_reviewer="auto_review"' in args, args
assert "--dangerously-bypass-approvals-and-sandbox" not in args, args
session = os.environ.get("TEST_THREAD") or "019a0000-1234-7000-8000-000000000001"
if args[1] == "resume":
    assert session in args, args
if prompt == "block":
    sys.path.insert(0, os.environ["TEST_SCRIPTS"])
    from events import append
    append(os.environ["AF_STATUS_FILE"], {"event":"test-cli-blocked", "pid":os.getpid()})
    with open(os.environ["TEST_FIFO"]) as fifo:
        fifo.read(2)
print(json.dumps({"type":"thread.started", "thread_id":session}))
if prompt == "fail":
    print(json.dumps({"type":"turn.failed", "error":{"message":"simulated worker failure"}}))
    sys.exit(1)
reply = "REPORT: decision — proceed?" if prompt == "decide" else "finished " + prompt
print(json.dumps({"type":"item.completed", "item":{"type":"agent_message", "text":reply}}))
print(json.dumps({"type":"turn.completed"}))
"""


class Workspace(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.root = Path(self.home.root).resolve()
        self.checkout = self.root / "checkout"
        origin = self.root / "remote" / "o" / "r.git"
        origin.parent.mkdir(parents=True)
        git(self.root, "init", "-q", "--bare", "-b", "main", str(origin))
        shutil.copytree(Path(ROOT) / "fixture" / "repo", self.checkout)
        (self.checkout / ".agents" / "skills" / "native").mkdir(parents=True)
        (self.checkout / ".agents" / "skills" / "native" / "SKILL.md").write_text(
            "---\nname: native\ndescription: Use this skill to check the stock CLI.\n---\n")
        git(self.checkout, "init", "-q", "-b", "main")
        git(self.checkout, "add", ".")
        git(self.checkout, "commit", "-qm", "fixture")
        git(self.checkout, "remote", "add", "origin", str(origin))
        git(self.checkout, "push", "-q", "origin", "main")
        self.bindir = self.root / "bin"
        self.bindir.mkdir()
        self.bare_path = os.pathsep.join((str(self.bindir), os.path.dirname(sys.executable), "/usr/bin", "/bin"))
        self.fake_path = self.bare_path
        path = self.bindir / "codex"
        path.write_text(f"#!{sys.executable}\n{FAKE}")
        path.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
        self.worker = {}
        self.task = self.root / "state" / "agent-foreman" / "tasks" / "o-r" / "t1"
        self.task.mkdir(parents=True)
        (self.task / "brief.md").write_text("Test brief.")
        self.provider_file = Path(config.providers_path())

    def cli(self, script, *args, data=None, status=0, path=None, env=None, cwd=None):
        result = run(script, *map(str, args), env={"PATH": path or self.fake_path, "AF_FOREMAN_CHECKOUT": str(self.checkout),
                                              **(env or {})},
                     stdin=json.dumps(data) if data is not None else None, workdir=cwd or self.checkout)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result

    def cfg(self, command, *args, **kwargs):
        return self.cli("config.py", command, *args, **kwargs)

    def initialize(self):
        self.cfg("providers", "--agent", "codex", "--init")
        draft = json.loads(self.cfg("show", "--project", PROJECT).stdout)
        draft["machines"] = {"local": str(self.checkout)}
        draft["tests"] = {"full": "make test"}
        self.cfg("save", "project", "--project", PROJECT, data=draft)
        return draft

    def choose_worker(self, live=False):
        cfg = self.initialize()
        if live:
            model = os.environ.get("FOREMAN_LIVE_CODEX_MODEL", "gpt-6.2-sol")
            data = json.loads(self.provider_file.read_text())
            data["providers"][0]["models"][0] = {"id": model, "name": "gpt-6.2-sol"}
            self.provider_file.write_text(json.dumps(data))
            cfg = config.load(PROJECT)
        bundle = json.loads(self.cli("bundle.py", "push", "local", "--project", PROJECT).stdout)["path"]
        clone = self.cli("clone.py", "make", "--project", PROJECT, "--task", self.task.name, "--agent", "lead",
                         "--ref", "origin/main", "--no-push")
        self.worker = json.loads(clone.stdout)
        self.launcher = Path(bundle) / "scripts" / "launch.py"
        snapshot = task_loop(cfg, difficulty="high", lead="gpt-6.2-sol", repo=PROJECT, task=self.task.name)
        (self.task / "loop.json").write_text(json.dumps(snapshot))

    def submit(self, operation, prompt, turn=None, **kw):
        turn = turn or str(uuid.uuid4())
        file = self.task / (turn + ".md")
        file.write_text(prompt)
        args = ["--prompt-file", file]
        if operation == "start":
            args += ["--cwd", self.worker["path"], "--launcher", self.launcher, "--profile", "gpt-6.2-sol"]
        return turn, self.turn(operation, turn, *args, **kw)

    def turn(self, operation, turn, *args, **kw):
        return self.cli("codex_worker.py", operation, "--task-dir", self.task, "--turn", turn, *args, **kw)


class Setup(Workspace):
    def test_setup_without_claude_or_herdr(self):
        preview = json.loads(self.cfg("providers", "--agent", "codex", "--init", "--dry-run").stdout)
        self.assertFalse(self.provider_file.exists())
        self.assertEqual(preview["proposed"]["providers"][0]["agent"], "codex")
        self.assertNotIn("claude", os.listdir(self.bindir))
        self.assertIsNone(shutil.which("claude", path=self.bare_path))
        self.assertIsNone(shutil.which("herdr", path=self.bare_path))
        self.cfg("providers", "--agent", "codex", "--init")
        draft = json.loads(self.cfg("show", "--project", PROJECT).stdout)
        draft.update(machines={"local": str(self.checkout)}, tests={"full": "make test"})
        self.cfg("check", "--project", PROJECT, status=3)
        self.cfg("save", "project", "--project", PROJECT, "--dry-run", data=draft)
        saved = Path(config.project_path(PROJECT))
        self.assertFalse(saved.exists())
        draft["tests"]["full"] = "make -s test"
        self.cfg("save", "project", "--project", PROJECT, data=draft)
        self.assertEqual(self.cfg("check", "--project", PROJECT).stdout.strip(), "ok")
        self.assertEqual(json.loads(saved.read_text())["tests"]["full"], "make -s test")
        skills = self.cli("loop.py", "skills", "--project", PROJECT, "--machine", "local", "--agent", "codex")
        self.assertEqual(json.loads(skills.stdout)["project_skills"], ["native"])
        linked = self.root / "linked"
        git(self.checkout, "worktree", "add", "--detach", str(linked))
        clone = self.cli("clone.py", "make", "--project", PROJECT, "--task", "linked", "--agent", "lead",
                         "--ref", "origin/main", "--from", linked, "--no-push")
        self.assertTrue((Path(json.loads(clone.stdout)["path"]) / ".agents/skills/native/SKILL.md").is_file())

    def test_setup_uses_visible_models_from_the_launcher(self):
        env = {"AF_FOREMAN_CODEX_MODELS": json.dumps(["default-model", "default-model", "alternate-model"])}
        preview = self.cfg("providers", "--agent", "codex", "--init", "--dry-run", env=env)
        expected = json.loads(preview.stdout)["proposed"]
        self.assertEqual(expected["tiers"]["high"], ["default-model", "alternate-model"])
        self.assertFalse(self.provider_file.exists())
        self.cfg("providers", "--agent", "codex", "--init", env=env)
        self.assertEqual(json.loads(self.provider_file.read_text()), expected)

    def test_mixed_providers_are_preserved_and_roles_can_use_claude(self):
        data = providers({"id": "openai", "agent": "codex", "models": [{"id": "gpt-6.2-sol"}]},
                         tiers={"low": ["haiku", "gpt-6.2-sol"], "mid": ["sonnet", "gpt-6.2-sol"],
                                "high": ["opus", "sonnet", "gpt-6.2-sol"]})
        self.home.write("config/agent-foreman/providers.json", data)
        original = self.provider_file.read_bytes()
        self.initialize()
        self.assertEqual(self.provider_file.read_bytes(), original)
        args = ("tier", "--project", PROJECT, "--difficulty", "high")
        lead = json.loads(self.cfg(*args, "--role", "lead", "--kind", "codex").stdout)
        self.assertEqual(lead["profiles"], ["gpt-6.2-sol"])
        for role in ("pair", "redteam", "qa"):
            candidates = json.loads(self.cfg(*args, "--role", role, "--lead", "gpt-6.2-sol").stdout)
            self.assertEqual(candidates["pick"], "opus")
            self.assertNotIn("gpt-6.2-sol", candidates["profiles"])


class Controller(Workspace):
    def test_boot_and_exact_resume(self):
        start = self.cli("codex_foreman.py")
        command = json.loads(start.stdout)
        self.assertEqual(command["marker"], str(self.checkout))
        self.assertIn("$agent-foreman", command["argv"][-1])
        self.assertIn('approvals_reviewer="auto_review"', command["argv"])
        self.assertNotIn("--yolo", command["argv"])
        self.assertNotIn("--dangerously-bypass-hook-trust", command["argv"])
        link = self.checkout / ".agents/skills/agent-foreman"
        self.assertTrue(link.is_symlink())
        self.assertNotIn("agent-foreman", git(self.checkout, "status", "--short"))
        self.cli("codex_foreman.py", "--resume", status=3)
        transcript = self.root / "native.jsonl"
        transcript.touch()
        hook = {"cwd": str(self.checkout), "session_id": THREAD, "transcript_path": str(transcript)}
        env = {"AF_FOREMAN_CHECKOUT": str(self.checkout)}
        self.cli("session.py", "codex", data=hook, env=env)
        self.cli("session.py", "codex", data={**hook, "cwd": str(self.root), "session_id": OTHER}, env=env)
        resumed = json.loads(self.cli("codex_foreman.py", "--resume").stdout)
        self.assertEqual(resumed["argv"][0], "resume")
        self.assertIn('approvals_reviewer="auto_review"', resumed["argv"])
        self.assertEqual(resumed["argv"][-2], THREAD)
        self.assertNotIn("--last", resumed["argv"])
        transcript.unlink()
        self.cli("codex_foreman.py", "--resume", status=3)


class CheckTimer(Workspace):
    def setUp(self):
        super().setUp()
        import codex_timer
        self.codex_timer = codex_timer
        self.queue_log = self.root / "queue.jsonl"
        self.codex_home = self.root / "codex-home"
        day = self.codex_home / "sessions" / datetime.datetime.fromtimestamp(
            int(THREAD.replace("-", "")[:12], 16) / 1000).strftime("%Y/%m/%d")
        day.mkdir(parents=True)
        self.transcript = day / f"rollout-2026-01-01T00-00-00-{THREAD}.jsonl"
        self.transcript.write_text('{"type":"session_meta"}\n')
        self.env = {**os.environ, "PATH": self.fake_path, "TEST_QUEUE_LOG": str(self.queue_log)}
        self.timer = codex_timer.Timer(THREAD, self.transcript, 600, env=self.env)

    def queued(self):
        return [json.loads(line) for line in self.queue_log.read_text().splitlines()] if self.queue_log.exists() else []

    def state(self):
        return json.loads(self.timer.state_path.read_text())

    def take(self, tag):
        with self.transcript.open("a") as f:
            f.write(json.dumps({"type": "response_item", "payload": {"role": "user", "content": tag}}) + "\n")

    def test_each_interval_queues_one_check_and_waits_until_the_foreman_takes_it(self):
        self.assertTrue(self.timer.tick())
        [first] = self.queued()
        self.assertEqual(first[:3], ["queue", "--thread", THREAD])
        tag = self.state()["pending"]
        self.assertIn(tag, first[first.index("--message") + 1])
        with self.transcript.open("a") as f:
            f.write("{}\n")  # the Foreman is busy with a turn
        self.assertTrue(self.timer.tick())
        self.assertEqual(len(self.queued()), 1)
        self.take(tag)
        self.assertTrue(self.timer.tick())
        self.assertEqual(len(self.queued()), 2)
        self.assertNotEqual(self.state()["pending"], tag)
        self.assertIsNotNone(self.state()["taken"])

    def test_a_refused_queue_is_recorded_and_tried_again(self):
        self.timer.env = {**self.env, "TEST_QUEUE_FAIL": "1"}
        self.timer.tick()
        self.assertIn("queue refused", self.state()["error"])
        self.assertIsNone(self.state()["pending"])
        self.timer.env = self.env
        self.timer.tick()
        self.assertEqual(len(self.queued()), 2)
        self.assertIsNone(self.state()["error"])

    def test_it_stops_when_a_check_stays_untaken_in_an_unchanged_conversation(self):
        self.timer.tick()
        self.assertTrue(self.timer.tick())
        self.assertFalse(self.timer.tick())
        self.assertIn("untaken", self.state()["error"])
        self.assertIsNotNone(self.state()["stopped"])
        self.assertEqual(len(self.queued()), 1)

    def timer_cli(self, *args, env=None, status=0):
        return self.cli("codex_timer.py", *args, env={"CODEX_HOME": str(self.codex_home),
                                                      "TEST_QUEUE_LOG": str(self.queue_log), **(env or {})},
                        status=status)

    def test_start_runs_one_timer_per_conversation_in_the_background(self):
        self.assertIn("no conversation", self.timer_cli("start", "--project", PROJECT, env={"CODEX_THREAD_ID": ""},
                                                        status=3).stderr)
        self.assertIn("no transcript", self.timer_cli("start", "--project", PROJECT,
                                                      env={"CODEX_THREAD_ID": OTHER}, status=3).stderr)
        started = json.loads(self.timer_cli("start", "--project", PROJECT, "--seconds", "0.2",
                                            env={"CODEX_THREAD_ID": THREAD}).stdout)
        self.addCleanup(lambda: os.kill(started["pid"], signal.SIGTERM) if self.alive(started["pid"]) else None)
        self.assertTrue(started["started"])
        deadline = time.time() + 10
        while not self.queued() and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(self.queued()), 1)
        again = json.loads(self.timer_cli("start", "--project", PROJECT, env={"CODEX_THREAD_ID": THREAD}).stdout)
        self.assertNotIn("started", again)
        self.assertEqual(again["pid"], started["pid"])
        deadline = time.time() + 10
        while self.alive(started["pid"]) and time.time() < deadline:  # nobody takes the check
            time.sleep(0.05)
        self.assertFalse(self.alive(started["pid"]))
        self.assertIn("untaken", json.loads(Path(started["state"]).read_text())["error"])

    def test_long_watch_message_retains_ack_fields(self):
        alert = dict(machine="dev", task="7", reason="reported", alert_id="1:reported:review")
        output = self.codex_timer.watch_output(json.dumps(dict(alert, done="x" * 5000)))
        self.assertEqual(json.loads(output.splitlines()[0]), alert)
        self.assertLessEqual(len(output), 4000)

    def test_an_alert_queues_the_watch_output_when_the_watch_returns(self):
        env = {"CODEX_THREAD_ID": THREAD}
        for bad in (["alert"], ["alert", "--"]):
            self.assertIn("needs a command", self.timer_cli(*bad, env=env, status=2).stderr)
        self.assertIn("no command", self.timer_cli("start", "--project", PROJECT, "--", "ls", env=env,
                                                   status=2).stderr)
        marker = self.root / "go"
        watch = [sys.executable, "-c", "import os, sys, time\n"
                 "while not os.path.exists(sys.argv[1]): time.sleep(0.05)\n"
                 "print('{\"reason\": \"verify-ready\"}')", str(marker)]
        started = json.loads(self.timer_cli("alert", "--", *watch, env=env).stdout)
        self.addCleanup(lambda: os.kill(started["pid"], signal.SIGTERM) if self.alive(started["pid"]) else None)
        time.sleep(0.3)
        self.assertEqual(self.queued(), [])  # nothing until the watch returns
        marker.write_text("")
        deadline = time.time() + 10
        while not self.queued() and time.time() < deadline:
            time.sleep(0.05)
        [message] = self.queued()
        self.assertEqual(message[:3], ["queue", "--thread", THREAD])
        text = message[message.index("--message") + 1]
        self.assertTrue(text.startswith("Watch alert:"))
        self.assertIn('{"reason": "verify-ready"}', text)
        self.assertEqual(self.codex_timer.relay(THREAD, [sys.executable, "-c", "import sys; sys.exit(4)"],
                                                env=self.env), 0)
        self.assertIn("exited 4", self.queued()[-1][-1])

    @staticmethod
    def alive(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True


class Worker(Workspace):
    def setUp(self):
        super().setUp()
        self.choose_worker()

    def test_two_turns_replay_and_decision(self):
        turn, _ = self.submit("start", "decide")
        decision = self.turn("wait", turn, "--timeout", 20)
        first = json.loads(decision.stdout)
        self.assertEqual((first["state"], first["session_id"]), ("decision", THREAD))
        _, replay = self.submit("start", "would be duplicate", turn)
        self.assertEqual(json.loads(replay.stdout), first)
        next_turn, _ = self.submit("send", "go")
        after = json.loads(self.turn("wait", next_turn, "--timeout", 20).stdout)
        self.assertEqual((after["state"], after["session_id"]), ("completed", THREAD))
        self.assertEqual(json.loads(Path(after["result"]).read_text())["result"], "finished go")
        self.assertEqual(json.loads(self.turn("inspect", turn).stdout), first)
        self.turn("wait", str(uuid.uuid4()), status=2)

    def test_lost_alias_refuses_to_create_a_new_conversation(self):
        first, _ = self.submit("start", "begin")
        self.turn("wait", first, "--timeout", 20)
        alias = json.loads((self.task / "worker.json").read_text())["alias"]
        Path(alias_path(alias)).unlink()
        second, _ = self.submit("send", "would create another session", env={"TEST_THREAD": OTHER})
        result = json.loads(self.turn("wait", second, "--timeout", 20, status=5).stdout)
        self.assertIn("no recorded Codex session", result["error"])

    def test_cannot_use_another_projects_clone(self):
        original = self.task
        self.task = original.parents[1] / "o-other" / original.name
        self.task.mkdir(parents=True)
        (self.task / "brief.md").write_text("Other project.")
        snapshot = json.loads((original / "loop.json").read_text())
        snapshot["repo"] = "o/other"
        (self.task / "loop.json").write_text(json.dumps(snapshot))
        _, attempt = self.submit("start", "fail before launch", status=2)
        self.assertIn("is not the lead clone", attempt.stderr)

    def test_failed_turn_is_distinct_from_timeout(self):
        first, _ = self.submit("start", "fail")
        result = json.loads(self.turn("wait", first, "--timeout", 20, status=5).stdout)
        self.assertEqual(result["state"], "failed")
        self.assertIn("simulated worker failure", result["error"])

    def test_wait_timeout_and_interrupted_supervisor_keep_the_lock(self):
        fifo = self.root / "gate.fifo"
        os.mkfifo(fifo)
        peer = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
        self.addCleanup(os.close, peer)
        env = {"TEST_FIFO": str(fifo), "TEST_SCRIPTS": str(Path(events.__file__).parent)}
        turn, _ = self.submit("start", "block", env=env)
        try:
            with closing(events.watch(self.task / "status.jsonl", after=0, timeout=20)) as stream:
                child = next((e["entry"]["pid"] for e in stream
                              if e.get("entry", {}).get("event") == "test-cli-blocked"), None)
            self.assertIsNotNone(child)
            running = json.loads(self.turn("inspect", turn).stdout)
            self.assertEqual(running["state"], "running")
            self.turn("wait", turn, "--timeout", 0, status=124)
            os.kill(running["pid"], signal.SIGKILL)
            self.submit("send", "overlap", status=2)
        finally:
            # Unblock only the temporary worker created by this test.
            os.write(peer, b"go")
        with (self.task / "worker.lock").open() as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        new, _ = self.submit("send", "block", env=env)
        try:
            result = self.turn("wait", turn, "--timeout", 0, status=6)
            self.assertEqual(json.loads(result.stdout)["state"], "interrupted")
            self.turn("wait", new, "--timeout", 0, status=124)
        finally:
            os.write(peer, b"go")
        self.turn("wait", new, "--timeout", 20)


@unittest.skipUnless(os.environ.get("FOREMAN_LIVE_CODEX"), "set FOREMAN_LIVE_CODEX=1 to run native Codex")
class Live(Workspace):
    def test_two_real_turns_and_a_task_artifact(self):
        self.choose_worker(live=True)
        real = os.environ["PATH"]
        tmp = self.root / "tmp"
        tmp.mkdir()
        env = {"TMPDIR": str(tmp)}
        first, _ = self.submit("start", "Remember the word cedar. Reply only: Ready.", path=real, env=env)
        saved = json.loads(self.turn("wait", first, "--timeout", 100, path=real).stdout)
        self.assertEqual(saved["state"], "completed")
        artifact = self.task / "native.txt"
        second, _ = self.submit("send",
                                f"Write just the remembered word to {artifact}. Then run exactly this Git command in "
                                "your disposable checkout: git switch -c smoke && printf x > smoke.txt && "
                                "git add smoke.txt && git -c user.name=Smoke -c user.email=smoke@example.invalid "
                                "commit -m smoke. Report any command error verbatim.",
                                path=real, env=env)
        resumed = json.loads(self.turn("wait", second, "--timeout", 120, path=real).stdout)
        self.assertEqual(resumed["session_id"], saved["session_id"])
        self.assertEqual(resumed["state"], "completed")
        self.assertEqual(artifact.read_text().strip().lower(), "cedar")
        self.assertEqual(git(self.worker["path"], "log", "-1", "--format=%s"), "smoke",
                         Path(resumed["result"]).read_text())
        print(f"real Codex {first} -> {second} used one native session, wrote cedar, and committed smoke")

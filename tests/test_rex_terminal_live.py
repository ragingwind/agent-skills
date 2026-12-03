"""Opt-in smoke test using the installed Rex CLI and a local offline harness."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from helpers import SCRIPTS

import bundle
import config
import rex_terminal


PROJECT = "isolated/foreman-smoke"
HARNESS = r'''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

args = sys.argv[1:]
session = args[args.index("--session-id") + 1]
scripts = Path(args[args.index("--plugin-dir") + 1]) / "scripts"


def hook(event, turn=None, reply=None):
    data = {"session_id": session}
    if turn:
        data["turn_id"] = turn
    if reply is not None:
        data["last_assistant_message"] = reply
    subprocess.run([sys.executable, str(scripts / "heartbeat.py"), event],
                   input=json.dumps(data), text=True, check=True)


hook("start")
for line in sys.stdin:
    prompt = line.rstrip("\n")
    turn = uuid.uuid4().hex
    hook("prompt", turn)
    if prompt == "ask-approval":
        print("SYNTHETIC PERMISSION GATE", flush=True)
        hook("permission", turn)
        prompt += "=" + sys.stdin.readline().strip()
    if prompt == "rename-on-host":
        sys.path.insert(0, str(scripts))
        import rex_terminal
        ref = json.loads((Path(os.environ["AF_TASK_DIR"]) / "terminal.json").read_text())
        rex_terminal.rename_on_host(ref, "Offline smoke in pane")
    if prompt == "show-fresh-viewport":
        print("Trust this folder?")
        for index in range(80):
            print(f"scrollback line {index}")
        print("\x1b[2J\x1b[H", end="")
    reply = "OFFLINE REPLY: " + prompt
    if prompt != "no-screen-output":
        print(reply, flush=True)
    hook("stop", turn, reply)
'''


@unittest.skipUnless(os.environ.get("FOREMAN_LIVE_REX") == "1", "set FOREMAN_LIVE_REX=1 to test installed Rex")
class RexTerminalJourney(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="afrex-", dir="/tmp")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        runtime = root / "rex-runtime"
        runtime.mkdir()
        socket = runtime / "server.sock"
        self.address = f"unix://{socket}"
        self.env = dict(os.environ, REX_RUNTIME_DIR=str(runtime), XDG_STATE_HOME=str(root / "state"),
                        XDG_CONFIG_HOME=str(root / "config"), XDG_CACHE_HOME=str(root / "cache"),
                        CLAUDE_CONFIG_DIR=str(root / "claude"))
        self.env.pop("REX_SERVER", None)
        binaries = root / "bin"
        binaries.mkdir()
        executable = binaries / "claude"
        executable.write_text(HARNESS, encoding="utf-8")
        executable.chmod(0o755)
        self.env["PATH"] = str(binaries) + os.pathsep + self.env["PATH"]
        with patch.dict(os.environ, self.env):
            config.write_json(config.project_path(PROJECT), {
                "machines": {"local": str(root), "builder": "/src/example"}, "workspace": "Isolated Foreman smoke",
                "terminal": {"backends": {"local": "rex"}, "servers": {"local": self.address}},
            })
            files = bundle.contents(config.load(PROJECT), {})
        self.bundle = root / "bundle"
        for relative, data in files.items():
            path = self.bundle / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.cwd = root / "scratch project"
        self.cwd.mkdir()
        self.task_root = root / "tasks"
        cfg = root / "rex.lua"
        cfg.touch()
        log = (root / "rex.log").open("w+", encoding="utf-8")
        self.addCleanup(log.close)
        rex = rex_terminal._prefix(self.address)[0]
        self.server = subprocess.Popen([rex, "server", "run", "--listen", self.address, "--state-dir",
                                        str(root / "rex-state"), "--config", str(cfg), "--restore=false"],
                                       env=self.env, stdout=log, stderr=log)
        self.addCleanup(self.stop, self.server)
        deadline = time.monotonic() + 5
        while not socket.is_socket() and self.server.poll() is None and time.monotonic() < deadline:
            time.sleep(.02)
        if not socket.is_socket():
            log.seek(0)
            self.fail(f"isolated Rex server did not start: {log.read()}")

    @staticmethod
    def stop(proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)

    def cli_args(self, operation, *args, task="smoke"):
        return [sys.executable, os.path.join(SCRIPTS, "terminal.py"), operation,
                "--project", PROJECT, "--task", task, *args]

    def run_cli(self, operation, *args, task="smoke", code=0):
        result = subprocess.run(self.cli_args(operation, *args, task=task), env=self.env,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout) if result.stdout else result.stderr

    def start(self, task="smoke"):
        return self.run_cli("start", "--cwd", str(self.cwd), "--bundle", str(self.bundle), "--profile", "opus",
                            "--task-dir", str(self.task_root / task), "--initial-prompt", "", task=task)

    def test_real_server_with_offline_hooks(self):
        ref = self.start()
        self.assertEqual((ref["state"], ref["backend"], ref["server"]), ("open", "rex", self.address))
        ready = self.run_cli("wait", "--until", "ready", "--timeout", "5")
        self.assertEqual(ready["state"], "ready")

        text = "literal payload ; $(not-a-command)"
        reply = self.run_cli("send", "--text", text, "--wait", "--timeout", "5")
        self.assertEqual(reply["state"], "reply")
        self.assertIn("OFFLINE REPLY: " + text, self.run_cli("read")["text"])
        current = self.run_cli("inspect")
        self.assertEqual(current["pane"], ref["pane"])
        self.assertEqual(current["journal"]["state"], "reply")

        reply = self.run_cli("send", "--text", "no-screen-output", "--wait", "--timeout", "5")
        self.assertEqual(reply["reply"], "OFFLINE REPLY: no-screen-output")
        self.assertNotIn(reply["reply"], self.run_cli("read")["text"])

        blocked = self.run_cli("send", "--text", "ask-approval", "--wait", "--timeout", "5")
        self.assertEqual(blocked["state"], "blocked")
        self.assertIn("lead is blocked", self.run_cli("send", "--text", "do not submit", code=2))
        rex_terminal.send(ref, "approved")
        reply = self.run_cli("wait", "--until", "reply", "--after", str(blocked["offset"]), "--timeout", "5")
        self.assertEqual((reply["state"], reply["turn_id"]), ("reply", blocked["turn_id"]))
        self.assertIn("OFFLINE REPLY: ask-approval=approved", self.run_cli("read")["text"])

        reply = self.run_cli("send", "--text", "show-fresh-viewport", "--wait", "--timeout", "5")
        self.assertEqual(reply["state"], "reply")
        self.assertIn("Trust this folder?", self.run_cli("read")["text"])
        screen = rex_terminal.read_visible(ref)
        self.assertIn("OFFLINE REPLY: show-fresh-viewport", screen)
        self.assertNotIn("Trust this folder?", screen)
        self.assertNotIn("scrollback line", screen)

        reply = self.run_cli("send", "--text", "rename-on-host", "--wait", "--timeout", "5")
        self.assertEqual(reply["state"], "reply")
        windows = rex_terminal._json(self.address, "window", "ls", "-s", ref["workspace"], "--json")
        self.assertIn("Offline smoke in pane", json.dumps(windows))
        self.assertEqual(self.run_cli("close"), {"state": "closed"})
        self.assertEqual(self.run_cli("inspect")["state"], "closed")

        self.start("lost")
        self.assertEqual(self.run_cli("wait", "--until", "ready", "--timeout", "5", task="lost")["state"], "ready")
        wait = subprocess.Popen(self.cli_args("wait", "--until", "reply", "--timeout", "5", task="lost"),
                                env=self.env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.stop, wait)
        time.sleep(.25)
        self.stop(self.server)
        output, error = wait.communicate(timeout=7)
        self.assertEqual(wait.returncode, 1, output + error)
        self.assertEqual(json.loads(output)["state"], "disconnected")
        self.assertEqual(self.run_cli("inspect", task="lost", code=1)["state"], "disconnected")

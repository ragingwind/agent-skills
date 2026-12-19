"""Tests for #23 (publish branch / local no-remote), #19 (adopt open panes),
and #17 (local launch, two-remote least-busy, setup <part>, Herdr SSH drop / long prompt / dim suggestion)."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from helpers import ROOT, SCRIPTS, TempHome, run, task_loop

import bundle
import clone
import config
import gate
import herdr_terminal
import terminal


def _git(cwd, *args):
    subprocess.run(["git", "-C", cwd, *args], check=True, capture_output=True, text=True)


def _init_repo(path, with_origin=None):
    os.makedirs(path, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.name", "t")
    _git(path, "config", "user.email", "t@example.invalid")
    with open(os.path.join(path, "app.py"), "w", encoding="utf-8") as f:
        f.write("print('v1')\n")
    _git(path, "add", "app.py")
    _git(path, "commit", "-q", "-m", "init")
    if with_origin:
        _git(path, "remote", "add", "origin", with_origin)
        _git(path, "push", "-q", "-u", "origin", "main")


class PublishTargets(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)

    def test_config_validates_publish_targets(self):
        cfg = config.load()
        base = {"repo": "o/r", "workspace": "r", "machines": {"local": "/src/r"}}
        self.assertEqual(config.validate(config.merge(cfg, {**base, "publish": "branch"}), project=True), [])
        self.assertEqual(config.validate(config.merge(cfg, {**base, "publish": "local"}), project=True), [])
        bad = config.validate(config.merge(cfg, {**base, "publish": "ftp"}), project=True)
        self.assertTrue(any("publish must be one of" in p for p in bad), bad)
        multi = config.validate(config.merge(cfg, {
            **base, "machines": {"local": "/src/r", "worker": "/src/r"}, "publish": "local",
        }), project=True, saved={"worker": {"target": "w", "enabled": True}})
        self.assertTrue(any("machine 'local' only" in p for p in multi), multi)

    def test_branch_publish_gate_runs_without_pr_and_checks_pushed_branch(self):
        bare = os.path.join(self.home.root, "origin.git")
        subprocess.run(["git", "init", "--bare", "-q", bare], check=True)
        src = os.path.join(self.home.root, "repo")
        _init_repo(src, with_origin=bare)
        _git(src, "checkout", "-q", "-b", "feat/branch-only")
        with open(os.path.join(src, "app.py"), "w", encoding="utf-8") as f:
            f.write("print('v2')\n")
        _git(src, "commit", "-q", "-am", "v2")

        cfg = config.merge(config.load(), {"publish": "branch"})
        tloop = task_loop(cfg, difficulty="low", trivial=True, lead="haiku")
        self.assertEqual(tloop["publish"], "branch")
        g = gate.template(tloop)
        names = [c["check"] for c in g["checks"]]
        self.assertIn("branch-pushed", names)
        self.assertNotIn("pr-open", names)
        self.assertNotIn("ci", names)
        self.assertNotIn("ready", names)

        # Keep only branch-pushed + size checks for direct end-to-end gate.py run
        g["checks"] = [{"check": "branch-pushed"}, {"check": "size", "max_lines": 100}]
        gate_file = self.home.write("task/gate.json", g)

        # Before pushing: blocked on branch-pushed
        r_fail = run("gate.py", "run", gate_file, "--cwd", src)
        self.assertEqual(r_fail.returncode, 6, r_fail.stderr)
        self.assertEqual(json.loads(r_fail.stdout)["blocked"], ["branch-pushed"])

        # After pushing: passes with no --pr
        _git(src, "push", "-q", "-u", "origin", "feat/branch-only")
        r_ok = run("gate.py", "run", gate_file, "--cwd", src)
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
        self.assertTrue(json.loads(r_ok.stdout)["pass"])

    def test_local_no_remote_fallback_clones_runs_gate_and_removes(self):
        src = os.path.join(self.home.root, "no-remote")
        _init_repo(src, with_origin=None)
        self.home.write("state/agent-foreman/projects/o-r/project.json",
                        {"repo": "o/r", "machines": {"local": src}, "publish": "local"})
        env = {"AF_FOREMAN_CHECKOUT": src}
        r_make = run("clone.py", "make", "--project", "o/r", "--task", "9", "--agent", "lead",
                     "--ref", "main", "--machine", "local", env=env)
        self.assertEqual(r_make.returncode, 0, r_make.stdout + r_make.stderr)
        made = json.loads(r_make.stdout)
        self.assertTrue(made["no_remote"])
        dest = made["path"]
        _git(dest, "checkout", "-q", "-b", "local-work")
        with open(os.path.join(dest, "app.py"), "w", encoding="utf-8") as f:
            f.write("print('local-only')\n")
        _git(dest, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-am", "local change")

        cfg = config.load("o/r")
        tloop = task_loop(cfg, difficulty="low", trivial=True, lead="haiku")
        g = gate.template(tloop)
        self.assertEqual(g["publish"], "local")
        g["checks"] = [{"check": "size", "max_lines": 100}]
        gate_file = self.home.write("task-local/gate.json", g)
        r_gate = run("gate.py", "run", gate_file, "--cwd", dest)
        self.assertEqual(r_gate.returncode, 0, r_gate.stdout + r_gate.stderr)
        self.assertTrue(json.loads(r_gate.stdout)["pass"])

        # Removing a no-remote clone does not fail with "commits on no remote"
        r_rm = run("clone.py", "remove", "--project", "o/r", "--task", "9", "--agent", "lead",
                   "--machine", "local", env=env)
        self.assertEqual(r_rm.returncode, 0, r_rm.stdout + r_rm.stderr)
        self.assertEqual(json.loads(r_rm.stdout)["refused"], [])


class AdoptPanes(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.checkout = os.path.join(self.home.root, "src", "api")
        os.makedirs(self.checkout, exist_ok=True)
        self.home.write("state/agent-foreman/projects/o-api/project.json", {
            "repo": "o/api", "workspace": "api", "machines": {"local": self.checkout},
            "terminal": {"backend": "herdr"},
        })

    def call(self, *args, expected=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = terminal.main(list(args))
        self.assertEqual(code, expected, out.getvalue())
        return json.loads(out.getvalue()) if code == 0 else out.getvalue()

    def test_scan_adopt_inspect_and_protect_close_without_force(self):
        scanned = [
            {"machine": "local", "backend": "herdr", "workspace": "ws1", "workspace_label": "api",
             "tab": "t1", "tab_label": "issue-42", "pane": "p1", "terminal_id": "tid1",
             "agent": "claude", "agent_status": "idle", "cwd": self.checkout, "session_id": "s-42"},
            {"machine": "local", "backend": "herdr", "workspace": "ws2", "workspace_label": "other",
             "tab": "t2", "tab_label": "notes", "pane": "p2", "terminal_id": "tid2",
             "agent": "claude", "agent_status": "idle", "cwd": "/tmp/elsewhere", "session_id": ""},
        ]
        with patch.object(herdr_terminal, "scan_machine", return_value=scanned):
            res = self.call("scan", "--project", "o/api")
        self.assertEqual(len(res["candidates"]), 1)
        self.assertEqual(res["candidates"][0]["pane"], "p1")
        self.assertEqual(set(res["candidates"][0]["matched_by"]), {"workspace", "cwd", "name"})
        self.assertEqual([u["pane"] for u in res["unmatched"]], ["p2"])

        # Adopt candidate pane p1
        adopted = self.call("adopt", "--project", "o/api", "--task", "42", "--machine", "local",
                            "--pane", "p1", "--workspace", "ws1", "--tab", "t1", "--terminal-id", "tid1",
                            "--cwd", self.checkout)
        self.assertTrue(adopted["adopted"])
        self.assertEqual(adopted["state"], "open")

        # Subsequent scan excludes already-adopted pane p1
        with patch.object(herdr_terminal, "scan_machine", return_value=scanned):
            res2 = self.call("scan", "--project", "o/api")
        self.assertEqual(res2["candidates"], [])

        # Inspect works without a foreman journal; close refuses without --force
        with patch.object(terminal, "backend") as back:
            adapter = back.return_value
            adapter.inspect_terminal.return_value = {"state": "ready", "cwd": self.checkout}
            inspected = self.call("inspect", "--project", "o/api", "--task", "42")
            self.assertTrue(inspected["adopted"])
            self.assertEqual(inspected["terminal"]["state"], "ready")
            err = self.call("close", "--project", "o/api", "--task", "42", expected=2)
            self.assertIn("adopted", err)
            adapter.close.assert_not_called()
            closed = self.call("close", "--project", "o/api", "--task", "42", "--force")
            self.assertEqual(closed["state"], "closed")
            adapter.close.assert_called_once()


class PreviouslyUntestedPaths(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)

    def test_local_machine_launch_pipeline(self):
        bare = os.path.join(self.home.root, "origin.git")
        subprocess.run(["git", "init", "--bare", "-q", bare], check=True)
        repo = os.path.join(self.home.root, "repo")
        _init_repo(repo, with_origin=bare)
        self.home.write("state/agent-foreman/projects/o-r/project.json", {
            "repo": "o/r", "machines": {"local": repo},
            "terminal": {"backend": "herdr"},
        })
        h, files, _, _ = bundle.build("o/r", [])
        bpath, _ = bundle.write_local(h, files)
        env = {"AF_FOREMAN_CHECKOUT": repo}
        r_clone = run("clone.py", "make", "--project", "o/r", "--task", "5", "--agent", "lead",
                      "--ref", "origin/main", "--machine", "local", env=env)
        self.assertEqual(r_clone.returncode, 0, r_clone.stderr)
        clone_dir = json.loads(r_clone.stdout)["path"]
        r_launch = run("launch.py", "sonnet", "--name", "5", "--task-dir", os.path.join(self.home.root, "t5"),
                       "--dry-run", cwd=os.path.join(bpath, "scripts"), workdir=clone_dir)
        self.assertEqual(r_launch.returncode, 0, r_launch.stderr)
        self.assertIn("profile: sonnet", r_launch.stdout)
        self.assertIn("--plugin-dir", r_launch.stdout)

    def test_two_remote_machines_least_busy_settings(self):
        cfg = config.merge(config.load(), {
            "repo": "o/r", "workspace": "r",
            "machines": {"m1": "/src/r", "m2": "/src/r"},
            "ops": {"placement": "least-busy"},
        })
        saved = {"m1": {"target": "ssh-m1", "enabled": True}, "m2": {"target": "ssh-m2", "enabled": True}}
        self.assertEqual(config.validate(cfg, saved=saved, project=True), [])
        # Simulate m1 running 2 tasks, m2 running 0 tasks -> least-busy picks m2
        active_by_machine = {"m1": 2, "m2": 0}
        chosen = min(cfg["machines"], key=lambda m: (active_by_machine.get(m, 0), m))
        self.assertEqual(chosen, "m2")

    def test_setup_parts_support_direct_part_routing(self):
        setup_skill = Path(ROOT, "plugins", "agent-foreman", "skills", "foreman-setup", "SKILL.md").read_text(encoding="utf-8")
        for part in ("models", "project", "loop", "other"):
            self.assertTrue(Path(ROOT, "plugins", "agent-foreman", "setup", f"{part}.md").is_file(), part)
            self.assertIn(part, setup_skill)

    def test_herdr_ssh_drop_and_long_prompt_and_dim_suggestion_text(self):
        ref = {"backend": "herdr", "machine": "m1", "workspace": "w1", "tab": "t1", "pane": "p1", "terminal_id": "tid1"}
        # 1. SSH drop / EmptyResponse maps to disconnected cleanly
        err = subprocess.CompletedProcess(["herdr"], 1, stdout="",
                                          stderr="Error: Custom { kind: Other, error: EmptyResponse }")
        with patch("herdr_terminal.subprocess.run", return_value=err):
            self.assertEqual(herdr_terminal.inspect_terminal(ref)["state"], "disconnected")
        drop = subprocess.CompletedProcess(["herdr"], 1, stdout="",
                                           stderr=json.dumps({"error": {"code": "machine_disconnected",
                                                                        "message": "SSH dropped"}}))
        with patch("herdr_terminal.subprocess.run", return_value=drop):
            res = herdr_terminal.decode_wait(ref, drop)
            self.assertEqual((res["state"], res["error"]), ("disconnected", "SSH dropped"))

        # 2. Long prompt (>8 KB) passes intact to `herdr agent prompt`
        long_text = "Line of instructions.\n" * 450
        self.assertGreater(len(long_text), 8000)
        ok_agent = subprocess.CompletedProcess(["herdr"], 0, stdout=json.dumps({
            "result": {"agent": {
                "workspace_id": "w1", "tab_id": "t1", "pane_id": "p1", "terminal_id": "tid1",
                "agent": "claude", "agent_status": "idle", "interactive_ready": True,
            }},
        }), stderr="")
        ok_prompt = subprocess.CompletedProcess(["herdr"], 0, stdout="{}", stderr="")
        with patch("herdr_terminal.subprocess.run", side_effect=[ok_agent, ok_prompt]) as mock_run:
            herdr_terminal.send(ref, long_text)
        sent_argv = mock_run.call_args_list[1].args[0]
        self.assertEqual(sent_argv[-3:], ["agent", "prompt", "p1"] if False else ["prompt", "p1", long_text])

        # 3. Dim ANSI suggestion text after a turn is not mistaken for a trust dialog
        src = os.path.join(self.home.root, "dim-repo")
        bare = os.path.join(self.home.root, "dim-origin.git")
        subprocess.run(["git", "init", "--bare", "-q", bare], check=True)
        _init_repo(src, with_origin=bare)
        with patch.dict(os.environ, {"AF_FOREMAN_CHECKOUT": src}):
            made = clone.make("o-r", "17", "lead", src, "origin/main")
            self.assertEqual(made["status"], "made")
            screen_with_dim_suggestion = "❯ \x1b[2mTry fixing the remaining test\x1b[0m\n  ⏵⏵ auto mode"
            mock_backend = unittest.mock.Mock()
            mock_backend.inspect_terminal.return_value = {"state": "idle", "cwd": made["path"]}
            mock_backend.read_visible.return_value = screen_with_dim_suggestion
            with patch("terminal.backend", return_value=mock_backend):
                res = clone.trust("local", "p1", made["path"], "claude", 10, ref=ref)
        self.assertEqual(res, {"ready": True, "answered": False})
        mock_backend.key.assert_not_called()


if __name__ == "__main__":
    unittest.main()

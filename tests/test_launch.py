import json
import os
import shlex
import shutil
import stat
import subprocess
import unittest

from helpers import SCRIPTS, TempHome, providers, run, task_loop

import bundle
import config

# A token-factory provider whose one model is named p.
GATEWAY = providers({"id": "gw", "base_url": "https://gw.example/anthropic", "auth": "bearer",
                     "token_env": "HF_TEST_TOKEN", "models": [{"id": "model-1", "name": "p", "context": 100000}]})


class Launch(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()

    def tearDown(self):
        self.home.close()

    def test_skill_mode_dry_run(self):
        r = run("launch.py", "sonnet", "--name", "issue-1", "--session-id", "abc-123", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("command: claude --name issue-1 --session-id abc-123 --model sonnet "
                      "--permission-mode auto", r.stdout)
        self.assertNotIn("--plugin-dir", r.stdout)

    def test_initial_prompt_is_one_argument_and_only_for_a_new_interactive_agent(self):
        fake = self.home.write("bin/claude", "#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n")
        os.chmod(fake, 0o700)
        env = {"PATH": os.path.dirname(fake) + os.pathsep + os.environ["PATH"]}
        message = "- Read the brief with spaces.md"
        run_result = run("launch.py", "sonnet", f"--initial-prompt={message}", env=env)
        self.assertEqual(run_result.returncode, 0, run_result.stderr)
        self.assertEqual(json.loads(run_result.stdout)[-2:], ["--", message])
        for extra in (["--print"], ["--resume", "old"]):
            rejected = run("launch.py", "sonnet", f"--initial-prompt={message}", *extra, env=env)
            self.assertEqual(rejected.returncode, 2)
            self.assertIn("new interactive session", rejected.stderr)

    def test_a_worktree_setting_is_refused(self):
        self.home.write("config/agent-foreman/config.json", {"launch": {"worktree": True}})
        r = run("launch.py", "sonnet", "--name", "issue-1", "--dry-run")
        self.assertEqual(r.returncode, 3)
        self.assertIn("launch: unknown key 'worktree'", r.stderr)

    def test_bundle_mode_adds_plugin_dir_and_uses_bundle_settings(self):
        root = os.path.join(self.home.root, "bundle")
        shutil.copytree(SCRIPTS, os.path.join(root, "scripts"))
        self.home.write("bundle/bundle.json", {"agent": "claude"})
        self.home.write("bundle/config.json", {"gateways": {"anthropic": {"kind": "anthropic"}},
                                               "profiles": {"opus": {"gateway": "anthropic", "model": "opus"}},
                                               "launch": {"permission": "default"}})
        r = run("launch.py", "opus", "--dry-run", cwd=os.path.join(root, "scripts"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"command: claude --model opus --plugin-dir {root}", r.stdout)

    def test_bundle_loads_its_plugin_dirs_whole(self):
        root = os.path.join(self.home.root, "bundle")
        shutil.copytree(SCRIPTS, os.path.join(root, "scripts"))
        self.home.write("bundle/plugins/flow/.claude-plugin/plugin.json", {"name": "flow"})
        self.home.write("bundle/bundle.json", {"agent": "claude"})
        settings = {"gateways": {"anthropic": {"kind": "anthropic"}},
                    "profiles": {"opus": {"gateway": "anthropic", "model": "opus"}},
                    "launch": {"permission": "default"}, "plugins": ["flow"]}
        self.home.write("bundle/config.json", settings)
        r = run("launch.py", "opus", "--dry-run", cwd=os.path.join(root, "scripts"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"--plugin-dir {root} --plugin-dir {root}/plugins/flow --disallowedTools", r.stdout)
        self.home.write("bundle/config.json", {**settings, "plugins": ["flow", "gone"]})
        r = run("launch.py", "opus", "--dry-run", cwd=os.path.join(root, "scripts"))
        self.assertEqual(r.returncode, 3)
        self.assertIn("the bundle lacks the plugin", r.stderr)

    def test_profile_for_another_agent_than_the_bundle_is_setup(self):
        root = os.path.join(self.home.root, "bundle")
        shutil.copytree(SCRIPTS, os.path.join(root, "scripts"))
        self.home.write("bundle/config.json", {"gateways": {"anthropic": {"kind": "anthropic"}},
                                               "profiles": {"opus": {"gateway": "anthropic", "model": "opus"}},
                                               "launch": {"permission": "default"}})
        for marker in ({"agents": ["elsewhere"]}, {"agent": "elsewhere"}):  # a bundle from before codex: one kind
            self.home.write("bundle/bundle.json", marker)
            r = run("launch.py", "opus", "--dry-run", cwd=os.path.join(root, "scripts"))
            self.assertEqual(r.returncode, 3)
            self.assertIn("this bundle serves elsewhere", r.stderr)

    def test_unknown_agent_kind_is_setup(self):
        self.home.write("config/agent-foreman/providers.json", providers(sonnet={"agent": "nope"}))
        r = run("launch.py", "sonnet", "--dry-run")
        self.assertEqual(r.returncode, 3)
        self.assertIn("agent 'nope' is not supported", r.stderr)

    def test_models_without_sonnet_still_launch(self):
        self.home.write("config/agent-foreman/providers.json",
                        {"providers": [{"id": "anthropic", "models": [{"id": "opus"}, {"id": "haiku"}]}],
                         "tiers": {"low": ["haiku"], "mid": ["haiku", "opus"], "high": ["opus", "haiku"]}})
        r = run("launch.py", "opus", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--model opus", r.stdout)

    def test_resume_continues_a_session(self):
        r = run("launch.py", "opus", "--name", "7", "--resume", "abc-123", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--name 7 --resume abc-123 --model opus", r.stdout)
        self.assertNotIn("--session-id", r.stdout)
        for extra in (["--session-id", "x"], ["--print", "--prompt-file", "p", "--out", "o"]):
            r = run("launch.py", "opus", "--resume", "abc-123", "--dry-run", *extra)
            self.assertEqual(r.returncode, 2, extra)
            self.assertIn("--resume continues a pane agent's session", r.stderr)

    def test_no_edit(self):
        r = run("launch.py", "opus", "--no-edit", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--disallowedTools 'Edit,Write,NotebookEdit,Bash(gh pr merge:*)'", r.stdout)
        # no agent may merge: the foreman does, after the gate
        self.assertIn("--disallowedTools 'Bash(gh pr merge:*)'", run("launch.py", "opus", "--dry-run").stdout)

    def test_unknown_profile_is_setup(self):
        self.assertEqual(run("launch.py", "nope", "--dry-run").returncode, 3)

    def test_bad_settings_is_setup(self):
        self.home.write("config/agent-foreman/config.json", {"launch": {"permission": "maybe"}})
        r = run("launch.py", "sonnet", "--dry-run")
        self.assertEqual(r.returncode, 3)
        self.assertIn("permission", r.stderr)

    def test_gateway_token_missing_then_set_without_printing_it(self):
        self.home.write("config/agent-foreman/providers.json", GATEWAY)
        env = {"HF_TEST_TOKEN": ""}
        r = run("launch.py", "p", "--dry-run", env=env)
        self.assertEqual(r.returncode, 4)
        self.assertIn("HF_TEST_TOKEN", r.stderr)
        r = run("launch.py", "p", "--dry-run", env={"HF_TEST_TOKEN": "secret-value-xyz"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ANTHROPIC_AUTH_TOKEN", r.stdout)
        self.assertNotIn("secret-value-xyz", r.stdout + r.stderr)

    def test_bad_project_argument(self):
        self.assertEqual(run("launch.py", "sonnet", "--project", "bad", "--dry-run").returncode, 2)
        r = run("launch.py", "--dry-run")  # the foreman always names the profile
        self.assertEqual(r.returncode, 2)
        self.assertIn("profile", r.stderr)


FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, sys
prompt = sys.stdin.read().strip()
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "garbage":
    print("not json")
    sys.exit(1)
out = {"type": "result", "subtype": "success", "is_error": False, "session_id": "s-1",
       "total_cost_usd": 0.01, "permission_denials": [],
       "result": "|".join([prompt, " ".join(sys.argv[1:]), os.environ.get("ANTHROPIC_BASE_URL", "-")]),
       "status": [os.environ.get("AF_STATUS_FILE", "-"), os.environ.get("AF_AGENT", "-")]}
if os.environ.get("FAKE_RESULT"):
    out["result"] = os.environ["FAKE_RESULT"]
if mode == "error":
    out.update(is_error=True, subtype="error_during_execution", result="rate limited")
if mode == "weekly-limit":
    out.update(is_error=True, subtype="error_during_execution",
               result="You've hit your weekly limit · resets Dec 3 at 3am (Asia/Seoul)")
    sys.stderr.write("private gateway details")
print(json.dumps(out))
if mode == "exit-after-result":
    sys.stderr.write("x" * 3000 + "disk full")
    sys.exit(2)
"""


class PromptMode(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        bindir = os.path.join(self.home.root, "bin")
        os.makedirs(bindir)
        path = os.path.join(bindir, "claude")
        with open(path, "w") as f:
            f.write(FAKE_CLAUDE)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        self.env = {"PATH": bindir + os.pathsep + os.environ["PATH"]}
        self.prompt = self.home.write("prompt.txt", "review #7")
        self.out = os.path.join(self.home.root, "runs", "review-1.json")

    def tearDown(self):
        self.home.close()

    def launch(self, *args, **env):
        return run("launch.py", *args, "--print", "--prompt-file", self.prompt, "--out", self.out,
                   env={**self.env, **env})

    def test_one_run_keeps_the_result_and_prints_a_summary(self):
        r = self.launch("opus", "--session-id", "abc", ANTHROPIC_BASE_URL="https://leaked.example")
        self.assertEqual(r.returncode, 0, r.stderr)
        summary = json.loads(r.stdout)
        self.assertEqual((summary["ok"], summary["session_id"], summary["cost"], summary["out"]),
                         (True, "s-1", 0.01, self.out))
        prompt, argv, base = json.load(open(self.out))["result"].split("|")
        self.assertEqual(prompt, "review #7")
        self.assertEqual(argv, "-p --output-format json --session-id abc --model opus --permission-mode auto "
                               "--disallowedTools Bash(gh pr merge:*)")
        self.assertEqual(base, "-")  # an inherited gateway variable never reaches an Anthropic agent

    def test_gateway_profile_reaches_the_agent(self):
        self.home.write("config/agent-foreman/providers.json", GATEWAY)
        r = self.launch("p", HF_TEST_TOKEN="secret-value-xyz")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.load(open(self.out))["result"].split("|")[2], "https://gw.example/anthropic")
        self.assertNotIn("secret-value-xyz", r.stdout + r.stderr)

    def test_failed_run_exits_5(self):
        for mode, words in (("error", "rate limited"), ("garbage", "not json")):
            r = self.launch("opus", FAKE_MODE=mode)
            self.assertEqual(r.returncode, 5, mode)
            summary = json.loads(r.stdout)
            self.assertFalse(summary["ok"])
            self.assertIn(words, summary["error"])

    def test_exit_code_and_stderr_are_recorded(self):
        r = self.launch("opus", FAKE_MODE="exit-after-result", FAKE_RESULT="done\nVerdict: approved")
        self.assertEqual(r.returncode, 5)
        summary = json.loads(r.stdout)
        self.assertEqual((summary["ok"], summary["verdict"]), (False, ""))
        self.assertTrue(summary["error"].startswith("exit 2 after a result: "), summary["error"])
        self.assertTrue(summary["error"].endswith("disk full"))
        with open(self.out[:-5] + ".meta.json") as f:
            meta = json.load(f)
        self.assertEqual((meta["ok"], meta["exit_code"], len(meta["stderr"])), (False, 2, 2000))
        self.assertTrue(meta["stderr"].endswith("disk full"))
        self.launch("opus")
        with open(self.out[:-5] + ".meta.json") as f:
            meta = json.load(f)
        self.assertEqual((meta["ok"], meta["exit_code"], meta["stderr"]), (True, 0, ""))

    def test_status_file_is_handed_over_or_cleared(self):
        r = self.launch("opus", "--status", "~/runs/o-r/7/status.jsonl", HOME=self.home.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.load(open(self.out))["status"],
                         [os.path.join(self.home.root, "runs", "o-r", "7", "status.jsonl"), "opus"])
        r = self.launch("opus", AF_STATUS_FILE="/lead/status.jsonl", AF_AGENT="lead")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.load(open(self.out))["status"], ["-", "-"])  # never the starter's file

    def git_checkout(self, path="clone"):
        repo = os.path.join(self.home.root, path)
        os.makedirs(os.path.dirname(repo), exist_ok=True)
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q",
                        "--allow-empty", "-m", "x"], check=True)
        return repo, subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    def test_task_folder_and_run_record(self):
        task = os.path.join(self.home.root, "task")
        out = os.path.join(task, "reviews", "pair-1-1.json")
        clone, head = self.git_checkout()
        self.home.write("config/agent-foreman/providers.json", GATEWAY)
        r = run("launch.py", "p", "--print", "--prompt-file", self.prompt, "--out", out, "--role", "pair",
                "--name", "pair-1", "--task-dir", task, env={**self.env, "HF_TEST_TOKEN": "t"}, workdir=clone)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.load(open(out))["status"], [os.path.join(task, "status.jsonl"), "pair-1"])
        meta = json.load(open(out[:-5] + ".meta.json"))
        self.assertEqual((meta["role"], meta["agent"], meta["profile"], meta["gateway"], meta["model"], meta["head"],
                          meta["ok"], meta["session_id"]), ("pair", "pair-1", "p", "gw", "p", head, True, "s-1"))
        self.assertTrue(meta["started"] <= meta["ended"])
        self.assertRegex(meta["ended"], r"\.\d{6}Z$")  # to the microsecond, so runs in one second still sort
        r = self.launch("opus", FAKE_MODE="error")
        self.assertFalse(json.load(open(self.out[:-5] + ".meta.json"))["ok"])
        r = run("launch.py", "opus", "--task-dir", task, "--dry-run", env=self.env)
        self.assertIn("AF_TASK_DIR", r.stdout.split("set:")[1].split("\n")[0])
        self.assertNotIn(task, r.stdout)

    def test_prompt_lead_runs_only_for_its_saved_route_and_keeps_the_attempt(self):
        task = os.path.join(self.home.root, "task")
        out = os.path.join(task, "lead-1.json")
        clone_path = "cache/agent-foreman/work/o-r/7/lead"
        clone, _ = self.git_checkout(clone_path)
        env = {**self.env, "AF_FOREMAN_CHECKOUT": self.home.root}
        saved = {"repo": "o/r", "triage": {"mode": "pane"}, "difficulty": "high", "task": "7",
                 "lead_profile": "sonnet"}
        self.home.write("task/loop.json", saved)
        args = ("sonnet", "--lead-prompt", "--print", "--prompt-file", self.prompt, "--out", out,
                "--name", "7", "--session-id", "123e4567-e89b-12d3-a456-426614174000", "--task-dir", task)
        result = run("launch.py", *args, env=env, workdir=clone)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("allow prompt mode", result.stderr)
        self.assertFalse(os.path.exists(out))
        self.home.write("task/loop.json", {**saved, "triage": {"mode": "prompt"}, "difficulty": "mid"})
        self.assertIn("task's push-enabled Foreman lead clone", run("launch.py", *args, env=env, workdir=clone).stderr)
        self.home.write(f"{clone_path}/.git/agent-foreman.json", {
            "project": "o-r", "task": "7", "agent": "lead", "push": True,
        })
        result = run("launch.py", *args, env={**env, "FAKE_RESULT": "REPORT: ready"}, workdir=clone)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["ok"])
        with open(out, encoding="utf-8") as file:
            self.assertEqual(json.load(file)["result"], "REPORT: ready")
        result = run("launch.py", *args, env=env, workdir=clone)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("already has a result", result.stderr)

    def test_weekly_limit_status_names_the_failed_claude_reviewer(self):
        task = os.path.join(self.home.root, "task")
        out = os.path.join(task, "reviews", "pair-1-1.json")
        journal = self.home.write("task/status.jsonl", json.dumps(
            {"event": "start", "step": "review", "stage": "review", "round": 2, "time": "2026-12-01T00:00:00Z"}
        ) + "\n")
        clone, _ = self.git_checkout()
        result = run("launch.py", "sonnet", "--print", "--prompt-file", self.prompt, "--out", out,
                     "--role", "pair", "--step", "review", "--name", "pair-1", "--task-dir", task,
                     env={**self.env, "FAKE_MODE": "weekly-limit"}, workdir=clone)
        self.assertEqual(result.returncode, 5, result.stderr)
        with open(journal) as handle:
            content = handle.read()
        _, start, end = (json.loads(line) for line in content.splitlines())
        self.assertEqual(start["event"], "role-run-start")
        self.assertEqual(end["event"], "role-run-end")
        self.assertEqual(start["launch_id"], end["launch_id"])
        self.assertEqual({k: end[k] for k in ("step", "role", "harness", "profile", "round", "reason", "limit_period",
                                             "resets", "evidence")},
                         {"step": "review", "role": "pair", "harness": "claude", "profile": "sonnet", "round": 2,
                          "reason": "usage-limit", "limit_period": "weekly", "resets": "Dec 3 at 3am (Asia/Seoul)",
                          "evidence": "reviews/pair-1-1.json"})
        self.assertNotIn("private gateway details", content)

    def test_a_check_role_records_the_round_of_the_build_session_that_ended(self):
        task = os.path.join(self.home.root, "task")
        out = os.path.join(task, "reviews", "redteam-1-1.json")
        self.home.write("task/loop.json", {
            "work": [{"id": "publish", "stage": "finalize", "actor": "lead", "does": "x", "next": {"done": "stop"}}],
            "check": [{"id": "redteam-review", "stage": "test", "actor": "redteam", "does": "x",
                       "next": {"approved": "stop"}}]})
        journal = self.home.write("task/status.jsonl", json.dumps(
            {"event": "end", "step": "publish", "stage": "finalize", "round": 4, "to": "stop",
             "time": "2026-12-01T00:00:00Z"}) + "\n")
        clone, _ = self.git_checkout()
        result = run("launch.py", "sonnet", "--print", "--prompt-file", self.prompt, "--out", out,
                     "--role", "redteam", "--step", "redteam-review", "--name", "redteam-1", "--task-dir", task,
                     env={**self.env, "FAKE_RESULT": "**Verdict: approved**"}, workdir=clone)
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(out[:-5] + ".meta.json") as f:
            self.assertEqual(json.load(f)["round"], 4)
        with open(journal) as f:
            runs = [json.loads(line) for line in f if "role-run" in line]
        self.assertEqual({r.get("round") for r in runs}, {4})
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=clone, capture_output=True, text=True).stdout.strip()
        self.assertEqual({r.get("head") for r in runs}, {head})

    def test_verdict_in_the_summary(self):
        r = self.launch("opus", FAKE_RESULT="must-fix: none\n**Verdict: approved**")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["verdict"], "approved")
        with open(self.out[:-5] + ".meta.json") as f:
            self.assertEqual(json.load(f)["verdict"], "approved")
        self.assertEqual(json.loads(self.launch("opus", FAKE_RESULT="no verdict here").stdout)["verdict"], "")

    def test_role_run_must_land_in_the_task_folder(self):
        task = os.path.join(self.home.root, "task")
        inside = os.path.join(task, "reviews", "pair-1-1.json")
        clone, _ = self.git_checkout()
        cases = [(["--name", "pair-1", "--out", inside], clone, "--task-dir"),
                 (["--task-dir", task, "--out", inside], clone, "--name"),
                 (["--task-dir", task, "--name", "pair-1", "--out", self.out], clone, "reviews/"),
                 (["--task-dir", task, "--name", "pair-1", "--out", inside], self.home.root, "not a git checkout")]
        for extra, where, words in cases:
            r = run("launch.py", "opus", "--print", "--prompt-file", self.prompt, "--role", "pair", *extra,
                    env=self.env, workdir=where)
            self.assertEqual(r.returncode, 2, extra)
            self.assertIn(words, r.stderr)
        self.assertFalse(os.path.exists(task))
        self.assertFalse(os.path.exists(self.out))

    def test_paths_with_a_tilde(self):
        prompt = "~/" + os.path.relpath(self.prompt, self.home.root)
        out = "~/runs/tilde.json"
        r = run("launch.py", "opus", "--print", "--prompt-file", prompt, "--out", out,
                env={**self.env, "HOME": self.home.root})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.home.root, "runs", "tilde.json")))

    def test_status_in_dry_run_names_only(self):
        r = run("launch.py", "opus", "--name", "t-7", "--status", "/x/status.jsonl", "--dry-run", env=self.env)
        self.assertIn("AF_STATUS_FILE", r.stdout.split("set:")[1].split("\n")[0])
        self.assertNotIn("/x/status.jsonl", r.stdout)
        r = run("launch.py", "opus", "--dry-run", env=self.env)
        self.assertIn("AF_STATUS_FILE", r.stdout.split("clear:")[1].split("\n")[0])

    def test_print_needs_files(self):
        self.assertEqual(run("launch.py", "opus", "--print", "--prompt-file", self.prompt, env=self.env).returncode, 2)
        self.assertEqual(run("launch.py", "opus", "--print", "--prompt-file", "/no/such", "--out", self.out,
                             env=self.env).returncode, 2)


CODEX = providers({"id": "openai", "agent": "codex", "models": [{"id": "gpt-5.5", "name": "gpt"}]})

FAKE_CODEX = """#!/usr/bin/env python3
import json, os, sys
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "garbage":
    print("not json")
    sys.exit(1)
prompt = sys.stdin.read().strip()
linked = sorted(os.listdir(".agents/skills")) if os.path.isdir(".agents/skills") else []
text = os.environ.get("FAKE_RESULT") or json.dumps({"prompt": prompt, "argv": sys.argv[1:], "linked": linked,
                                                    "alias": os.environ.get("AF_SESSION_ALIAS", "-")})
print(json.dumps({"type": "thread.started", "thread_id": "t-1"}))
print(json.dumps({"type": "turn.started"}))
if mode == "fail":
    print(json.dumps({"type": "turn.failed", "error": {"message": "usage limit reached"}}))
    sys.exit(1)
print(json.dumps({"type": "item.completed", "item": {"id": "i0", "type": "agent_message", "text": "working on it"}}))
print(json.dumps({"type": "item.completed", "item": {"id": "i1", "type": "agent_message", "text": text}}))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}}))
"""


class WorkflowPrompt(unittest.TestCase):
    def test_saved_qa_prompt_reaches_both_adapters_from_a_bundle(self):
        home = TempHome()
        self.addCleanup(home.close)
        home.write("config/agent-foreman/providers.json", CODEX)
        clone = os.path.join(home.root, "clone")
        subprocess.run(["git", "init", "-q", clone], check=True)
        subprocess.run(["git", "-C", clone, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        repo = "o/r"
        instructions = "Run make api-check and compare the API response to the scenario."
        home.write("state/agent-foreman/projects/o-r/project.json", {
            "repo": repo, "machines": {"local": clone}, "loop": {"check": [{"id": "test", "does": instructions}]},
        })
        data = task_loop(config.load(repo), lead="sonnet")
        digest, files, _, _ = bundle.build(repo, [])
        path, _ = bundle.write_local(digest, files)
        scripts = os.path.join(path, "scripts")
        env = {**os.environ, "PATH": os.path.join(home.root, "bin") + os.pathsep + os.environ["PATH"]}
        for kind, profile, fake in (("claude", "opus", FAKE_CLAUDE), ("codex", "gpt", FAKE_CODEX)):
            with self.subTest(kind=kind):
                executable = home.write(f"bin/{kind}", fake)
                os.chmod(executable, os.stat(executable).st_mode | stat.S_IEXEC)
                data["roles"]["qa"]["profiles"] = [profile]
                snapshot = home.write("task/loop.json", data)
                task_dir = os.path.dirname(snapshot)
                rendered = run("loop.py", "prompt", "--step", "test", "--task-dir", task_dir,
                               cwd=scripts, workdir=clone)
                self.assertEqual(rendered.returncode, 0, rendered.stderr)
                request = json.loads(rendered.stdout)
                launch = subprocess.run(shlex.split(request["commands"][0]), cwd=clone, capture_output=True, text=True,
                                        env=env)
                self.assertEqual(launch.returncode, 0, launch.stderr + launch.stdout)
                with open(request["out"]) as f:
                    received = json.load(f)["result"]
                text = received.rsplit("|", 2)[0] if kind == "claude" else json.loads(received)["prompt"]
                with open(request["prompt"]) as f:
                    self.assertEqual(text, f.read().strip())
                self.assertIn(instructions, text)
                self.assertIn("Verdict: pass", text)


class Codex(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.home.write("config/agent-foreman/providers.json", CODEX)
        bindir = os.path.join(self.home.root, "bin")
        os.makedirs(bindir)
        path = os.path.join(bindir, "codex")
        with open(path, "w") as f:
            f.write(FAKE_CODEX)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        self.env = {"PATH": bindir + os.pathsep + os.environ["PATH"]}
        self.prompt = self.home.write("prompt.txt", "review #7")
        self.out = os.path.join(self.home.root, "runs", "review-1.json")

    def tearDown(self):
        self.home.close()

    def clone(self):
        repo = os.path.join(self.home.root, "clone")
        self.home.write("clone/.claude/skills/tidy/SKILL.md", "---\nname: tidy\ndescription: x\n---\n")
        self.home.write("clone/.claude/skills/notes.md", "not a skill")
        self.home.write("clone/.agents/skills/own/SKILL.md", "---\nname: own\ndescription: x\n---\n")
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
        subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q",
                        "-m", "x"], check=True)
        return repo

    def test_pane_command(self):
        r = run("launch.py", "gpt", "--name", "lead-1", "--session-id", "abc-123", "--dry-run", env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("agent:   codex", r.stdout)
        self.assertIn("AF_SESSION_ALIAS", r.stdout.split("set:")[1].split("\n")[0])
        command = r.stdout.split("command: ")[1]
        self.assertTrue(command.startswith("codex --model gpt-5.5 --sandbox workspace-write -c "),
                        command)
        self.assertIn('approvals_reviewer="auto_review"', command)
        self.assertIn("hook.py session", command)
        self.assertIn("hook.py guard", command)
        self.assertNotIn("--no-edit", command)
        self.assertTrue(command.strip().endswith("--dangerously-bypass-hook-trust"), command)

    def test_managed_pane_command(self):
        self.home.write("config/agent-foreman/config.json", {"launch": {"permission": "default"}})
        clone = self.clone()
        task = os.path.join(self.home.root, "task")
        args = ["gpt", "--session-id", "foreman-lead-id", "--task-dir", task, "--managed-turn"]
        r = run("launch.py", *args, env=self.env, workdir=clone, stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)
        items = [row["item"] for row in map(json.loads, r.stdout.splitlines()) if row["type"] == "item.completed"]
        launch = json.loads(items[-1]["text"])
        command = launch["argv"]
        self.assertEqual(command[:2], ["--model", "gpt-5.5"])
        self.assertIn('approval_policy="on-request"', command)
        self.assertIn('default_permissions="agent-foreman-lead"', command)
        permission = next(a for a in command if a.startswith("permissions.agent-foreman-lead="))
        self.assertIn(json.dumps(os.path.join(os.path.realpath(clone), ".git")) + '="write"', permission)
        self.assertIn(json.dumps(task) + '="write"', permission)
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", command)
        self.assertNotIn("-", command)
        self.assertEqual(launch["alias"], "foreman-lead-id")
        self.assertEqual(launch["linked"], ["own", "tidy"])
        r = run("launch.py", *args, "--lock-fd", "7", "--dry-run", env=self.env, workdir=clone)
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("--lock-fd", r.stderr)

    def test_managed_pane_honors_bypass(self):
        self.home.write("config/agent-foreman/config.json", {"launch": {"permission": "bypass"}})
        task = os.path.join(self.home.root, "task")
        r = run("launch.py", "gpt", "--session-id", "foreman-lead-id", "--task-dir", task,
                "--managed-turn", env=self.env, workdir=self.clone(), stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)
        items = [row["item"] for row in map(json.loads, r.stdout.splitlines()) if row["type"] == "item.completed"]
        launch = json.loads(items[-1]["text"])
        command = launch["argv"]
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", command)
        self.assertFalse(any(arg.startswith(("approval_policy=", "default_permissions=")) for arg in command))
        self.assertEqual(launch["alias"], "foreman-lead-id")

    def test_resume_finds_codex_own_id(self):
        r = run("launch.py", "gpt", "--resume", "abc-12345", "--dry-run", env={**self.env, "HOME": self.home.root})
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("abc-12345", r.stderr)
        self.assertNotIn("--last", r.stdout)
        self.home.write("state/agent-foreman/sessions/abc-12345.json", {"session_id": "019a0000-1234-7000-8000-000000000001"})
        r = run("launch.py", "gpt", "--resume", "abc-12345", "--dry-run", env=self.env)
        self.assertTrue(r.stdout.strip().endswith("--dangerously-bypass-hook-trust 019a0000-1234-7000-8000-000000000001"), r.stdout)

    def test_prompt_mode_reads_json_lines(self):
        clone = self.clone()
        r = run("launch.py", "gpt", "--print", "--prompt-file", self.prompt, "--out", self.out, "--no-edit",
                env={**self.env, "AF_SESSION_ALIAS": "lead-alias-1"}, workdir=clone)
        self.assertEqual(r.returncode, 0, r.stderr)
        summary = json.loads(r.stdout)
        self.assertEqual((summary["ok"], summary["session_id"], summary["cost"]), (True, "t-1", None))
        answer = json.loads(launch_answer(self.out))
        self.assertEqual(answer["prompt"], "review #7")
        self.assertEqual(answer["argv"][:4], ["exec", "--json", "--model", "gpt-5.5"])
        self.assertIn('approvals_reviewer="auto_review"', answer["argv"])
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", answer["argv"])
        self.assertIn("guard --no-edit", " ".join(answer["argv"]))
        self.assertEqual(answer["alias"], "-")  # a role never writes over its starter's session record
        self.assertEqual(answer["linked"], ["own", "tidy"])

    def test_prompt_mode_verdict_and_failure(self):
        r = run("launch.py", "gpt", "--print", "--prompt-file", self.prompt, "--out", self.out,
                env={**self.env, "FAKE_RESULT": "- could: none\n\nVerdict: approved"})
        self.assertEqual(json.loads(r.stdout)["verdict"], "approved")
        with open(self.out) as f:  # the gate reads the answer file in Claude Code's names
            saved = json.load(f)
        self.assertEqual((saved["result"], saved["session_id"], saved["is_error"], saved["usage"]["output_tokens"]),
                         ("- could: none\n\nVerdict: approved", "t-1", False, 2))
        for mode, words in (("fail", "usage limit reached"), ("garbage", "not json")):
            r = run("launch.py", "gpt", "--print", "--prompt-file", self.prompt, "--out", self.out,
                    env={**self.env, "FAKE_MODE": mode})
            self.assertEqual(r.returncode, 5, mode)
            self.assertIn(words, json.loads(r.stdout)["error"])

    def test_bundle_skills_are_linked_and_kept_out_of_git(self):
        root = os.path.join(self.home.root, "bundle")
        shutil.copytree(SCRIPTS, os.path.join(root, "scripts"))
        self.home.write("bundle/bundle.json", {"agents": ["claude", "codex"]})
        self.home.write("bundle/config.json", {"gateways": {"openai": {"kind": "openai"}},
                                               "profiles": {"gpt": {"gateway": "openai", "model": "gpt-5.5",
                                                                    "agent": "codex"}},
                                               "launch": {"permission": "bypass"}})
        self.home.write("bundle/.claude-plugin/plugin.json", {"name": "foreman-kit"})
        self.home.write("bundle/skills/commit/SKILL.md", "---\nname: commit\n---\n")
        self.home.write("bundle/plugins/flow/.claude-plugin/plugin.json", {"name": "flow"})
        self.home.write("bundle/plugins/flow/skills/plan/SKILL.md", "---\nname: plan\n---\n")
        clone = self.clone()
        for _ in range(2):
            r = run("launch.py", "gpt", "--print", "--prompt-file", self.prompt, "--out", self.out, env=self.env,
                    cwd=os.path.join(root, "scripts"), workdir=clone)
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(launch_answer(self.out))["linked"], ["flow--plan", "foreman-kit--commit", "own",
                                                                         "tidy"])
        skills = os.path.join(clone, ".agents", "skills")
        self.assertEqual(os.readlink(os.path.join(skills, "foreman-kit--commit")), os.path.join(root, "skills", "commit"))
        self.assertEqual(os.readlink(os.path.join(skills, "tidy")), os.path.join("..", "..", ".claude", "skills", "tidy"))
        self.assertFalse(os.path.islink(os.path.join(skills, "own")))
        with open(os.path.join(clone, ".git", "info", "exclude")) as f:
            excluded = [line for line in f.read().splitlines() if line.startswith("/")]
        self.assertEqual(excluded, ["/.agents/skills/foreman-kit--commit", "/.agents/skills/flow--plan",
                                    "/.agents/skills/tidy"])
        status = subprocess.run(["git", "-C", clone, "status", "--porcelain"], capture_output=True, text=True)
        self.assertEqual(status.stdout, "")

    def test_codex_on_a_compatible_gateway_is_setup(self):
        self.home.write("config/agent-foreman/providers.json", GATEWAY)
        self.home.write("config/agent-foreman/config.json", {})
        bad = providers({"id": "gw", "base_url": "https://gw.example/anthropic", "auth": "bearer",
                         "token_env": "HF_TEST_TOKEN", "models": [{"id": "model-1", "name": "p", "context": 100000,
                                                                   "agent": "codex"}]})
        self.home.write("config/agent-foreman/providers.json", bad)
        r = run("launch.py", "p", "--dry-run", env={**self.env, "HF_TEST_TOKEN": "t"})
        self.assertEqual(r.returncode, 3)
        self.assertIn("codex cannot run on gateway gw", r.stderr)

    def test_effort_flag_reaches_claude_and_codex(self):
        r_claude = run("launch.py", "sonnet", "--effort", "medium", "--dry-run", env=self.env)
        self.assertEqual(r_claude.returncode, 0, r_claude.stderr)
        self.assertIn("--effort medium", r_claude.stdout)
        r_codex = run("launch.py", "gpt", "--effort", "high", "--dry-run", env=self.env)
        self.assertEqual(r_codex.returncode, 0, r_codex.stderr)
        self.assertIn('model_reasoning_effort="high"', r_codex.stdout)
        r_plain = run("launch.py", "sonnet", "--dry-run", env=self.env)
        self.assertEqual(r_plain.returncode, 0, r_plain.stderr)
        self.assertNotIn("--effort", r_plain.stdout)


def launch_answer(out):
    with open(out) as f:
        return json.load(f)["result"]


if __name__ == "__main__":
    unittest.main()

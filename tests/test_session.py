"""session.py and the plugin's hooks: a foreman started again gets the last
exchanges of the project's earlier foreman session."""
import json
import os
import subprocess
import unittest

from helpers import ROOT, TempHome, run

PLUGIN = os.path.join(ROOT, "plugins", "agent-foreman")


def user(text, **extra):
    return {"type": "user", "message": {"role": "user", "content": text}, **extra}


def assistant(*blocks, **extra):
    return {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}, **extra}


def text(t):
    return {"type": "text", "text": t}


CONVERSATION = [
    {"type": "custom-title", "customTitle": "foreman acme/api"},
    user("Add a --json flag to the list command."),
    assistant({"type": "thinking", "thinking": "THINKING-NOTE"}, text("I'll check the ledger first.")),
    assistant({"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}),
    user([{"type": "tool_result", "tool_use_id": "t1", "content": "TOOL OUTPUT"}]),
    assistant(text("Started task 7 on local.")),
    user('<channel source="imessage">PING</channel>', isMeta=True),
    user("<task-notification>\n<task-id>x</task-id></task-notification>"),
    user([text("[Request interrupted by user]")]),
    user("SIDE QUESTION", isSidechain=True),
    assistant(text("SIDE ANSWER"), isSidechain=True),
    user([text("What waits on me?"), {"type": "image", "source": {}}]),
    assistant(text("Pull request 12 waits on your merge.")),
]


class Session(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.repo = os.path.join(self.home.root, "api")
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", "git@github.com:acme/api.git"], check=True)
        self.transcript = self.write_transcript("a.jsonl", CONVERSATION)
        self.record = os.path.join(self.home.env["XDG_STATE_HOME"], "agent-foreman", "foreman", "acme-api.json")
        self.registry = os.path.join(os.path.dirname(self.record), "acme-api.sessions.jsonl")

    def tearDown(self):
        self.home.close()

    def write_transcript(self, name, entries, tail=""):
        return self.home.write(name, "\n".join(json.dumps(e) for e in entries) + "\n" + tail)

    def hook(self, event, session="A", cwd=None, transcript=None, project_dir="", **fields):
        data = {"session_id": session, "transcript_path": transcript or self.transcript, "cwd": cwd or self.repo,
                "hook_event_name": event, "agent_type": "agent-foreman:agent-foreman", **fields}
        data = {k: v for k, v in data.items() if v is not None}
        r = run("session.py", "stop" if event == "Stop" else "start", stdin=json.dumps(data), workdir=self.repo,
                env={"CLAUDE_PROJECT_DIR": project_dir})
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"] if r.stdout.strip() else None

    def started(self, **fields):
        return self.hook("SessionStart", session="B", source="startup", **fields)

    def test_other_sessions_do_nothing(self):
        for fields in ({"agent_type": None}, {"agent_type": "Explore"}, {"agent_type": "other:agent-foreman"},
                       {"agent_id": "sub-1"}):
            self.assertIsNone(self.hook("Stop", **fields), fields)
            self.assertFalse(os.path.exists(self.record), fields)
            self.assertFalse(os.path.exists(self.registry), fields)
            self.assertIsNone(self.started(**fields), fields)

    def test_each_turn_records_where_the_conversation_is(self):
        for agent in ("agent-foreman", "agent-foreman:agent-foreman"):
            self.hook("Stop", agent_type=agent)
            with open(self.record) as f:
                saved = json.load(f)
            self.assertEqual((saved["session"], saved["transcript"], saved["cwd"]), ("A", self.transcript, self.repo))
            self.assertRegex(saved["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def registered(self):
        with open(self.registry) as f:
            return [json.loads(line) for line in f]

    def test_each_session_joins_the_project_registry_once(self):
        self.hook("Stop")
        self.hook("Stop")
        other = self.write_transcript("b.jsonl", CONVERSATION)
        self.hook("Stop", session="C", transcript=other)
        self.hook("Stop")
        entries = self.registered()
        self.assertEqual([(e["session"], e["transcript"], e["harness"], e["cwd"]) for e in entries],
                         [("A", self.transcript, "claude", self.repo), ("C", other, "claude", self.repo)])
        self.assertRegex(entries[0]["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        with open(self.record) as f:
            self.assertEqual(json.load(f)["session"], "A")  # the latest session, as before

    def test_a_turn_that_ends_in_another_folder_counts_for_the_folder_the_session_started_in(self):
        elsewhere = os.path.join(self.home.root, "scratch")
        os.makedirs(elsewhere)
        self.hook("Stop", cwd=elsewhere, project_dir=self.repo)
        with open(self.record) as f:
            self.assertEqual(json.load(f)["cwd"], self.repo)
        self.assertEqual([(e["session"], e["cwd"]) for e in self.registered()], [("A", self.repo)])
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.record))), ["acme-api.json", "acme-api.sessions.jsonl"])

    def test_a_codex_foreman_session_joins_the_registry_once(self):
        root = os.path.realpath(self.repo)
        session = "019a0000-1234-7000-8000-000000000001"
        data = {"session_id": session, "transcript_path": self.transcript, "cwd": root}
        for _ in range(2):
            r = run("session.py", "codex", stdin=json.dumps(data), env={"AF_FOREMAN_CHECKOUT": root})
            self.assertEqual(r.returncode, 0, r.stderr)
        run("session.py", "codex", stdin=json.dumps({**data, "cwd": self.home.root}), env={"AF_FOREMAN_CHECKOUT": root})
        self.assertEqual([(e["session"], e["transcript"], e["harness"], e["cwd"]) for e in self.registered()],
                         [(session, self.transcript, "codex", root)])

    def test_the_first_start_only_names_the_session(self):
        self.assertEqual(self.started(), {"hookEventName": "SessionStart", "sessionTitle": "foreman acme/api"})

    def test_a_new_start_brings_back_the_last_exchanges(self):
        self.hook("Stop")
        added = self.started()["additionalContext"]
        self.assertIn(self.transcript, added)
        self.assertIn('"Resume"', added)
        order = ["[person] Add a --json flag to the list command.", "[foreman] Started task 7 on local.",
                 "[person] What waits on me?", "[foreman] Pull request 12 waits on your merge."]
        self.assertEqual([added.index(s) for s in order], sorted(added.index(s) for s in order))
        for left_out in ("I'll check the ledger", "TOOL OUTPUT", "PING", "task-notification", "interrupted",
                         "SIDE", "THINKING-NOTE"):
            self.assertNotIn(left_out, added)

    def test_a_named_session_keeps_its_name(self):
        self.hook("Stop")
        out = self.started(session_title="mine")
        self.assertNotIn("sessionTitle", out)
        self.assertIn("additionalContext", out)

    def test_resume_and_clear_add_nothing(self):
        self.hook("Stop")
        for source in ("resume", "clear", "compact"):
            self.assertIsNone(self.hook("SessionStart", session="B", source=source), source)

    def test_a_gone_transcript_or_the_same_session_adds_nothing(self):
        self.hook("Stop")
        self.assertNotIn("additionalContext", self.hook("SessionStart", session="A", source="startup"))
        os.remove(self.transcript)
        self.assertNotIn("additionalContext", self.started())

    def test_a_cut_last_line_is_skipped(self):
        cut = self.write_transcript("cut.jsonl", CONVERSATION, tail='{"type": "user", "mess')
        self.hook("Stop", transcript=cut)
        self.assertIn("Pull request 12", self.started()["additionalContext"])

    def test_a_long_conversation_fits_and_keeps_the_latest(self):
        turns = []
        for i in range(200):
            turns += [user(f"question {i} " + "q" * 900), assistant(text(f"answer {i} " + "a" * 900))]
        turns += [user("last question"), assistant(text("LAST " + "z" * 5000))]
        self.hook("Stop", transcript=self.write_transcript("long.jsonl", turns))
        added = self.started()["additionalContext"]
        self.assertLessEqual(len(added), 10000)
        self.assertIn("[person] last question", added)
        self.assertIn("[foreman] LAST zzz", added)
        self.assertIn(" [...]", added)
        self.assertNotIn("question 0 ", added)

    def test_outside_a_checkout_the_folder_is_the_project(self):
        folder = os.path.join(self.home.root, "plain")
        os.makedirs(folder)
        self.hook("Stop", cwd=folder)
        out = self.hook("SessionStart", session="B", cwd=folder, source="startup")
        self.assertEqual(out["sessionTitle"], f"foreman {folder}")
        self.assertIn("Pull request 12", out["additionalContext"])
        self.assertFalse(os.path.exists(self.record))

    def test_a_wrong_call_is_refused(self):
        self.assertEqual(run("session.py", "save", stdin="{}").returncode, 2)

    def test_turn_usage_and_log_usage_report(self):
        # Turn 1: two calls, first streamed in two chunks (same message id), plus a sidechain call that is ignored
        turn1 = [
            user("Start task 1"),
            {"type": "assistant", "message": {
                "id": "m1", "role": "assistant", "content": [text("checking")],
                "usage": {"input_tokens": 100, "cache_read_input_tokens": 900,
                          "cache_creation_input_tokens": 200, "output_tokens": 20},
            }},
            {"type": "assistant", "message": {
                "id": "m1", "role": "assistant", "content": [text("checking more")],
                "usage": {"input_tokens": 100, "cache_read_input_tokens": 900,
                          "cache_creation_input_tokens": 200, "output_tokens": 50},
            }},
            {"type": "assistant", "isSidechain": True, "message": {
                "id": "side1", "role": "assistant", "content": [text("ignored")],
                "usage": {"input_tokens": 5000, "output_tokens": 500},
            }},
            {"type": "assistant", "message": {
                "id": "m2", "role": "assistant", "content": [text("done")],
                "usage": {"input_tokens": 150, "cache_read_input_tokens": 1200,
                          "cache_creation_input_tokens": 50, "output_tokens": 80},
            }},
        ]
        tr = self.write_transcript("usage.jsonl", turn1)
        self.hook("Stop", session="U1", transcript=tr)

        usage_file = os.path.join(self.home.env["XDG_STATE_HOME"], "agent-foreman", "projects", "acme-api",
                                  "turn-usage.jsonl")
        with open(usage_file, encoding="utf-8") as f:
            rows = [json.loads(line) for line in f]
        self.assertEqual(len(rows), 1)
        r1 = rows[0]
        self.assertEqual((r1["session"], r1["harness"], r1["calls"]), ("U1", "claude", 2))
        self.assertEqual((r1["input"], r1["cache_read"], r1["cache_write"], r1["output"], r1["context"]),
                         (250, 2100, 250, 130, 1400))

        # Turn 2: append one more call; only delta is recorded
        with open(tr, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "assistant", "message": {
                "id": "m3", "role": "assistant", "content": [text("next")],
                "usage": {"input_tokens": 300, "cache_read_input_tokens": 2000,
                          "cache_creation_input_tokens": 0, "output_tokens": 70},
            }}) + "\n")
        self.hook("Stop", session="U1", transcript=tr)
        with open(usage_file, encoding="utf-8") as f:
            rows = [json.loads(line) for line in f]
        self.assertEqual(len(rows), 2)
        r2 = rows[1]
        self.assertEqual((r2["calls"], r2["input"], r2["cache_read"], r2["output"], r2["context"]),
                         (1, 300, 2000, 70, 2300))

        # log.py usage --by hour and --by turn
        by_turn = run("log.py", "usage", "--project", "acme/api", "--by", "turn")
        self.assertEqual(by_turn.returncode, 0, by_turn.stderr)
        turn_data = json.loads(by_turn.stdout)
        self.assertEqual(turn_data["totals"]["turns"], 2)
        self.assertEqual(turn_data["totals"]["calls"], 3)
        self.assertEqual(turn_data["totals"]["input"], 550)
        self.assertEqual(turn_data["totals"]["cache_read"], 4100)
        self.assertEqual(turn_data["totals"]["output"], 200)
        self.assertEqual(turn_data["totals"]["max_context"], 2300)
        self.assertEqual(turn_data["totals"]["last_context"], 2300)

        by_hour = run("log.py", "usage", "--project", "acme/api", "--by", "hour")
        self.assertEqual(by_hour.returncode, 0, by_hour.stderr)
        hour_data = json.loads(by_hour.stdout)
        self.assertEqual(len(hour_data["hours"]), 1)
        self.assertEqual(hour_data["hours"][0]["calls"], 3)
        self.assertEqual(hour_data["hours"][0]["output"], 200)

    def test_codex_turn_usage_deduplicates_token_counts(self):
        root = os.path.realpath(self.repo)
        sid = "019a0000-1234-7000-8000-000000000009"
        entries = [
            {"type": "event_msg", "payload": {"type": "token_count", "info": {
                "last_token_usage": {"input_tokens": 1000, "cached_input_tokens": 400, "output_tokens": 60},
                "total_token_usage": {"input_tokens": 1000, "output_tokens": 60},
            }}},
            # duplicate rate-limit update with same total_token_usage must be skipped
            {"type": "event_msg", "payload": {"type": "token_count", "info": {
                "last_token_usage": {"input_tokens": 1000, "cached_input_tokens": 400, "output_tokens": 60},
                "total_token_usage": {"input_tokens": 1000, "output_tokens": 60},
            }}},
        ]
        tr = self.write_transcript("codex-usage.jsonl", entries)
        r = run("session.py", "codex",
                stdin=json.dumps({"session_id": sid, "transcript_path": tr, "cwd": root}),
                env={"AF_FOREMAN_CHECKOUT": root})
        self.assertEqual(r.returncode, 0, r.stderr)
        rep = json.loads(run("log.py", "usage", "--project", "acme/api").stdout)
        self.assertEqual(rep["totals"]["turns"], 1)
        self.assertEqual((rep["totals"]["calls"], rep["totals"]["input"], rep["totals"]["cache_read"],
                          rep["totals"]["output"], rep["totals"]["last_context"]), (1, 1000, 400, 60, 1000))

    def test_high_context_warns_and_rotation_handoff_is_consumed_once(self):
        import memory
        memory.add_entry(
            "acme/api", "pin-gate", "rule", "Never bypass the gate", "Always run gate.py.",
            pinned=True,
        )
        self.home.write("state/agent-foreman/projects/acme-api/terminals/10.json", {
            "task": "10", "machine": "local", "backend": "rex", "pane": "block:1", "state": "open",
        })
        tr = self.write_transcript("big.jsonl", [
            user("Keep going"),
            {"type": "assistant", "message": {
                "id": "m-big", "role": "assistant", "content": [text("working")],
                "usage": {"input_tokens": 500, "cache_read_input_tokens": 2000,
                          "cache_creation_input_tokens": 0, "output_tokens": 100},
            }},
        ])
        # Trigger context warning with threshold=2000 (context=2500)
        stop_in = json.dumps({"session_id": "R1", "transcript_path": tr, "cwd": self.repo,
                              "hook_event_name": "Stop", "agent_type": "agent-foreman:agent-foreman"})
        r_stop = run("session.py", "stop", stdin=stop_in, workdir=self.repo,
                     env={"CLAUDE_PROJECT_DIR": self.repo, "AF_CONTEXT_WARN_TOKENS": "2000"})
        self.assertEqual(r_stop.returncode, 0, r_stop.stderr)
        warn = json.loads(r_stop.stdout)
        self.assertIn("systemMessage", warn)
        self.assertIn("session.py handoff --project acme/api --write", warn["systemMessage"])

        usage_file = os.path.join(self.home.env["XDG_STATE_HOME"], "agent-foreman", "projects", "acme-api",
                                  "turn-usage.jsonl")
        with open(usage_file, encoding="utf-8") as f:
            last_row = json.loads(f.read().splitlines()[-1])
        self.assertTrue(last_row["rotation_recommended"])

        # Write rotation handoff packet
        r_ho = run("session.py", "handoff", "--project", "acme/api", "--write")
        self.assertEqual(r_ho.returncode, 0, r_ho.stderr)
        ho_info = json.loads(r_ho.stdout)
        self.assertTrue(os.path.isfile(ho_info["path"]))
        self.assertEqual(ho_info["omitted_mandatory"], [])

        # New session startup consumes rotation-handoff.md once
        started = self.started()
        self.assertIn("Session rotation handoff for acme/api", started["additionalContext"])
        self.assertIn("[m:pin-gate]", started["additionalContext"])
        self.assertIn("task `10`", started["additionalContext"])
        self.assertFalse(os.path.isfile(ho_info["path"]))
        self.assertTrue(os.path.isfile(ho_info["path"][:-3] + ".consumed.md"))


class Hooks(unittest.TestCase):
    def test_the_plugin_hooks_run_session_py(self):
        with open(os.path.join(PLUGIN, "hooks", "hooks.json")) as f:
            hooks = json.load(f)["hooks"]
        self.assertEqual(set(hooks), {"SessionStart", "UserPromptSubmit", "Stop", "PreToolUse"})
        self.assertEqual(hooks["SessionStart"][0]["matcher"], "startup|compact")
        self.assertEqual(hooks["PreToolUse"][0]["matcher"], "Bash|Edit|Write|MultiEdit|NotebookEdit")
        for event, arg in (("SessionStart", "start"), ("UserPromptSubmit", "prompt"),
                           ("Stop", "stop"), ("PreToolUse", "guard")):
            command = hooks[event][0]["hooks"][0]["command"]
            self.assertEqual(command, f'python3 "${{CLAUDE_PLUGIN_ROOT}}/scripts/session.py" {arg}')
        self.assertTrue(os.path.isfile(os.path.join(PLUGIN, "scripts", "session.py")))


if __name__ == "__main__":
    unittest.main()

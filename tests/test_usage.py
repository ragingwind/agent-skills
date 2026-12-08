"""usage.py: the foreman's own token use, from Claude Code and Codex
transcripts, collected incrementally and kept without message text."""
import glob
import json
import os
import time
import unittest

from helpers import TempHome, run

PROJECT = "acme/api"
CLAUDE_ID = "11111111-2222-4333-8444-555555555555"
CODEX_ID = "019a0000-1234-7000-8000-0000000000c0"
SECRETS = ("PERSON-SECRET", "OUTPUT-SECRET", "NOTE-SECRET", "CRON-SECRET", "HOOK-SECRET", "SUMMARY-SECRET",
           "THINK-SECRET", "INSTR-SECRET", "/secret/home", "SYSTEM-SECRET", "acct-SECRET")
MEMORY = "cat /secret/home/.local/state/agent-foreman/projects/acme-api/memory.md"


def usage(inp, read=1000, created=0, out=10, thinking=0):
    u = {"input_tokens": inp, "cache_read_input_tokens": read, "cache_creation_input_tokens": created,
         "output_tokens": out}
    if thinking:
        u["output_tokens_details"] = {"thinking_tokens": thinking}
    return u


class Claude:
    """A Claude Code transcript, one record per line, as the harness writes it."""

    def __init__(self):
        self.lines = [{"type": "session-owner", "accountUuid": "acct-SECRET"}]
        self.n = 0
        self.at = "2026-12-01T00:00:00Z"

    def rec(self, **r):
        self.n += 1
        r.setdefault("uuid", f"u{self.n}")
        r.setdefault("timestamp", self.at)
        self.lines.append(r)
        return r["uuid"]

    def user(self, content, **extra):
        return self.rec(type="user", message={"role": "user", "content": content}, **extra)

    def assistant(self, mid, blocks, u, stop="tool_use"):
        for b in blocks:  # one record per content block, each with the message's usage
            self.rec(type="assistant", message={"id": mid, "role": "assistant", "model": "claude-x", "content": [b],
                                                "usage": u, "stop_reason": stop})

    def attachment(self, kind, text):
        return self.rec(type="attachment", attachment={"type": kind}, rendered=[{"content": text}])

    def text(self):
        return "".join(json.dumps(r) + "\n" for r in self.lines)


def bash(tid, command):
    return {"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": command}}


def result(tid, text):
    return [{"type": "tool_result", "tool_use_id": tid, "content": text}]


def claude_session():
    """Seven calls: a person's turn with a tool, a background-task turn that
    reads the same file again, a scheduled prompt, a Stop hook block across
    a compaction, and a person's turn after it."""
    c = Claude()
    c.rec(type="api-request-shape", shape={"system": [{"type": "text", "text": "SYSTEM-SECRET " * 50}],
                                           "tools": [{"name": "Bash"}]})
    c.attachment("instructions", "<system-reminder>\nCodebase and user instructions INSTR-SECRET\n</system-reminder>")
    kept = c.user("PERSON-SECRET: what waits on me?", turnOrigin="human")
    c.assistant("m1", [{"type": "thinking", "thinking": "THINK-SECRET"}, bash("t1", MEMORY)],
                usage(5, 1000, 200, 30, 20))
    c.user(result("t1", "OUTPUT-SECRET rules"))
    c.assistant("m2", [{"type": "text", "text": "Nothing NOTE-SECRET."}], usage(1, 1300, 50, 30))
    c.assistant("m2", [{"type": "text", "text": " Done."}], usage(1, 1300, 50, 45), stop="end_turn")
    c.user("<task-notification>\n<task-id>b1</task-id>NOTE-SECRET</task-notification>")
    c.assistant("m3", [bash("t2", MEMORY)], usage(1, 1400, 10, 20))
    c.user(result("t2", "OUTPUT-SECRET rules"))
    c.assistant("m4", [{"type": "text", "text": "ok"}], usage(1, 1500, 10, 5), stop="end_turn")
    c.rec(type="system", subtype="scheduled_task_fire", prompt="CRON-SECRET")
    c.user("foreman check CRON-SECRET", isMeta=True, turnOrigin="scheduled")
    c.assistant("m5", [{"type": "text", "text": "quiet"}], usage(1, 1600, 10, 5), stop="end_turn")
    c.user("Stop hook feedback:\nHOOK-SECRET off the DAG", isMeta=True, hookText="HOOK-SECRET")
    c.rec(type="system", subtype="compact_boundary", content="Conversation compacted",
          compactMetadata={"trigger": "auto", "preTokens": 1700, "preservedMessages": {"uuids": [kept]}})
    c.user("This session is being continued from a previous conversation. SUMMARY-SECRET", isCompactSummary=True)
    c.attachment("invoked_skills", "<system-reminder>\nThe following skills were invoked EARLIER: SKILL\n"
                                   "</system-reminder>")
    c.assistant("m6", [{"type": "text", "text": "fixed"}], usage(2, 700, 100, 5), stop="end_turn")
    c.at = "2026-12-02T00:00:00Z"
    c.user([{"type": "text", "text": "PERSON-SECRET thanks"}], turnOrigin="human")
    c.assistant("m7", [{"type": "text", "text": "welcome"}], usage(2, 900, 10, 5), stop="end_turn")
    return c


def codex_lines(at="2026-12-01T00:00:00Z"):
    def item(p):
        return {"timestamp": at, "type": "response_item", "payload": p}

    def tokens(inp, cached, out, reasoning, total):
        last = {"input_tokens": inp, "cached_input_tokens": cached, "cache_write_input_tokens": 0,
                "output_tokens": out, "reasoning_output_tokens": reasoning, "total_tokens": inp + out}
        return {"timestamp": at, "type": "event_msg", "payload": {"type": "token_count", "info": {
            "last_token_usage": last, "total_token_usage": {"total_tokens": total}}}}

    def message(role, text):
        kind = "output_text" if role == "assistant" else "input_text"
        return item({"type": "message", "role": role, "content": [{"type": kind, "text": text}]})

    return [
        {"timestamp": at, "type": "session_meta", "payload": {"id": CODEX_ID, "cwd": "/secret/home/api",
                                                              "creator_account_id": "acct-SECRET"}},
        message("developer", "You are Codex. SYSTEM-SECRET"),
        message("user", "<environment_context><cwd>/secret/home/api</cwd></environment_context>"),
        message("user", "PERSON-SECRET start the foreman"),
        item({"type": "reasoning", "summary": [], "encrypted_content": "THINK-SECRET"}),
        item({"type": "function_call", "name": "exec_command", "call_id": "c1",
              "arguments": json.dumps({"cmd": "gh pr view 12 --repo acme/api"})}),
        item({"type": "function_call_output", "call_id": "c1", "output": "OUTPUT-SECRET"}),
        tokens(1000, 800, 20, 5, 1020),  # Codex reports a call's usage after the tool output it led to
        tokens(1000, 800, 20, 5, 1020),  # the same usage again: not another call
        message("assistant", "Pull request 12 waits. NOTE-SECRET"),
        tokens(1100, 1000, 30, 0, 2150),
        {"timestamp": at, "type": "event_msg", "payload": {"type": "task_complete"}},
        {"timestamp": at, "type": "compacted", "payload": {"message": "", "replacement_history": [
            {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "SYSTEM-SECRET"}]},
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "PERSON-SECRET"}]},
            {"type": "compaction", "encrypted_content": "SUMMARY-SECRET"}]}},
        message("user", "PERSON-SECRET what next?"),
        message("assistant", "Nothing."),
        tokens(400, 0, 10, 0, 2560),
    ]


class Usage(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.folder = os.path.join(self.home.env["XDG_STATE_HOME"], "agent-foreman", "projects", "acme-api", "usage")

    def tearDown(self):
        self.home.close()

    def write(self, name, text):
        return self.home.write(name, text)

    def collect(self, *args, code=0):
        r = run("usage.py", "collect", "--project", PROJECT, *args)
        self.assertEqual(r.returncode, code, r.stderr)
        return r

    def backfill(self, path, harness, code=0):
        return self.collect("--transcript", path, "--harness", harness, code=code)

    def saved(self, harness, session):
        with open(os.path.join(self.folder, f"{harness}-{session}.json")) as f:
            return json.load(f)

    def claude(self):
        path = self.write(f"{CLAUDE_ID}.jsonl", claude_session().text())
        self.backfill(path, "claude")
        return self.saved("claude", CLAUDE_ID)

    def test_claude_totals_context_and_compaction(self):
        d = self.claude()
        self.assertEqual(d["calls"], 7)
        self.assertEqual(d["tokens"], {"input": 13, "cache read": 8400, "cache creation": 390, "output": 115})
        ctx = [1205, 1351, 1411, 1511, 1611, 802, 912]
        self.assertEqual([r[0] for r in d["state"]["rows"]], ctx)
        self.assertEqual(d["context"]["max"], 1611)
        self.assertEqual(d["context"]["median"], 1351)
        self.assertEqual(d["compactions"], [{"at": "2026-12-01T00:00:00Z", "trigger": "auto", "before": 1611,
                                             "after": 802}])
        self.assertEqual((d["first_at"], d["last_at"]), ("2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z"))

    def test_claude_turn_triggers(self):
        t = self.claude()["triggers"]
        self.assertEqual({k: (v["turns"], v["calls"]) for k, v in t.items()},
                         {"person": (2, 3), "task notification": (1, 2), "scheduled prompt": (1, 1),
                          "hook block": (1, 1)})
        self.assertEqual(t["person"]["context"], 1205 + 1351 + 912)

    def test_claude_composition_and_rereads(self):
        d = self.claude()
        comp = d["composition"]
        for cat in ("tool result/Bash: read file via shell (memory.md)",
                    "tool call input/Bash: read file via shell (memory.md)", "assistant/thinking",
                    "harness/instructions (CLAUDE.md, AGENTS.md)", "harness/system prompt + tool definitions",
                    "compaction/summary", "skill/re-injected after compaction", "event/background task notification",
                    "person/typed message", "scheduled prompt"):
            self.assertIn(cat, comp)
        self.assertAlmostEqual(sum(comp.values()), 1, places=3)
        self.assertEqual(d["fit"]["method"], "prior")
        self.assertIsInstance(d["fit"]["median_error"], float)
        self.assertIsInstance(d["fit"]["p95_error"], float)
        reread = d["rereads"]["file: memory.md"]
        self.assertEqual((reread["entries"], reread["repeats"], reread["identical"]), (1, 1, 1))
        self.assertEqual(d["tool_calls"], {"Bash: read file via shell (memory.md)": 2})

    def test_the_compaction_keeps_preserved_records(self):
        hist = self.claude()["state"]["hist"]
        kept, after = "PERSON-SECRET: what waits on me?", "PERSON-SECRET thanks"
        self.assertEqual(hist["person/typed message"][0], len(kept) + len(after))  # preservedMessages, then m7's
        self.assertNotIn("tool result/Bash: read file via shell (memory.md)", hist)

    def test_the_fit_finds_the_coefficients(self):
        c, ascii_chars, blocks = Claude(), 0, 0
        for i in range(60):
            c.user("q" * (100 + 37 * (i % 7)))
            ascii_chars += 100 + 37 * (i % 7)
            blocks += 1
            c.assistant(f"m{i}", [{"type": "text", "text": "a" * (50 + 11 * (i % 5))}],
                        usage(round(0.5 * ascii_chars + 20 * blocks + 3000), 0, 0, 5), stop="end_turn")
            ascii_chars += 50 + 11 * (i % 5)
            blocks += 1
        self.backfill(self.write(f"{CLAUDE_ID}.jsonl", c.text()), "claude")
        f = self.saved("claude", CLAUDE_ID)["fit"]
        self.assertEqual(f["method"], "least squares")
        self.assertAlmostEqual(f["coef"]["ascii"], 0.5, places=2)
        self.assertAlmostEqual(f["coef"]["blocks"], 20, delta=1)
        self.assertAlmostEqual(f["coef"]["intercept"], 3000, delta=50)
        self.assertLess(f["p95_error"], 0.001)

    def test_codex_totals_compaction_and_triggers(self):
        path = self.write(f"rollout-2026-12-01T00-00-00-{CODEX_ID}.jsonl",
                          "".join(json.dumps(r) + "\n" for r in codex_lines()))
        self.backfill(path, "codex")
        d = self.saved("codex", CODEX_ID)
        self.assertEqual(d["calls"], 3)
        self.assertEqual(d["tokens"], {"input": 2500, "cached": 1800, "cache write": 0, "output": 60,
                                       "reasoning": 5})
        self.assertEqual([r[0] for r in d["state"]["rows"]], [1000, 1100, 400])
        self.assertEqual([(c["before"], c["after"]) for c in d["compactions"]], [(1100, 400)])
        self.assertEqual({k: (v["turns"], v["calls"]) for k, v in d["triggers"].items()}, {"person": (2, 3)})
        for cat in ("tool result/shell: gh pr view", "tool call input/shell: gh pr view", "harness/system prompt",
                    "harness/environment", "compaction/summary", "person/typed message"):
            self.assertIn(cat, d["composition"])
        self.assertEqual(d["state"]["hist"].keys() & {"tool result/shell: gh pr view"}, set())

    def test_collecting_again_or_in_parts_equals_collecting_once(self):
        whole = claude_session().text()
        once = self.write(f"once/{CLAUDE_ID}.jsonl", whole)
        self.backfill(once, "claude")
        expected = self.saved("claude", CLAUDE_ID)
        self.collect()
        self.assertEqual(self.saved("claude", CLAUDE_ID), expected)

        os.remove(os.path.join(self.folder, f"claude-{CLAUDE_ID}.json"))
        os.remove(os.path.join(self.home.env["XDG_STATE_HOME"], "agent-foreman", "foreman", "acme-api.sessions.jsonl"))
        lines = whole.splitlines(keepends=True)
        cut = whole.index("m3")  # inside a line: the part written so far ends mid-record
        parts = self.write(f"parts/{CLAUDE_ID}.jsonl", whole[:cut])
        self.backfill(parts, "claude")
        first = self.saved("claude", CLAUDE_ID)
        self.assertLess(first["calls"], 7)
        self.assertEqual(first["state"]["offset"], len(whole[:cut].rsplit("\n", 1)[0].encode()) + 1)
        with open(parts, "a") as f:
            f.write(whole[cut:])
        self.collect()
        self.assertEqual(self.saved("claude", CLAUDE_ID), expected)
        self.assertGreater(len(lines), 10)

    def test_nothing_of_the_conversation_is_stored(self):
        self.claude()
        path = self.write(f"rollout-x-{CODEX_ID}.jsonl", "".join(json.dumps(r) + "\n" for r in codex_lines()))
        self.backfill(path, "codex")
        files = glob.glob(os.path.join(self.folder, "*.json"))
        self.assertEqual(len(files), 2)
        for name in files:
            with open(name) as f:
                text = f.read()
            for secret in SECRETS + ("what waits", "rules", "foreman check", "acme/api"):
                self.assertNotIn(secret, text, (name, secret))

    def test_an_unknown_format_stops_with_a_message(self):
        good = claude_session().text().splitlines(keepends=True)
        codex = [json.dumps(r) + "\n" for r in codex_lines()]
        bad_count = codex_lines()
        bad_count[7]["payload"]["info"] = {"last_token_usage": {"prompt": 3}}
        cases = [
            ("claude", good[:4] + ["{not json\n"] + good[4:], "not a JSON line"),
            ("claude", good[:3] + [json.dumps({"type": "assistant", "uuid": "x", "message": {
                "id": "m0", "role": "assistant", "content": []}}) + "\n"], "message.usage input_tokens"),
            ("claude", codex, "Codex transcript"),
            ("codex", [json.dumps(r) + "\n" for r in bad_count], "token_count"),
            ("codex", codex[1:], "session_meta"),
            ("claude", good[2:3] + [json.dumps({"type": "progress", "data": "x" * 1000}) + "\n"] * 1100,
             "no model call"),
        ]
        registry = os.path.join(self.home.env["XDG_STATE_HOME"], "agent-foreman", "foreman", "acme-api.sessions.jsonl")
        for i, (harness, lines, problem) in enumerate(cases):
            with self.subTest(problem):
                session = f"{i:08d}-2222-4333-8444-555555555555"
                r = self.backfill(self.write(f"{session}.jsonl", "".join(lines)), harness, code=1)
                self.assertIn(problem, r.stderr)
                self.assertIn("format", r.stderr)
                self.assertFalse(os.path.exists(os.path.join(self.folder, f"{harness}-{session}.json")))
                os.remove(registry)

    def test_the_registry_lists_what_collect_reads(self):
        path = self.write(f"{CLAUDE_ID}.jsonl", claude_session().text())
        registry = os.path.join(self.home.env["XDG_STATE_HOME"], "agent-foreman", "foreman", "acme-api.sessions.jsonl")
        os.makedirs(os.path.dirname(registry))
        with open(registry, "w") as f:
            entry = {"session": CLAUDE_ID, "transcript": path, "harness": "claude", "cwd": "/x", "at": "t"}
            f.write(json.dumps(entry) + "\n" + json.dumps(entry) + "\n")
        out = json.loads(self.collect().stdout)
        self.assertEqual([(s["session"], s["status"]) for s in out["sessions"]], [(CLAUDE_ID, "read")])
        self.assertEqual(self.saved("claude", CLAUDE_ID)["calls"], 7)

    def test_report_lists_the_largest_sources(self):
        self.claude()
        r = run("usage.py", "report", "--project", PROJECT, "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        rep = json.loads(r.stdout)
        self.assertEqual((rep["sessions"], rep["calls"]), (1, 7))
        self.assertEqual(rep["compactions"]["count"], 1)
        self.assertEqual(rep["triggers"]["person"]["turns"], 2)
        cats = [c for c in rep["candidates"] if c["kind"] == "category"]
        fams = [c for c in rep["candidates"] if c["kind"] == "family"]
        self.assertTrue(cats and fams)
        self.assertEqual([c["share"] for c in cats], sorted((c["share"] for c in cats), reverse=True))
        self.assertIn("Bash: read file via shell (memory.md)", [c["source"] for c in fams])
        self.assertTrue(all("tokens_read" in c["evidence"] for c in rep["candidates"]))
        self.assertIsNotNone(rep["fit"][0]["median_error"])
        text = run("usage.py", "report", "--project", PROJECT)
        self.assertIn("largest context sources", text.stdout)
        now = Claude()
        now.at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        now.user("PERSON-SECRET hi", turnOrigin="human")
        now.assistant("n1", [{"type": "text", "text": "hello"}], usage(1, 500), stop="end_turn")
        self.backfill(self.write(f"{CODEX_ID}.jsonl", now.text()), "claude")
        both = json.loads(run("usage.py", "report", "--project", PROJECT, "--json").stdout)
        recent = json.loads(run("usage.py", "report", "--project", PROJECT, "--days", "1", "--json").stdout)
        self.assertEqual((both["sessions"], recent["sessions"], recent["calls"]), (2, 1, 1))

    def test_a_streamed_message_counts_once_with_its_full_usage(self):
        c = Claude()
        c.user("PERSON-SECRET go", turnOrigin="human")
        c.assistant("m1", [{"type": "thinking", "thinking": ""}], {"input_tokens": 0})  # a partial record
        c.assistant("m1", [{"type": "text", "text": "ok"}], usage(7, 900, 0, 12), stop="end_turn")
        self.backfill(self.write(f"{CLAUDE_ID}.jsonl", c.text()), "claude")
        d = self.saved("claude", CLAUDE_ID)
        self.assertEqual((d["calls"], d["tokens"]["output"], [r[0] for r in d["state"]["rows"]]), (1, 12, [907]))

    def test_command_families_hold_no_prose(self):
        import usage
        cases = {
            "python3 $P/scripts/status.py read --project acme/api": "af status.py read",
            "python3 $P/scripts/fulltest.py refuses to run twice": "af fulltest.py",
            "python3 $P/scripts/remote.py box-001 -- python3 $B/scripts/clone.py make --task 1":
                "af remote.py -> clone.py make",
            "python3 /tmp/my_notes.py summarize": "script my_notes.py",
            "gh pr view 12 --repo acme/api": "gh pr view",
            "gh api repos/acme/api/pulls": "gh api",
            "git -C /x log --oneline": "git log",
            "echo git or not": "git",
            MEMORY: "read file via shell (memory.md)",
        }
        for command, kind in cases.items():
            self.assertEqual(usage.bash_kind(command)[0], kind, command)

    def test_bad_arguments(self):
        for args in (["collect", "--project", "acme"], ["collect", "--project", PROJECT, "--harness", "claude"],
                     ["report", "--project", PROJECT, "--days", "0"],
                     ["collect", "--project", PROJECT, "--transcript", "nosession.jsonl", "--harness", "claude"]):
            with self.subTest(args):
                r = run("usage.py", *args)
                self.assertEqual(r.returncode, 2)
                self.assertTrue(any(line.startswith("usage.py:") for line in r.stderr.splitlines()), r.stderr)


if __name__ == "__main__":
    unittest.main()

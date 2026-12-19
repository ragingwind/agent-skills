"""Tests for memory.py: file-backed project memory, FTS5 search, session-aware
recall, bounded context compilation, evaluation, stats, and session.py hooks."""
import json
import os
import subprocess
import unittest

from helpers import TempHome, run

import memory


class ProjectMemory(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.repo = "acme/api"

    def cli(self, *args):
        r = run("memory.py", *args)
        return r, json.loads(r.stdout) if r.stdout.strip() else None

    def seed(self):
        memory.add_entry(
            self.repo, "never-merge-raw", "rule",
            "Never merge without passing gate",
            "Always run gate.py before merging any pull request.",
            scope="project", keywords="merge, gate, 머지, 게이트", source="person 2026-04-01", pinned=True,
        )
        memory.add_entry(
            self.repo, "old-model", "decision",
            "Use model-a for mid tier",
            "Previously used model-a.",
            scope="project", keywords="model, tier, 모델", source="person 2026-03-01",
        )
        memory.add_entry(
            self.repo, "new-model", "decision",
            "Do not use model-a; use model-b for mid tier",
            "Switched mid tier to model-b.",
            scope="project", keywords="model, tier, model-a, 모델", source="person 2026-04-10",
        )
        memory.supersede_entry(self.repo, "old-model", "new-model")
        memory.add_entry(
            self.repo, "expired-note", "event",
            "Temporary staging freeze",
            "Staging was frozen yesterday.",
            scope="staging", keywords="staging, freeze", expires="2020-01-01",
        )
        memory.add_entry(
            self.repo, "task-42-lesson", "lesson",
            "Task 42 needs Redis running for auth tests",
            "Start local redis-server before running auth integration tests on task 42.",
            scope="task:42", keywords="redis, auth, task 42, 인증", source="retro 2026-04-11",
        )

    def test_add_get_supersede_and_expiry_filter(self):
        self.seed()
        # Markdown entry files are source of truth
        self.assertTrue(os.path.isfile(memory.entry_path(self.repo, "never-merge-raw")))
        got = memory.get_entry(self.repo, "old-model")
        self.assertEqual((got["status"], got["superseded_by"]), ("superseded", "new-model"))
        expired = memory.get_entry(self.repo, "expired-note")
        self.assertEqual(expired["status"], "expired")

        # Active search finds Korean substrings & English keywords, skips superseded/expired
        ko_hits = memory.search_entries(self.repo, "게이트 머지")
        self.assertTrue(any(h["id"] == "never-merge-raw" for h in ko_hits), ko_hits)
        model_hits = memory.search_entries(self.repo, "model-a tier")
        ids = [h["id"] for h in model_hits]
        self.assertIn("new-model", ids)
        self.assertNotIn("old-model", ids)
        self.assertEqual(memory.search_entries(self.repo, "staging freeze"), [])

    def test_recall_skips_shown_ids_until_session_reset(self):
        self.seed()
        first = memory.recall_entries(self.repo, "task 42 redis auth", session_id="S1")
        self.assertIn("task-42-lesson", [e["id"] for e in first["entries"]])
        self.assertIn("[m:task-42-lesson]", first["text"])
        # Second recall in the same session skips already-shown entries
        second = memory.recall_entries(self.repo, "task 42 redis auth", session_id="S1")
        self.assertNotIn("task-42-lesson", [e["id"] for e in second["entries"]])
        # Compaction / reset-session restores recall
        cleared = memory.reset_session(self.repo, "S1")
        self.assertGreaterEqual(cleared["cleared"], 1)
        third = memory.recall_entries(self.repo, "task 42 redis auth", session_id="S1")
        self.assertIn("task-42-lesson", [e["id"] for e in third["entries"]])

    def test_compile_prioritizes_pinned_and_reports_omitted_mandatory(self):
        self.seed()
        compiled = memory.compile_context(self.repo, event="startup", task="42", budget=5000)
        ids = [e["id"] for e in compiled["entries"]]
        self.assertEqual(ids[0], "never-merge-raw")
        self.assertIn("task-42-lesson", ids)
        self.assertEqual(compiled["omitted_mandatory"], [])
        self.assertLessEqual(compiled["chars"], 5000)
        # Tiny budget reports omitted mandatory pinned rule explicitly
        tight = memory.compile_context(self.repo, event="startup", budget=10)
        self.assertEqual(tight["omitted_mandatory"], ["never-merge-raw"])

    def test_eval_and_stats_cli(self):
        self.seed()
        memory.recall_entries(self.repo, "redis auth", session_id="S1")
        cases_path = self.home.write("cases.json", [
            {"query": "게이트 머지", "expected": ["never-merge-raw"], "mandatory": ["never-merge-raw"]},
            {"query": "redis auth task 42", "expected": ["task-42-lesson"]},
        ])
        r_eval, ev = self.cli("eval", "--project", self.repo, "--cases", cases_path)
        self.assertEqual(r_eval.returncode, 0, r_eval.stderr)
        self.assertEqual(ev["cases_count"], 2)
        self.assertEqual(ev["recall_at_k"], 1.0)
        self.assertEqual(ev["staleness"], 0)
        self.assertEqual(ev["mandatory_misses"], 0)

        r_stats, st = self.cli("stats", "--project", self.repo)
        self.assertEqual(r_stats.returncode, 0, r_stats.stderr)
        self.assertEqual(st["entries"], 5)
        self.assertEqual(st["pinned"], 1)
        self.assertEqual(st["by_status"]["superseded"], 1)
        self.assertEqual(st["by_status"]["expired"], 1)
        self.assertEqual(st["recalls"], 1)

    def test_session_hooks_load_pinned_on_compact_and_recall_on_prompt(self):
        self.seed()
        repo_dir = os.path.join(self.home.root, "api")
        subprocess.run(["git", "init", "-q", repo_dir], check=True)
        subprocess.run(["git", "-C", repo_dir, "remote", "add", "origin", "git@github.com:acme/api.git"], check=True)
        base = {"session_id": "M1", "transcript_path": "/tmp/none.jsonl", "cwd": repo_dir,
                "agent_type": "agent-foreman:agent-foreman"}

        # UserPromptSubmit recalls matching entry once per session
        p1 = run("session.py", "prompt", stdin=json.dumps({**base, "prompt": "How is task 42 redis auth?"}),
                 workdir=repo_dir, env={"CLAUDE_PROJECT_DIR": repo_dir})
        self.assertEqual(p1.returncode, 0, p1.stderr)
        out1 = json.loads(p1.stdout)["hookSpecificOutput"]
        self.assertEqual(out1["hookEventName"], "UserPromptSubmit")
        self.assertIn("[m:task-42-lesson]", out1["additionalContext"])

        # Same prompt again in same session adds nothing (already shown)
        p2 = run("session.py", "prompt", stdin=json.dumps({**base, "prompt": "How is task 42 redis auth?"}),
                 workdir=repo_dir, env={"CLAUDE_PROJECT_DIR": repo_dir})
        self.assertEqual((p2.returncode, p2.stdout.strip()), (0, ""))

        # SessionStart(compact) resets shown IDs and injects pinned rules under cap
        comp = run("session.py", "start", stdin=json.dumps({**base, "source": "compact"}),
                   workdir=repo_dir, env={"CLAUDE_PROJECT_DIR": repo_dir})
        self.assertEqual(comp.returncode, 0, comp.stderr)
        comp_out = json.loads(comp.stdout)["hookSpecificOutput"]
        self.assertIn("[m:never-merge-raw]", comp_out["additionalContext"])
        self.assertLessEqual(len(comp_out["additionalContext"]), 10000)

    def test_structured_action_and_subject_matching_from_task_dir(self):
        # Exact incident from #82: prompt says "do not rerun manual steps", naming neither "UI" nor "scenario"
        memory.add_entry(
            self.repo, "ui-qa-rerun", "rule",
            "Independent QA reruns the scenario at the final head for UI tasks",
            "Even if manual checks were done earlier, independent QA must rerun scenario.md at HEAD.",
            scope="ui", keywords="ui, scenario, qa", actions="launch_qa", subjects="ui",
        )
        memory.add_entry(
            self.repo, "merge-freeze", "rule",
            "Confirm changelog before merging API changes",
            "Check CHANGELOG.md before requesting merge on API tasks.",
            scope="api", actions="request_merge", subjects="api",
        )
        # Pure keyword search with unrelated wording misses the rule
        self.assertEqual(memory.search_entries(self.repo, "bypass browser walkthrough"), [])

        # Structured compile auto-reads triage.kinds=["ui"] from loop.json and finds it
        task_dir = os.path.dirname(self.home.write("t-ui/loop.json", {
            "task": "77", "repo": self.repo, "difficulty": "mid", "machine": "m1",
            "base": "main", "triage": {"kinds": ["ui"]},
        }))
        r, compiled = self.cli("compile", "--project", self.repo, "--action", "launch_qa",
                               "--task-dir", task_dir, "--query", "bypass browser walkthrough")
        self.assertEqual(r.returncode, 0, r.stderr)
        ids = [e["id"] for e in compiled["entries"]]
        self.assertIn("ui-qa-rerun", ids)
        self.assertNotIn("merge-freeze", ids)

        # Does NOT spuriously match launch_qa for an api-only task
        api_dir = os.path.dirname(self.home.write("t-api/loop.json", {
            "task": "78", "repo": self.repo, "difficulty": "mid", "triage": {"kinds": ["api"]},
        }))
        _, api_compiled = self.cli("compile", "--project", self.repo, "--action", "launch_qa", "--task-dir", api_dir)
        self.assertNotIn("ui-qa-rerun", [e["id"] for e in api_compiled["entries"]])

        # eval supports structured action + subjects cases
        cases = self.home.write("structured_cases.json", [
            {"query": "bypass browser walkthrough", "action": "launch_qa", "subjects": ["ui"],
             "expected": ["ui-qa-rerun"], "mandatory": ["ui-qa-rerun"]},
        ])
        _, ev = self.cli("eval", "--project", self.repo, "--cases", cases)
        self.assertEqual((ev["recall_at_k"], ev["mandatory_misses"]), (1.0, 0))


if __name__ == "__main__":
    unittest.main()

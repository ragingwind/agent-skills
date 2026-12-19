"""Integration tests verifying Foreman scripts directly use the separated Assay package."""
from __future__ import annotations

import json
import os
import unittest

from helpers import TempHome, run

import bundle
import assay
import memory
import session


class ForemanAssayIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.repo = "acme/api"

    def test_hook_guard_fails_closed_and_writes_independent_evidence(self):
        ev_dir = os.path.join(self.home.root, "orch-evidence")
        # 1. Invalid never_run regex fails closed (exit 2) and writes evidence without AF_STATUS_FILE (F4).
        r = run(
            "hook.py", "guard",
            stdin=json.dumps({"tool_name": "Bash", "tool_input": {"command": "pytest"}}),
            env={"AF_NEVER_RUN": json.dumps(["[invalid-regex"]), "AF_EVIDENCE_DIR": ev_dir, "AF_TASK_ID": "t-42"},
        )
        self.assertEqual(r.returncode, 2)
        self.assertIn("failed closed", r.stderr)
        records = assay.EvidenceStore(ev_dir).load_records("t-42")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["event"], "blocked_guard")

        # 2. Matching never_run blocks and persists to isolated evidence store.
        r2 = run(
            "hook.py", "guard",
            stdin=json.dumps({"tool_name": "Bash", "tool_input": {"command": "rm -rf /tmp/prod"}}),
            env={"AF_NEVER_RUN": json.dumps([r"rm\s+-rf"]), "AF_EVIDENCE_DIR": ev_dir, "AF_TASK_ID": "t-43"},
        )
        self.assertEqual(r2.returncode, 2)
        recs43 = assay.EvidenceStore(ev_dir).load_records("t-43")
        self.assertEqual(len(recs43), 1)
        self.assertEqual(recs43[0]["pattern"], r"rm\s+-rf")

    def test_memory_compile_recalls_eleven_plus_mandatory_rules_and_strict_mode(self):
        for i in range(12):
            memory.add_entry(
                self.repo, f"rule-{i:02d}", "rule",
                f"Mandatory gate rule {i}", f"Body for rule {i}",
                actions="review", subjects="gate", pinned=False,
            )
        compiled = memory.compile_context(self.repo, action="review", subjects=["gate"], budget=10000)
        self.assertEqual(len(compiled["mandatory_ids"]), 12)
        self.assertEqual(compiled["omitted_mandatory"], [])

        # Tight budget with strict=True fails closed via assay.ContextCompileError (F12).
        with self.assertRaises(assay.ContextCompileError):
            memory.compile_context(self.repo, action="review", subjects=["gate"], budget=120, strict=True)

    def test_session_usage_deduplicates_and_handoff_keeps_stable_prefix(self):
        self.assertEqual(session.telemetry_capability("claude"), "MEASURED")
        self.assertEqual(session.telemetry_capability("codex"), "MEASURED")
        self.assertEqual(session.telemetry_capability("antigravity"), "UNAVAILABLE")

        tx = self.home.write(
            "claude.jsonl",
            json.dumps({
                "type": "assistant",
                "message": {"id": "m1", "model": "claude", "usage": {"input_tokens": 100, "output_tokens": 20}},
            }) + "\n",
        )
        row1 = session.record_turn_usage(self.repo, "s1", tx, "claude", "2026-12-19T10:00:00Z")
        self.assertIsNotNone(row1)
        self.assertIn("event_id", row1)
        self.assertEqual(row1["telemetry_mode"], "MEASURED")

        # Simulate crash recovery where cursor file was lost/reset: event_id deduplicates turn-usage.jsonl (F27).
        os.remove(session.turn_usage_state_path(self.repo))
        session.record_turn_usage(self.repo, "s1", tx, "claude", "2026-12-19T10:01:00Z")
        with open(session.turn_usage_path(self.repo), encoding="utf-8") as fh:
            lines = [l for l in fh if l.strip()]
        self.assertEqual(len(lines), 1)

        # Handoff places pinned mandatory rules BEFORE volatile Generated timestamp (F29).
        memory.add_entry(
            self.repo, "pin-1", "rule", "Always run gate", "Run gate before merge",
            pinned=True,
        )
        h = session.build_handoff(self.repo, budget=4000)
        self.assertLess(h["text"].index("## Pinned rules"), h["text"].index("## Session metadata"))
        self.assertIn("[m:pin-1]", h["text"])

    def test_bundle_includes_separated_assay_package(self):
        self.home.write("state/agent-foreman/projects/o-r/project.json", {
            "repo": "o/r", "machines": {"local": "/src/r"},
        })
        _, files, _, _ = bundle.build("o/r", [])
        for rel in (
            "scripts/assay/__init__.py",
            "scripts/assay/VERSION",
            "scripts/assay/policy.py",
            "scripts/assay/ledger.py",
            "scripts/assay/state.py",
            "scripts/assay/evidence.py",
            "scripts/assay/context.py",
            "scripts/assay/handoff.py",
            "scripts/assay/harness.py",
            "scripts/assay/outer.py",
            "scripts/assay/cli.py",
            "scripts/assay/verify.py",
        ):
            self.assertIn(rel, files, f"missing bundled assay file: {rel}")

    def test_live_verify_cli_passes_all_probes(self):
        import subprocess, sys
        from helpers import ROOT
        cli = os.path.join(ROOT, "plugins", "agent-foreman", "skills", "foreman-assay", "scripts", "assay", "cli.py")
        r = subprocess.run([sys.executable, cli, "verify", "--json"], capture_output=True, text=True, check=True)
        report = json.loads(r.stdout)
        self.assertTrue(report["ok"], report)
        self.assertGreaterEqual(report["passed"], 7)
        self.assertEqual(report["passed"], report["total"])

    def test_every_companion_skill_is_wired_into_all_harnesses(self):
        """Prevent silent skill registration drift across Claude, Codex, and Antigravity."""
        from pathlib import Path
        import re
        import subprocess
        import sys
        from helpers import ROOT
        import install

        plugin = Path(ROOT) / "plugins" / "agent-foreman"
        skills_root = plugin / "skills"
        on_disk = sorted(
            d.name for d in skills_root.iterdir()
            if d.is_dir() and (d / "SKILL.md").is_file()
        )
        self.assertIn("foreman-assay", on_disk)
        companions = [s for s in on_disk if s != "agent-foreman"]

        # 1. Every SKILL.md has valid frontmatter matching its folder and stays under 24 KB.
        for name in on_disk:
            raw = (skills_root / name / "SKILL.md").read_text(encoding="utf-8")
            self.assertLess(len(raw.encode("utf-8")), 24 * 1024, f"{name}/SKILL.md exceeds 24 KB")
            self.assertRegex(raw, rf"(?m)^name:\s*{re.escape(name)}\s*$", f"{name}: frontmatter name mismatch")
            self.assertRegex(raw, r"(?m)^description:\s*\S+", f"{name}: missing frontmatter description")

        # 2. Antigravity mainAgent YAML `skills:` list includes EVERY skill on disk.
        agy_agent = (plugin / "antigravity" / "agents" / "agent-foreman.md").read_text(encoding="utf-8")
        agy_declared = set(re.findall(r"^\s*-\s*skills/([a-z0-9-]+)\s*$", agy_agent, re.M))
        self.assertEqual(agy_declared, set(on_disk), f"Antigravity agent missing skills: {set(on_disk) - agy_declared}")

        # 3. Foreman main SKILL.md companion table lists EVERY companion skill with a valid relative path.
        main_skill = (skills_root / "agent-foreman" / "SKILL.md").read_text(encoding="utf-8")
        for name in companions:
            self.assertIn(f"../{name}/SKILL.md", main_skill, f"skills/agent-foreman/SKILL.md missing link to {name}")

        # 4. Codex installer entry names EVERY companion skill.
        for name in companions:
            self.assertIn(f"`{name}`", install.CODEX_ENTRY, f"install.py CODEX_ENTRY missing {name}")

        # 5. Claude plugin manifest exposes `./skills` and agent-foreman.md routes `/agent-foreman:foreman-assay`.
        claude_manifest = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(claude_manifest.get("skills"), "./skills")
        claude_agent = (plugin / "agents" / "agent-foreman.md").read_text(encoding="utf-8")
        self.assertIn("/agent-foreman:foreman-assay", claude_agent)

        # 6. Every file path referenced by `skills/foreman-assay/SKILL.md` resolves and cli.py runs from its relative path.
        assay_dir = skills_root / "foreman-assay"
        self.assertTrue((assay_dir / "ASSAY.md").is_file())
        assay_cli = assay_dir / "scripts" / "assay" / "cli.py"
        self.assertTrue(assay_cli.is_file())
        r = subprocess.run([sys.executable, str(assay_cli), "version"], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(r.stdout)["assay_version"], assay.ASSAY_VERSION)

    def test_gate_failure_classification_and_retro_unknown_escape_contract(self):
        # Verify gate failure classifier maps pending_ci -> RETRY_BACKOFF and weakened_test -> WAITING_HUMAN (F8).
        ci_fail = assay.classify_gate_failure("pending_ci", retry_count=1)
        self.assertEqual(ci_fail["action"], "RETRY_BACKOFF")
        self.assertTrue(ci_fail["retryable"])
        wt_fail = assay.classify_gate_failure("weakened_test")
        self.assertEqual(wt_fail["action"], "WAITING_HUMAN")
        self.assertFalse(wt_fail["retryable"])

        # Verify retro.py replay emits candidate_escape_outcome == UNKNOWN (F16).
        import retro
        self.home.write("state/agent-foreman/projects/o-r/project.json", {
            "repo": "o/r", "machines": {"local": "/src/r"},
        })
        cand = self.home.write("cand.json", {"repo": "o/r", "machines": {"local": "/src/r"}})
        rep = retro.replay("o/r", cand)
        self.assertEqual(rep["candidate_escape_outcome"], "UNKNOWN")
        self.assertIn("requires_prospective_evaluation", rep)


if __name__ == "__main__":
    unittest.main()

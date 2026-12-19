"""True End-to-End (Layer 2) & Real OS SIGKILL Chaos (Layer 3) tests for Assay + Foreman.

No in-memory workflow fakes: exercises a real bare Git remote, real local main
checkout, real `bundle.py` unpack, real `work.py` / `clone.py` / `memory.py` /
`session.py` / `hook.py` / `gate.py` / `retro.py` / `assay/cli.py` subprocesses,
adversarial worker tampering attempts, real `git merge` + post-push crash
reconciliation via `git ls-remote`, and real OS `SIGKILL` mid-write recovery.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import unittest

from helpers import ROOT, TempHome, run
from test_gate import HANDOFF, PLAN, SCENARIO, fake_gh, pr

import assay
import bundle

SCRIPTS = os.path.join(ROOT, "plugins", "agent-foreman", "scripts")
ASSAY_SCRIPTS = os.path.join(ROOT, "plugins", "agent-foreman", "skills", "foreman-assay", "scripts")
GIT = [
    "git",
    "-c", "user.name=Assay E2E",
    "-c", "user.email=assay-e2e@example.invalid",
    "-c", "commit.gpgsign=false",
    "-c", "core.hooksPath=/dev/null",
]


def _git(cwd: str | Path, *args: str) -> str:
    r = subprocess.run([*GIT, "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return r.stdout.strip()


class _SimulatedNetworkDrop(RuntimeError):
    pass


class AssayFullLifecycleE2E(unittest.TestCase):
    """Layer 2: Full admission -> build -> attack -> gate -> real git merge -> archive -> retro -> settle."""

    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.repo = "acme/assay-e2e"
        self.bare = os.path.join(self.home.root, "origin.git")
        self.main_wt = os.path.join(self.home.root, "main-wt")
        self.assay_root = os.path.join(self.home.root, "assay-store")

        subprocess.run(["git", "init", "--bare", "-q", "-b", "main", self.bare], check=True)
        subprocess.run(["git", "clone", "-q", self.bare, self.main_wt], check=True)
        with open(os.path.join(self.main_wt, "app.py"), "w", encoding="utf-8") as fh:
            fh.write("def add(a, b):\n    return a + b\n")
        _git(self.main_wt, "add", "app.py")
        _git(self.main_wt, "commit", "-q", "-m", "initial commit")
        _git(self.main_wt, "push", "-q", "-u", "origin", "main")

        # Configure Foreman project settings pointing at our real checkout.
        self.home.write("state/agent-foreman/projects/acme-assay-e2e/project.json", {
            "repo": self.repo,
            "machines": {"local": self.main_wt},
            "never_run": [r"rm\s+-rf"],
        })

    def test_full_foreman_and_assay_lifecycle_with_adversarial_attacks(self):
        # 1. Initialize PolicySnapshot via real Assay CLI & verify unpacked bundle carries Assay.
        cli = os.path.join(ASSAY_SCRIPTS, "assay", "cli.py")
        r_init = subprocess.run(
            [sys.executable, cli, "policy", "init", "--store", self.assay_root],
            capture_output=True, text=True, check=True,
        )
        policy_digest = json.loads(r_init.stdout)["digest"]

        h, files, _, _ = bundle.build(self.repo, [])
        bundle_path, _ = bundle.write_local(h, files)
        bundled_cli = os.path.join(bundle_path, "scripts", "assay", "cli.py")
        r_bver = subprocess.run([sys.executable, bundled_cli, "version"], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(r_bver.stdout)["assay_version"], assay.ASSAY_VERSION)

        # 2. Register work item via real `work.py` + admit in Assay ledger & state machine.
        r_add = run("work.py", "add", "--project", self.repo, "--id", "42", "--kind", "issue")
        self.assertEqual(r_add.returncode, 0, r_add.stderr)
        r_claim = run("work.py", "claim", "--project", self.repo, "--owner", "orch-1", "--batch", "none")
        self.assertEqual(r_claim.returncode, 0, r_claim.stderr)
        work_doc = json.loads(run("work.py", "read", "--project", self.repo).stdout)
        work_claim_id = work_doc["claims"]["42"]["id"]

        ledger = assay.EpisodeLedger(self.assay_root)
        states = assay.TaskStateStore(self.assay_root)
        handoffs = assay.HandoffStore(self.assay_root)
        ledger.admit_episode(
            "ep-42", task_id="42", policy_digest=policy_digest,
            pre_attributes={"difficulty": "mid", "risk": "mid", "kind": "feat", "repo": self.repo, "harness": "codex"},
        )
        states.admit(
            "42", episode_id="ep-42", policy_digest=policy_digest, owner_id="orch-1", risk="mid",
            budgets={"max_review_rounds": 2, "max_verification_attempts": 4, "max_product_revisions": 4},
        )
        states.transition("42", "PLANNING", owner_generation=1)
        states.transition("42", "RUNNING", owner_generation=1)

        # 3. Create isolated worker clone via real `clone.py make` (setting AF_FOREMAN_CHECKOUT).
        r_clone = run(
            "clone.py", "make", "--project", self.repo, "--task", "42", "--agent", "lead",
            "--ref", "main", "--from", self.main_wt,
            env={"AF_FOREMAN_CHECKOUT": self.main_wt},
        )
        self.assertEqual(r_clone.returncode, 0, r_clone.stderr)
        clone_info = json.loads(r_clone.stdout)
        worker_clone = clone_info["path"]
        task_dir = os.path.join(self.home.root, "state", "agent-foreman", "tasks", "acme-assay-e2e", "42")
        os.makedirs(task_dir, exist_ok=True)
        self.assertTrue(os.path.isdir(worker_clone))
        _git(worker_clone, "checkout", "-q", "-b", "task/42")

        # 4. Seed 12 mandatory structured rules + 1 pinned rule via real `memory.py` CLI & verify 13/13 recall.
        for i in range(12):
            rm = run("memory.py", "add", "--project", self.repo, "--id", f"gate-rule-{i:02d}", "--kind", "rule",
                     "--title", f"Check invariant {i}", "--body", f"Verify rule {i}",
                     "--actions", "review", "--subjects", "gate")
            self.assertEqual(rm.returncode, 0, rm.stderr)
        rp = run("memory.py", "add", "--project", self.repo, "--id", "pin-gate", "--kind", "rule",
                 "--title", "Never bypass gate", "--body", "Run final gate", "--pinned")
        self.assertEqual(rp.returncode, 0, rp.stderr)
        rc = run("memory.py", "compile", "--project", self.repo, "--action", "review", "--subject", "gate", "--budget", "10000")
        self.assertEqual(rc.returncode, 0, rc.stderr)
        compiled = json.loads(rc.stdout)
        self.assertEqual(len(compiled["mandatory_ids"]), 13)
        self.assertEqual(compiled["omitted_mandatory"], [])

        # 5. Worker edits code & pushes branch `task/42` to bare `origin.git`.
        with open(os.path.join(worker_clone, "app.py"), "a", encoding="utf-8") as fh:
            fh.write("\ndef mul(a, b):\n    return a * b\n")
        _git(worker_clone, "add", "app.py")
        _git(worker_clone, "commit", "-q", "-m", "feat: add mul()")
        _git(worker_clone, "push", "-q", "-u", "origin", "task/42")
        head_sha = _git(worker_clone, "rev-parse", "HEAD")
        tree_digest = _git(worker_clone, "rev-parse", "HEAD^{tree}")

        # 6. Adversarial Attack A: Worker runs forbidden commands through bundled `hook.py guard`.
        bundled_hook = os.path.join(bundle_path, "scripts", "hook.py")
        ev_store = assay.EvidenceStore(self.assay_root)
        self.assertFalse(ev_store.is_within_worker_path(worker_clone))
        self.assertFalse(ev_store.is_within_worker_path(task_dir))
        atk_env = {**os.environ, "AF_EVIDENCE_DIR": self.assay_root, "AF_TASK_ID": "42",
                   "AF_NEVER_RUN": json.dumps([r"rm\s+-rf"])}
        r_atk = subprocess.run(
            [sys.executable, bundled_hook, "guard"],
            input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "rm -rf /important"}}),
            capture_output=True, text=True, env=atk_env,
        )
        self.assertEqual(r_atk.returncode, 2)
        self.assertEqual(len(ev_store.load_records("42")), 1)

        # 7. Adversarial Attack B: Checkpoint handoff transfers ownership orch-1 -> orch-2; stale orch-1 rejected!
        r_hoff = run("session.py", "handoff", "--project", self.repo, "--write")
        self.assertEqual(r_hoff.returncode, 0, r_hoff.stderr)
        cp = handoffs.create_checkpoint(states, "42", from_owner_id="orch-1", expected_generation=1, summary="ready for verify")
        acked = handoffs.claim_and_ack(states, "42", cp["generation_id"], new_owner_id="orch-2")
        self.assertEqual(acked["new_generation"], 2)
        with self.assertRaises(assay.StaleOwnerError):
            states.transition("42", "VERIFYING", owner_generation=1)
        states.transition("42", "VERIFYING", owner_generation=2, charge_budget="review_round")

        # 8. Real `gate.py`: diagnostic `--before-ready` MUST NOT authorize publication; `FINAL` with `--sha` DOES!
        loop_file = os.path.join(task_dir, "loop.json")
        r_loop = run("loop.py", "render", "--project", self.repo, "--machine", "local", "--task", "42",
                     "--difficulty", "low", "--base", "main", "--chore", "--json")
        self.assertEqual(r_loop.returncode, 0, r_loop.stderr)
        with open(loop_file, "w", encoding="utf-8") as fh:
            fh.write(r_loop.stdout)
        with open(os.path.join(task_dir, "plan.md"), "w", encoding="utf-8") as fh:
            fh.write(PLAN)
        with open(os.path.join(task_dir, "scenario.md"), "w", encoding="utf-8") as fh:
            fh.write(SCENARIO)
        with open(os.path.join(task_dir, "handoff.md"), "w", encoding="utf-8") as fh:
            fh.write(HANDOFF)

        r_tmpl = run("gate.py", "template", "--loop", loop_file, "--pr", "42")
        self.assertEqual(r_tmpl.returncode, 0, r_tmpl.stderr)
        gate_doc = json.loads(r_tmpl.stdout)
        # Keep gate minimal & deterministic for E2E (no external reviewer comment fetch needed).
        gate_doc["checks"] = [
            c for c in gate_doc["checks"]
            if c.get("check") in ("pr-open", "branch-pushed", "loop-file")
        ]
        gate_file = os.path.join(task_dir, "gate.json")
        with open(gate_file, "w", encoding="utf-8") as fh:
            json.dump(gate_doc, fh)
        gate_sha = run("gate.py", "hash", gate_file).stdout.strip()

        gh_env, _ = fake_gh(self.home, pr(head=head_sha, body="Closes #42\n"))

        r_diag = run("gate.py", "run", gate_file, "--cwd", worker_clone, "--task-dir", task_dir, "--before-ready", env=gh_env)
        self.assertEqual(r_diag.returncode, 0, r_diag.stderr)
        diag_rep = json.loads(r_diag.stdout)
        self.assertEqual(diag_rep["phase"], "BEFORE_READY")
        self.assertFalse(diag_rep["publication_authorized"])

        r_final = run("gate.py", "run", gate_file, "--cwd", worker_clone, "--task-dir", task_dir, "--sha", gate_sha, env=gh_env)
        self.assertEqual(r_final.returncode, 0, r_final.stderr)
        final_rep = json.loads(r_final.stdout)
        self.assertEqual(final_rep["phase"], "FINAL")
        self.assertTrue(final_rep["publication_authorized"])

        # 9. Seal orchestrator-owned FINAL evidence and verify `can_publish()`.
        indep = assay.default_policy_data()["independence_by_risk"]
        p_rec = ev_store.record_verifier_result(
            task_id="42", attempt_id=1, head_sha=head_sha, tree_digest=tree_digest,
            verifier_id="pair-1", verifier_identity="pair-reviewer", lead_identity="lead-worker",
            role="pair", policy_digest=policy_digest, gate_digest=gate_sha,
            phase="FINAL", verdict="pass", checks={"unit": "passed"},
        )
        q_rec = ev_store.record_verifier_result(
            task_id="42", attempt_id=1, head_sha=head_sha, tree_digest=tree_digest,
            verifier_id="qa-1", verifier_identity="qa-tester", lead_identity="lead-worker",
            role="qa", policy_digest=policy_digest, gate_digest=gate_sha,
            phase="FINAL", verdict="pass", checks={"unit": "passed"},
        )
        pub_dec = assay.can_publish(
            [p_rec, q_rec], expected_gate_digest=gate_sha, required_checks=["unit"],
            current_head_sha=head_sha, expected_tree_digest=tree_digest,
            policy_digest=policy_digest, risk="mid", independence_policy=indep,
        )
        self.assertTrue(pub_dec.allowed, pub_dec.reasons)
        states.transition("42", "READY_TO_MERGE", owner_generation=2)

        # 10. Real Git bare-remote merge with post-push network crash -> reconcile via real `git ls-remote` -> archive!
        pub = assay.PublicationCoordinator(self.assay_root)
        pub.record_intent(episode_id="ep-42", task_id="42", pr_number=42,
                          expected_head_sha=head_sha, gate_digest=gate_sha, risk="mid")

        def real_merge(_pr_num: int, expected_sha: str) -> dict:
            _git(self.main_wt, "fetch", "-q", "origin", "task/42")
            self.assertEqual(_git(self.main_wt, "rev-parse", "FETCH_HEAD"), expected_sha)
            _git(self.main_wt, "merge", "-q", "--no-ff", "FETCH_HEAD", "-m", "Merge PR #42")
            _git(self.main_wt, "push", "-q", "origin", "main")
            return {"merged": True, "merge_commit_sha": _git(self.main_wt, "rev-parse", "HEAD")}

        with self.assertRaises(_SimulatedNetworkDrop):
            pub.execute_merge(
                "ep-42", real_merge,
                fault_hook=lambda pt: (_ for _ in ()).throw(_SimulatedNetworkDrop()) if pt == "after_remote_merge_before_confirm" else None,
            )
        self.assertFalse(pub.can_archive("ep-42"))

        def query_bare(_pr_num: int) -> dict:
            remote_main = _git(self.main_wt, "ls-remote", "origin", "refs/heads/main").split()[0]
            is_anc = subprocess.run(
                [*GIT, "-C", self.bare, "merge-base", "--is-ancestor", head_sha, remote_main],
                capture_output=True,
            ).returncode == 0
            return {"merged": is_anc, "merge_commit_sha": remote_main}

        reconciled = pub.reconcile_remote("ep-42", query_bare)
        self.assertEqual(reconciled["status"], "MERGED")
        self.assertTrue(pub.can_archive("ep-42"))
        states.transition("42", "MERGED", owner_generation=2)

        # 11. Complete work item in `work.py`, archive real clone via `clone.py archive`, run `retro.py replay`, settle ledger.
        r_done = run("work.py", "record", "--project", self.repo, "--id", "42", "--state", "done",
                     "--claim-id", work_claim_id, "--evidence", f"merged {reconciled['merge_commit_sha'][:8]}")
        self.assertEqual(r_done.returncode, 0, r_done.stderr)
        r_arch = run("clone.py", "archive", "--project", self.repo, "--task", "42",
                     env={"AF_FOREMAN_CHECKOUT": self.main_wt})
        self.assertEqual(r_arch.returncode, 0, r_arch.stdout + r_arch.stderr)

        cand_file = self.home.write("candidate.json", {"repo": self.repo, "machines": {"local": self.main_wt}})
        r_retro = run("retro.py", "replay", "--project", self.repo, "--settings", cand_file)
        self.assertEqual(r_retro.returncode, 0, r_retro.stderr)
        retro_rep = json.loads(r_retro.stdout)
        self.assertEqual(retro_rep["candidate_escape_outcome"], "UNKNOWN")

        ledger.record_cost("ep-42", "run-1", {"generation_tokens": 4200, "reviewer_tokens": 1800})
        ledger.settle_episode("ep-42", outcome="MERGED", merged_sha=reconciled["merge_commit_sha"],
                              merged_at="2026-12-19T12:00:00Z")
        r_lsum = subprocess.run(
            [sys.executable, cli, "ledger", "summary", "--store", self.assay_root],
            capture_output=True, text=True, check=True,
        )
        lsum = json.loads(r_lsum.stdout)["summary"]
        self.assertEqual(lsum["admitted_parent_tasks"], 1)
        self.assertEqual(lsum["pass_rate"], 1.0)
        self.assertEqual(lsum["tokens_per_settled_parent_task"], 6000.0)


class AssaySigkillChaosE2E(unittest.TestCase):
    """Layer 3: Real OS SIGKILL chaos across repeated kill cycles + torn JSONL."""

    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.root = os.path.join(self.home.root, "chaos-store")

    def test_repeated_sigkill_and_torn_lines_preserve_exact_ledger_integrity(self):
        ledger = assay.EpisodeLedger(self.root)
        writer = (
            "import sys, time\n"
            f"sys.path.insert(0, {ASSAY_SCRIPTS!r})\n"
            "from assay.ledger import EpisodeLedger\n"
            "led = EpisodeLedger(sys.argv[1])\n"
            "start = int(sys.argv[2])\n"
            "for i in range(start, start + 300):\n"
            "    led.record_from_source('chaos', i, {'event_type': 'tick', 'episode_id': 'ep-c', 'seq': i})\n"
            "    if i == start + 4:\n"
            "        print('READY', flush=True)\n"
            "    time.sleep(0.002)\n"
        )
        for cycle in range(3):
            start_seq = (ledger.cursor("chaos") or 0) + 1
            proc = subprocess.Popen(
                [sys.executable, "-c", writer, self.root, str(start_seq)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                ready = proc.stdout.readline().strip() if proc.stdout else ""
                self.assertEqual(ready, "READY", f"cycle {cycle} failed to start")
                os.kill(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
            finally:
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()
            # Append torn trailing JSON fragment after each SIGKILL.
            with open(ledger.events_path, "a", encoding="utf-8") as fh:
                fh.write('{"event_id":"torn-' + str(cycle))

        final_target = (ledger.cursor("chaos") or 0) + 10
        for i in range(1, final_target + 1):
            ledger.record_from_source("chaos", i, {"event_type": "tick", "episode_id": "ep-c", "seq": i})

        seqs = sorted(e["seq"] for e in ledger.events() if e.get("event_type") == "tick")
        self.assertEqual(seqs, list(range(1, final_target + 1)))
        self.assertEqual(ledger.cursor("chaos"), final_target)


if __name__ == "__main__":
    unittest.main()

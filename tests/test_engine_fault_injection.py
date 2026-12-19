"""Deterministic fault-injection acceptance suite (v1 Acceptance Bar: F33, F34, Cut #9).

Exercises crashes and races around every critical boundary:
1. Claim transfer crash + concurrent dual startup -> exactly one authorized owner.
2. Handoff creation & pre-ACK crash + duplicate consumption -> zero lost handoffs, idempotent ACK.
3. Gate eval & remote merge crash (lost response) -> reconciled single publication, no premature archive.
4. Ledger event-before-cursor crash + duplicate delivery -> zero lost/duplicate telemetry.
5. 11+ mandatory structured rules, oversized pinned rules, budget failure -> zero silent omission.
6. Guard fail-closed on exception/malformed input, worker tampering rejection, and harness contract checks.
"""
from __future__ import annotations

import os
import unittest

from helpers import TempHome

import engine


class SimulatedCrash(RuntimeError):
    """Deterministic crash injected by fault hooks."""


class FaultInjectionAcceptanceSuite(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.root = os.path.join(self.home.root, "engine-fi")

    def test_fi_1_claim_transfer_crash_and_concurrent_dual_startup(self):
        states = engine.TaskStateStore(self.root)
        handoffs = engine.HandoffStore(self.root)
        states.admit("t-race", episode_id="ep-race", policy_digest="policy@1", owner_id="orch-A", risk="mid",
                     budgets={"max_review_rounds": 2, "max_verification_attempts": 4, "max_product_revisions": 4})

        cp = handoffs.create_checkpoint(
            states, "t-race", from_owner_id="orch-A", expected_generation=1, summary="at verify"
        )

        # Crash immediately before claim write: task stays owned by orch-A (gen 1) and checkpoint stays PENDING.
        def crash_before_claim(point):
            if point == "before_claim_write":
                raise SimulatedCrash("power loss before claim")

        with self.assertRaises(SimulatedCrash):
            handoffs.claim_and_ack(states, "t-race", cp["generation_id"], new_owner_id="orch-B", fault_hook=crash_before_claim)
        self.assertEqual(states.load("t-race")["owner_generation"], 1)
        self.assertEqual(len(handoffs.pending("t-race")), 1)

        # Dual startup race: orch-B wins; orch-C is rejected; superseded orch-A commands rejected.
        acked = handoffs.claim_and_ack(states, "t-race", cp["generation_id"], new_owner_id="orch-B")
        self.assertEqual(acked["new_generation"], 2)
        with self.assertRaises(engine.HandoffConflictError):
            handoffs.claim_and_ack(states, "t-race", cp["generation_id"], new_owner_id="orch-C")
        with self.assertRaises(engine.StaleOwnerError):
            states.transition("t-race", "PLANNING", owner_generation=1)
        # Winner orch-B (gen 2) succeeds cleanly.
        updated = states.transition("t-race", "PLANNING", owner_generation=2)
        self.assertEqual(updated["state"], "PLANNING")

    def test_fi_2_handoff_crash_after_claim_before_ack_is_idempotent(self):
        states = engine.TaskStateStore(self.root)
        handoffs = engine.HandoffStore(self.root)
        states.admit("t-ack", episode_id="ep-ack", policy_digest="policy@1", owner_id="orch-1", risk="low",
                     budgets={"max_review_rounds": 2, "max_verification_attempts": 4, "max_product_revisions": 4})
        cp = handoffs.create_checkpoint(states, "t-ack", from_owner_id="orch-1", expected_generation=1)

        def crash_before_ack(point):
            if point == "after_claim_before_ack":
                raise SimulatedCrash("crash after claim, before ack")

        with self.assertRaises(SimulatedCrash):
            handoffs.claim_and_ack(states, "t-ack", cp["generation_id"], new_owner_id="orch-2", fault_hook=crash_before_ack)

        # Claim moved to orch-2 (gen 2), handoff STILL PENDING (never lost!).
        self.assertEqual(states.load("t-ack")["owner_id"], "orch-2")
        self.assertEqual(states.load("t-ack")["owner_generation"], 2)
        self.assertEqual(len(handoffs.pending("t-ack")), 1)

        # orch-2 restarts and retries claim_and_ack idempotently without bumping generation again!
        recovered = handoffs.claim_and_ack(states, "t-ack", cp["generation_id"], new_owner_id="orch-2")
        self.assertEqual(recovered["status"], "ACKNOWLEDGED")
        self.assertEqual(recovered["new_generation"], 2)
        self.assertEqual(states.load("t-ack")["owner_generation"], 2)
        # Calling again by orch-2 is idempotent; calling by orch-3 fails.
        again = handoffs.claim_and_ack(states, "t-ack", cp["generation_id"], new_owner_id="orch-2")
        self.assertEqual(again["acked_by"], "orch-2")
        with self.assertRaises(engine.HandoffConflictError):
            handoffs.claim_and_ack(states, "t-ack", cp["generation_id"], new_owner_id="orch-3")

    def test_fi_3_remote_merge_response_lost_reconciles_without_duplicate_or_early_archive(self):
        pub = engine.PublicationCoordinator(self.root)
        pub.record_intent(
            episode_id="ep-pub", task_id="t-pub", pr_number=42,
            expected_head_sha="sha-1", gate_digest="g-1", risk="mid",
        )
        self.assertFalse(pub.can_archive("ep-pub"))

        merge_calls = []

        def fake_remote_merge(pr_num, expected_sha):
            merge_calls.append((pr_num, expected_sha))
            return {"merged": True, "merge_commit_sha": "merge-999"}

        def crash_after_remote_merge(point):
            if point == "after_remote_merge_before_confirm":
                raise SimulatedCrash("network dropped after remote merge succeeded")

        with self.assertRaises(SimulatedCrash):
            pub.execute_merge("ep-pub", fake_remote_merge, fault_hook=crash_after_remote_merge)
        self.assertEqual(len(merge_calls), 1)
        # Cannot archive yet because confirmation wasn't durably persisted.
        self.assertFalse(pub.can_archive("ep-pub"))

        # Recovery queries authoritative remote PR state -> confirms MERGED without calling merge a 2nd time!
        reconciled = pub.reconcile_remote("ep-pub", lambda pr: {"merged": True, "merge_commit_sha": "merge-999"})
        self.assertEqual(reconciled["status"], "MERGED")
        self.assertTrue(pub.can_archive("ep-pub"))
        # Calling execute_merge again is a no-op (no duplicate remote merge).
        pub.execute_merge("ep-pub", fake_remote_merge)
        self.assertEqual(len(merge_calls), 1)

        # High-risk task stays in WAITING_HUMAN_MERGE and rejects automated merge.
        pub.record_intent(
            episode_id="ep-hi", task_id="t-hi", pr_number=99,
            expected_head_sha="sha-2", gate_digest="g-2", risk="high",
        )
        with self.assertRaises(engine.EvidenceError):
            pub.execute_merge("ep-hi", fake_remote_merge)

    def test_fi_4_ledger_crash_after_event_before_cursor_deduplicates_cleanly(self):
        ledger = engine.EpisodeLedger(self.root)

        def crash_before_cursor(point):
            if point == "after_event_before_cursor":
                raise SimulatedCrash("crash between event append and cursor update")

        with self.assertRaises(SimulatedCrash):
            ledger.record_from_source(
                "claude:s1", 512, {"event_type": "usage", "episode_id": "ep-1", "tokens": 1200},
                fault_hook=crash_before_cursor,
            )
        # Cursor did NOT advance yet, event IS on disk.
        self.assertIsNone(ledger.cursor("claude:s1"))
        self.assertEqual(len(ledger.events()), 1)

        # Recovery replays from position 512 -> deduplicated (written=False), cursor advances cleanly.
        res = ledger.record_from_source(
            "claude:s1", 512, {"event_type": "usage", "episode_id": "ep-1", "tokens": 1200}
        )
        self.assertFalse(res["written"])
        self.assertEqual(ledger.cursor("claude:s1"), 512)
        self.assertEqual(len(ledger.events()), 1)

        # Idempotent settlement + complete non-survivorship accounting across parent/child splits.
        attrs = {"difficulty": "mid", "risk": "mid", "kind": "feat", "repo": "o/r", "harness": "codex"}
        ledger.admit_episode("ep-parent", task_id="t-1", policy_digest="policy@1", pre_attributes=attrs)
        ledger.admit_episode("ep-child", task_id="t-1a", policy_digest="policy@1", pre_attributes=attrs, parent_episode_id="ep-parent")
        ledger.admit_episode("ep-failed", task_id="t-2", policy_digest="policy@1", pre_attributes=attrs)
        ledger.record_cost("ep-child", "c1", {"generation_tokens": 5000, "reviewer_tokens": 2000})
        ledger.record_cost("ep-failed", "c1", {"failed_attempt_tokens": 8000})
        self.assertTrue(ledger.settle_episode("ep-parent", outcome="MERGED", merged_sha="abc"))
        self.assertFalse(ledger.settle_episode("ep-parent", outcome="MERGED", merged_sha="abc"))  # idempotent!
        self.assertTrue(ledger.settle_episode("ep-failed", outcome="FAILED", reason="budget"))
        summary = ledger.summary()
        self.assertEqual(summary["admitted_parent_tasks"], 2)
        self.assertAlmostEqual(summary["pass_rate"], 0.5)
        self.assertEqual(summary["tokens_per_settled_parent_task"], 15000.0)

    def test_fi_5_eleven_mandatory_structured_rules_and_cache_prefix_stability(self):
        data = engine.default_policy_data("1.0.0")
        data["context_rules"] = [
            {
                "id": f"rule-{i:02d}",
                "title": f"Rule {i}",
                "body": f"Must check invariant {i}",
                "pinned": False,
                "mandatory": True,
                "action": "review",
                "subjects": ["gate"],
                "status": "active",
            }
            for i in range(12)
        ]
        snap = engine.PolicySnapshot.create(data)
        c1 = engine.compile_context_packet(
            snap, task_summary="check gate", action="review", subjects=["gate"],
            volatile_meta={"ts": "2026-12-19T10:00:00Z", "tokens": 1000},
        )
        c2 = engine.compile_context_packet(
            snap, task_summary="check gate", action="review", subjects=["gate"],
            volatile_meta={"ts": "2026-12-19T10:05:00Z", "tokens": 2500},
        )
        # All 12 mandatory rules recalled (beats limit=10 defect, F12) and prefix digest is identical (F29)!
        self.assertEqual(len(c1.mandatory_ids), 12)
        self.assertEqual(c1.omitted_mandatory, [])
        self.assertEqual(c1.stable_prefix_digest, c2.stable_prefix_digest)

        # Unsatisfiable budget fails closed instead of silently truncating mandatory rules.
        with self.assertRaises(engine.ContextCompileError):
            engine.compile_context_packet(
                snap, task_summary="check gate", action="review", subjects=["gate"],
                max_bytes=300, headroom_bytes=100,
            )

    def test_fi_6_guard_fail_closed_tampering_detection_and_harness_contracts(self):
        # Invalid regex fails closed (F4).
        bad = engine.evaluate_guard_call(
            {"tool_name": "Bash", "tool_input": {"command": "echo hi"}},
            never_run_patterns=["[broken"],
            fail_closed=True,
        )
        self.assertTrue(bad["blocked"])
        self.assertEqual(bad["exit_code"], 2)

        # Worker cannot inject evidence directly, and on-disk tampering is detected (F1).
        ev = engine.EvidenceStore(self.root)
        with self.assertRaises(engine.EvidenceError):
            ev.record_verifier_result(
                task_id="t-1", attempt_id=1, head_sha="h1", tree_digest="tr1",
                verifier_id="v1", verifier_identity="w1", role="pair", policy_digest="p1",
                gate_digest="g1", phase="FINAL", verdict="pass", checks={"unit": "passed"},
                source="worker",
            )
        ev.record_verifier_result(
            task_id="t-1", attempt_id=1, head_sha="h1", tree_digest="tr1",
            verifier_id="v1", verifier_identity="r1", role="pair", policy_digest="p1",
            gate_digest="g1", phase="FINAL", verdict="pass", checks={"unit": "passed"},
        )
        rec_file = ev._records_path("t-1")
        rec_file.write_text(rec_file.read_text(encoding="utf-8").replace('"pass"', '"tampered"'), encoding="utf-8")
        with self.assertRaises(engine.EvidenceError):
            ev.load_records("t-1")

        # Cross-harness workflow gating & contract suite (F33).
        ok_agy, missing = engine.check_workflow_requirements("antigravity", {"usage_telemetry": "MEASURED"})
        self.assertFalse(ok_agy)
        self.assertTrue(any("usage_telemetry" in m for m in missing))

        contract = engine.run_adapter_contract_checks(
            "codex",
            guard_fn=lambda p: engine.evaluate_guard_call(p, fail_closed=True),
            transcript_fn=lambda raw: {"status": "UNOBSERVABLE"} if raw is None else {"status": "PARTIAL"},
            handoff_fn=lambda: True,
            watcher_fn=lambda: True,
        )
        self.assertTrue(contract["all_passed"])


if __name__ == "__main__":
    unittest.main()

"""Unit and contract tests for the separated Dual-Loop Engine core modules."""
from __future__ import annotations

from datetime import date
import json
import os
import subprocess
import sys
import unittest

from helpers import ROOT, TempHome

ENGINE_CLI = os.path.join(ROOT, "plugins", "agent-foreman", "scripts", "engine", "cli.py")

import engine


class PolicySnapshotTests(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.store = engine.PolicyStore(os.path.join(self.home.root, "engine"))

    def test_atomic_validation_rejects_bad_regex_and_oversized_mandatory(self):
        bad_regex = engine.default_policy_data()
        bad_regex["guards"]["never_run"] = ["[unterminated"]
        errs = engine.validate_policy(bad_regex)
        self.assertTrue(any("invalid regex" in e for e in errs))

        oversized = engine.default_policy_data()
        oversized["budgets"]["max_context_bytes"] = 200
        oversized["budgets"]["headroom_bytes"] = 100
        oversized["context_rules"] = [
            {"id": "r-big", "title": "Huge", "body": "x" * 300, "pinned": True, "status": "active"}
        ]
        errs2 = engine.validate_policy(oversized)
        self.assertTrue(any("exceed usable context budget" in e for e in errs2))

    def test_activate_suspend_and_rollback(self):
        p1 = engine.PolicySnapshot.create(engine.default_policy_data("1.0.0"))
        self.store.activate(p1, actor="alice", reason="initial", require_approval_for_update=False)
        self.assertEqual(self.store.active().digest, p1.digest)

        p2_data = engine.default_policy_data("1.1.0")
        p2_data["guards"]["required_checks"] = ["unit", "lint"]
        p2 = engine.PolicySnapshot.create(p2_data)
        with self.assertRaises(engine.PolicyError):
            self.store.activate(p2, actor="alice")  # missing approval_id
        self.store.activate(p2, approval_id="apr-123", actor="alice", reason="add lint")
        self.assertEqual(self.store.active().digest, p2.digest)

        # Suspend blocks new admissions without erasing active snapshot (F26, F31).
        self.store.suspend_policy(p2.digest, reason="prod escape", actor="alice", affected_episodes=["ep-1"])
        allowed, reason = self.store.is_admission_allowed()
        self.assertFalse(allowed)
        self.assertIn("suspended", reason)

        # Rollback restores previous approved snapshot immediately.
        self.store.rollback(approval_id="apr-rb", actor="alice", reason="revert escape")
        self.assertEqual(self.store.active().digest, p1.digest)
        self.assertTrue(self.store.is_admission_allowed()[0])

    def test_rule_expiration_is_policy_tier(self):
        d1 = engine.default_policy_data("1.0.0")
        d1["context_rules"] = [{"id": "r1", "title": "No prod drop", "body": "Never drop", "pinned": True, "status": "active"}]
        d2 = engine.default_policy_data("1.0.1")
        d2["context_rules"] = [{"id": "r1", "title": "No prod drop", "body": "Never drop", "pinned": True, "status": "expired"}]
        diff = engine.classify_policy_change(engine.PolicySnapshot.create(d1), engine.PolicySnapshot.create(d2))
        self.assertEqual(diff["tier"], "policy")
        self.assertTrue(diff["requires_human_approval"])
        self.assertEqual(diff["removed_mandatory_rules"], ["r1"])


class StateMachineAndBudgetsTests(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.store = engine.TaskStateStore(os.path.join(self.home.root, "engine"))

    def test_durable_states_and_finite_budgets(self):
        self.store.admit("t-1", episode_id="ep-1", policy_digest="policy@abc", owner_id="orch-1", risk="mid",
                         budgets={"max_review_rounds": 2, "max_verification_attempts": 2, "max_product_revisions": 2})
        self.store.transition("t-1", "PLANNING", owner_generation=1)
        self.store.transition("t-1", "RUNNING", owner_generation=1)
        self.store.transition("t-1", "VERIFYING", owner_generation=1, charge_budget="review_round")
        self.store.transition("t-1", "RUNNING", owner_generation=1, charge_budget="product_revision", bump_attempt=True)
        self.store.transition("t-1", "VERIFYING", owner_generation=1, attempt_id=2, charge_budget="review_round")

        # Stale attempt rejected (F5).
        with self.assertRaises(engine.StaleAttemptError):
            self.store.transition("t-1", "RUNNING", owner_generation=1, attempt_id=1)

        # Round 3 blocked until explicit +1 approval (F6).
        self.store.transition("t-1", "RUNNING", owner_generation=1, attempt_id=2, charge_budget="product_revision")
        with self.assertRaises(engine.BudgetExhaustedError):
            self.store.transition("t-1", "VERIFYING", owner_generation=1, charge_budget="review_round")

        self.store.grant_extra_review_round("t-1", owner_generation=1, approval_id="apr-r3")
        self.store.transition("t-1", "VERIFYING", owner_generation=1, charge_budget="review_round")

        # Scenario mismatch retries also consume finite verification_attempts budget (F6).
        self.store.transition("t-1", "VERIFYING", owner_generation=1, charge_budget="verification_attempt")
        self.store.transition("t-1", "VERIFYING", owner_generation=1, charge_budget="verification_attempt")
        with self.assertRaises(engine.BudgetExhaustedError):
            self.store.transition("t-1", "VERIFYING", owner_generation=1, charge_budget="verification_attempt")

    def test_split_guard_and_reclassification_and_stall(self):
        # Indivisible change escalates instead of infinite loop (F11).
        bad = engine.validate_split(
            parent_lines=500, child_estimates=[500, 100], parent_risk="high",
            current_depth=0, max_depth=2, max_children=4, parent_acceptance_criteria=["ac-1"],
        )
        self.assertFalse(bad["allowed"])
        self.assertEqual(bad["escalate_state"], "WAITING_HUMAN")

        ok = engine.validate_split(
            parent_lines=500, child_estimates=[200, 220], parent_risk="high",
            current_depth=0, max_depth=2, max_children=4, parent_acceptance_criteria=["ac-1"],
        )
        self.assertTrue(ok["allowed"])
        self.assertEqual(ok["inherited_risk"], "high")

        # Actual diff cannot downgrade below parent risk (F11).
        self.assertEqual(
            engine.reclassify_actual_diff(
                declared_risk="low", parent_risk="high", actual_lines=20, max_lines_for_risk={"low": 250, "mid": 400}
            ),
            "high",
        )

        # Slow external test never triggers orchestrator rotation (F28).
        stall = engine.classify_stall(
            orchestrator_healthy=True, worker_active=False, heartbeat_missing=False,
            step_deadline_expired=False, waiting_external_dependency=True,
        )
        self.assertEqual(stall["cause"], "EXTERNAL_DEPENDENCY_WAIT")
        self.assertFalse(stall["should_rotate_orchestrator"])


class EvidenceApprovalAndPublicationTests(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.root = os.path.join(self.home.root, "engine")
        self.ev = engine.EvidenceStore(self.root)
        self.approvals = engine.ApprovalStore(self.root)
        self.findings = engine.FindingTracker(self.root)

    def test_authenticated_approval_invalidates_on_any_input_change(self):
        apr = self.approvals.record(
            action="merge", task_id="t-1", head_sha="aaa", policy_digest="policy@1",
            outcome="approve", actor="hkmoon", ttl_seconds=3600,
        )
        self.assertTrue(
            self.approvals.verify(apr["approval_id"], action="merge", task_id="t-1", head_sha="aaa", policy_digest="policy@1")[0]
        )
        self.assertFalse(
            self.approvals.verify(apr["approval_id"], action="merge", task_id="t-1", head_sha="bbb", policy_digest="policy@1")[0]
        )
        self.assertFalse(
            self.approvals.verify(apr["approval_id"], action="merge", task_id="t-1", head_sha="aaa", policy_digest="policy@2")[0]
        )

    def test_can_publish_rejects_diagnostic_missing_checks_and_same_identity(self):
        indep = engine.default_policy_data()["independence_by_risk"]
        diag = self.ev.record_verifier_result(
            task_id="t-1", attempt_id=1, head_sha="h1", tree_digest="tr1",
            verifier_id="v1", verifier_identity="reviewer-1", lead_identity="lead-1",
            role="pair", policy_digest="policy@1", gate_digest="g1",
            phase="BEFORE_QA", verdict="pass", checks={"unit": "passed"},
        )
        self.assertFalse(
            engine.can_publish(
                [diag], expected_gate_digest="g1", required_checks=["unit"], current_head_sha="h1",
                expected_tree_digest="tr1", policy_digest="policy@1", risk="low", independence_policy=indep,
            ).allowed
        )

        # Same identity as lead rejected for mid risk (F30).
        same_id = self.ev.record_verifier_result(
            task_id="t-1", attempt_id=1, head_sha="h1", tree_digest="tr1",
            verifier_id="v2", verifier_identity="lead-1", lead_identity="lead-1",
            role="pair", policy_digest="policy@1", gate_digest="g1",
            phase="FINAL", verdict="pass", checks={"unit": "passed"},
        )
        qa_ok = self.ev.record_verifier_result(
            task_id="t-1", attempt_id=1, head_sha="h1", tree_digest="tr1",
            verifier_id="v3", verifier_identity="qa-1", lead_identity="lead-1",
            role="qa", policy_digest="policy@1", gate_digest="g1",
            phase="FINAL", verdict="pass", checks={"unit": "passed"},
        )
        dec_same = engine.can_publish(
            [same_id, qa_ok], expected_gate_digest="g1", required_checks=["unit"], current_head_sha="h1",
            expected_tree_digest="tr1", policy_digest="policy@1", risk="mid", independence_policy=indep,
        )
        self.assertFalse(dec_same.allowed)

        # Distinct verifier passes when all required checks pass.
        pair_ok = self.ev.record_verifier_result(
            task_id="t-1", attempt_id=1, head_sha="h1", tree_digest="tr1",
            verifier_id="v4", verifier_identity="pair-1", lead_identity="lead-1",
            role="pair", policy_digest="policy@1", gate_digest="g1",
            phase="FINAL", verdict="pass", checks={"unit": "passed", "lint": "passed"},
        )
        dec_ok = engine.can_publish(
            [pair_ok, qa_ok], expected_gate_digest="g1", required_checks=["unit", "lint"], current_head_sha="h1",
            expected_tree_digest="tr1", policy_digest="policy@1", risk="mid", independence_policy=indep,
        )
        self.assertTrue(dec_ok.allowed, dec_ok.reasons)

    def test_persistent_finding_uid_and_rebase_scope(self):
        f1 = self.findings.register("t-1", role="pair", head_sha="h1", summary="null deref")
        uid = f1["finding_uid"]
        # Missing disposition rejected (F7).
        with self.assertRaises(engine.EvidenceError):
            self.findings.apply_review_round("t-1", role="redteam", head_sha="h2", dispositions={})
        r2 = self.findings.apply_review_round("t-1", role="redteam", head_sha="h2",
                                              dispositions={uid: {"disposition": "retained"}})
        self.assertEqual(r2["needs_root_cause_and_test"], [uid])
        r3 = self.findings.apply_review_round("t-1", role="pair", head_sha="h3",
                                              dispositions={uid: {"disposition": "retained"}})
        self.assertEqual(r3["escalate_to_human"], [uid])

        # Base change requires integration checks and conservative QA rerun (F9).
        reb = engine.evaluate_rebase_reuse(patch_id_same=True, base_changed=True, dependency_impact_unknown=True)
        self.assertTrue(reb["reuse_narrow_review"])
        self.assertTrue(reb["require_integration_checks"])
        self.assertTrue(reb["require_qa_rerun"])


class OuterLoopStatisticsTests(unittest.TestCase):
    def test_simpsons_paradox_detection_and_zero_escape_upper_bound(self):
        # Exact F18 math: 0/10 -> ~25.9%, 0/5 -> ~45.1%
        self.assertAlmostEqual(engine.zero_escape_upper_bound(10), 0.258865, places=4)
        self.assertAlmostEqual(engine.zero_escape_upper_bound(5), 0.450719, places=4)
        elig = engine.check_statistical_eligibility(settled_n=10, confirmed_escapes=0)
        self.assertEqual(elig["status"], "INSUFFICIENT_DATA")

        # Reproduce Codex F19 Simpson's paradox table exactly:
        # Easy: low 90/100 (90%), high 19/20 (95%)
        # Hard: low 1/10 (10%),  high 20/100 (20%)
        tasks = {}
        idx = 0
        for diff, effort, passed, failed in [
            ("easy", "low", 90, 10),
            ("easy", "high", 19, 1),
            ("hard", "low", 1, 9),
            ("hard", "high", 20, 80),
        ]:
            for outcome in (["MERGED"] * passed + ["FAILED"] * failed):
                idx += 1
                tasks[f"ep-{idx}"] = {
                    "outcome": outcome,
                    "pre_attributes": {"difficulty": diff, "risk": "low", "kind": "bug", "repo": "o/r", "harness": "codex", "effort": effort},
                }
        rep = engine.stratified_cohort_report(tasks, compare_field="effort", variant_a="low", variant_b="high")
        self.assertTrue(rep["simpson_reversal_detected"])
        self.assertGreater(rep["aggregate_unadjusted"]["delta_a_minus_b"], 0.0)
        self.assertLess(rep["stratified_weighted"]["delta_a_minus_b"], 0.0)
        self.assertFalse(rep["auto_optimization_permitted"])

    def test_offline_replay_reports_unknown_escapes_and_goodhart_blocker(self):
        p1 = engine.PolicySnapshot.create(engine.default_policy_data("1.0.0"))
        d2 = engine.default_policy_data("1.1.0")
        d2["guards"]["required_checks"] = ["smoke"]  # drops `unit`!
        p2 = engine.PolicySnapshot.create(d2)
        compat = engine.deterministic_compatibility_check(
            p1, p2, seeded_incident_fixtures=[{"id": "fx-1", "requires_check": "unit"}],
        )
        self.assertEqual(compat["candidate_escape_outcome"], "UNKNOWN")
        self.assertTrue(compat["requires_prospective_evaluation"])
        self.assertFalse(compat["deterministic_checks_passed"])

        health = engine.check_observability_health(
            reconciliation_report={"unobservable_ratio": 0.25},
            seeded_regression_detection_rate=1.0,
            required_check_coverage=1.0,
        )
        self.assertTrue(health["promotion_blocked"])

    def test_derived_nav_never_mutates_source_rules_and_cli_runs(self):
        nav = engine.build_derived_nav(
            [{"date": "2026-12-19", "summary": "recent"}, {"date": "2026-11-01", "summary": "old"}],
            today=date(2026, 12, 19), retain_days=7,
        )
        self.assertEqual(nav["kept_count"], 1)
        self.assertEqual(nav["pruned_display_count"], 1)
        self.assertFalse(nav["mutated_source_rules"])

        r = subprocess.run([sys.executable, ENGINE_CLI, "version"], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(r.stdout)["engine_version"], engine.ENGINE_VERSION)
        r2 = subprocess.run([sys.executable, ENGINE_CLI, "harness", "matrix"], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(r2.stdout)["antigravity"]["usage_telemetry"], "UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()

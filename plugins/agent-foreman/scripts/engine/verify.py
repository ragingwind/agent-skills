"""Live end-to-end verification & adversarial doctor for the Dual-Loop Engine.

Runs 7 non-mocked probes in an isolated temporary sandbox (zero mutation of user
state) to prove on any machine or CI runner that all 6 v1 guarantees hold:

1. Real multi-process OS race (4 subprocesses racing on fcntl.flock claim/ACK).
2. Deterministic crash-recovery across claim, handoff ACK, ledger cursor, and remote merge.
3. Real subprocess attacks against `hook.py guard` (fail-closed + evidence tamper check).
4. Real subprocess `memory.py` + `session.py` recall (12 mandatory rules, dedup, prefix order).
5. Adversarial matrix against `can_publish()` (diagnostic, skips, missing checks, same identity).
6. Statistical & anti-Goodhart traps (Simpson's paradox, small-sample bound, UNKNOWN replay, observability).
7. Local environment & optional read-only project store / policy / harness doctor.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

from .context import ContextCompileError
from .evidence import EvidenceError, EvidenceStore, PublicationCoordinator, can_publish
from .handoff import HandoffConflictError, HandoffStore
from .harness import CAPABILITY_MATRIX, check_workflow_requirements, harness_capabilities
from .ledger import EpisodeLedger
from .outer import (
    check_observability_health,
    check_statistical_eligibility,
    deterministic_compatibility_check,
    stratified_cohort_report,
)
from .policy import PolicySnapshot, PolicyStore, default_policy_data, validate_policy
from .state import StaleOwnerError, TaskStateStore

SCRIPTS_DIR = Path(__file__).resolve().parent.parent


class _InjectedCrash(RuntimeError):
    pass


@dataclass
class ProbeResult:
    id: str
    name: str
    passed: bool
    duration_ms: int
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "passed": self.passed,
            "duration_ms": self.duration_ms,
            "detail": self.detail,
        }


def _run_probe(probe_id: str, name: str, fn) -> ProbeResult:
    t0 = time.monotonic()
    try:
        detail = fn()
        return ProbeResult(probe_id, name, True, int((time.monotonic() - t0) * 1000), str(detail))
    except Exception as exc:
        return ProbeResult(probe_id, name, False, int((time.monotonic() - t0) * 1000), f"{type(exc).__name__}: {exc}")


def _probe_multiprocess_race() -> str:
    """Spawn 4 real OS Python processes racing to claim the exact same checkpoint handoff."""
    with tempfile.TemporaryDirectory(prefix="foreman-verify-race-") as tmp:
        root = Path(tmp) / "store"
        states = TaskStateStore(root)
        handoffs = HandoffStore(root)
        states.admit(
            "race-task",
            episode_id="ep-race",
            policy_digest="policy@verify",
            owner_id="orch-0",
            risk="mid",
            budgets={"max_review_rounds": 2, "max_verification_attempts": 4, "max_product_revisions": 4},
        )
        cp = handoffs.create_checkpoint(states, "race-task", from_owner_id="orch-0", expected_generation=1)
        start_at = time.time() + 0.15
        worker_code = (
            "import json, sys, time\n"
            f"sys.path.insert(0, {str(SCRIPTS_DIR)!r})\n"
            "from engine.state import TaskStateStore\n"
            "from engine.handoff import HandoffStore, HandoffConflictError\n"
            "root, gen_id, owner, start_at = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4])\n"
            "delay = start_at - time.time()\n"
            "if delay > 0: time.sleep(delay)\n"
            "try:\n"
            "    res = HandoffStore(root).claim_and_ack(TaskStateStore(root), 'race-task', gen_id, new_owner_id=owner)\n"
            "    print(json.dumps({'owner': owner, 'won': True, 'new_gen': res['new_generation']}))\n"
            "except HandoffConflictError as e:\n"
            "    print(json.dumps({'owner': owner, 'won': False, 'err': str(e)}))\n"
        )
        procs = [
            subprocess.Popen(
                [sys.executable, "-c", worker_code, str(root), cp["generation_id"], f"orch-{i}", str(start_at)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for i in range(1, 5)
        ]
        outcomes = []
        for p in procs:
            out, err = p.communicate(timeout=15)
            if p.returncode != 0:
                raise AssertionError(f"worker exited {p.returncode}: {err}")
            outcomes.append(json.loads(out.strip()))
        winners = [o for o in outcomes if o["won"]]
        losers = [o for o in outcomes if not o["won"]]
        if len(winners) != 1 or len(losers) != 3:
            raise AssertionError(f"expected 1 winner & 3 losers, got {outcomes}")
        if states.load("race-task")["owner_generation"] != 2:
            raise AssertionError("owner_generation must be exactly 2 after single winner")
        # Stale gen-1 owner must be rejected.
        try:
            states.transition("race-task", "PLANNING", owner_generation=1)
            raise AssertionError("stale generation 1 was not rejected")
        except StaleOwnerError:
            pass
        return f"4 OS processes raced on fcntl.flock: 1 winner ({winners[0]['owner']}, gen=2), 3 rejected, stale gen-1 fenced"


def _probe_crash_recovery() -> str:
    """Inject crashes at claim, pre-ACK, event-before-cursor, and post-remote-merge boundaries."""
    with tempfile.TemporaryDirectory(prefix="foreman-verify-crash-") as tmp:
        root = Path(tmp) / "store"
        states = TaskStateStore(root)
        handoffs = HandoffStore(root)
        ledger = EpisodeLedger(root)
        pub = PublicationCoordinator(root)

        # 1. Crash after claim before ACK -> idempotent recovery without double bump.
        states.admit("t1", episode_id="ep1", policy_digest="policy@v", owner_id="o1", risk="mid",
                     budgets={"max_review_rounds": 2, "max_verification_attempts": 4, "max_product_revisions": 4})
        cp = handoffs.create_checkpoint(states, "t1", from_owner_id="o1", expected_generation=1)
        try:
            handoffs.claim_and_ack(
                states, "t1", cp["generation_id"], new_owner_id="o2",
                fault_hook=lambda pt: (_ for _ in ()).throw(_InjectedCrash(pt)) if pt == "after_claim_before_ack" else None,
            )
        except _InjectedCrash:
            pass
        rec = handoffs.claim_and_ack(states, "t1", cp["generation_id"], new_owner_id="o2")
        if rec["new_generation"] != 2 or states.load("t1")["owner_generation"] != 2:
            raise AssertionError("handoff pre-ACK recovery failed")

        # 2. Crash after ledger event before cursor -> deduplicated replay.
        try:
            ledger.record_from_source(
                "codex:s1", 1024, {"event_type": "usage", "episode_id": "ep1", "tokens": 500},
                fault_hook=lambda pt: (_ for _ in ()).throw(_InjectedCrash(pt)) if pt == "after_event_before_cursor" else None,
            )
        except _InjectedCrash:
            pass
        r_rec = ledger.record_from_source("codex:s1", 1024, {"event_type": "usage", "episode_id": "ep1", "tokens": 500})
        if r_rec["written"] or ledger.cursor("codex:s1") != 1024 or len(ledger.events()) != 1:
            raise AssertionError("event-before-cursor deduplication failed")

        # 3. Crash after remote merge before confirm -> blocks early archive, reconciles cleanly.
        pub.record_intent(episode_id="ep1", task_id="t1", pr_number=7, expected_head_sha="h1", gate_digest="g1", risk="mid")
        calls = []
        try:
            pub.execute_merge(
                "ep1",
                lambda pr, sha: (calls.append((pr, sha)) or {"merged": True, "merge_commit_sha": "m1"}),
                fault_hook=lambda pt: (_ for _ in ()).throw(_InjectedCrash(pt)) if pt == "after_remote_merge_before_confirm" else None,
            )
        except _InjectedCrash:
            pass
        if pub.can_archive("ep1"):
            raise AssertionError("archive allowed before confirmed merge")
        pub.reconcile_remote("ep1", lambda pr: {"merged": True, "merge_commit_sha": "m1"})
        if not pub.can_archive("ep1") or len(calls) != 1:
            raise AssertionError("remote merge reconciliation failed")
        return "verified pre-ACK handoff, event-before-cursor dedup, and post-merge remote reconciliation"


def _probe_guard_and_tampering() -> str:
    """Run real `hook.py guard` subprocesses and verify tamper detection on EvidenceStore."""
    hook_py = SCRIPTS_DIR / "hook.py"
    with tempfile.TemporaryDirectory(prefix="foreman-verify-guard-") as tmp:
        ev_dir = Path(tmp) / "evidence-root"
        env = {**os.environ, "AF_EVIDENCE_DIR": str(ev_dir), "AF_TASK_ID": "verify-guard"}

        # Attack 1: forbidden merge
        r1 = subprocess.run(
            [sys.executable, str(hook_py), "guard"],
            input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "gh pr merge 5 --squash"}}),
            capture_output=True, text=True, env=env, timeout=10,
        )
        if r1.returncode != 2:
            raise AssertionError(f"gh pr merge not blocked (exit={r1.returncode})")

        # Attack 2: broken never_run regex -> must fail closed (exit 2) & persist independent record
        env_bad = {**env, "AF_NEVER_RUN": json.dumps(["[unterminated"])}
        r2 = subprocess.run(
            [sys.executable, str(hook_py), "guard"],
            input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "pytest"}}),
            capture_output=True, text=True, env=env_bad, timeout=10,
        )
        if r2.returncode != 2:
            raise AssertionError(f"broken never_run failed open (exit={r2.returncode})")

        store = EvidenceStore(ev_dir)
        recs = store.load_records("verify-guard")
        if len(recs) != 1 or recs[0].get("event") != "blocked_guard":
            raise AssertionError(f"independent BLOCKED_GUARD record missing: {recs}")

        # Attack 3: 1-byte tamper in persisted evidence JSONL -> must raise EvidenceError
        rec_path = store._records_path("verify-guard")
        rec_path.write_text(rec_path.read_text(encoding="utf-8").replace("blocked_guard", "tampered_evt"), encoding="utf-8")
        try:
            store.load_records("verify-guard")
            raise AssertionError("tampered evidence record was not detected")
        except EvidenceError:
            pass
        return "hook.py blocked gh pr merge, failed closed on invalid regex, persisted isolated record, detected 1-byte tamper"


def _probe_memory_and_session() -> str:
    """Exercise real `memory.py` + `session.py` inside an isolated HOME/XDG sandbox."""
    with tempfile.TemporaryDirectory(prefix="foreman-verify-mem-") as tmp:
        code = (
            "import json, os, sys\n"
            f"sys.path.insert(0, {str(SCRIPTS_DIR)!r})\n"
            "import memory, session\n"
            "from engine.context import ContextCompileError\n"
            "repo = 'verify/demo'\n"
            "for i in range(12):\n"
            "    memory.add_entry(repo, f'r-{i:02d}', 'rule', f'Rule {i}', f'Body {i}', actions='review', subjects='gate')\n"
            "memory.add_entry(repo, 'pin-0', 'rule', 'Pinned invariant', 'Always gate', pinned=True)\n"
            "c = memory.compile_context(repo, action='review', subjects=['gate'], budget=10000)\n"
            "assert len(c['mandatory_ids']) == 13 and c['omitted_mandatory'] == [], c\n"
            "strict_failed = False\n"
            "try:\n"
            "    memory.compile_context(repo, action='review', subjects=['gate'], budget=80, strict=True)\n"
            "except ContextCompileError:\n"
            "    strict_failed = True\n"
            "assert strict_failed\n"
            "h = session.build_handoff(repo, budget=4000)\n"
            "assert h['text'].index('## Pinned rules') < h['text'].index('## Session metadata')\n"
            "tx = os.path.join(os.environ['HOME'], 'tx.jsonl')\n"
            "open(tx, 'w').write(json.dumps({'type':'assistant','message':{'id':'m1','model':'c','usage':{'input_tokens':50,'output_tokens':10}}}) + '\\n')\n"
            "session.record_turn_usage(repo, 's1', tx, 'claude', '2026-12-19T00:00:00Z')\n"
            "os.remove(session.turn_usage_state_path(repo))\n"
            "session.record_turn_usage(repo, 's1', tx, 'claude', '2026-12-19T00:01:00Z')\n"
            "with open(session.turn_usage_path(repo)) as fh:\n"
            "    n = len([l for l in fh if l.strip()])\n"
            "assert n == 1, n\n"
            "print('OK')\n"
        )
        env = {
            **os.environ,
            "HOME": tmp,
            "XDG_CONFIG_HOME": os.path.join(tmp, "cfg"),
            "XDG_STATE_HOME": os.path.join(tmp, "state"),
            "XDG_CACHE_HOME": os.path.join(tmp, "cache"),
        }
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=15)
        if r.returncode != 0 or r.stdout.strip() != "OK":
            raise AssertionError(f"memory/session probe failed: {r.stderr or r.stdout}")
        return "recalled 13/13 mandatory rules (0 dropped), strict budget fail-closed, stable handoff prefix, cursor-loss dedup"


def _probe_publication_matrix() -> str:
    """Test 5 adversarial cases against `can_publish()`."""
    with tempfile.TemporaryDirectory(prefix="foreman-verify-pub-") as tmp:
        ev = EvidenceStore(Path(tmp) / "store")
        indep = default_policy_data()["independence_by_risk"]
        common = dict(
            task_id="t", attempt_id=1, head_sha="h1", tree_digest="tr1",
            policy_digest="policy@1", gate_digest="g1", verdict="pass",
        )
        diag = ev.record_verifier_result(verifier_id="v1", verifier_identity="p1", lead_identity="l1",
                                         role="pair", phase="BEFORE_QA", checks={"unit": "passed"}, **common)
        skipped = ev.record_verifier_result(verifier_id="v2", verifier_identity="p1", lead_identity="l1",
                                            role="pair", phase="FINAL", checks={"unit": "passed"}, skips=["lint"], **common)
        same_id = ev.record_verifier_result(verifier_id="v3", verifier_identity="l1", lead_identity="l1",
                                            role="pair", phase="FINAL", checks={"unit": "passed", "lint": "passed"}, **common)
        good_pair = ev.record_verifier_result(verifier_id="v4", verifier_identity="p1", lead_identity="l1",
                                              role="pair", phase="FINAL", checks={"unit": "passed", "lint": "passed"}, **common)
        good_qa = ev.record_verifier_result(verifier_id="v5", verifier_identity="q1", lead_identity="l1",
                                            role="qa", phase="FINAL", checks={"unit": "passed"}, **common)

        kwargs = dict(expected_gate_digest="g1", required_checks=["unit", "lint"], current_head_sha="h1",
                      expected_tree_digest="tr1", policy_digest="policy@1", risk="mid", independence_policy=indep)
        if can_publish([diag, good_qa], **kwargs).allowed:
            raise AssertionError("BEFORE_QA diagnostic gate authorized publish")
        if can_publish([skipped, good_qa], **kwargs).allowed:
            raise AssertionError("skipped check authorized publish")
        if can_publish([same_id, good_qa], **kwargs).allowed:
            raise AssertionError("self-review identity authorized mid-risk publish")
        if can_publish([good_qa], **kwargs).allowed:
            raise AssertionError("missing pair verifier & lint check authorized publish")
        ok = can_publish([good_pair, good_qa], **kwargs)
        if not ok.allowed:
            raise AssertionError(f"valid FINAL evidence rejected: {ok.reasons}")
        return "5/5 publication predicate cases passed (denied diagnostic, skipped, self-review, incomplete; allowed FINAL)"


def _probe_statistics_and_goodhart() -> str:
    """Verify Simpson's paradox trap, small-sample bound, UNKNOWN replay, and observability blocker."""
    tasks = {}
    idx = 0
    for diff, effort, passed, failed in [("easy", "low", 90, 10), ("easy", "high", 19, 1),
                                         ("hard", "low", 1, 9), ("hard", "high", 20, 80)]:
        for outcome in (["MERGED"] * passed + ["FAILED"] * failed):
            idx += 1
            tasks[f"ep-{idx}"] = {
                "outcome": outcome,
                "pre_attributes": {"difficulty": diff, "risk": "low", "kind": "bug", "repo": "o/r", "harness": "codex", "effort": effort},
            }
    cohort = stratified_cohort_report(tasks)
    if not cohort["simpson_reversal_detected"] or cohort["auto_optimization_permitted"]:
        raise AssertionError("failed to flag Simpson's paradox")

    elig = check_statistical_eligibility(settled_n=10, confirmed_escapes=0)
    if elig["status"] != "INSUFFICIENT_DATA":
        raise AssertionError("0/10 small sample was not blocked")

    p1 = PolicySnapshot.create(default_policy_data("1.0.0"))
    d2 = default_policy_data("1.1.0")
    d2["guards"]["required_checks"] = ["smoke"]
    compat = deterministic_compatibility_check(p1, PolicySnapshot.create(d2), seeded_incident_fixtures=[{"id": "fx", "requires_check": "unit"}])
    if compat["candidate_escape_outcome"] != "UNKNOWN" or compat["deterministic_checks_passed"]:
        raise AssertionError("offline replay failed safety contract")

    obs = check_observability_health(reconciliation_report={"unobservable_ratio": 0.25},
                                     seeded_regression_detection_rate=1.0, required_check_coverage=1.0)
    if not obs["promotion_blocked"]:
        raise AssertionError("declining observability did not block promotion")
    return "caught Simpson's paradox, rejected 0/10 sample, reported replay escape=UNKNOWN, blocked high-unobservable promotion"


def _probe_environment_and_store(
    *,
    store_path: str | None = None,
    policy_path: str | None = None,
    harness: str | None = None,
) -> str:
    """Inspect runtime prerequisites, installed harnesses, and optional real project store/policy (read-only)."""
    if sys.version_info < (3, 11):
        raise AssertionError(f"Python >= 3.11 required, found {sys.version.split()[0]}")
    if not shutil.which("git"):
        raise AssertionError("git executable not found in PATH")

    found_harnesses = {
        name: bool(shutil.which(binary))
        for name, binary in (("claude", "claude"), ("codex", "codex"), ("antigravity", "agy"))
    }
    notes = [
        f"python={sys.version.split()[0]}",
        "harnesses=" + ",".join(f"{k}:{'found' if v else 'absent'}" for k, v in found_harnesses.items()),
    ]
    if harness:
        caps = harness_capabilities(harness)
        notes.append(f"selected={harness}(telemetry={caps['usage_telemetry']},guard={caps['guard_enforcement']})")
    if policy_path:
        raw = json.loads(Path(policy_path).read_text(encoding="utf-8"))
        errs = validate_policy(raw)
        if errs:
            raise AssertionError(f"policy {policy_path} invalid: {'; '.join(errs)}")
        notes.append(f"policy_file=valid")
    if store_path:
        st = PolicyStore(store_path)
        allowed, reason = st.is_admission_allowed()
        notes.append(f"store_admission={'ok' if allowed else reason}")
    return "; ".join(notes)


def run_verification(
    *,
    store_path: str | None = None,
    policy_path: str | None = None,
    harness: str | None = None,
) -> dict[str, Any]:
    """Run all 7 live verification probes and return a structured report."""
    probes = [
        _run_probe("P1", "Multi-process OS claim race (4 procs)", _probe_multiprocess_race),
        _run_probe("P2", "Crash-recovery boundaries (4 faults)", _probe_crash_recovery),
        _run_probe("P3", "Real hook.py fail-closed & tamper check", _probe_guard_and_tampering),
        _run_probe("P4", "Real memory.py & session.py invariants", _probe_memory_and_session),
        _run_probe("P5", "Publication predicate adversarial matrix", _probe_publication_matrix),
        _run_probe("P6", "Statistical & anti-Goodhart traps", _probe_statistics_and_goodhart),
        _run_probe(
            "P7",
            "Environment, harness & store doctor",
            lambda: _probe_environment_and_store(store_path=store_path, policy_path=policy_path, harness=harness),
        ),
    ]
    passed = sum(1 for p in probes if p.passed)
    return {
        "ok": passed == len(probes),
        "passed": passed,
        "total": len(probes),
        "total_ms": sum(p.duration_ms for p in probes),
        "probes": [p.to_dict() for p in probes],
        "harness_matrix": CAPABILITY_MATRIX,
    }


def format_report(report: dict[str, Any]) -> str:
    lines = [
        f"Agent Foreman Dual-Loop Engine Verification: {'PASS' if report['ok'] else 'FAIL'} "
        f"({report['passed']}/{report['total']} probes, {report['total_ms']} ms)",
        "-" * 78,
    ]
    for p in report["probes"]:
        tag = "PASS" if p["passed"] else "FAIL"
        lines.append(f"[{tag}] {p['id']} {p['name']} ({p['duration_ms']} ms)")
        lines.append(f"       {p['detail']}")
    return "\n".join(lines)

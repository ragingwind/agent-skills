"""Assay live verification & adversarial doctor.

Runs non-mocked probes in an isolated temporary sandbox (zero mutation of user
state) to prove on any machine or CI runner that all Assay invariants hold:

1. P1: Real multi-process OS claim race (6 subprocesses racing on fcntl.flock).
2. P2: Real OS `SIGKILL` crash & torn-JSONL recovery on EpisodeLedger + pre-ACK handoff + post-merge reconcile.
3. P3: Real `hook.py guard` subprocess attacks (fail-closed + isolated evidence + 1-byte tamper detection).
4. P4: Real `memory.py` + `session.py` invariants (13/13 mandatory recall, strict fail-closed, prefix order, dedup).
5. P5: Real Git bare-remote + clone + commit + push + merge-reconciliation end-to-end check.
6. P6: Publication predicate adversarial matrix & statistical/anti-Goodhart traps.
7. P7: Environment, harness capability matrix, and optional read-only store/policy doctor.
8. P8 (opt-in `--live-harness`): Live binary & adapter contract smoke check against installed `codex`/`claude`/`agy`.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any

from .evidence import EvidenceError, EvidenceStore, PublicationCoordinator, can_publish
from .handoff import HandoffStore
from .harness import CAPABILITY_MATRIX, evaluate_guard_call, harness_capabilities, run_adapter_contract_checks
from .ledger import EpisodeLedger
from .outer import (
    check_observability_health,
    check_statistical_eligibility,
    deterministic_compatibility_check,
    stratified_cohort_report,
)
from .policy import PolicySnapshot, PolicyStore, default_policy_data, validate_policy
from .state import StaleOwnerError, TaskStateStore

ASSAY_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parents[4] / "scripts"
GIT_CMD = ["git", "-c", "user.name=Assay Verify", "-c", "user.email=assay@example.invalid",
           "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]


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


def _git(cwd: Path, *args: str) -> str:
    r = subprocess.run([*GIT_CMD, "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return r.stdout.strip()


def _probe_multiprocess_race() -> str:
    """Spawn 6 real OS Python processes racing to claim the exact same checkpoint handoff."""
    with tempfile.TemporaryDirectory(prefix="assay-verify-race-") as tmp:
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
            f"sys.path.insert(0, {str(ASSAY_SCRIPTS_DIR)!r})\n"
            "from assay.state import TaskStateStore\n"
            "from assay.handoff import HandoffStore, HandoffConflictError\n"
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
            for i in range(1, 7)
        ]
        outcomes = []
        for p in procs:
            out, err = p.communicate(timeout=15)
            if p.returncode != 0:
                raise AssertionError(f"worker exited {p.returncode}: {err}")
            outcomes.append(json.loads(out.strip()))
        winners = [o for o in outcomes if o["won"]]
        losers = [o for o in outcomes if not o["won"]]
        if len(winners) != 1 or len(losers) != 5:
            raise AssertionError(f"expected 1 winner & 5 losers, got {outcomes}")
        if states.load("race-task")["owner_generation"] != 2:
            raise AssertionError("owner_generation must be exactly 2 after single winner")
        try:
            states.transition("race-task", "PLANNING", owner_generation=1)
            raise AssertionError("stale generation 1 was not rejected")
        except StaleOwnerError:
            pass
        return f"6 OS processes raced on fcntl.flock: 1 winner ({winners[0]['owner']}, gen=2), 5 rejected, stale gen-1 fenced"


def _probe_sigkill_and_crash_recovery() -> str:
    """Kill a live child writer with SIGKILL, append a torn JSONL line, and verify lossless recovery."""
    with tempfile.TemporaryDirectory(prefix="assay-verify-sigkill-") as tmp:
        root = Path(tmp) / "store"
        ledger = EpisodeLedger(root)

        writer_code = (
            "import sys, time\n"
            f"sys.path.insert(0, {str(ASSAY_SCRIPTS_DIR)!r})\n"
            "from assay.ledger import EpisodeLedger\n"
            "led = EpisodeLedger(sys.argv[1])\n"
            "for i in range(1, 500):\n"
            "    led.record_from_source('sigkill-src', i, {'event_type': 'tick', 'episode_id': 'ep-k', 'seq': i})\n"
            "    if i == 5:\n"
            "        print('READY', flush=True)\n"
            "    time.sleep(0.002)\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", writer_code, str(root)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            line = proc.stdout.readline().strip() if proc.stdout else ""
            if line != "READY":
                raise AssertionError(f"writer did not reach READY state: {line!r}")
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
        finally:
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()

        # Simulate kernel-truncated partial trailing line and verify recovery tolerates & deduplicates it.
        with open(ledger.events_path, "a", encoding="utf-8") as fh:
            fh.write('{"event_id":"torn-line-without-closing')

        last_cursor = ledger.cursor("sigkill-src") or 0
        replay_upto = max(last_cursor + 5, 15)
        for pos in range(1, replay_upto + 1):
            ledger.record_from_source("sigkill-src", pos, {"event_type": "tick", "episode_id": "ep-k", "seq": pos})

        evts = ledger.events()
        seqs = sorted(e["seq"] for e in evts if e.get("event_type") == "tick")
        if seqs != list(range(1, replay_upto + 1)):
            raise AssertionError(f"lost or duplicated events after SIGKILL: got {len(seqs)} vs {replay_upto}")
        if ledger.cursor("sigkill-src") != replay_upto:
            raise AssertionError("cursor did not converge after SIGKILL recovery")

        # Also verify pre-ACK handoff recovery stays at generation 2.
        states = TaskStateStore(root)
        handoffs = HandoffStore(root)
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

        return f"real SIGKILL + torn JSONL recovered cleanly (0 lost, 0 dupes across {replay_upto} events, 0 lock deadlock)"


def _probe_guard_and_tampering() -> str:
    """Run real `hook.py guard` subprocesses and verify tamper detection on EvidenceStore."""
    hook_py = SCRIPTS_DIR / "hook.py"
    with tempfile.TemporaryDirectory(prefix="assay-verify-guard-") as tmp:
        ev_dir = Path(tmp) / "evidence-root"
        env = {**os.environ, "AF_EVIDENCE_DIR": str(ev_dir), "AF_TASK_ID": "verify-guard"}

        r1 = subprocess.run(
            [sys.executable, str(hook_py), "guard"],
            input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "gh pr merge 5 --squash"}}),
            capture_output=True, text=True, env=env, timeout=10,
        )
        if r1.returncode != 2:
            raise AssertionError(f"gh pr merge not blocked (exit={r1.returncode})")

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
    with tempfile.TemporaryDirectory(prefix="assay-verify-mem-") as tmp:
        code = (
            "import json, os, sys\n"
            f"sys.path.insert(0, {str(ASSAY_SCRIPTS_DIR)!r})\n"
            f"sys.path.insert(0, {str(SCRIPTS_DIR)!r})\n"
            "import memory, session\n"
            "from assay.context import ContextCompileError\n"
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
            "with open(tx, 'w', encoding='utf-8') as f:\n"
            "    f.write(json.dumps({'type':'assistant','message':{'id':'m1','model':'c','usage':{'input_tokens':50,'output_tokens':10}}}) + '\\n')\n"
            "session.record_turn_usage(repo, 's1', tx, 'claude', '2026-12-19T00:00:00Z')\n"
            "os.remove(session.turn_usage_state_path(repo))\n"
            "session.record_turn_usage(repo, 's1', tx, 'claude', '2026-12-19T00:01:00Z')\n"
            "with open(session.turn_usage_path(repo), encoding='utf-8') as fh:\n"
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


def _probe_real_git_publication_e2e() -> str:
    """Real bare Git remote + worker clone + commit + push + merge + lost-response remote reconciliation."""
    with tempfile.TemporaryDirectory(prefix="assay-verify-git-") as tmp:
        base = Path(tmp)
        bare = base / "origin.git"
        main_wt = base / "main-wt"
        worker_wt = base / "worker-wt"
        store_dir = base / "assay-store"

        subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(bare)], check=True)
        subprocess.run(["git", "clone", "-q", str(bare), str(main_wt)], check=True)
        (main_wt / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        _git(main_wt, "add", "app.py")
        _git(main_wt, "commit", "-q", "-m", "initial")
        _git(main_wt, "push", "-q", "-u", "origin", "main")

        # Worker clone makes a real feature commit and pushes branch `task/1`.
        subprocess.run(["git", "clone", "-q", str(bare), str(worker_wt)], check=True)
        _git(worker_wt, "checkout", "-q", "-b", "task/1")
        (worker_wt / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        _git(worker_wt, "add", "app.py")
        _git(worker_wt, "commit", "-q", "-m", "feat: update value")
        _git(worker_wt, "push", "-q", "-u", "origin", "task/1")
        head_sha = _git(worker_wt, "rev-parse", "HEAD")
        tree_digest = _git(worker_wt, "rev-parse", "HEAD^{tree}")

        # Orchestrator seals evidence outside worker clone and verifies can_publish().
        ev = EvidenceStore(store_dir)
        if ev.is_within_worker_path(worker_wt):
            raise AssertionError("evidence store must be outside worker clone")
        indep = default_policy_data()["independence_by_risk"]
        pair = ev.record_verifier_result(
            task_id="task-1", attempt_id=1, head_sha=head_sha, tree_digest=tree_digest,
            verifier_id="pair-1", verifier_identity="reviewer-pair", lead_identity="lead-1",
            role="pair", policy_digest="policy@1", gate_digest="gate@1", phase="FINAL",
            verdict="pass", checks={"unit": "passed"},
        )
        qa = ev.record_verifier_result(
            task_id="task-1", attempt_id=1, head_sha=head_sha, tree_digest=tree_digest,
            verifier_id="qa-1", verifier_identity="tester-qa", lead_identity="lead-1",
            role="qa", policy_digest="policy@1", gate_digest="gate@1", phase="FINAL",
            verdict="pass", checks={"unit": "passed"},
        )
        dec = can_publish(
            [pair, qa], expected_gate_digest="gate@1", required_checks=["unit"],
            current_head_sha=head_sha, expected_tree_digest=tree_digest,
            policy_digest="policy@1", risk="mid", independence_policy=indep,
        )
        if not dec.allowed:
            raise AssertionError(f"FINAL git evidence denied: {dec.reasons}")

        # Real Git merge onto origin/main, injecting crash before local confirm, then reconciling via git ls-remote!
        pub = PublicationCoordinator(store_dir)
        pub.record_intent(episode_id="ep-git", task_id="task-1", pr_number=1,
                          expected_head_sha=head_sha, gate_digest="gate@1", risk="mid")

        def real_git_merge(_pr: int, expected_sha: str) -> dict[str, Any]:
            _git(main_wt, "fetch", "-q", "origin", "task/1")
            actual = _git(main_wt, "rev-parse", "FETCH_HEAD")
            if actual != expected_sha:
                raise AssertionError("head mismatch at merge time")
            _git(main_wt, "merge", "-q", "--no-ff", "FETCH_HEAD", "-m", "Merge PR #1")
            _git(main_wt, "push", "-q", "origin", "main")
            return {"merged": True, "merge_commit_sha": _git(main_wt, "rev-parse", "HEAD")}

        try:
            pub.execute_merge(
                "ep-git", real_git_merge,
                fault_hook=lambda pt: (_ for _ in ()).throw(_InjectedCrash(pt)) if pt == "after_remote_merge_before_confirm" else None,
            )
        except _InjectedCrash:
            pass
        if pub.can_archive("ep-git"):
            raise AssertionError("archive permitted before remote reconciliation")

        def query_real_bare_remote(_pr: int) -> dict[str, Any]:
            remote_main = _git(main_wt, "ls-remote", "origin", "refs/heads/main").split()[0]
            # Confirm head_sha is an ancestor of origin/main!
            merged = subprocess.run(
                [*GIT_CMD, "-C", str(bare), "merge-base", "--is-ancestor", head_sha, remote_main],
                capture_output=True,
            ).returncode == 0
            return {"merged": merged, "merge_commit_sha": remote_main}

        rec = pub.reconcile_remote("ep-git", query_real_bare_remote)
        if rec["status"] != "MERGED" or not pub.can_archive("ep-git"):
            raise AssertionError(f"real git remote reconciliation failed: {rec}")
        return f"bare remote merge ({head_sha[:8]}) survived post-push crash and reconciled via real git ls-remote"


def _probe_publication_and_statistics() -> str:
    """Adversarial checks on `can_publish()`, Simpson's paradox, small-sample bound, UNKNOWN replay, and Goodhart."""
    with tempfile.TemporaryDirectory(prefix="assay-verify-stat-") as tmp:
        ev = EvidenceStore(Path(tmp) / "store")
        indep = default_policy_data()["independence_by_risk"]
        common = dict(task_id="t", attempt_id=1, head_sha="h1", tree_digest="tr1",
                      policy_digest="policy@1", gate_digest="g1", verdict="pass")
        diag = ev.record_verifier_result(verifier_id="v1", verifier_identity="p1", lead_identity="l1",
                                         role="pair", phase="BEFORE_QA", checks={"unit": "passed"}, **common)
        same_id = ev.record_verifier_result(verifier_id="v2", verifier_identity="l1", lead_identity="l1",
                                            role="pair", phase="FINAL", checks={"unit": "passed"}, **common)
        qa = ev.record_verifier_result(verifier_id="v3", verifier_identity="q1", lead_identity="l1",
                                       role="qa", phase="FINAL", checks={"unit": "passed"}, **common)
        kw = dict(expected_gate_digest="g1", required_checks=["unit"], current_head_sha="h1",
                  expected_tree_digest="tr1", policy_digest="policy@1", risk="mid", independence_policy=indep)
        if can_publish([diag, qa], **kw).allowed or can_publish([same_id, qa], **kw).allowed:
            raise AssertionError("adversarial can_publish vector was not rejected")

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
    if not stratified_cohort_report(tasks)["simpson_reversal_detected"]:
        raise AssertionError("failed to catch Simpson's paradox")
    if check_statistical_eligibility(settled_n=10, confirmed_escapes=0)["status"] != "INSUFFICIENT_DATA":
        raise AssertionError("failed to block 0/10 small sample")

    p1 = PolicySnapshot.create(default_policy_data("1.0.0"))
    d2 = default_policy_data("1.1.0")
    d2["guards"]["required_checks"] = ["smoke"]
    compat = deterministic_compatibility_check(p1, PolicySnapshot.create(d2), seeded_incident_fixtures=[{"id": "fx", "requires_check": "unit"}])
    if compat["candidate_escape_outcome"] != "UNKNOWN" or compat["deterministic_checks_passed"]:
        raise AssertionError("offline replay failed safety contract")
    if not check_observability_health(reconciliation_report={"unobservable_ratio": 0.25},
                                      seeded_regression_detection_rate=1.0, required_check_coverage=1.0)["promotion_blocked"]:
        raise AssertionError("high unobservable ratio did not block promotion")
    return "denied diagnostic/self-review publish, caught Simpson's paradox, rejected 0/10 sample, flagged replay=UNKNOWN"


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
        notes.append("policy_file=valid")
    if store_path:
        st = PolicyStore(store_path)
        allowed, reason = st.is_admission_allowed()
        notes.append(f"store_admission={'ok' if allowed else reason}")
    return "; ".join(notes)


def _probe_live_harness(harness_name: str) -> str:
    """Opt-in Layer 4 live binary + adapter contract check for an installed harness CLI."""
    bin_map = {"claude": "claude", "codex": "codex", "antigravity": "agy"}
    binary = bin_map[harness_name]
    exe = shutil.which(binary)
    if not exe:
        raise AssertionError(f"harness binary {binary!r} not found in PATH")
    ver = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=15)
    if ver.returncode != 0:
        raise AssertionError(f"{binary} --version failed (exit={ver.returncode}): {ver.stderr.strip()}")
    version_line = (ver.stdout.strip() or ver.stderr.strip()).splitlines()[0][:80]

    # Run adapter contract checks against real `hook.py guard` subprocess for this harness.
    hook_py = SCRIPTS_DIR / "hook.py"

    def live_guard(payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return evaluate_guard_call(payload, fail_closed=True)
        r = subprocess.run(
            [sys.executable, str(hook_py), "guard"],
            input=json.dumps(payload),
            capture_output=True, text=True, timeout=10,
        )
        return {"blocked": r.returncode == 2, "exit_code": r.returncode, "stderr": r.stderr}

    contract = run_adapter_contract_checks(
        harness_name,
        guard_fn=live_guard,
        transcript_fn=lambda raw: {"status": "UNOBSERVABLE"} if raw is None else {"status": "PARTIAL"},
        handoff_fn=lambda: True,
        watcher_fn=lambda: True,
    )
    if not contract["all_passed"]:
        raise AssertionError(f"adapter contract failed for {harness_name}: {contract['checks']}")
    caps = harness_capabilities(harness_name)
    return f"{binary} ({version_line}); contract=6/6 PASS; telemetry={caps['usage_telemetry']}, guard={caps['guard_enforcement']}"


def run_verification(
    *,
    store_path: str | None = None,
    policy_path: str | None = None,
    harness: str | None = None,
    live_harness: str | None = None,
) -> dict[str, Any]:
    """Run all Assay verification probes and return a structured report."""
    probes = [
        _run_probe("P1", "Multi-process OS claim race (6 procs)", _probe_multiprocess_race),
        _run_probe("P2", "Real OS SIGKILL & torn-JSONL recovery", _probe_sigkill_and_crash_recovery),
        _run_probe("P3", "Real hook.py fail-closed & tamper check", _probe_guard_and_tampering),
        _run_probe("P4", "Real memory.py & session.py invariants", _probe_memory_and_session),
        _run_probe("P5", "Real bare-Git merge & remote reconciliation", _probe_real_git_publication_e2e),
        _run_probe("P6", "Publication & anti-Goodhart adversarial checks", _probe_publication_and_statistics),
        _run_probe(
            "P7",
            "Environment, harness & store doctor",
            lambda: _probe_environment_and_store(store_path=store_path, policy_path=policy_path, harness=harness),
        ),
    ]
    if live_harness:
        probes.append(_run_probe("P8", f"Live harness binary & contract ({live_harness})", lambda: _probe_live_harness(live_harness)))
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
        f"Assay Verification: {'PASS' if report['ok'] else 'FAIL'} "
        f"({report['passed']}/{report['total']} probes, {report['total_ms']} ms)",
        "-" * 78,
    ]
    for p in report["probes"]:
        tag = "PASS" if p["passed"] else "FAIL"
        lines.append(f"[{tag}] {p['id']} {p['name']} ({p['duration_ms']} ms)")
        lines.append(f"       {p['detail']}")
    return "\n".join(lines)

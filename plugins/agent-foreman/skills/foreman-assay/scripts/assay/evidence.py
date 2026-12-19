"""Orchestrator-owned evidence, authenticated approvals, finding lifecycle, and publication control.

Enforces:
- Strict separation between worker-writable submissions and orchestrator-owned
  evidence bound to (task_id, attempt_id, head_sha, tree_digest, verifier_id, policy_digest) (F1, F23).
- Authenticated, input-bound human approvals invalidated if any bound field changes (F2).
- Single orchestrator-only `can_publish()` predicate refusing diagnostic/skipped/incomplete
  gate results and enforcing risk-based verifier independence (F3, F30).
- Persistent `finding_uid` lifecycle requiring explicit resolution/retention across heads (F7).
- 5-type gate failure classification with bounded exponential backoff (F8).
- Conservative rebase / patch-id scope guard requiring integration checks on base change (F9).
- Split publication intent -> remote state reconciliation -> confirmed merge before archive (F10).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable

from .policy import atomic_write_json, canonical_json, file_lock, utc_now

APPROVAL_OUTCOMES = frozenset({"approve", "reject", "revise", "abandon"})
FINDING_DISPOSITIONS = frozenset({"resolved", "retained", "reopened", "related_to"})
GATE_PHASES = frozenset({"FINAL", "DIAGNOSTIC", "BEFORE_READY", "BEFORE_QA"})


class EvidenceError(ValueError):
    """Raised when evidence, approval, or publication invariants fail."""


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _append_jsonl_safe(path: Path, row: dict[str, Any]) -> None:
    """Append one canonical JSON line, terminating any prior SIGKILL-torn trailing line first."""
    needs_newline = False
    if path.is_file() and path.stat().st_size > 0:
        with open(path, "rb") as check_fh:
            check_fh.seek(-1, os.SEEK_END)
            needs_newline = check_fh.read(1) != b"\n"
    with open(path, "a", encoding="utf-8") as handle:
        if needs_newline:
            handle.write("\n")
        handle.write(canonical_json(row) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _digest_record(payload: dict[str, Any]) -> str:
    body = {k: v for k, v in payload.items() if k != "record_digest"}
    return "evd-" + hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()[:16]


class EvidenceStore:
    """Orchestrator-owned evidence store kept outside worker write authority (F1)."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.evidence_dir = self.root / "evidence"
        self.lock_path = self.evidence_dir / ".evidence.lock"

    def _task_dir(self, task_id: str) -> Path:
        safe = task_id.replace("/", "_")
        return self.evidence_dir / safe

    def _records_path(self, task_id: str) -> Path:
        return self._task_dir(task_id) / "records.jsonl"

    def ensure_isolated_dir(self, task_id: str) -> Path:
        d = self._task_dir(task_id)
        d.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.evidence_dir, 0o700)
            os.chmod(d, 0o700)
        except OSError:
            pass
        return d

    def is_within_worker_path(self, worker_dir: str | Path) -> bool:
        """Verify orchestrator evidence store does not reside inside a worker-writable path (F1)."""
        ev = self.evidence_dir.resolve()
        wk = Path(worker_dir).resolve()
        try:
            ev.relative_to(wk)
            return True
        except ValueError:
            return False

    def record_verifier_result(
        self,
        *,
        task_id: str,
        attempt_id: int,
        head_sha: str,
        tree_digest: str,
        verifier_id: str,
        verifier_identity: str,
        role: str,
        policy_digest: str,
        gate_digest: str,
        phase: str,
        verdict: str,
        checks: dict[str, str],
        skips: list[str] | None = None,
        findings: list[dict[str, Any]] | None = None,
        lead_identity: str | None = None,
        source: str = "orchestrator",
    ) -> dict[str, Any]:
        """Capture and integrity-seal a verifier result directly from the orchestrator."""
        if source != "orchestrator":
            raise EvidenceError("worker submissions cannot be stored directly as trusted evidence")
        if phase not in GATE_PHASES:
            raise EvidenceError(f"invalid gate phase: {phase}")
        rec = {
            "task_id": task_id,
            "attempt_id": int(attempt_id),
            "head_sha": head_sha,
            "tree_digest": tree_digest,
            "verifier_id": verifier_id,
            "verifier_identity": verifier_identity,
            "lead_identity": lead_identity,
            "role": role,
            "policy_digest": policy_digest,
            "gate_digest": gate_digest,
            "phase": phase,
            "verdict": verdict,
            "checks": dict(checks),
            "skips": list(skips or []),
            "findings": list(findings or []),
            "source": "orchestrator",
            "captured_at": utc_now(),
        }
        rec["record_digest"] = _digest_record(rec)
        with file_lock(self.lock_path):
            self.ensure_isolated_dir(task_id)
            _append_jsonl_safe(self._records_path(task_id), rec)
        return rec

    def record_guard_block(
        self,
        *,
        task_id: str,
        pattern: str,
        command: str,
        reason: str,
        tool: str = "",
        agent: str = "",
    ) -> dict[str, Any]:
        """Persist a BLOCKED_GUARD record independently of worker AF_STATUS_FILE (F4)."""
        rec = {
            "event": "blocked_guard",
            "task_id": task_id,
            "pattern": pattern,
            "command": command[:200],
            "reason": reason,
            "tool": tool,
            "agent": agent,
            "source": "orchestrator",
            "captured_at": utc_now(),
        }
        rec["record_digest"] = _digest_record(rec)
        with file_lock(self.lock_path):
            self.ensure_isolated_dir(task_id)
            _append_jsonl_safe(self._records_path(task_id), rec)
        return rec

    def load_records(self, task_id: str) -> list[dict[str, Any]]:
        path = self._records_path(task_id)
        if not path.is_file():
            return []
        verified: list[dict[str, Any]] = []
        with file_lock(self.lock_path):
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec.get("record_digest") != _digest_record(rec):
                    raise EvidenceError(f"tampered evidence record detected for {task_id}")
                verified.append(rec)
        return verified


class ApprovalStore:
    """Orchestrator-controlled authenticated approval channel bound to exact inputs (F2)."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.approvals_dir = self.root / "approvals"
        self.lock_path = self.approvals_dir / ".approvals.lock"

    def _path(self, task_id: str) -> Path:
        safe = task_id.replace("/", "_")
        return self.approvals_dir / f"{safe}.jsonl"

    @staticmethod
    def _binding_digest(rec: dict[str, Any]) -> str:
        bound = {
            "action": rec["action"],
            "task_id": rec["task_id"],
            "head_sha": rec["head_sha"],
            "policy_digest": rec["policy_digest"],
            "outcome": rec["outcome"],
            "actor": rec["actor"],
            "channel": rec["channel"],
            "issued_at": rec["issued_at"],
            "expires_at": rec["expires_at"],
        }
        return "apr-" + hashlib.sha256(canonical_json(bound).encode("utf-8")).hexdigest()[:16]

    def record(
        self,
        *,
        action: str,
        task_id: str,
        head_sha: str,
        policy_digest: str,
        outcome: str,
        actor: str,
        channel: str = "cli-authenticated",
        ttl_seconds: int = 86400,
        note: str = "",
    ) -> dict[str, Any]:
        if outcome not in APPROVAL_OUTCOMES:
            raise EvidenceError(f"invalid approval outcome: {outcome}")
        if not actor.strip():
            raise EvidenceError("approval actor must be non-empty")
        now = datetime.now(timezone.utc)
        rec = {
            "action": action,
            "task_id": task_id,
            "head_sha": head_sha,
            "policy_digest": policy_digest,
            "outcome": outcome,
            "actor": actor,
            "channel": channel,
            "note": note,
            "issued_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "expires_at": (now + timedelta(seconds=int(ttl_seconds))).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        rec["approval_id"] = self._binding_digest(rec)
        with file_lock(self.lock_path):
            self.approvals_dir.mkdir(parents=True, exist_ok=True)
            _append_jsonl_safe(self._path(task_id), rec)
        return rec

    def verify(
        self,
        approval_id: str,
        *,
        action: str,
        task_id: str,
        head_sha: str,
        policy_digest: str,
        now: str | None = None,
    ) -> tuple[bool, str]:
        """Verify an approval against every bound input and expiration (F2)."""
        path = self._path(task_id)
        if not path.is_file():
            return False, "no approval records for task"
        current_dt = _parse_iso(now) if now else datetime.now(timezone.utc)
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get("approval_id") != approval_id:
                continue
            if self._binding_digest(rec) != approval_id:
                return False, "approval integrity check failed"
            if rec["outcome"] != "approve":
                return False, f"approval outcome is {rec['outcome']}, not approve"
            if rec["action"] != action:
                return False, f"approval action mismatch ({rec['action']} != {action})"
            if rec["head_sha"] != head_sha:
                return False, "approval invalidated: head_sha changed"
            if rec["policy_digest"] != policy_digest:
                return False, "approval invalidated: policy_digest changed"
            if current_dt > _parse_iso(rec["expires_at"]):
                return False, "approval expired"
            return True, "ok"
        return False, f"approval_id not found: {approval_id}"


class FindingTracker:
    """Persistent finding identity & recurrence tracker across heads and roles (F7)."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.findings_dir = self.root / "findings"
        self.lock_path = self.findings_dir / ".findings.lock"

    def _path(self, task_id: str) -> Path:
        safe = task_id.replace("/", "_")
        return self.findings_dir / f"{safe}.json"

    def _load_unlocked(self, task_id: str) -> dict[str, Any]:
        path = self._path(task_id)
        if not path.is_file():
            return {"task_id": task_id, "findings": {}}
        return json.loads(path.read_text(encoding="utf-8"))

    def register(
        self,
        task_id: str,
        *,
        role: str,
        head_sha: str,
        summary: str,
        severity: str = "must-fix",
        location: str = "",
    ) -> dict[str, Any]:
        with file_lock(self.lock_path):
            doc = self._load_unlocked(task_id)
            seed = f"{task_id}:{len(doc['findings']) + 1}:{summary}:{location}:{utc_now()}"
            uid = "FND-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
            entry = {
                "finding_uid": uid,
                "first_role": role,
                "summary": summary,
                "severity": severity,
                "location": location,
                "status": "open",
                "heads_observed": [head_sha],
                "related_to": [],
                "history": [{"at": utc_now(), "event": "opened", "role": role, "head_sha": head_sha}],
            }
            doc["findings"][uid] = entry
            atomic_write_json(self._path(task_id), doc)
            return entry

    def apply_review_round(
        self,
        task_id: str,
        *,
        role: str,
        head_sha: str,
        dispositions: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        """Require explicit disposition for every currently open finding_uid (F7)."""
        with file_lock(self.lock_path):
            doc = self._load_unlocked(task_id)
            open_uids = {uid for uid, f in doc["findings"].items() if f["status"] in ("open", "reopened")}
            missing = sorted(open_uids - set(dispositions))
            if missing:
                raise EvidenceError(f"review round missing explicit dispositions for open findings: {', '.join(missing)}")

            needs_root_cause: list[str] = []
            escalate_human: list[str] = []
            for uid, spec in dispositions.items():
                if uid not in doc["findings"]:
                    raise EvidenceError(f"unknown finding_uid: {uid}")
                disp = spec.get("disposition")
                if disp not in FINDING_DISPOSITIONS:
                    raise EvidenceError(f"invalid disposition {disp!r} for {uid}")
                entry = doc["findings"][uid]
                if disp == "resolved":
                    entry["status"] = "resolved"
                elif disp in ("retained", "reopened"):
                    entry["status"] = "reopened" if disp == "reopened" else "open"
                    if head_sha not in entry["heads_observed"]:
                        entry["heads_observed"].append(head_sha)
                elif disp == "related_to":
                    target = spec.get("target_uid")
                    if not target or target not in doc["findings"]:
                        raise EvidenceError(f"related_to requires valid target_uid for {uid}")
                    if target not in entry["related_to"]:
                        entry["related_to"].append(target)
                entry["history"].append(
                    {"at": utc_now(), "disposition": disp, "role": role, "head_sha": head_sha, "note": spec.get("note", "")}
                )
                count = len(entry["heads_observed"])
                if entry["status"] != "resolved":
                    if count >= 3:
                        escalate_human.append(uid)
                    elif count >= 2:
                        needs_root_cause.append(uid)

            atomic_write_json(self._path(task_id), doc)
            return {
                "needs_root_cause_and_test": sorted(needs_root_cause),
                "escalate_to_human": sorted(escalate_human),
                "open_findings": sorted(
                    uid for uid, f in doc["findings"].items() if f["status"] in ("open", "reopened")
                ),
            }

    def load(self, task_id: str) -> dict[str, Any]:
        with file_lock(self.lock_path):
            return self._load_unlocked(task_id)


def evaluate_rebase_reuse(
    *,
    patch_id_same: bool,
    base_changed: bool,
    dependency_impact_unknown: bool = True,
    shared_config_changed: bool = False,
) -> dict[str, bool]:
    """Patch equivalence allows narrow review reuse only; base change requires integration checks (F9)."""
    require_integration = bool(base_changed)
    require_qa = (not patch_id_same) or (
        base_changed and (dependency_impact_unknown or shared_config_changed)
    )
    return {
        "reuse_narrow_review": bool(patch_id_same),
        "require_integration_checks": require_integration,
        "require_qa_rerun": require_qa,
    }


def classify_gate_failure(
    failure_kind: str,
    *,
    retry_count: int = 0,
    max_retries: int = 5,
    base_backoff_sec: int = 30,
    max_backoff_sec: int = 600,
) -> dict[str, Any]:
    """Map gate failures to typed outgoing transitions with bounded backoff (F8)."""
    if failure_kind in ("pending_ci", "github_api_unavailable", "transient_infra"):
        if retry_count >= max_retries:
            return {
                "action": "BLOCKED_INFRA",
                "next_state": "BLOCKED_INFRA",
                "retryable": False,
                "backoff_sec": None,
                "charge_budget": None,
            }
        delay = min(base_backoff_sec * (2**retry_count), max_backoff_sec)
        next_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "action": "RETRY_BACKOFF",
            "next_state": "VERIFYING",
            "retryable": True,
            "backoff_sec": delay,
            "next_retry_at": next_at,
            "charge_budget": None,
        }
    if failure_kind == "stale_base":
        return {
            "action": "REBASE_AND_REVERIFY",
            "next_state": "VERIFYING",
            "retryable": True,
            "charge_budget": "verification_attempt",
        }
    if failure_kind in ("mandatory_test_failed", "product_defect"):
        return {
            "action": "REBUILD",
            "next_state": "RUNNING",
            "retryable": True,
            "charge_budget": "product_revision",
        }
    if failure_kind == "scenario_mismatch":
        return {
            "action": "REVERIFY",
            "next_state": "VERIFYING",
            "retryable": True,
            "charge_budget": "verification_attempt",
        }
    if failure_kind in ("weakened_test", "unresolved_incident", "policy_violation", "cap_reached"):
        return {
            "action": "WAITING_HUMAN",
            "next_state": "WAITING_HUMAN",
            "retryable": False,
            "charge_budget": None,
        }
    return {
        "action": "WAITING_HUMAN",
        "next_state": "WAITING_HUMAN",
        "retryable": False,
        "reason": f"unclassified gate failure: {failure_kind}",
        "charge_budget": None,
    }


@dataclass(frozen=True)
class PublishDecision:
    allowed: bool
    reasons: list[str]
    checked_at: str


def can_publish(
    evidence_records: list[dict[str, Any]],
    *,
    expected_gate_digest: str,
    required_checks: list[str],
    current_head_sha: str,
    expected_tree_digest: str,
    policy_digest: str,
    risk: str,
    independence_policy: dict[str, Any],
    unresolved_incidents: int = 0,
    weakened_tests: bool = False,
    independence_exception_approved: bool = False,
) -> PublishDecision:
    """Single orchestrator-only publication predicate (F1, F3, F23, F30)."""
    reasons: list[str] = []
    if not evidence_records:
        return PublishDecision(False, ["no orchestrator-owned evidence records"], utc_now())

    # Filter strictly to trusted, FINAL-phase records matching current head, tree, gate, and policy.
    final_records: list[dict[str, Any]] = []
    for rec in evidence_records:
        if rec.get("source") != "orchestrator":
            continue
        if rec.get("phase") != "FINAL":
            continue
        if rec.get("head_sha") != current_head_sha:
            continue
        if rec.get("tree_digest") != expected_tree_digest:
            continue
        if rec.get("policy_digest") != policy_digest:
            continue
        if rec.get("gate_digest") != expected_gate_digest:
            continue
        if rec.get("skips"):
            reasons.append(f"unauthorized skipped checks in verifier {rec.get('verifier_id')}: {rec['skips']}")
            continue
        final_records.append(rec)

    if not final_records:
        reasons.append(
            "no FINAL orchestrator evidence matching current head_sha, tree_digest, policy_digest, and gate_digest"
        )
        return PublishDecision(False, reasons, utc_now())

    # Explicit required CI/check IDs must all appear and pass (F3).
    passed_checks: set[str] = set()
    for rec in final_records:
        for cid, status in (rec.get("checks") or {}).items():
            if status == "passed":
                passed_checks.add(cid)
    missing_checks = [c for c in required_checks if c not in passed_checks]
    if missing_checks:
        reasons.append(f"missing or non-passing required checks: {', '.join(missing_checks)}")

    # Verifier roles & independence by risk (F30).
    risk_spec = independence_policy.get(risk, {})
    req_roles = list(risk_spec.get("required_verifiers", []))
    require_distinct = bool(risk_spec.get("require_distinct_identity", False))
    passing_by_role: dict[str, list[dict[str, Any]]] = {}
    for rec in final_records:
        if rec.get("verdict") == "pass":
            passing_by_role.setdefault(rec.get("role", ""), []).append(rec)

    for role in req_roles:
        recs = passing_by_role.get(role, [])
        if not recs:
            reasons.append(f"missing passing FINAL evidence for required verifier role: {role}")
            continue
        if require_distinct:
            has_distinct = any(
                r.get("verifier_identity") and r.get("verifier_identity") != r.get("lead_identity")
                for r in recs
            )
            if not has_distinct and not independence_exception_approved:
                reasons.append(
                    f"verifier role {role} lacks distinct execution identity from lead (risk={risk})"
                )

    if unresolved_incidents > 0:
        reasons.append(f"{unresolved_incidents} unresolved incident(s) block publication")
    if weakened_tests:
        reasons.append("weakened-test warning requires human resolution")

    return PublishDecision(allowed=not reasons, reasons=reasons, checked_at=utc_now())


class PublicationCoordinator:
    """Split publication intent, remote merge reconciliation, and archive authorization (F10)."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.pub_dir = self.root / "publications"
        self.lock_path = self.pub_dir / ".pub.lock"

    def _path(self, episode_id: str) -> Path:
        safe = episode_id.replace("/", "_")
        return self.pub_dir / f"{safe}.json"

    def record_intent(
        self,
        *,
        episode_id: str,
        task_id: str,
        pr_number: int,
        expected_head_sha: str,
        gate_digest: str,
        risk: str,
        fault_hook: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Persist publication intent BEFORE attempting remote merge (F10)."""
        with file_lock(self.lock_path):
            path = self._path(episode_id)
            if path.is_file():
                existing = json.loads(path.read_text(encoding="utf-8"))
                if existing.get("status") == "MERGED":
                    return existing
            rec = {
                "episode_id": episode_id,
                "task_id": task_id,
                "pr_number": int(pr_number),
                "expected_head_sha": expected_head_sha,
                "gate_digest": gate_digest,
                "risk": risk,
                "status": "WAITING_HUMAN_MERGE" if risk == "high" else "INTENT_RECORDED",
                "merge_commit_sha": None,
                "recorded_at": utc_now(),
                "confirmed_at": None,
            }
            atomic_write_json(path, rec)
            if fault_hook:
                fault_hook("after_intent_recorded")
            return rec

    def execute_merge(
        self,
        episode_id: str,
        merge_fn: Callable[[int, str], dict[str, Any]],
        *,
        fault_hook: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Execute remote merge guarded by expected_head_sha and idempotent against prior confirmation."""
        with file_lock(self.lock_path):
            path = self._path(episode_id)
            if not path.is_file():
                raise EvidenceError(f"publication intent missing for {episode_id}")
            rec = json.loads(path.read_text(encoding="utf-8"))
            if rec["status"] == "MERGED":
                return rec
            if rec["risk"] == "high":
                raise EvidenceError("high-risk tasks remain in WAITING_HUMAN_MERGE; automated merge forbidden")
            if fault_hook:
                fault_hook("before_remote_merge")
            result = merge_fn(rec["pr_number"], rec["expected_head_sha"])
            if fault_hook:
                fault_hook("after_remote_merge_before_confirm")
            if result.get("merged"):
                rec["status"] = "MERGED"
                rec["merge_commit_sha"] = result.get("merge_commit_sha")
                rec["confirmed_at"] = utc_now()
                atomic_write_json(path, rec)
            return rec

    def reconcile_remote(
        self,
        episode_id: str,
        remote_query_fn: Callable[[int], dict[str, Any]],
    ) -> dict[str, Any]:
        """Reconcile authoritative remote PR state on recovery (never guess locally) (F10)."""
        with file_lock(self.lock_path):
            path = self._path(episode_id)
            if not path.is_file():
                raise EvidenceError(f"publication intent missing for {episode_id}")
            rec = json.loads(path.read_text(encoding="utf-8"))
            remote = remote_query_fn(rec["pr_number"])
            if remote.get("merged"):
                rec["status"] = "MERGED"
                rec["merge_commit_sha"] = remote.get("merge_commit_sha")
                rec["confirmed_at"] = rec.get("confirmed_at") or utc_now()
            elif remote.get("closed"):
                rec["status"] = "CLOSED_UNMERGED"
            atomic_write_json(path, rec)
            return rec

    def can_archive(self, episode_id: str) -> bool:
        """Archive is permitted ONLY after authoritative remote MERGED confirmation (F10)."""
        path = self._path(episode_id)
        if not path.is_file():
            return False
        rec = json.loads(path.read_text(encoding="utf-8"))
        return rec.get("status") == "MERGED" and bool(rec.get("confirmed_at"))

"""Single authoritative 12-state durable FSM with fencing, finite budgets, and bounded splits.

Enforces:
- 12 explicit durable states instead of an overloaded `stop` target (F5).
- Mandatory interruption metadata (reason, allowed next states, authorized resolver,
  required evidence) on every blocking state (F5).
- Monotonic (owner_generation, attempt_id) fencing rejecting stale owners/attempts (F5, F14).
- Independent finite budgets (review_rounds, verification_attempts, product_revisions)
  preserved across rotation, replanning, and worker replacement (F6).
- Bounded automatic splitting preserving parent risk & acceptance criteria, with
  actual-diff risk reclassification before final verification (F11).
- Explicit stall cause classification separating worker/infra delays from orchestrator
  failure (F28).
- Emergency hold transition without mutating an active task's pinned policy (F31).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
import json

from .policy import atomic_write_json, file_lock, utc_now

STATES = frozenset(
    {
        "ADMITTED",
        "PLANNING",
        "WAITING_HUMAN",
        "RUNNING",
        "VERIFYING",
        "READY_TO_MERGE",
        "WAITING_HUMAN_MERGE",
        "MERGED",
        "BLOCKED_INFRA",
        "BLOCKED_GUARD",
        "FAILED",
        "CANCELLED",
    }
)

INTERRUPTION_STATES = frozenset(
    {"WAITING_HUMAN", "BLOCKED_INFRA", "BLOCKED_GUARD", "WAITING_HUMAN_MERGE"}
)

TERMINAL_STATES = frozenset({"MERGED", "FAILED", "CANCELLED"})

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "ADMITTED": frozenset({"PLANNING", "WAITING_HUMAN", "CANCELLED"}),
    "PLANNING": frozenset({"RUNNING", "WAITING_HUMAN", "CANCELLED"}),
    "WAITING_HUMAN": frozenset({"PLANNING", "RUNNING", "VERIFYING", "CANCELLED", "FAILED"}),
    "RUNNING": frozenset({"VERIFYING", "BLOCKED_GUARD", "BLOCKED_INFRA", "WAITING_HUMAN", "CANCELLED"}),
    "VERIFYING": frozenset(
        {
            "RUNNING",
            "VERIFYING",
            "READY_TO_MERGE",
            "WAITING_HUMAN_MERGE",
            "BLOCKED_INFRA",
            "WAITING_HUMAN",
            "CANCELLED",
        }
    ),
    "READY_TO_MERGE": frozenset({"MERGED", "VERIFYING", "BLOCKED_INFRA", "WAITING_HUMAN"}),
    "WAITING_HUMAN_MERGE": frozenset({"MERGED", "CANCELLED", "VERIFYING"}),
    "BLOCKED_INFRA": frozenset({"RUNNING", "VERIFYING", "READY_TO_MERGE", "FAILED", "CANCELLED"}),
    "BLOCKED_GUARD": frozenset({"RUNNING", "CANCELLED", "FAILED"}),
    "MERGED": frozenset(),
    "FAILED": frozenset(),
    "CANCELLED": frozenset(),
}

RISK_RANK = {"low": 1, "mid": 2, "high": 3}

STALL_CAUSES = frozenset(
    {
        "WORKER_INACTIVE",
        "MISSING_HEARTBEAT",
        "STEP_DEADLINE_EXPIRED",
        "EXTERNAL_DEPENDENCY_WAIT",
        "ORCHESTRATOR_FAILURE",
    }
)


class StateError(ValueError):
    """Base error for illegal state machine operations."""


class StaleOwnerError(StateError):
    """Raised when a superseded orchestrator attempts to mutate task state."""


class StaleAttemptError(StateError):
    """Raised when a stale attempt attempts a state transition."""


class BudgetExhaustedError(StateError):
    """Raised when a finite task budget is exhausted."""


class SplitError(StateError):
    """Raised when a split violates strict progress or depth/child bounds."""


def classify_stall(
    *,
    orchestrator_healthy: bool,
    worker_active: bool,
    heartbeat_missing: bool,
    step_deadline_expired: bool,
    waiting_external_dependency: bool,
) -> dict[str, Any]:
    """Separate stall root causes so slow tests never trigger orchestrator rotation (F28)."""
    if not orchestrator_healthy:
        cause = "ORCHESTRATOR_FAILURE"
        action = "checkpoint_and_replace_orchestrator"
    elif waiting_external_dependency:
        cause = "EXTERNAL_DEPENDENCY_WAIT"
        action = "wait_and_reconcile_dependency"
    elif step_deadline_expired:
        cause = "STEP_DEADLINE_EXPIRED"
        action = "reconcile_worker_and_escalate_if_stuck"
    elif heartbeat_missing:
        cause = "MISSING_HEARTBEAT"
        action = "probe_worker_terminal_and_reconcile"
    elif not worker_active:
        cause = "WORKER_INACTIVE"
        action = "reconcile_worker_state"
    else:
        cause = "EXTERNAL_DEPENDENCY_WAIT"
        action = "continue_watching"
    return {
        "cause": cause,
        "should_rotate_orchestrator": cause == "ORCHESTRATOR_FAILURE",
        "recommended_action": action,
    }


def validate_split(
    *,
    parent_lines: int,
    child_estimates: list[int],
    parent_risk: str,
    current_depth: int,
    max_depth: int,
    max_children: int,
    parent_acceptance_criteria: list[str],
) -> dict[str, Any]:
    """Validate a bounded plan split; escalate indivisible work instead of looping (F11)."""
    if current_depth >= max_depth:
        return {
            "allowed": False,
            "escalate_state": "WAITING_HUMAN",
            "reason": f"split depth limit reached ({current_depth} >= {max_depth})",
        }
    if not child_estimates or len(child_estimates) < 2:
        return {
            "allowed": False,
            "escalate_state": "WAITING_HUMAN",
            "reason": "indivisible work: fewer than 2 child slices produced",
        }
    if len(child_estimates) > max_children:
        return {
            "allowed": False,
            "escalate_state": "WAITING_HUMAN",
            "reason": f"child count {len(child_estimates)} exceeds max_children ({max_children})",
        }
    if any(est <= 0 or est >= parent_lines for est in child_estimates):
        return {
            "allowed": False,
            "escalate_state": "WAITING_HUMAN",
            "reason": "no measurable progress: each child must be strictly smaller than parent",
        }
    return {
        "allowed": True,
        "next_depth": current_depth + 1,
        "inherited_risk": parent_risk,
        "inherited_acceptance_criteria": list(parent_acceptance_criteria),
        "aggregate_verification_required": True,
    }


def reclassify_actual_diff(
    *,
    declared_risk: str,
    parent_risk: str,
    actual_lines: int,
    max_lines_for_risk: dict[str, int],
    touches_sensitive_paths: bool = False,
) -> str:
    """Reclassify risk on the actual diff before final verification (never downgrade below parent) (F11)."""
    rank = max(RISK_RANK[declared_risk], RISK_RANK[parent_risk])
    if touches_sensitive_paths:
        rank = max(rank, RISK_RANK["high"])
    if actual_lines > max_lines_for_risk.get("mid", 400):
        rank = max(rank, RISK_RANK["high"])
    elif actual_lines > max_lines_for_risk.get("low", 250):
        rank = max(rank, RISK_RANK["mid"])
    for name, r in RISK_RANK.items():
        if r == rank:
            return name
    return "high"


@dataclass
class TaskStateStore:
    """File-backed durable task state store with atomic owner_generation fencing."""

    root: Path

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.state_dir = self.root / "state"
        self.lock_path = self.state_dir / ".state.lock"

    def _task_path(self, task_id: str) -> Path:
        safe = task_id.replace("/", "_")
        return self.state_dir / f"{safe}.json"

    def _load_unlocked(self, task_id: str) -> dict[str, Any]:
        path = self._task_path(task_id)
        if not path.is_file():
            raise StateError(f"task state not found: {task_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def load(self, task_id: str) -> dict[str, Any]:
        with file_lock(self.lock_path):
            return self._load_unlocked(task_id)

    def admit(
        self,
        task_id: str,
        *,
        episode_id: str,
        policy_digest: str,
        owner_id: str,
        risk: str,
        budgets: dict[str, int],
    ) -> dict[str, Any]:
        with file_lock(self.lock_path):
            path = self._task_path(task_id)
            if path.is_file():
                raise StateError(f"task already admitted: {task_id}")
            record = {
                "task_id": task_id,
                "episode_id": episode_id,
                "policy_digest": policy_digest,
                "risk": risk,
                "state": "ADMITTED",
                "owner_id": owner_id,
                "owner_generation": 1,
                "attempt_id": 1,
                "interruption": None,
                "budgets": {
                    "review_rounds": 0,
                    "max_review_rounds": int(budgets.get("max_review_rounds", 2)),
                    "approved_extra_rounds": 0,
                    "verification_attempts": 0,
                    "max_verification_attempts": int(budgets.get("max_verification_attempts", 6)),
                    "product_revisions": 0,
                    "max_product_revisions": int(budgets.get("max_product_revisions", 4)),
                },
                "history": [
                    {
                        "at": utc_now(),
                        "from": None,
                        "to": "ADMITTED",
                        "owner_id": owner_id,
                        "owner_generation": 1,
                        "attempt_id": 1,
                        "reason": "admitted",
                    }
                ],
            }
            atomic_write_json(path, record)
            return record

    def claim_ownership(
        self,
        task_id: str,
        *,
        new_owner_id: str,
        expected_generation: int,
        fault_hook: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Atomically transfer task ownership by incrementing owner_generation (F14)."""
        with file_lock(self.lock_path):
            rec = self._load_unlocked(task_id)
            if rec["owner_generation"] != expected_generation:
                raise StaleOwnerError(
                    f"claim conflict for {task_id}: expected generation {expected_generation}, "
                    f"actual {rec['owner_generation']} (owner={rec['owner_id']})"
                )
            if fault_hook:
                fault_hook("before_claim_write")
            rec["owner_id"] = new_owner_id
            rec["owner_generation"] += 1
            rec["history"].append(
                {
                    "at": utc_now(),
                    "event": "ownership_transfer",
                    "owner_id": new_owner_id,
                    "owner_generation": rec["owner_generation"],
                }
            )
            atomic_write_json(self._task_path(task_id), rec)
            if fault_hook:
                fault_hook("after_claim_write")
            return rec

    def grant_extra_review_round(
        self,
        task_id: str,
        *,
        owner_generation: int,
        approval_id: str,
    ) -> dict[str, Any]:
        """Grant exactly +1 approved review round (never unbounded) (F6)."""
        if not approval_id:
            raise StateError("granting an extra review round requires approval_id")
        with file_lock(self.lock_path):
            rec = self._load_unlocked(task_id)
            if rec["owner_generation"] != owner_generation:
                raise StaleOwnerError(f"stale owner generation {owner_generation} != {rec['owner_generation']}")
            rec["budgets"]["approved_extra_rounds"] += 1
            rec["history"].append(
                {
                    "at": utc_now(),
                    "event": "grant_extra_round",
                    "approval_id": approval_id,
                    "owner_generation": owner_generation,
                }
            )
            atomic_write_json(self._task_path(task_id), rec)
            return rec

    def transition(
        self,
        task_id: str,
        to_state: str,
        *,
        owner_generation: int,
        attempt_id: int | None = None,
        reason: str = "",
        interruption: dict[str, Any] | None = None,
        charge_budget: str | None = None,
        bump_attempt: bool = False,
    ) -> dict[str, Any]:
        """Execute a fenced, validated state transition."""
        if to_state not in STATES:
            raise StateError(f"unknown target state: {to_state}")
        with file_lock(self.lock_path):
            rec = self._load_unlocked(task_id)
            if rec["owner_generation"] != owner_generation:
                raise StaleOwnerError(
                    f"stale owner_generation {owner_generation}; current is {rec['owner_generation']}"
                )
            if attempt_id is not None and attempt_id != rec["attempt_id"]:
                raise StaleAttemptError(f"stale attempt_id {attempt_id}; current is {rec['attempt_id']}")

            current = rec["state"]
            if to_state not in ALLOWED_TRANSITIONS[current]:
                raise StateError(f"illegal transition {current} -> {to_state}")

            if to_state in INTERRUPTION_STATES:
                if not isinstance(interruption, dict):
                    raise StateError(f"transition to {to_state} requires interruption metadata")
                for req in ("reason_code", "allowed_next_states", "authorized_resolver", "required_evidence"):
                    if not interruption.get(req):
                        raise StateError(f"interruption missing required field: {req}")

            # Enforce finite budgets (F6)
            budgets = rec["budgets"]
            if charge_budget == "review_round":
                allowed_rounds = budgets["max_review_rounds"] + budgets["approved_extra_rounds"]
                if budgets["review_rounds"] >= allowed_rounds:
                    raise BudgetExhaustedError(
                        f"review_rounds cap reached ({budgets['review_rounds']}/{allowed_rounds}); human approval required"
                    )
                budgets["review_rounds"] += 1
            elif charge_budget == "verification_attempt":
                if budgets["verification_attempts"] >= budgets["max_verification_attempts"]:
                    raise BudgetExhaustedError(
                        f"verification_attempts cap reached ({budgets['verification_attempts']}/{budgets['max_verification_attempts']})"
                    )
                budgets["verification_attempts"] += 1
            elif charge_budget == "product_revision":
                if budgets["product_revisions"] >= budgets["max_product_revisions"]:
                    raise BudgetExhaustedError(
                        f"product_revisions cap reached ({budgets['product_revisions']}/{budgets['max_product_revisions']})"
                    )
                budgets["product_revisions"] += 1
            elif charge_budget is not None:
                raise StateError(f"unknown charge_budget kind: {charge_budget}")

            if bump_attempt:
                rec["attempt_id"] += 1

            rec["state"] = to_state
            rec["interruption"] = dict(interruption) if to_state in INTERRUPTION_STATES else None
            rec["history"].append(
                {
                    "at": utc_now(),
                    "from": current,
                    "to": to_state,
                    "owner_generation": owner_generation,
                    "attempt_id": rec["attempt_id"],
                    "reason": reason,
                    "charge_budget": charge_budget,
                }
            )
            atomic_write_json(self._task_path(task_id), rec)
            return rec

    def place_emergency_hold(self, task_id: str, *, reason: str, policy_digest: str) -> dict[str, Any]:
        """Hold an active task in WAITING_HUMAN without mutating its pinned policy (F31)."""
        with file_lock(self.lock_path):
            rec = self._load_unlocked(task_id)
            if rec["state"] in TERMINAL_STATES:
                return rec
            if rec["state"] == "WAITING_HUMAN":
                return rec
            current = rec["state"]
            rec["state"] = "WAITING_HUMAN"
            rec["interruption"] = {
                "reason_code": "emergency_hold",
                "allowed_next_states": ["PLANNING", "RUNNING", "VERIFYING", "CANCELLED"],
                "authorized_resolver": "human",
                "required_evidence": f"explicit reconciliation against replacement policy (suspended {policy_digest})",
                "created_at": utc_now(),
            }
            rec["history"].append(
                {
                    "at": utc_now(),
                    "from": current,
                    "to": "WAITING_HUMAN",
                    "owner_generation": rec["owner_generation"],
                    "attempt_id": rec["attempt_id"],
                    "reason": f"emergency_hold: {reason}",
                }
            )
            atomic_write_json(self._task_path(task_id), rec)
            return rec

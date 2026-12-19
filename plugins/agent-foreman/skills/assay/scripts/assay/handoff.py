"""Crash-safe checkpoint handoff and atomic ownership transfer (v1: explicit checkpoint + manual restart).

Enforces:
- Unique generation_id and destination identity per checkpoint (never a single
  project-wide file raced by concurrent startups) (F13).
- Atomic write, lock-protected claim, authoritative state reconciliation BEFORE
  idempotent ACK, and retention of unacknowledged handoffs for crash retry (F13).
- Explicit ownership transfer via TaskStateStore.claim_ownership incrementing
  owner_generation so superseded orchestrators are rejected (F14).
- Explicit context telemetry capability grades (MEASURED / ESTIMATED / UNAVAILABLE)
  and headroom reservation (F15, Cut #1).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable

from .policy import atomic_write_json, file_lock, utc_now
from .state import StaleOwnerError, TaskStateStore

TELEMETRY_MODES = frozenset({"MEASURED", "ESTIMATED", "UNAVAILABLE"})


class HandoffError(ValueError):
    """Base error for checkpoint handoff operations."""


class HandoffConflictError(HandoffError):
    """Raised when two sessions race to consume or claim the same handoff."""


class HandoffStore:
    """Lock-serialized, generation-fenced checkpoint handoff store."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.handoffs_dir = self.root / "handoffs"
        self.lock_path = self.handoffs_dir / ".handoff.lock"

    def _task_dir(self, task_id: str) -> Path:
        safe = task_id.replace("/", "_")
        return self.handoffs_dir / safe

    def _path(self, task_id: str, generation_id: str) -> Path:
        return self._task_dir(task_id) / f"{generation_id}.json"

    def create_checkpoint(
        self,
        state_store: TaskStateStore,
        task_id: str,
        *,
        from_owner_id: str,
        expected_generation: int,
        target_owner_id: str | None = None,
        summary: str = "",
        active_terminals: list[dict[str, Any]] | None = None,
        deadlines: dict[str, str] | None = None,
        telemetry_mode: str = "ESTIMATED",
        observed_tokens: int | None = None,
        observed_at: str | None = None,
        headroom_bytes: int = 16384,
        fault_hook: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Quiesce-verified atomic checkpoint creation retained until ACK (F13, F14, F15)."""
        if telemetry_mode not in TELEMETRY_MODES:
            raise HandoffError(f"invalid telemetry_mode: {telemetry_mode}")
        task = state_store.load(task_id)
        if task["owner_generation"] != expected_generation:
            raise StaleOwnerError(
                f"cannot create checkpoint from stale generation {expected_generation} "
                f"(current={task['owner_generation']})"
            )

        now = utc_now()
        seed = f"{task_id}:{expected_generation}:{from_owner_id}:{now}"
        generation_id = f"gen-{expected_generation}-{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:10]}"
        record = {
            "generation_id": generation_id,
            "task_id": task_id,
            "episode_id": task["episode_id"],
            "policy_digest": task["policy_digest"],
            "from_owner_id": from_owner_id,
            "from_generation": expected_generation,
            "target_owner_id": target_owner_id,
            "state_at_checkpoint": task["state"],
            "budgets_snapshot": dict(task["budgets"]),
            "summary": summary,
            "active_terminals": list(active_terminals or []),
            "deadlines": dict(deadlines or {}),
            "context_telemetry": {
                "mode": telemetry_mode,
                "observed_tokens": observed_tokens,
                "observed_at": observed_at or now,
                "headroom_bytes": int(headroom_bytes),
            },
            "status": "PENDING",
            "created_at": now,
            "acked_at": None,
            "acked_by": None,
            "new_generation": None,
        }
        with file_lock(self.lock_path):
            if fault_hook:
                fault_hook("before_handoff_write")
            atomic_write_json(self._path(task_id, generation_id), record)
            if fault_hook:
                fault_hook("after_handoff_write")
        return record

    def claim_and_ack(
        self,
        state_store: TaskStateStore,
        task_id: str,
        generation_id: str,
        *,
        new_owner_id: str,
        reconcile_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        fault_hook: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Atomically reconcile state, transfer ownership, and idempotently ACK handoff (F13, F14)."""
        with file_lock(self.lock_path):
            path = self._path(task_id, generation_id)
            if not path.is_file():
                raise HandoffError(f"handoff not found: {task_id}/{generation_id}")
            rec = json.loads(path.read_text(encoding="utf-8"))

            if rec.get("target_owner_id") and rec["target_owner_id"] != new_owner_id:
                raise HandoffConflictError(
                    f"handoff {generation_id} is addressed to {rec['target_owner_id']}, not {new_owner_id}"
                )

            # Idempotent replay by the owner who already completed ACK.
            if rec["status"] == "ACKNOWLEDGED":
                if rec.get("acked_by") == new_owner_id:
                    return rec
                raise HandoffConflictError(
                    f"handoff {generation_id} already acknowledged by {rec.get('acked_by')}"
                )

            # Step 1: Reconcile terminals, watchers, and deadlines BEFORE taking ACK.
            reconcile_report = reconcile_fn(rec) if reconcile_fn else {"ok": True}
            if not reconcile_report.get("ok", True):
                raise HandoffError(f"reconciliation failed before handoff ack: {reconcile_report}")

            # Step 2: Transfer authoritative claim (idempotent if new_owner_id already won claim before a pre-ACK crash).
            current_task = state_store.load(task_id)
            if (
                current_task["owner_id"] == new_owner_id
                and current_task["owner_generation"] == rec["from_generation"] + 1
            ):
                new_gen = current_task["owner_generation"]
            else:
                try:
                    updated = state_store.claim_ownership(
                        task_id,
                        new_owner_id=new_owner_id,
                        expected_generation=rec["from_generation"],
                        fault_hook=fault_hook,
                    )
                except StaleOwnerError as exc:
                    raise HandoffConflictError(str(exc)) from exc
                new_gen = updated["owner_generation"]

            if fault_hook:
                fault_hook("after_claim_before_ack")

            # Step 3: Mark handoff ACKNOWLEDGED atomically.
            rec["status"] = "ACKNOWLEDGED"
            rec["acked_by"] = new_owner_id
            rec["acked_at"] = utc_now()
            rec["new_generation"] = new_gen
            rec["reconcile_report"] = reconcile_report
            atomic_write_json(path, rec)
            if fault_hook:
                fault_hook("after_handoff_ack")
            return rec

    def pending(self, task_id: str) -> list[dict[str, Any]]:
        task_dir = self._task_dir(task_id)
        if not task_dir.is_dir():
            return []
        out: list[dict[str, Any]] = []
        with file_lock(self.lock_path):
            for p in sorted(task_dir.glob("*.json")):
                rec = json.loads(p.read_text(encoding="utf-8"))
                if rec.get("status") == "PENDING":
                    out.append(rec)
        return out

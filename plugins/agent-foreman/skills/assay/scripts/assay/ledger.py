"""Append-only EpisodeLedger with admission-to-settlement accounting and crash-safe cursors.

Enforces:
- Admission registration of every episode before work begins (no survivorship bias, F17).
- Cumulative orchestration cost tracking per settled parent task across retries,
  failed attempts, splits, reviewer startup, clone prep, cache misses, and human
  interventions (F35).
- Crash-safe multi-file ordering: persist event with deterministic (source_id, position)
  event_id BEFORE advancing cursor; deduplicate idempotently on recovery (F27).
- Idempotent settlement keyed by stable episode_id (F10).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable

from .policy import atomic_write_json, canonical_json, file_lock, utc_now

TERMINAL_OUTCOMES = frozenset(
    {"MERGED", "FAILED", "CANCELLED", "ABANDONED", "BLOCKED_INFRA", "BLOCKED_GUARD"}
)

COST_FIELDS = (
    "generation_tokens",
    "reviewer_tokens",
    "cache_miss_tokens",
    "failed_attempt_tokens",
    "clone_prep_sec",
    "context_compile_ms",
    "reconcile_sec",
    "idle_sec",
    "human_interventions",
    "usd_estimate",
)


class LedgerError(ValueError):
    """Raised on ledger invariant violations."""


def stable_event_id(source_id: str, position: int | str) -> str:
    raw = f"{source_id}:{position}".encode("utf-8")
    return "evt-" + hashlib.sha256(raw).hexdigest()[:16]


class EpisodeLedger:
    """Append-only JSONL ledger with lock-serialized, event-before-cursor durability."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.ledger_dir = self.root / "ledger"
        self.events_path = self.ledger_dir / "episodes.jsonl"
        self.cursors_path = self.ledger_dir / "cursors.json"
        self.lock_path = self.ledger_dir / ".ledger.lock"

    def _read_events_unlocked(self) -> list[dict[str, Any]]:
        if not self.events_path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        with open(self.events_path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    # Ignore torn trailing line on crash recovery; intact prior lines remain valid.
                    continue
        return rows

    def _existing_ids_unlocked(self) -> set[str]:
        return {str(row["event_id"]) for row in self._read_events_unlocked() if row.get("event_id")}

    def _append_unlocked(self, row: dict[str, Any]) -> bool:
        """Append row if its event_id is not already present. Returns True if newly written."""
        event_id = row.get("event_id")
        if not event_id:
            raise LedgerError("event_id is required")
        if event_id in self._existing_ids_unlocked():
            return False
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        # If a prior SIGKILL left a torn trailing line without '\n', terminate it
        # first so the newly appended record is never glued onto corrupt bytes.
        needs_newline = False
        if self.events_path.is_file() and self.events_path.stat().st_size > 0:
            with open(self.events_path, "rb") as check_fh:
                check_fh.seek(-1, os.SEEK_END)
                needs_newline = check_fh.read(1) != b"\n"
        with open(self.events_path, "a", encoding="utf-8") as handle:
            if needs_newline:
                handle.write("\n")
            handle.write(canonical_json(row) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return True

    def _read_cursors_unlocked(self) -> dict[str, Any]:
        if not self.cursors_path.is_file():
            return {}
        return json.loads(self.cursors_path.read_text(encoding="utf-8"))

    def cursor(self, source_id: str) -> Any:
        with file_lock(self.lock_path):
            return self._read_cursors_unlocked().get(source_id)

    def record_from_source(
        self,
        source_id: str,
        position: int | str,
        payload: dict[str, Any],
        *,
        fault_hook: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Persist an event BEFORE advancing its source cursor (F27).

        If a crash occurs after event append and before cursor replacement, replaying
        from the previous cursor recomputes the same `event_id`, skips duplicate
        append, and cleanly advances the cursor.
        """
        event_id = stable_event_id(source_id, position)
        row = {
            "event_id": event_id,
            "source_id": source_id,
            "position": position,
            "recorded_at": utc_now(),
            **payload,
        }
        with file_lock(self.lock_path):
            written = self._append_unlocked(row)
            if fault_hook:
                fault_hook("after_event_before_cursor")
            cursors = self._read_cursors_unlocked()
            cursors[source_id] = position
            atomic_write_json(self.cursors_path, cursors)
            if fault_hook:
                fault_hook("after_cursor")
            return {"event_id": event_id, "written": written, "cursor": position}

    def append_event(
        self,
        event_id: str,
        event_type: str,
        episode_id: str,
        payload: dict[str, Any],
        *,
        fault_hook: Callable[[str], None] | None = None,
    ) -> bool:
        row = {
            "event_id": event_id,
            "event_type": event_type,
            "episode_id": episode_id,
            "recorded_at": utc_now(),
            **payload,
        }
        with file_lock(self.lock_path):
            written = self._append_unlocked(row)
            if fault_hook:
                fault_hook("after_append")
            return written

    def admit_episode(
        self,
        episode_id: str,
        *,
        task_id: str,
        policy_digest: str,
        pre_attributes: dict[str, Any],
        parent_episode_id: str | None = None,
    ) -> bool:
        """Register an episode at ADMITTED with pre-assignment attributes (F17, F19)."""
        required_attrs = ("difficulty", "risk", "kind", "repo", "harness")
        missing = [k for k in required_attrs if not pre_attributes.get(k)]
        if missing:
            raise LedgerError(f"missing pre_attributes at admission: {', '.join(missing)}")
        return self.append_event(
            event_id=f"admit:{episode_id}",
            event_type="admitted",
            episode_id=episode_id,
            payload={
                "task_id": task_id,
                "parent_episode_id": parent_episode_id or episode_id,
                "policy_digest": policy_digest,
                "pre_attributes": dict(pre_attributes),
            },
        )

    def record_cost(
        self,
        episode_id: str,
        cost_key: str,
        costs: dict[str, int | float],
        *,
        stage: str = "",
        attempt_id: int = 1,
    ) -> bool:
        """Record idempotent orchestration cost delta for an episode (F35)."""
        clean: dict[str, int | float] = {}
        for k, v in costs.items():
            if k not in COST_FIELDS:
                raise LedgerError(f"unknown cost field: {k}")
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
                raise LedgerError(f"cost {k} must be a non-negative number")
            clean[k] = v
        return self.append_event(
            event_id=f"cost:{episode_id}:{cost_key}",
            event_type="cost",
            episode_id=episode_id,
            payload={"stage": stage, "attempt_id": attempt_id, "costs": clean},
        )

    def record_friction(
        self,
        episode_id: str,
        friction_key: str,
        *,
        attempted_third_round: bool = False,
        unresolved_at_cap: int = 0,
        backward_transitions: int = 0,
        checkpoints: int = 0,
        pre_checkpoint_headroom_bytes: int | None = None,
        recovery_overhead_sec: float = 0.0,
    ) -> bool:
        """Record uncensored friction metrics (F32)."""
        return self.append_event(
            event_id=f"friction:{episode_id}:{friction_key}",
            event_type="friction",
            episode_id=episode_id,
            payload={
                "attempted_third_round": bool(attempted_third_round),
                "unresolved_at_cap": int(unresolved_at_cap),
                "backward_transitions": int(backward_transitions),
                "checkpoints": int(checkpoints),
                "pre_checkpoint_headroom_bytes": pre_checkpoint_headroom_bytes,
                "recovery_overhead_sec": float(recovery_overhead_sec),
            },
        )

    def settle_episode(
        self,
        episode_id: str,
        *,
        outcome: str,
        reason: str = "",
        merged_sha: str | None = None,
        deployed_at: str | None = None,
        merged_at: str | None = None,
        fault_hook: Callable[[str], None] | None = None,
    ) -> bool:
        """Record idempotent terminal outcome keyed by episode_id (F10, F17)."""
        if outcome not in TERMINAL_OUTCOMES:
            raise LedgerError(f"invalid terminal outcome: {outcome}")
        return self.append_event(
            event_id=f"settle:{episode_id}",
            event_type="settled",
            episode_id=episode_id,
            payload={
                "outcome": outcome,
                "reason": reason,
                "merged_sha": merged_sha,
                "deployed_at": deployed_at,
                "merged_at": merged_at,
            },
            fault_hook=fault_hook,
        )

    def events(self) -> list[dict[str, Any]]:
        with file_lock(self.lock_path):
            return self._read_events_unlocked()

    def episodes(self) -> dict[str, dict[str, Any]]:
        """Project admitted episodes with cumulative costs, friction, and settlement."""
        proj: dict[str, dict[str, Any]] = {}
        for row in self.events():
            ep_id = row.get("episode_id")
            if not ep_id:
                continue
            etype = row.get("event_type")
            rec = proj.setdefault(
                ep_id,
                {
                    "episode_id": ep_id,
                    "parent_episode_id": ep_id,
                    "task_id": None,
                    "policy_digest": None,
                    "pre_attributes": {},
                    "admitted_at": None,
                    "outcome": "IN_PROGRESS",
                    "settled_at": None,
                    "merged_sha": None,
                    "merged_at": None,
                    "deployed_at": None,
                    "costs": {k: 0 for k in COST_FIELDS},
                    "friction": {
                        "attempted_third_round": False,
                        "unresolved_at_cap": 0,
                        "backward_transitions": 0,
                        "checkpoints": 0,
                        "min_pre_checkpoint_headroom_bytes": None,
                        "recovery_overhead_sec": 0.0,
                    },
                },
            )
            if etype == "admitted":
                rec["task_id"] = row.get("task_id")
                rec["parent_episode_id"] = row.get("parent_episode_id") or ep_id
                rec["policy_digest"] = row.get("policy_digest")
                rec["pre_attributes"] = dict(row.get("pre_attributes") or {})
                rec["admitted_at"] = row.get("recorded_at")
            elif etype == "cost":
                for k, v in (row.get("costs") or {}).items():
                    if k in rec["costs"]:
                        rec["costs"][k] += v
            elif etype == "friction":
                fr = rec["friction"]
                if row.get("attempted_third_round"):
                    fr["attempted_third_round"] = True
                fr["unresolved_at_cap"] = max(fr["unresolved_at_cap"], int(row.get("unresolved_at_cap", 0)))
                fr["backward_transitions"] += int(row.get("backward_transitions", 0))
                fr["checkpoints"] += int(row.get("checkpoints", 0))
                fr["recovery_overhead_sec"] += float(row.get("recovery_overhead_sec", 0.0))
                hr = row.get("pre_checkpoint_headroom_bytes")
                if hr is not None:
                    cur = fr["min_pre_checkpoint_headroom_bytes"]
                    fr["min_pre_checkpoint_headroom_bytes"] = hr if cur is None else min(cur, hr)
            elif etype == "settled":
                rec["outcome"] = row.get("outcome")
                rec["settled_at"] = row.get("recorded_at")
                rec["merged_sha"] = row.get("merged_sha")
                rec["merged_at"] = row.get("merged_at")
                rec["deployed_at"] = row.get("deployed_at")
        return proj

    def rollup_parent_tasks(self) -> dict[str, dict[str, Any]]:
        """Aggregate child split episodes and retries onto each admitted parent task (F17, F35)."""
        eps = self.episodes()
        parents: dict[str, dict[str, Any]] = {}
        for ep in eps.values():
            if ep["admitted_at"] is None:
                continue
            pid = ep["parent_episode_id"]
            bucket = parents.setdefault(
                pid,
                {
                    "parent_episode_id": pid,
                    "children": [],
                    "policy_digest": ep["policy_digest"],
                    "pre_attributes": dict(ep["pre_attributes"]),
                    "outcome": ep["outcome"],
                    "total_costs": {k: 0 for k in COST_FIELDS},
                    "total_tokens": 0,
                },
            )
            bucket["children"].append(ep["episode_id"])
            if ep["episode_id"] == pid:
                bucket["policy_digest"] = ep["policy_digest"]
                bucket["pre_attributes"] = dict(ep["pre_attributes"])
                bucket["outcome"] = ep["outcome"]
            for k in COST_FIELDS:
                bucket["total_costs"][k] += ep["costs"][k]
            bucket["total_tokens"] = (
                bucket["total_costs"]["generation_tokens"]
                + bucket["total_costs"]["reviewer_tokens"]
                + bucket["total_costs"]["cache_miss_tokens"]
                + bucket["total_costs"]["failed_attempt_tokens"]
            )
        return parents

    def summary(self) -> dict[str, Any]:
        """Return complete admission-to-settlement accounting (never success-only)."""
        parents = self.rollup_parent_tasks()
        admitted = len(parents)
        by_outcome: dict[str, int] = {}
        settled_merged = 0
        total_tokens_all = 0
        total_usd_all = 0.0
        for p in parents.values():
            out = p["outcome"]
            by_outcome[out] = by_outcome.get(out, 0) + 1
            total_tokens_all += p["total_tokens"]
            total_usd_all += float(p["total_costs"]["usd_estimate"])
            if out == "MERGED":
                settled_merged += 1
        return {
            "admitted_parent_tasks": admitted,
            "by_outcome": by_outcome,
            "pass_rate": (settled_merged / admitted) if admitted else 0.0,
            "total_tokens_all_attempts": total_tokens_all,
            "tokens_per_settled_parent_task": (total_tokens_all / settled_merged) if settled_merged else None,
            "usd_per_settled_parent_task": (total_usd_all / settled_merged) if settled_merged else None,
        }

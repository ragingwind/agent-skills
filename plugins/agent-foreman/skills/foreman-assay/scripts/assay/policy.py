"""Immutable, versioned PolicySnapshot management for the Dual-Loop Engine.

Enforces:
- One atomic, versioned policy document covering routing, context rules, guards,
  budgets, and risk-based verifier independence (v2 Cut #5, F24).
- Atomic pre-activation validation: schema, regex compilation for never_run (F4),
  mandatory rule budget satisfiability (F12), explicit required CI checks (F3),
  and rollback compatibility (F26).
- Immediate emergency admission suspension and targeted task holds without
  mutating active episodes' pinned policies (F31).
- Strict tier classification: any change altering mandatory retrieval, rule
  expiration, or supersession is Policy-tier (never unattended Safe) (F25).
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

SCHEMA_VERSION = 1
RISK_LEVELS = ("low", "mid", "high")
ALLOWED_RULE_STATUSES = ("active", "superseded", "expired")


class PolicyError(ValueError):
    """Raised when a policy snapshot is invalid, missing, or violates invariants."""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_policy_digest(payload: dict[str, Any]) -> str:
    body = {k: v for k, v in payload.items() if k != "digest"}
    return "policy@" + hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()[:16]


def atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


@contextmanager
def file_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def default_policy_data(policy_version: str = "1.0.0") -> dict[str, Any]:
    """Return a valid baseline PolicySnapshot dictionary."""
    return {
        "schema_version": SCHEMA_VERSION,
        "policy_version": policy_version,
        "created_at": utc_now(),
        "previous_digest": None,
        "routing": {
            "default": {
                "low": {"model": "default", "effort": "medium", "max_lines": 250},
                "mid": {"model": "default", "effort": "medium", "max_lines": 400},
                "high": {"model": "default", "effort": "high", "max_lines": 500},
            }
        },
        "context_rules": [],
        "guards": {
            "never_run": [],
            "required_checks": ["unit"],
            "forbid_worker_merge": True,
            "fail_closed_hooks": True,
        },
        "budgets": {
            "max_context_bytes": 65536,
            "headroom_bytes": 16384,
            "max_review_rounds": 2,
            "max_verification_attempts": 6,
            "max_product_revisions": 4,
            "max_split_depth": 2,
            "max_split_children": 4,
            "nav_soft_bytes": 5120,
            "nav_hard_bytes": 16384,
        },
        "independence_by_risk": {
            "low": {"required_verifiers": ["pair"], "require_distinct_identity": False, "allow_human_exception": True},
            "mid": {"required_verifiers": ["pair", "qa"], "require_distinct_identity": True, "allow_human_exception": True},
            "high": {
                "required_verifiers": ["pair", "redteam", "qa"],
                "require_distinct_identity": True,
                "allow_human_exception": True,
            },
        },
    }


def mandatory_rule_ids(policy_data: dict[str, Any]) -> set[str]:
    """Return IDs of active rules that are pinned or explicitly mandatory."""
    out: set[str] = set()
    for rule in policy_data.get("context_rules", []):
        if rule.get("status", "active") != "active":
            continue
        if rule.get("pinned") or rule.get("mandatory"):
            out.add(str(rule["id"]))
    return out


def validate_policy(data: dict[str, Any]) -> list[str]:
    """Validate a PolicySnapshot payload atomically. Returns a list of errors."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["policy must be a JSON object"]
    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")
    if not isinstance(data.get("policy_version"), str) or not data["policy_version"].strip():
        errors.append("policy_version must be a non-empty string")

    for section in ("routing", "context_rules", "guards", "budgets", "independence_by_risk"):
        if section not in data:
            errors.append(f"missing required section: {section}")

    if errors:
        return errors

    # Guards validation (F3, F4)
    guards = data["guards"]
    if not isinstance(guards, dict):
        errors.append("guards must be an object")
    else:
        never_run = guards.get("never_run", [])
        if not isinstance(never_run, list):
            errors.append("guards.never_run must be a list")
        else:
            for idx, pat in enumerate(never_run):
                if not isinstance(pat, str) or not pat.strip():
                    errors.append(f"guards.never_run[{idx}] must be a non-empty regex string")
                    continue
                try:
                    re.compile(pat)
                except re.error as exc:
                    errors.append(f"guards.never_run[{idx}] invalid regex {pat!r}: {exc}")

        req_checks = guards.get("required_checks")
        if not isinstance(req_checks, list) or not req_checks or not all(
            isinstance(c, str) and c.strip() for c in req_checks
        ):
            errors.append("guards.required_checks must be a non-empty list of explicit check IDs")

    # Budgets validation (F12, F29)
    budgets = data["budgets"]
    if not isinstance(budgets, dict):
        errors.append("budgets must be an object")
    else:
        int_fields = (
            "max_context_bytes",
            "headroom_bytes",
            "max_review_rounds",
            "max_verification_attempts",
            "max_product_revisions",
            "max_split_depth",
            "max_split_children",
            "nav_soft_bytes",
            "nav_hard_bytes",
        )
        for field in int_fields:
            val = budgets.get(field)
            if not isinstance(val, int) or isinstance(val, bool) or val <= 0:
                errors.append(f"budgets.{field} must be a positive integer")
        if isinstance(budgets.get("max_context_bytes"), int) and isinstance(budgets.get("headroom_bytes"), int):
            if budgets["max_context_bytes"] <= budgets["headroom_bytes"]:
                errors.append("budgets.max_context_bytes must exceed budgets.headroom_bytes")
        if isinstance(budgets.get("nav_soft_bytes"), int) and isinstance(budgets.get("nav_hard_bytes"), int):
            if budgets["nav_soft_bytes"] > budgets["nav_hard_bytes"]:
                errors.append("budgets.nav_soft_bytes must not exceed budgets.nav_hard_bytes")

    # Context rules validation + mandatory budget satisfiability (F12, F25)
    rules = data["context_rules"]
    if not isinstance(rules, list):
        errors.append("context_rules must be a list")
    else:
        seen_ids: set[str] = set()
        mandatory_bytes = 0
        for idx, rule in enumerate(rules):
            if not isinstance(rule, dict):
                errors.append(f"context_rules[{idx}] must be an object")
                continue
            rid = rule.get("id")
            if not isinstance(rid, str) or not rid.strip():
                errors.append(f"context_rules[{idx}].id must be a non-empty string")
            elif rid in seen_ids:
                errors.append(f"duplicate context rule id: {rid}")
            else:
                seen_ids.add(rid)
            status = rule.get("status", "active")
            if status not in ALLOWED_RULE_STATUSES:
                errors.append(f"context_rules[{idx}].status must be one of {ALLOWED_RULE_STATUSES}")
            body = rule.get("body", "")
            title = rule.get("title", "")
            if not isinstance(body, str) or not isinstance(title, str):
                errors.append(f"context_rules[{idx}] title and body must be strings")
            elif status == "active" and (rule.get("pinned") or rule.get("mandatory")):
                mandatory_bytes += len(f"[{rid}] {title}\n{body}\n".encode("utf-8"))

        if isinstance(budgets, dict):
            usable = budgets.get("max_context_bytes", 0) - budgets.get("headroom_bytes", 0)
            if isinstance(usable, int) and usable > 0 and mandatory_bytes > usable:
                errors.append(
                    f"mandatory rules ({mandatory_bytes} bytes) exceed usable context budget ({usable} bytes)"
                )

    # Independence by risk validation (F30)
    indep = data["independence_by_risk"]
    if not isinstance(indep, dict):
        errors.append("independence_by_risk must be an object")
    else:
        for level in RISK_LEVELS:
            spec = indep.get(level)
            if not isinstance(spec, dict):
                errors.append(f"independence_by_risk.{level} must be an object")
                continue
            verifiers = spec.get("required_verifiers")
            if not isinstance(verifiers, list) or not all(isinstance(v, str) and v.strip() for v in verifiers):
                errors.append(f"independence_by_risk.{level}.required_verifiers must be a list of verifier roles")

    if "digest" in data and data["digest"] != compute_policy_digest(data):
        errors.append("policy digest does not match payload contents")

    return errors


@dataclass(frozen=True)
class PolicySnapshot:
    digest: str
    data: dict[str, Any]

    @classmethod
    def create(cls, data: dict[str, Any]) -> "PolicySnapshot":
        copied = json.loads(json.dumps(data))
        copied.pop("digest", None)
        errors = validate_policy(copied)
        if errors:
            raise PolicyError("invalid policy snapshot: " + "; ".join(errors))
        digest = compute_policy_digest(copied)
        copied["digest"] = digest
        return cls(digest=digest, data=copied)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PolicySnapshot":
        errors = validate_policy(data)
        if errors:
            raise PolicyError("invalid policy snapshot: " + "; ".join(errors))
        digest = data.get("digest") or compute_policy_digest(data)
        copied = json.loads(json.dumps(data))
        copied["digest"] = digest
        return cls(digest=digest, data=copied)

    @property
    def policy_version(self) -> str:
        return str(self.data["policy_version"])

    @property
    def budgets(self) -> dict[str, int]:
        return dict(self.data["budgets"])

    @property
    def guards(self) -> dict[str, Any]:
        return dict(self.data["guards"])

    @property
    def context_rules(self) -> list[dict[str, Any]]:
        return list(self.data["context_rules"])

    @property
    def independence_by_risk(self) -> dict[str, dict[str, Any]]:
        return dict(self.data["independence_by_risk"])


def classify_policy_change(old: PolicySnapshot, new: PolicySnapshot) -> dict[str, Any]:
    """Classify the diff between two PolicySnapshots.

    Per F25 and Cut #8, any modification to PolicySnapshot (including rule
    expiration or supersession) is strictly Policy-tier and requires review.
    """
    changed_sections: list[str] = []
    for section in ("routing", "context_rules", "guards", "budgets", "independence_by_risk"):
        if canonical_json(old.data.get(section)) != canonical_json(new.data.get(section)):
            changed_sections.append(section)

    old_mandatory = mandatory_rule_ids(old.data)
    new_mandatory = mandatory_rule_ids(new.data)
    removed_mandatory = sorted(old_mandatory - new_mandatory)
    added_mandatory = sorted(new_mandatory - old_mandatory)

    old_checks = set(old.guards.get("required_checks", []))
    new_checks = set(new.guards.get("required_checks", []))
    removed_checks = sorted(old_checks - new_checks)
    added_checks = sorted(new_checks - old_checks)

    tier = "none" if not changed_sections else "policy"
    return {
        "tier": tier,
        "requires_human_approval": tier == "policy",
        "changed_sections": changed_sections,
        "removed_mandatory_rules": removed_mandatory,
        "added_mandatory_rules": added_mandatory,
        "removed_required_checks": removed_checks,
        "added_required_checks": added_checks,
        "reduces_verification": bool(removed_checks or removed_mandatory),
    }


class PolicyStore:
    """File-backed store of immutable PolicySnapshots with atomic activation & rollback."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.policies_dir = self.root / "policies"
        self.state_path = self.root / "policy-state.json"
        self.lock_path = self.root / ".policy.lock"

    def _snapshot_path(self, digest: str) -> Path:
        safe = digest.replace("/", "_")
        return self.policies_dir / f"{safe}.json"

    def _read_state(self) -> dict[str, Any]:
        if not self.state_path.is_file():
            return {
                "active_digest": None,
                "previous_digest": None,
                "suspended_digests": {},
                "history": [],
            }
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def save_snapshot(self, snapshot: PolicySnapshot) -> Path:
        """Persist an immutable snapshot. Existing digests are never overwritten."""
        path = self._snapshot_path(snapshot.digest)
        with file_lock(self.lock_path):
            if path.is_file():
                existing = PolicySnapshot.from_dict(json.loads(path.read_text(encoding="utf-8")))
                if existing.digest != snapshot.digest:
                    raise PolicyError(f"corrupt existing snapshot at {path}")
                return path
            atomic_write_json(path, snapshot.data)
            return path

    def load(self, digest: str) -> PolicySnapshot:
        path = self._snapshot_path(digest)
        if not path.is_file():
            raise PolicyError(f"policy snapshot not found: {digest}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        snap = PolicySnapshot.from_dict(raw)
        if snap.digest != digest:
            raise PolicyError(f"policy digest mismatch on disk for {digest}: got {snap.digest}")
        return snap

    def active(self) -> PolicySnapshot | None:
        state = self._read_state()
        digest = state.get("active_digest")
        return self.load(digest) if digest else None

    def state(self) -> dict[str, Any]:
        return self._read_state()

    def activate(
        self,
        snapshot: PolicySnapshot,
        *,
        approval_id: str | None = None,
        actor: str = "system",
        reason: str = "activate",
        require_approval_for_update: bool = True,
    ) -> dict[str, Any]:
        """Validate and atomically activate a PolicySnapshot, retaining rollback target."""
        with file_lock(self.lock_path):
            state = self._read_state()
            current_digest = state.get("active_digest")
            if current_digest is not None and require_approval_for_update and not approval_id:
                raise PolicyError("policy update requires an authenticated approval_id")

            # Verify rollback compatibility: current active snapshot must remain loadable & valid (F26)
            if current_digest is not None:
                prev = self.load(current_digest)
                if prev.data.get("schema_version") != snapshot.data.get("schema_version"):
                    raise PolicyError("rollback compatibility check failed: schema_version mismatch")

            snap_path = self._snapshot_path(snapshot.digest)
            if not snap_path.is_file():
                atomic_write_json(snap_path, snapshot.data)

            if current_digest != snapshot.digest:
                state["previous_digest"] = current_digest
                state["active_digest"] = snapshot.digest
            state.setdefault("history", []).append(
                {
                    "action": "activate",
                    "at": utc_now(),
                    "digest": snapshot.digest,
                    "previous_digest": current_digest,
                    "approval_id": approval_id,
                    "actor": actor,
                    "reason": reason,
                }
            )
            atomic_write_json(self.state_path, state)
            return state

    def suspend_policy(
        self,
        digest: str,
        *,
        reason: str,
        actor: str,
        affected_episodes: list[str] | None = None,
    ) -> dict[str, Any]:
        """Immediately suspend new admissions to `digest` and record targeted holds (F26, F31)."""
        with file_lock(self.lock_path):
            self.load(digest)
            state = self._read_state()
            state.setdefault("suspended_digests", {})[digest] = {
                "reason": reason,
                "actor": actor,
                "at": utc_now(),
                "affected_episodes": sorted(set(affected_episodes or [])),
            }
            state.setdefault("history", []).append(
                {
                    "action": "suspend",
                    "at": utc_now(),
                    "digest": digest,
                    "actor": actor,
                    "reason": reason,
                }
            )
            atomic_write_json(self.state_path, state)
            return state

    def is_admission_allowed(self, digest: str | None = None) -> tuple[bool, str]:
        state = self._read_state()
        target = digest or state.get("active_digest")
        if not target:
            return False, "no active policy snapshot"
        suspended = state.get("suspended_digests", {}).get(target)
        if suspended:
            return False, f"policy {target} suspended: {suspended['reason']}"
        try:
            self.load(target)
        except PolicyError as exc:
            return False, str(exc)
        return True, "ok"

    def rollback(self, *, approval_id: str, actor: str, reason: str) -> dict[str, Any]:
        """Immediately restore the previously approved PolicySnapshot (F26)."""
        if not approval_id:
            raise PolicyError("rollback requires an authenticated approval_id")
        with file_lock(self.lock_path):
            state = self._read_state()
            target = state.get("previous_digest")
            if not target:
                raise PolicyError("no previous approved policy snapshot available for rollback")
            self.load(target)
            current = state.get("active_digest")
            state["active_digest"] = target
            state["previous_digest"] = current
            state.get("suspended_digests", {}).pop(target, None)
            state.setdefault("history", []).append(
                {
                    "action": "rollback",
                    "at": utc_now(),
                    "from_digest": current,
                    "to_digest": target,
                    "approval_id": approval_id,
                    "actor": actor,
                    "reason": reason,
                }
            )
            atomic_write_json(self.state_path, state)
            return state

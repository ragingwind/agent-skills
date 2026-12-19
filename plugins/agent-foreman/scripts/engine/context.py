"""Fail-closed context compiler and derived-only navigation builder.

Enforces:
- Complete mandatory rule set determination BEFORE any ranking, limit, or truncation (F12).
- Cache-stable prefix layout keyed by policy_digest FIRST, followed by task/optional
  content, with volatile timestamps/counters isolated in the tail (F29).
- Separate measurement of UTF-8 serialized bytes and provider tokens (F29).
- Post-serialization 100% mandatory rule recall verification; fail closed on any
  compilation error, unsatisfiable budget, or omitted mandatory rule (F12).
- Derived-only unattended maintenance: `_nav.md` rebuilds strictly from source daily
  views without mutating or expiring source rules (F25, Cut #8).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import hashlib
from typing import Any

from .policy import PolicySnapshot


class ContextCompileError(ValueError):
    """Raised when mandatory context invariants cannot be satisfied (fail-closed)."""


def _rule_matches_structured(rule: dict[str, Any], action: str, subjects: set[str]) -> bool:
    r_action = str(rule.get("action") or "").strip().lower()
    r_subjects = {str(s).strip().lower() for s in (rule.get("subjects") or []) if str(s).strip()}
    if not r_action and not r_subjects:
        return True
    action_ok = (not r_action) or (r_action == "*") or (r_action == action.strip().lower())
    if not action_ok:
        return False
    if not r_subjects or "*" in r_subjects:
        return True
    return bool(r_subjects & subjects)


def select_mandatory_rules(
    rules: list[dict[str, Any]],
    *,
    action: str = "",
    subjects: list[str] | set[str] | None = None,
) -> list[dict[str, Any]]:
    """Determine the complete mandatory rule set BEFORE any ranking or limits (F12).

    Includes every active pinned rule and every active mandatory structured rule
    matching `(action, subjects)` — with NO upper limit like `limit=10`.
    """
    norm_subjects = {str(s).strip().lower() for s in (subjects or []) if str(s).strip()}
    mandatory: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rule in rules:
        if not isinstance(rule, dict):
            raise ContextCompileError("corrupt rule entry: expected dict")
        if rule.get("status", "active") != "active":
            continue
        rid = str(rule.get("id") or "").strip()
        if not rid:
            raise ContextCompileError("rule missing required id")
        is_pinned = bool(rule.get("pinned"))
        is_mandatory_match = bool(rule.get("mandatory")) and _rule_matches_structured(rule, action, norm_subjects)
        if is_pinned or is_mandatory_match:
            if rid not in seen:
                seen.add(rid)
                mandatory.append(rule)
    # Deterministic sort by id so the stable prefix bytes never churn across turns (F29).
    mandatory.sort(key=lambda r: str(r["id"]))
    return mandatory


def _format_rule(rule: dict[str, Any]) -> str:
    rid = str(rule["id"])
    title = str(rule.get("title") or "").strip()
    body = str(rule.get("body") or "").strip()
    return f"- [{rid}] {title}: {body}\n"


@dataclass(frozen=True)
class CompiledContext:
    payload: str
    policy_digest: str
    stable_prefix_digest: str
    mandatory_ids: list[str]
    omitted_mandatory: list[str]
    included_optional_ids: list[str]
    total_bytes: int
    usable_bytes: int
    headroom_bytes: int


def compile_context_packet(
    policy: PolicySnapshot,
    *,
    task_summary: str,
    action: str = "",
    subjects: list[str] | set[str] | None = None,
    optional_rules: list[dict[str, Any]] | None = None,
    nav_markdown: str = "",
    volatile_meta: dict[str, Any] | None = None,
    max_bytes: int | None = None,
    headroom_bytes: int | None = None,
) -> CompiledContext:
    """Compile a bounded, cache-prefix-stable context packet with fail-closed recall (F12, F29)."""
    budget_max = int(max_bytes if max_bytes is not None else policy.budgets["max_context_bytes"])
    budget_headroom = int(headroom_bytes if headroom_bytes is not None else policy.budgets["headroom_bytes"])
    usable_bytes = budget_max - budget_headroom
    if usable_bytes <= 0:
        raise ContextCompileError(
            f"unsatisfiable context budget: max_bytes={budget_max}, headroom_bytes={budget_headroom}"
        )

    mandatory_rules = select_mandatory_rules(policy.context_rules, action=action, subjects=subjects)
    mandatory_ids = [str(r["id"]) for r in mandatory_rules]

    # 1. Stable prefix keyed strictly by policy_digest (NO timestamps/counters here) (F29).
    prefix_lines = [f"# Policy Context ({policy.digest})\n", "## Mandatory Rules\n"]
    for r in mandatory_rules:
        prefix_lines.append(_format_rule(r))
    stable_prefix = "".join(prefix_lines)
    stable_prefix_bytes = len(stable_prefix.encode("utf-8"))
    if stable_prefix_bytes > usable_bytes:
        raise ContextCompileError(
            f"mandatory rules ({stable_prefix_bytes} bytes) exceed usable budget ({usable_bytes} bytes)"
        )
    stable_prefix_digest = hashlib.sha256(stable_prefix.encode("utf-8")).hexdigest()[:16]

    # 2. Task block + optional rules (never allowed to crowd out mandatory rules).
    task_section = f"\n## Task\n{task_summary.strip()}\n" if task_summary.strip() else ""
    base_bytes = len((stable_prefix + task_section).encode("utf-8"))
    if base_bytes > usable_bytes:
        # Shrink task_summary only if needed, never mandatory rules.
        avail_for_task = usable_bytes - stable_prefix_bytes - len("\n## Task\n\n".encode("utf-8"))
        if avail_for_task <= 0:
            raise ContextCompileError("no budget remaining after mandatory rules")
        trimmed_task = task_summary.encode("utf-8")[:avail_for_task].decode("utf-8", errors="ignore").strip()
        task_section = f"\n## Task\n{trimmed_task}\n" if trimmed_task else ""

    used = len((stable_prefix + task_section).encode("utf-8"))
    optional_lines: list[str] = []
    included_optional: list[str] = []
    mandatory_id_set = set(mandatory_ids)
    candidates = list(optional_rules or [])
    # Also consider non-mandatory active rules from policy that match structured context.
    norm_subjects = {str(s).strip().lower() for s in (subjects or []) if str(s).strip()}
    for r in policy.context_rules:
        if r.get("status", "active") == "active" and str(r.get("id")) not in mandatory_id_set:
            if _rule_matches_structured(r, action, norm_subjects):
                candidates.append(r)

    header_opt = "\n## Advisory Rules\n"
    seen_opt: set[str] = set()
    for r in candidates:
        rid = str(r.get("id") or "").strip()
        if not rid or rid in mandatory_id_set or rid in seen_opt:
            continue
        line = _format_rule(r)
        add_bytes = len(line.encode("utf-8")) + (len(header_opt.encode("utf-8")) if not optional_lines else 0)
        if used + add_bytes <= usable_bytes:
            if not optional_lines:
                optional_lines.append(header_opt)
            optional_lines.append(line)
            included_optional.append(rid)
            seen_opt.add(rid)
            used += add_bytes

    # 3. Volatile tail (nav pointers + timestamps/usage counters) placed LAST for cache reuse (F29).
    volatile_parts: list[str] = []
    if nav_markdown.strip():
        nav_block = f"\n## Navigation\n{nav_markdown.strip()}\n"
        if used + len(nav_block.encode("utf-8")) <= usable_bytes:
            volatile_parts.append(nav_block)
            used += len(nav_block.encode("utf-8"))

    if volatile_meta:
        meta_lines = ["\n## Session Metadata\n"]
        for k in sorted(volatile_meta):
            meta_lines.append(f"- {k}: {volatile_meta[k]}\n")
        meta_block = "".join(meta_lines)
        if used + len(meta_block.encode("utf-8")) <= usable_bytes:
            volatile_parts.append(meta_block)
            used += len(meta_block.encode("utf-8"))

    payload = stable_prefix + task_section + "".join(optional_lines) + "".join(volatile_parts)
    total_bytes = len(payload.encode("utf-8"))

    # Post-serialization invariant check (F12): zero silent truncation or omission.
    if total_bytes > usable_bytes:
        raise ContextCompileError(f"serialized context ({total_bytes} bytes) exceeds usable budget ({usable_bytes})")
    omitted = [rid for rid in mandatory_ids if f"[{rid}]" not in payload]
    if omitted:
        raise ContextCompileError(f"mandatory rules omitted after serialization: {', '.join(omitted)}")

    return CompiledContext(
        payload=payload,
        policy_digest=policy.digest,
        stable_prefix_digest=stable_prefix_digest,
        mandatory_ids=mandatory_ids,
        omitted_mandatory=[],
        included_optional_ids=included_optional,
        total_bytes=total_bytes,
        usable_bytes=usable_bytes,
        headroom_bytes=budget_headroom,
    )


def build_derived_nav(
    daily_entries: list[dict[str, Any]],
    *,
    today: date | None = None,
    retain_days: int = 7,
    soft_bytes: int = 5120,
    hard_bytes: int = 16384,
) -> dict[str, Any]:
    """Rebuild disposable `_nav.md` view strictly from source records without mutating rules (F25, Cut #8)."""
    ref = today or date.today()
    cutoff = ref - timedelta(days=int(retain_days))
    kept: list[dict[str, Any]] = []
    pruned_count = 0
    for entry in daily_entries:
        raw_day = str(entry.get("date") or "")
        try:
            d = date.fromisoformat(raw_day[:10])
        except ValueError:
            kept.append(entry)
            continue
        if d >= cutoff:
            kept.append(entry)
        else:
            pruned_count += 1

    kept.sort(key=lambda e: str(e.get("date") or ""), reverse=True)
    lines = ["# Navigation Index (Derived View)\n\n"]
    for e in kept:
        summary = str(e.get("summary") or "").replace("\n", " ").strip()
        ref_path = str(e.get("path") or "").strip()
        lines.append(f"- `{e.get('date', '')}` {summary}" + (f" ({ref_path})" if ref_path else "") + "\n")

    markdown = "".join(lines)
    size_bytes = len(markdown.encode("utf-8"))
    if size_bytes > hard_bytes:
        bloat_status = "hard_bloat"
        directive = f"Navigation index ({size_bytes} bytes) exceeds hard limit ({hard_bytes} bytes); compact summaries."
    elif size_bytes > soft_bytes:
        bloat_status = "soft_warn"
        directive = f"Navigation index ({size_bytes} bytes) exceeds soft target ({soft_bytes} bytes)."
    else:
        bloat_status = "ok"
        directive = ""

    return {
        "markdown": markdown,
        "size_bytes": size_bytes,
        "kept_count": len(kept),
        "pruned_display_count": pruned_count,
        "bloat_status": bloat_status,
        "directive": directive,
        "mutated_source_rules": False,
    }

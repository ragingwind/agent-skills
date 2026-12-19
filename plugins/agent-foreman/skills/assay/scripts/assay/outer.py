"""Episode-boundary Outer Loop: authoritative reconciliation, statistical audits, and compatibility checks.

Enforces:
- Authoritative reconciliation from Admission Ledger, Git commits, PR/CI records, and
  orchestrator receipts FIRST; transcripts are secondary bounded typed enrichment with
  explicit `UNOBSERVABLE` classification (F22, Cut #6).
- Honest 5-state delayed escape attribution (`CONFIRMED_ESCAPE`, `SUSPECTED_ESCAPE`,
  `UNRELATED_FIX`, `UNRESOLVED`, `MISSING_EXPOSURE`) anchored to deployment/merge (F20).
- Stratified cohort comparison defeating Simpson's paradox — no automatic effort
  optimization from confounded small samples (F19, Cut #3).
- Exact statistical upper-bound check separating cadence from eligibility (`INSUFFICIENT_DATA`) (F18).
- Anti-Goodhart observability health checks blocking policy promotion when evidence
  quality, required-check coverage, or seeded regression detection declines (F21).
- Uncensored friction metrics (attempted 3rd rounds, unresolved at cap, backward
  transitions, checkpoints, pre-checkpoint headroom) across all admitted episodes (F32).
- Deterministic compatibility replay that ALWAYS marks unexecuted candidate escapes
  as `UNKNOWN` and demands prospective evaluation for any verification reduction (F16, Cut #2).
- Reproducible audit baselines pinning snapshot, adapter/model revisions, cohort,
  cutoff, horizon, and denominators, with immediate suspension on `REGRESSED` (F26).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .context import ContextCompileError, compile_context_packet
from .policy import PolicySnapshot, classify_policy_change, utc_now

ESCAPE_STATES = frozenset(
    {"CONFIRMED_ESCAPE", "SUSPECTED_ESCAPE", "UNRELATED_FIX", "UNRESOLVED", "MISSING_EXPOSURE"}
)
RECONCILE_CLASSES = frozenset({"COVERED", "UNRECORDED", "NEEDS_JUDGMENT", "UNOBSERVABLE"})


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def sanitize_external_text(raw: Any, max_len: int = 160) -> str:
    """Parse external natural language into a bounded, single-line plain field (F22)."""
    if not isinstance(raw, str):
        return ""
    cleaned = " ".join(raw.replace("\r", " ").replace("\n", " ").split())
    return cleaned[:max_len]


def reconcile_authoritative(
    *,
    admitted_episodes: dict[str, dict[str, Any]],
    git_commits: list[dict[str, Any]],
    pull_requests: list[dict[str, Any]],
    orchestrator_receipts: list[dict[str, Any]],
    transcripts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Reconcile authoritative Git/PR/receipt IDs first; enrich with transcripts second (F22, Cut #6)."""
    admitted_shas = {
        ep.get("merged_sha") for ep in admitted_episodes.values() if ep.get("merged_sha")
    }
    receipt_shas = {r.get("head_sha") for r in orchestrator_receipts if r.get("head_sha")}
    receipt_prs = {r.get("pr_number") for r in orchestrator_receipts if r.get("pr_number") is not None}
    pr_by_sha = {p.get("merge_commit_sha"): p for p in pull_requests if p.get("merge_commit_sha")}

    items: list[dict[str, Any]] = []
    counts = {k: 0 for k in RECONCILE_CLASSES}

    # 1. Authoritative Git commits & PRs
    for commit in git_commits:
        sha = str(commit.get("sha") or "")
        pr = pr_by_sha.get(sha)
        pr_num = pr.get("number") if pr else commit.get("pr_number")
        subject = sanitize_external_text(commit.get("subject", ""))
        if sha in admitted_shas or sha in receipt_shas or (pr_num is not None and pr_num in receipt_prs):
            cls = "COVERED"
        elif pr is not None:
            cls = "UNRECORDED"
        else:
            cls = "NEEDS_JUDGMENT"
        counts[cls] += 1
        items.append({"source": "git", "id": sha, "pr_number": pr_num, "summary": subject, "classification": cls})

    # 2. Secondary transcript enrichment (never trusted as ground truth or executable policy)
    for tx in transcripts or []:
        tx_id = str(tx.get("session_id") or "unknown")
        if tx.get("missing") or tx.get("unreadable") or not tx.get("harness_supported", True):
            cls = "UNOBSERVABLE"
        elif tx.get("head_sha") in receipt_shas or tx.get("episode_id") in admitted_episodes:
            cls = "COVERED"
        elif tx.get("substantive_edits") or tx.get("recovery_command_detected"):
            cls = "UNRECORDED"
        else:
            cls = "NEEDS_JUDGMENT"
        counts[cls] += 1
        items.append(
            {
                "source": "transcript",
                "id": tx_id,
                "harness": sanitize_external_text(tx.get("harness", ""), 32),
                "summary": sanitize_external_text(tx.get("summary", "")),
                "recovery_detected": bool(tx.get("recovery_command_detected")),
                "classification": cls,
            }
        )

    total = len(items)
    unobservable_ratio = (counts["UNOBSERVABLE"] / total) if total else 0.0
    return {
        "counts": counts,
        "total": total,
        "unobservable_ratio": unobservable_ratio,
        "items": items,
    }


def attribute_escapes(
    episodes: dict[str, dict[str, Any]],
    followups: list[dict[str, Any]],
    *,
    settle_days: int = 14,
    now: str | None = None,
) -> dict[str, Any]:
    """Classify delayed post-merge outcomes into 5 explicit attribution states (F20).

    Never treats missing exposure or unresolved attribution as zero escapes.
    """
    current_dt = _parse_iso(now) if now else datetime.now(timezone.utc)
    by_episode: dict[str, list[dict[str, Any]]] = {}
    for fu in followups:
        ep_id = str(fu.get("episode_id") or "")
        if ep_id:
            by_episode.setdefault(ep_id, []).append(fu)

    records: dict[str, dict[str, Any]] = {}
    counts = {k: 0 for k in ESCAPE_STATES}
    counts["CLEAN_SETTLED"] = 0
    counts["PENDING_SETTLE"] = 0

    for ep_id, ep in episodes.items():
        if ep.get("outcome") != "MERGED":
            continue
        anchor_ts = ep.get("deployed_at") or ep.get("merged_at")
        if not anchor_ts:
            state = "MISSING_EXPOSURE"
            counts[state] += 1
            records[ep_id] = {"episode_id": ep_id, "state": state, "settled": False}
            continue

        anchor_dt = _parse_iso(anchor_ts)
        settled = current_dt >= anchor_dt + timedelta(days=int(settle_days))
        fus = by_episode.get(ep_id, [])

        # Explicit precedence: confirmed > suspected > unresolved > unrelated > clean/pending
        fu_states = {str(f.get("attribution") or "UNRESOLVED") for f in fus}
        if "CONFIRMED_ESCAPE" in fu_states:
            state = "CONFIRMED_ESCAPE"
        elif "SUSPECTED_ESCAPE" in fu_states:
            state = "SUSPECTED_ESCAPE"
        elif "UNRESOLVED" in fu_states:
            state = "UNRESOLVED"
        elif fus and fu_states <= {"UNRELATED_FIX"}:
            state = "UNRELATED_FIX"
        elif settled:
            state = "CLEAN_SETTLED"
        else:
            state = "PENDING_SETTLE"

        counts[state] += 1
        records[ep_id] = {
            "episode_id": ep_id,
            "state": state,
            "settled": settled,
            "anchor_source": "deployed_at" if ep.get("deployed_at") else "merged_at",
            "anchor_at": anchor_ts,
            "followup_count": len(fus),
        }

    settled_known = counts["CLEAN_SETTLED"] + counts["UNRELATED_FIX"] + counts["CONFIRMED_ESCAPE"]
    return {
        "counts": counts,
        "settled_attributable_n": settled_known,
        "confirmed_escapes": counts["CONFIRMED_ESCAPE"],
        "suspected_escapes": counts["SUSPECTED_ESCAPE"],
        "records": records,
    }


def zero_escape_upper_bound(settled_n: int, *, confidence: float = 0.95) -> float:
    """Exact one-sided upper confidence bound on true escape rate when 0 escapes observed (F18)."""
    if settled_n <= 0:
        return 1.0
    return 1.0 - ((1.0 - confidence) ** (1.0 / settled_n))


def check_statistical_eligibility(
    *,
    settled_n: int,
    confirmed_escapes: int,
    max_allowed_escape_bound: float = 0.05,
    min_settled: int = 60,
    confidence: float = 0.95,
) -> dict[str, Any]:
    """Separate scheduling cadence from statistical eligibility (F18)."""
    if settled_n < min_settled:
        upper = zero_escape_upper_bound(settled_n, confidence=confidence) if confirmed_escapes == 0 else None
        return {
            "status": "INSUFFICIENT_DATA",
            "settled_n": settled_n,
            "min_settled": min_settled,
            "confirmed_escapes": confirmed_escapes,
            "one_sided_zero_escape_upper_bound": upper,
            "reason": f"settled exposure {settled_n} < required minimum {min_settled}",
        }
    if confirmed_escapes == 0:
        upper = zero_escape_upper_bound(settled_n, confidence=confidence)
        if upper > max_allowed_escape_bound:
            return {
                "status": "INSUFFICIENT_DATA",
                "settled_n": settled_n,
                "confirmed_escapes": 0,
                "one_sided_zero_escape_upper_bound": upper,
                "reason": f"95% upper bound {upper:.3f} exceeds margin {max_allowed_escape_bound:.3f}",
            }
        return {
            "status": "ELIGIBLE",
            "settled_n": settled_n,
            "confirmed_escapes": 0,
            "one_sided_zero_escape_upper_bound": upper,
        }
    observed_rate = confirmed_escapes / settled_n
    status = "EXCEEDS_MARGIN" if observed_rate > max_allowed_escape_bound else "ELIGIBLE"
    return {
        "status": status,
        "settled_n": settled_n,
        "confirmed_escapes": confirmed_escapes,
        "observed_escape_rate": observed_rate,
    }


def stratified_cohort_report(
    parent_tasks: dict[str, dict[str, Any]],
    *,
    compare_field: str = "effort",
    variant_a: str = "low",
    variant_b: str = "high",
    strata_keys: tuple[str, ...] = ("difficulty", "risk", "kind", "repo", "harness"),
    min_per_stratum: int = 5,
) -> dict[str, Any]:
    """Compare variants ONLY within overlapping strata using fixed cohort weights (F19, Cut #3)."""
    strata: dict[tuple[Any, ...], dict[str, list[dict[str, Any]]]] = {}
    agg = {variant_a: {"pass": 0, "n": 0}, variant_b: {"pass": 0, "n": 0}}

    for task in parent_tasks.values():
        attrs = task.get("pre_attributes") or {}
        val = attrs.get(compare_field)
        if val not in (variant_a, variant_b):
            continue
        passed = 1 if task.get("outcome") == "MERGED" else 0
        agg[val]["pass"] += passed
        agg[val]["n"] += 1
        key = tuple(attrs.get(k) for k in strata_keys)
        strata.setdefault(key, {variant_a: [], variant_b: []})[val].append(task)

    overlapping: list[dict[str, Any]] = []
    total_weight = 0
    weighted_a = 0.0
    weighted_b = 0.0
    for key, bucket in sorted(strata.items()):
        na, nb = len(bucket[variant_a]), len(bucket[variant_b])
        if na < min_per_stratum or nb < min_per_stratum:
            continue
        pa = sum(1 for t in bucket[variant_a] if t.get("outcome") == "MERGED") / na
        pb = sum(1 for t in bucket[variant_b] if t.get("outcome") == "MERGED") / nb
        weight = na + nb
        total_weight += weight
        weighted_a += pa * weight
        weighted_b += pb * weight
        overlapping.append(
            {
                "stratum": dict(zip(strata_keys, key)),
                f"{variant_a}_n": na,
                f"{variant_a}_pass_rate": pa,
                f"{variant_b}_n": nb,
                f"{variant_b}_pass_rate": pb,
                "delta_a_minus_b": pa - pb,
                "weight": weight,
            }
        )

    agg_a = (agg[variant_a]["pass"] / agg[variant_a]["n"]) if agg[variant_a]["n"] else None
    agg_b = (agg[variant_b]["pass"] / agg[variant_b]["n"]) if agg[variant_b]["n"] else None

    if not overlapping:
        return {
            "status": "ABSTAIN",
            "reason": "no overlapping strata meet minimum sample size",
            "aggregate_unadjusted": {variant_a: agg_a, variant_b: agg_b},
            "overlapping_strata": [],
            "simpson_reversal_detected": False,
            "auto_optimization_permitted": False,
        }

    strat_a = weighted_a / total_weight
    strat_b = weighted_b / total_weight
    agg_diff = (agg_a - agg_b) if (agg_a is not None and agg_b is not None) else 0.0
    strat_diff = strat_a - strat_b
    simpson = (agg_diff > 0 and strat_diff < 0) or (agg_diff < 0 and strat_diff > 0)

    return {
        "status": "DESCRIPTIVE_ONLY",
        "compare_field": compare_field,
        "variant_a": variant_a,
        "variant_b": variant_b,
        "aggregate_unadjusted": {variant_a: agg_a, variant_b: agg_b, "delta_a_minus_b": agg_diff},
        "stratified_weighted": {variant_a: strat_a, variant_b: strat_b, "delta_a_minus_b": strat_diff},
        "simpson_reversal_detected": simpson,
        "overlapping_strata": overlapping,
        "auto_optimization_permitted": False,
    }


def summarize_uncensored_friction(episodes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Compute uncensored friction metrics with all admitted/blocked episodes in denominator (F32)."""
    total = len(episodes)
    if total == 0:
        return {
            "admitted_episodes": 0,
            "attempted_third_round_rate": 0.0,
            "episodes_with_unresolved_at_cap": 0,
            "avg_backward_transitions": 0.0,
            "avg_checkpoints": 0.0,
            "min_pre_checkpoint_headroom_bytes": None,
            "total_recovery_overhead_sec": 0.0,
        }
    third_rounds = 0
    unresolved_cap = 0
    backwards = 0
    checkpoints = 0
    min_hr: int | None = None
    recovery_sec = 0.0
    for ep in episodes.values():
        fr = ep.get("friction") or {}
        if fr.get("attempted_third_round"):
            third_rounds += 1
        if int(fr.get("unresolved_at_cap", 0)) > 0:
            unresolved_cap += 1
        backwards += int(fr.get("backward_transitions", 0))
        checkpoints += int(fr.get("checkpoints", 0))
        recovery_sec += float(fr.get("recovery_overhead_sec", 0.0))
        hr = fr.get("min_pre_checkpoint_headroom_bytes")
        if hr is not None:
            min_hr = hr if min_hr is None else min(min_hr, hr)
    return {
        "admitted_episodes": total,
        "attempted_third_round_rate": third_rounds / total,
        "episodes_with_unresolved_at_cap": unresolved_cap,
        "avg_backward_transitions": backwards / total,
        "avg_checkpoints": checkpoints / total,
        "min_pre_checkpoint_headroom_bytes": min_hr,
        "total_recovery_overhead_sec": recovery_sec,
    }


def check_observability_health(
    *,
    reconciliation_report: dict[str, Any],
    seeded_regression_detection_rate: float,
    required_check_coverage: float,
    max_unobservable_ratio: float = 0.10,
) -> dict[str, Any]:
    """Anti-Goodhart promotion blocker: declining observability blocks policy promotion (F21)."""
    blockers: list[str] = []
    unobs = float(reconciliation_report.get("unobservable_ratio", 0.0))
    if unobs > max_unobservable_ratio:
        blockers.append(f"unobservable ratio {unobs:.2f} exceeds {max_unobservable_ratio:.2f}")
    if seeded_regression_detection_rate < 1.0:
        blockers.append(
            f"seeded regression detection rate {seeded_regression_detection_rate:.2f} < 1.00"
        )
    if required_check_coverage < 1.0:
        blockers.append(f"required check coverage {required_check_coverage:.2f} < 1.00")
    return {
        "healthy": not blockers,
        "promotion_blocked": bool(blockers),
        "blockers": blockers,
    }


def deterministic_compatibility_check(
    current: PolicySnapshot,
    candidate: PolicySnapshot,
    *,
    context_eval_cases: list[dict[str, Any]] | None = None,
    seeded_incident_fixtures: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Offline deterministic replay ONLY; candidate escape outcome is explicitly UNKNOWN (F16, Cut #2)."""
    diff = classify_policy_change(current, candidate)
    recall_failures: list[str] = []
    for idx, case in enumerate(context_eval_cases or []):
        try:
            compiled = compile_context_packet(
                candidate,
                task_summary=str(case.get("task_summary", "eval")),
                action=str(case.get("action", "")),
                subjects=case.get("subjects") or [],
            )
            expected_ids = set(case.get("expected_mandatory_ids") or [])
            missing = sorted(expected_ids - set(compiled.mandatory_ids))
            if missing:
                recall_failures.append(f"case[{idx}] missing mandatory rules: {', '.join(missing)}")
        except ContextCompileError as exc:
            recall_failures.append(f"case[{idx}] compile failed: {exc}")

    # Verify known seeded incident fixtures remain blocked by candidate never_run / required checks.
    fixture_failures: list[str] = []
    cand_checks = set(candidate.guards.get("required_checks", []))
    cand_never_run = candidate.guards.get("never_run", [])
    import re

    for fx in seeded_incident_fixtures or []:
        fid = str(fx.get("id", "fixture"))
        req_check = fx.get("requires_check")
        if req_check and req_check not in cand_checks:
            fixture_failures.append(f"{fid}: candidate omits required check {req_check}")
        blocked_cmd = fx.get("must_block_command")
        if blocked_cmd and not any(re.search(pat, blocked_cmd) for pat in cand_never_run):
            fixture_failures.append(f"{fid}: candidate no longer blocks command {blocked_cmd!r}")

    rollback_compatible = current.data.get("schema_version") == candidate.data.get("schema_version")
    passed = (not recall_failures) and (not fixture_failures) and rollback_compatible

    return {
        "deterministic_checks_passed": passed,
        "candidate_escape_outcome": "UNKNOWN",
        "requires_prospective_evaluation": bool(diff["reduces_verification"]),
        "policy_diff": diff,
        "mandatory_recall_100_percent": not recall_failures,
        "recall_failures": recall_failures,
        "seeded_fixtures_preserved": not fixture_failures,
        "fixture_failures": fixture_failures,
        "rollback_compatible": rollback_compatible,
    }


def create_audit_baseline(
    snapshot: PolicySnapshot,
    *,
    adapter_versions: dict[str, str],
    model_versions: dict[str, str],
    cohort_spec: dict[str, Any],
    dataset_cutoff: str,
    settle_days: int,
    denominators: dict[str, int],
    metrics: dict[str, float],
) -> dict[str, Any]:
    """Pin full reproducible audit baseline (never reconstructed with hindsight) (F26)."""
    return {
        "captured_at": utc_now(),
        "policy_digest": snapshot.digest,
        "policy_version": snapshot.policy_version,
        "policy_contents": snapshot.data,
        "adapter_versions": dict(adapter_versions),
        "model_versions": dict(model_versions),
        "cohort_spec": dict(cohort_spec),
        "dataset_cutoff": dataset_cutoff,
        "settle_days": int(settle_days),
        "denominators": dict(denominators),
        "metrics": dict(metrics),
    }


def evaluate_audit(
    baseline: dict[str, Any],
    after_metrics: dict[str, float],
    *,
    settled_n: int,
    confirmed_escapes: int,
    min_settled: int = 60,
    max_escape_rate_regression: float = 0.0,
) -> dict[str, Any]:
    """Compare baseline vs post-promotion outcomes; flag immediate suspension on REGRESSED (F18, F26)."""
    before_escape = float(baseline["metrics"].get("escape_rate", 0.0))
    after_escape = (confirmed_escapes / settled_n) if settled_n > 0 else 0.0

    # Immediate safety regression check even before full min_settled if confirmed escapes already exceed baseline!
    if settled_n > 0 and (after_escape - before_escape) > max_escape_rate_regression and confirmed_escapes > 0:
        return {
            "verdict": "REGRESSED",
            "suspend_policy_immediately": True,
            "reason": f"confirmed escape rate regressed ({before_escape:.3f} -> {after_escape:.3f})",
            "settled_n": settled_n,
            "confirmed_escapes": confirmed_escapes,
        }

    elig = check_statistical_eligibility(
        settled_n=settled_n,
        confirmed_escapes=confirmed_escapes,
        min_settled=min_settled,
    )
    if elig["status"] == "INSUFFICIENT_DATA":
        return {
            "verdict": "INSUFFICIENT_DATA",
            "suspend_policy_immediately": False,
            "reason": elig["reason"],
            "settled_n": settled_n,
            "confirmed_escapes": confirmed_escapes,
        }

    before_cost = baseline["metrics"].get("tokens_per_settled_parent_task")
    after_cost = after_metrics.get("tokens_per_settled_parent_task")
    if before_cost and after_cost and after_cost > before_cost * 1.25:
        return {
            "verdict": "REGRESSED",
            "suspend_policy_immediately": True,
            "reason": f"total orchestration cost regressed ({before_cost:.0f} -> {after_cost:.0f})",
            "settled_n": settled_n,
            "confirmed_escapes": confirmed_escapes,
        }

    return {
        "verdict": "CONFIRMED",
        "suspend_policy_immediately": False,
        "settled_n": settled_n,
        "confirmed_escapes": confirmed_escapes,
    }

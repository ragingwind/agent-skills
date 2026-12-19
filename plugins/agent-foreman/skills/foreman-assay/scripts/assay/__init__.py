"""Assay: separated, independently versioned verification & control core for Agent Foreman.

Pure Python 3.11+ standard library package consumed by `agent-foreman` scripts
and independently testable/updatable via unit, E2E, SIGKILL chaos, and live probes.
"""
from __future__ import annotations

from pathlib import Path

ASSAY_VERSION = (Path(__file__).resolve().parent / "VERSION").read_text(encoding="utf-8").strip()

from .context import CompiledContext, ContextCompileError, build_derived_nav, compile_context_packet, select_mandatory_rules
from .evidence import (
    ApprovalStore,
    EvidenceError,
    EvidenceStore,
    FindingTracker,
    PublicationCoordinator,
    PublishDecision,
    can_publish,
    classify_gate_failure,
    evaluate_rebase_reuse,
)
from .handoff import HandoffConflictError, HandoffError, HandoffStore
from .harness import (
    CAPABILITY_MATRIX,
    HarnessCapabilityError,
    capability_matrix,
    check_workflow_requirements,
    evaluate_guard_call,
    harness_capabilities,
    run_adapter_contract_checks,
    validate_never_run_patterns,
)
from .ledger import EpisodeLedger, LedgerError, stable_event_id
from .outer import (
    attribute_escapes,
    check_observability_health,
    check_statistical_eligibility,
    create_audit_baseline,
    deterministic_compatibility_check,
    evaluate_audit,
    reconcile_authoritative,
    stratified_cohort_report,
    summarize_uncensored_friction,
    zero_escape_upper_bound,
)
from .policy import (
    PolicyError,
    PolicySnapshot,
    PolicyStore,
    classify_policy_change,
    default_policy_data,
    validate_policy,
)
from .state import (
    ALLOWED_TRANSITIONS,
    INTERRUPTION_STATES,
    STATES,
    TERMINAL_STATES,
    BudgetExhaustedError,
    StaleAttemptError,
    StaleOwnerError,
    StateError,
    TaskStateStore,
    classify_stall,
    reclassify_actual_diff,
    validate_split,
)
from .verify import format_report, run_verification

__all__ = [
    "ASSAY_VERSION",
    "PolicyError",
    "PolicySnapshot",
    "PolicyStore",
    "classify_policy_change",
    "default_policy_data",
    "validate_policy",
    "EpisodeLedger",
    "LedgerError",
    "stable_event_id",
    "STATES",
    "INTERRUPTION_STATES",
    "TERMINAL_STATES",
    "ALLOWED_TRANSITIONS",
    "StateError",
    "StaleOwnerError",
    "StaleAttemptError",
    "BudgetExhaustedError",
    "TaskStateStore",
    "classify_stall",
    "validate_split",
    "reclassify_actual_diff",
    "EvidenceError",
    "EvidenceStore",
    "ApprovalStore",
    "FindingTracker",
    "PublicationCoordinator",
    "PublishDecision",
    "can_publish",
    "classify_gate_failure",
    "evaluate_rebase_reuse",
    "CompiledContext",
    "ContextCompileError",
    "select_mandatory_rules",
    "compile_context_packet",
    "build_derived_nav",
    "HandoffError",
    "HandoffConflictError",
    "HandoffStore",
    "CAPABILITY_MATRIX",
    "HarnessCapabilityError",
    "capability_matrix",
    "harness_capabilities",
    "check_workflow_requirements",
    "validate_never_run_patterns",
    "evaluate_guard_call",
    "run_adapter_contract_checks",
    "reconcile_authoritative",
    "attribute_escapes",
    "zero_escape_upper_bound",
    "check_statistical_eligibility",
    "stratified_cohort_report",
    "summarize_uncensored_friction",
    "check_observability_health",
    "deterministic_compatibility_check",
    "create_audit_baseline",
    "evaluate_audit",
    "run_verification",
    "format_report",
]

# Agent Foreman Dual-Loop Engine

> **Separated, independently versioned execution and policy evolution core** (`scripts/engine/`)

`scripts/engine/` isolates Agent Foreman's durable state machine, trust boundaries (evidence, approvals, publication), fail-closed context compilation, crash-safe checkpoint handoffs, cross-harness capability checks, and episode-boundary policy audits into a **pure Python 3.11+ standard-library package**.

Foreman scripts (`hook.py`, `memory.py`, `session.py`, `gate.py`, `retro.py`, `bundle.py`) consume this core directly while allowing the engine to be tested, fault-injected, and updated independently.

---

## Why a Separated Core

Long-running agent orchestrators fail silently in four recurring ways:

1. **Broken trust boundaries**: reading gate/review inputs from worker-writable folders, treating a non-empty `Person:` line as human approval, or letting `never_run` hooks fail open on exceptions.
2. **Ambiguous state & crash loss**: overloading a single `stop` state for completion, human waits, and infra failures; advancing transcript cursors before persisting usage events; renaming a single handoff file without transferring ownership (`claim`).
3. **Silent mandatory rule loss**: dropping mandatory structured rules behind a `limit=10` cap or post-compilation truncation.
4. **Invalid self-optimization**: treating offline replay as proof of zero escapes on unexecuted steps, computing metrics only on succeeded tasks (survivorship bias), or falling for Simpson's paradox on confounded difficulty strata.

`scripts/engine/` enforces these invariants in one authoritative, decoupled package.

---

## Module Layout

```text
plugins/agent-foreman/scripts/engine/
├── VERSION        # Independent semantic version (e.g. 0.1.0)
├── __init__.py    # Public API and ENGINE_VERSION
├── policy.py      # Single immutable PolicySnapshot@<digest>, atomic validation, suspension, rollback
├── ledger.py      # Append-only EpisodeLedger, total orchestration cost, event-before-cursor writes
├── state.py       # 12-state durable FSM, owner_generation fencing, finite budgets, bounded splits, stall classifier
├── evidence.py    # Orchestrator-owned evidence/, input-bound approvals, persistent finding_uid, can_publish(), split publication
├── context.py     # Fail-closed context compiler, cache-stable prefix, derived-only _nav.md builder
├── handoff.py     # Generation-fenced checkpoint handoffs with idempotent ACK after reconciliation
├── harness.py     # Claude/Codex/Antigravity capability matrix, fail-closed guard evaluation, adapter contracts
├── outer.py       # Authoritative Git/PR/receipt reconciler, 5-state escape attribution, stratified cohorts, deterministic replay
├── verify.py      # 7 live end-to-end, multi-process race, adversarial attack, and environment doctor probes (`cli.py verify`)
└── cli.py         # Standalone CLI for live verification, policies, harness capabilities, and ledger summaries
```

---

## Core Architecture

### 1. Two-Contract Loop Boundary

The Inner Loop (per-task execution) and Outer Loop (episode-boundary audit and policy proposals) communicate strictly through two contracts:

- **`PolicySnapshot@<digest>` (immutable)**: combines `routing`, `context_rules`, `guards`, `budgets`, and `independence_by_risk` into one document validated and activated atomically. Every episode pins its `policy_digest` at `ADMITTED`; active tasks never have policy silently mutated underneath them.
- **`EpisodeLedger` (append-only JSONL)**: registers every task at `ADMITTED` and accounts for all outcomes (including failed, cancelled, and blocked work) and **total orchestration cost per settled parent task** across retries, failed attempts, splits, reviewer startup, cache misses, and human interventions.

On emergency triggers (such as a production escape), the engine suspends new admissions to the affected digest and places targeted in-flight tasks in `WAITING_HUMAN` rather than mutating policy mid-task.

### 2. Durable States & Trust Boundaries

- **12 durable states**: `ADMITTED`, `PLANNING`, `WAITING_HUMAN`, `RUNNING`, `VERIFYING`, `READY_TO_MERGE`, `WAITING_HUMAN_MERGE`, `MERGED`, `BLOCKED_INFRA`, `BLOCKED_GUARD`, `FAILED`, `CANCELLED`.
- **Single ownership**: every transition validates monotonic `(owner_generation, attempt_id)` and rejects superseded owners or stale attempts.
- **Orchestrator-owned evidence**: worker submissions cannot be written directly into `evidence/`; every captured verifier record is integrity-sealed with a SHA-256 digest.
- **Input-bound human approvals**: each approval binds `(action, task_id, head_sha, policy_digest, expires_at)` and invalidates immediately if any bound input changes.
- **Single publication predicate `can_publish()`**: requires `phase == FINAL`, zero unauthorized skips, matching gate digest, current `head_sha` and tree digest, explicit coverage of every required CI check ID, and risk-appropriate verifier independence.

### 3. Foreman Script Integration

| Foreman script | How it uses `engine` |
| --- | --- |
| `hook.py` | Evaluates `never_run` and merge/edit guards via `engine.harness.evaluate_guard_call` (fail-closed exit 2) and persists `BLOCKED_GUARD` independently via `EvidenceStore.record_guard_block` when `AF_EVIDENCE_DIR` is set |
| `memory.py` | Selects the complete mandatory set (all pinned + matching structured `rule` entries) before applying optional limits, verifies post-assembly inclusion, and raises `ContextCompileError` in `strict=True` mode |
| `session.py` | Persists turn usage events (`fsync` + `event_id` dedup) before advancing cursors, exposes `telemetry_capability(harness)`, and places pinned mandatory rules before volatile timestamps in handoffs |
| `gate.py` | Tags gate run reports with explicit `phase` (`FINAL` vs `DIAGNOSTIC`/`BEFORE_READY`/`BEFORE_QA`), `publication_authorized`, and typed `failure_classifications` |
| `retro.py` | Marks offline `replay()` output with `candidate_escape_outcome: "UNKNOWN"` and `requires_prospective_evaluation` |
| `bundle.py` | Bundles `scripts/engine/` alongside `scripts/adapters/` for remote worker machines |

---

## Quickstart (Copyable Commands)

### 0. One-command live verification (recommended after install or upgrade)

Runs 7 non-mocked probes inside an isolated temporary sandbox (touching zero user files): a real 4-process OS `fcntl.flock` race, crash-recovery boundaries, live `hook.py` fail-closed & tamper attacks, live `memory.py`/`session.py` invariants, a 5-case `can_publish()` attack matrix, Simpson's paradox & anti-Goodhart traps, and an environment/harness doctor.

```sh
python3 plugins/agent-foreman/scripts/engine/cli.py verify
# Machine-readable JSON for CI, or inspect a real harness/store read-only:
python3 plugins/agent-foreman/scripts/engine/cli.py verify --harness codex --json
```

### 1. Inspect engine version and harness capabilities

```sh
python3 plugins/agent-foreman/scripts/engine/cli.py version
python3 plugins/agent-foreman/scripts/engine/cli.py harness matrix
```

Verify whether a harness satisfies a workflow's required capabilities before dispatch:

```sh
python3 plugins/agent-foreman/scripts/engine/cli.py harness check codex --require guard_enforcement=true --require usage_telemetry=MEASURED
python3 plugins/agent-foreman/scripts/engine/cli.py harness check antigravity --require usage_telemetry=MEASURED
```

### 2. Initialize, validate, and inspect policies and ledger

```sh
# Initialize a store with a validated baseline PolicySnapshot
python3 plugins/agent-foreman/scripts/engine/cli.py policy init --store /tmp/foreman-engine

# Atomically validate a policy file (regexes, mandatory rule budget, explicit check IDs)
python3 plugins/agent-foreman/scripts/engine/cli.py policy validate /tmp/foreman-engine/policies/policy@*.json

# Print admission-to-settlement summary and uncensored friction metrics
python3 plugins/agent-foreman/scripts/engine/cli.py ledger summary --store /tmp/foreman-engine
```

### 3. Suspend and roll back a regressed policy

```sh
python3 plugins/agent-foreman/scripts/engine/cli.py policy suspend \
  --store /tmp/foreman-engine \
  --digest policy@<digest> \
  --reason "production escape #123" \
  --actor hkmoon

python3 plugins/agent-foreman/scripts/engine/cli.py policy rollback \
  --store /tmp/foreman-engine \
  --approval-id apr-<id> \
  --actor hkmoon \
  --reason "restore previous approved snapshot"
```

---

## Cross-Harness Capability Matrix

Only capabilities backed by adapter contract checks are declared. Workflows requiring unavailable capabilities fail fast at admission instead of degrading silently.

| Harness | `guard_enforcement` | `usage_telemetry` | `handoff_delivery` | `transcript_enrichment` | `watcher_survival` |
| --- | --- | --- | --- | --- | --- |
| `claude` | `true` | `MEASURED` | `HOOK_INJECT` | `true` | `true` |
| `codex` | `true` | `MEASURED` | `HOOK_INJECT` | `true` | `true` |
| `antigravity` | `false` | `UNAVAILABLE` | `MANUAL_RESTART` | `true` | `false` |

---

## Testing & Deterministic Fault-Injection Bar

Run the engine suites independently or as part of the full repository test suite:

```sh
# 1. Core unit/contract tests + deterministic fault-injection suite + Foreman integration
(cd tests && python3 -m unittest test_engine_core test_engine_fault_injection test_engine_foreman_integration -v)

# 2. Full repository suite
(cd tests && python3 -m unittest discover -q)
```

### Mandatory Fault-Injection Acceptance Scenarios (`test_engine_fault_injection.py`)
1. Crash before/after `claim` transfer + concurrent dual startup -> single valid `owner_generation`
2. Crash after `claim` and before handoff ACK + duplicate consumption -> zero lost handoffs, idempotent recovery
3. Lost response after remote merge -> authoritative remote reconciliation prevents duplicate merges and premature archiving
4. Crash after ledger event write and before cursor advance -> deterministic `event_id` deduplication and clean cursor recovery
5. 12 simultaneous mandatory structured rules and tight budget -> zero silent drops, fail-closed `ContextCompileError`, stable cache prefix
6. Invalid `never_run` regex, evidence file tampering, and cross-harness contract checks -> fail-closed blocking and immediate tamper detection

---

## Versioning & Upgrade Rules

1. Bump `scripts/engine/VERSION` using SemVer whenever engine behavior or public contracts change.
2. Before any breaking `schema_version` change to `PolicySnapshot`, verify rollback compatibility (`PolicyStore.activate`) and ship a migration path.
3. All engine changes must pass `test_engine_fault_injection.py` and the full `tests/` suite across Python 3.11–3.13 before merge.

## Related Docs

- [한국어 가이드 (ENGINE.kr.md)](ENGINE.kr.md)
- [Agent Foreman README](README.md)
- [Agent Foreman Architecture](ARCHITECTURE.md)

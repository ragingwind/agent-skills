# Assay — Independent Verification & Control Core for Agent Foreman

> **Self-contained, independently versioned verification and control skill** (`skills/foreman-assay/`)

On a foundry floor, an **assay** tests the metal independently before stamping the hallmark — no self-report, no honor system. `skills/foreman-assay/` brings that boundary to Agent Foreman as one self-contained skill directory (`SKILL.md`, `ASSAY.md`, and `scripts/assay/`): a pure Python 3.11+ standard-library package that enforces single ownership, immutable policies, tamper-evident evidence, input-bound approvals, fail-closed guards and context compilation, crash-safe handoffs, and statistically sound episode audits.

Foreman scripts (`hook.py`, `memory.py`, `session.py`, `gate.py`, `retro.py`, `bundle.py`) consume `assay` directly while allowing the core to be tested, chaos-verified, and upgraded independently.

---

## Why a Separated Core

Long-running coding-agent orchestrators fail silently in four recurring ways:

1. **Broken trust boundaries**: reading gate/review inputs from worker-writable folders, treating a non-empty `Person:` string as human approval, or letting `never_run` hooks fail open on exceptions.
2. **Ambiguous state & crash loss**: overloading `stop` for completion, human waits, and infra failures; advancing transcript cursors before persisting usage events; renaming a single handoff file without transferring ownership (`claim`).
3. **Silent mandatory rule loss**: dropping mandatory structured rules behind a `limit=10` cap or post-compilation truncation.
4. **Invalid self-optimization**: treating offline replay as proof of zero escapes on unexecuted steps, computing metrics only on succeeded tasks (survivorship bias), or falling for Simpson's paradox on confounded difficulty strata.

`skills/foreman-assay/scripts/assay/` enforces these invariants in one authoritative, decoupled package.

---

## Module Layout

```text
plugins/agent-foreman/skills/foreman-assay/
├── SKILL.md           # Thin /agent-foreman:foreman-assay entry point
├── ASSAY.md           # Architecture, contracts, and 4-layer verification guide
└── scripts/
    └── assay/
        ├── VERSION        # Independent semantic version (e.g. 0.1.0)
        ├── __init__.py    # Public API and ASSAY_VERSION
        ├── policy.py      # Single immutable PolicySnapshot@<digest>, atomic validation, suspension, rollback
        ├── ledger.py      # Append-only EpisodeLedger, total orchestration cost, event-before-cursor writes
        ├── state.py       # 12-state durable FSM, owner_generation fencing, finite budgets, bounded splits, stall classifier
        ├── evidence.py    # Orchestrator-owned evidence/, input-bound approvals, persistent finding_uid, can_publish(), split publication
        ├── context.py     # Fail-closed context compiler, cache-stable prefix, derived-only _nav.md builder
        ├── handoff.py     # Generation-fenced checkpoint handoffs with idempotent ACK after reconciliation
        ├── harness.py     # Claude/Codex/Antigravity capability matrix, fail-closed guard evaluation, adapter contracts
        ├── outer.py       # Authoritative Git/PR/receipt reconciler, 5-state escape attribution, stratified cohorts, deterministic replay
        ├── verify.py      # Live 7-probe verifier (6-proc OS race, SIGKILL, real Git merge, hook/memory/session, opt-in --live-harness)
        └── cli.py         # Standalone CLI for live verification, policies, harness capabilities, and ledger summaries
```

---

## Core Architecture

### 1. Two-Contract Loop Boundary

The Inner Loop (per-task execution) and Outer Loop (episode-boundary audit and policy proposals) communicate strictly through two contracts:

- **`PolicySnapshot@<digest>` (immutable)**: combines `routing`, `context_rules`, `guards`, `budgets`, and `independence_by_risk` into one document validated and activated atomically. Every episode pins its `policy_digest` at `ADMITTED`; active tasks never have policy mutated underneath them.
- **`EpisodeLedger` (append-only JSONL)**: registers every task at `ADMITTED` and accounts for all outcomes (including failed, cancelled, and blocked work) and **total orchestration cost per settled parent task** across retries, failed attempts, splits, reviewer startup, cache misses, and human interventions.

On emergency triggers (such as a production escape), Assay suspends new admissions to the affected digest and places targeted in-flight tasks in `WAITING_HUMAN` rather than mutating policy mid-task.

### 2. Durable States & Trust Boundaries

- **12 durable states**: `ADMITTED`, `PLANNING`, `WAITING_HUMAN`, `RUNNING`, `VERIFYING`, `READY_TO_MERGE`, `WAITING_HUMAN_MERGE`, `MERGED`, `BLOCKED_INFRA`, `BLOCKED_GUARD`, `FAILED`, `CANCELLED`.
- **Single ownership**: every transition validates monotonic `(owner_generation, attempt_id)` and rejects superseded owners or stale attempts.
- **Orchestrator-owned evidence**: worker submissions cannot be written directly into `evidence/`; every captured verifier record is integrity-sealed with a SHA-256 digest.
- **Input-bound human approvals**: each approval binds `(action, task_id, head_sha, policy_digest, expires_at)` and invalidates immediately if any bound input changes.
- **Single publication predicate `can_publish()`**: requires `phase == FINAL`, zero unauthorized skips, matching gate digest, current `head_sha` and tree digest, explicit coverage of every required CI check ID, and risk-appropriate verifier independence.

### 3. Foreman Script Integration

| Foreman script | How it uses `assay` |
| --- | --- |
| `hook.py` | Evaluates `never_run` and merge/edit guards via `assay.harness.evaluate_guard_call` (fail-closed exit 2) and persists `BLOCKED_GUARD` independently via `EvidenceStore.record_guard_block` when `AF_EVIDENCE_DIR` is set |
| `memory.py` | Selects the complete mandatory set (all pinned + matching structured `rule` entries) before applying optional limits, verifies post-assembly inclusion, and raises `ContextCompileError` in `strict=True` mode |
| `session.py` | Persists turn usage events (`fsync` + `event_id` dedup) before advancing cursors, exposes `telemetry_capability(harness)`, and places pinned mandatory rules before volatile timestamps in handoffs |
| `gate.py` | Tags gate run reports with explicit `phase` (`FINAL` vs `DIAGNOSTIC`/`BEFORE_READY`/`BEFORE_QA`), `publication_authorized`, and typed `failure_classifications` |
| `retro.py` | Marks offline `replay()` output with `candidate_escape_outcome: "UNKNOWN"` and `requires_prospective_evaluation` |
| `bundle.py` | Bundles `skills/foreman-assay/scripts/assay/` into the worker bundle's `scripts/assay/` runtime alongside `scripts/adapters/` |

---

## Quickstart (Copyable Commands)

### 1. Run live verification (recommended after install or upgrade)

Runs 7 non-mocked probes inside an isolated temporary sandbox (touching zero user files): a 6-process OS `fcntl.flock` claim race, real OS `SIGKILL` + torn-JSONL recovery, live `hook.py` fail-closed & tamper attacks, live `memory.py`/`session.py` invariants, a real bare-Git merge & `git ls-remote` reconciliation check, publication/statistical/anti-Goodhart checks, and an environment doctor.

```sh
python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py verify

# Machine-readable JSON for CI, or audit a real harness/store read-only:
python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py verify --harness codex --json

# Opt-in Layer 4 live binary & adapter contract check against an installed harness:
python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py verify --live-harness codex
```

### 2. Inspect version, harness capabilities, policies, and ledger

```sh
python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py version
python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py harness matrix
python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py harness check codex --require guard_enforcement=true --require usage_telemetry=MEASURED

# Initialize a store with a validated baseline PolicySnapshot
python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py policy init --store /tmp/foreman-assay

# Atomically validate a policy file (regexes, mandatory rule budget, explicit check IDs)
python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py policy validate /tmp/foreman-assay/policies/policy@*.json

# Print admission-to-settlement summary and uncensored friction metrics
python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py ledger summary --store /tmp/foreman-assay
```

### 3. Suspend and roll back a regressed policy

```sh
python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py policy suspend \
  --store /tmp/foreman-assay \
  --digest policy@<digest> \
  --reason "production escape #123" \
  --actor hkmoon

python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py policy rollback \
  --store /tmp/foreman-assay \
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

## 4-Layer Verification Model

Assay is verified across four distinct layers:

1. **Layer 1 — Deterministic unit & fault-injection suites** (`test_assay_core.py`, `test_assay_fault_injection.py`): state transitions, finite budgets, approval invalidation, `can_publish()` matrix, Simpson's paradox, 95% upper bounds, and pre/post-fault hooks.
2. **Layer 2 — Full Foreman + Git E2E pipeline** (`test_assay_e2e.py`): real bare Git remote, real `bundle.py` unpack, real `work.py`, `clone.py`, `memory.py`, `session.py`, `hook.py`, `gate.py`, `retro.py`, adversarial worker attacks, real `git merge` + post-push crash reconciliation via `git ls-remote`, archive, and ledger settlement.
3. **Layer 3 — Real OS `SIGKILL` chaos & multi-process contention** (`test_assay_e2e.py`, `assay/verify.py`): repeated `os.kill(pid, SIGKILL)` during active ledger writes + torn JSONL fragments + 6-process OS `fcntl.flock` claim races.
4. **Layer 4 — Opt-in live harness binary smoke check** (`cli.py verify --live-harness codex|claude|antigravity`): verifies installed harness binaries and live `hook.py` adapter contracts on developer machines or release checks.

```sh
# Run all 4 Assay test suites (unit, fault-injection, integration, full Git E2E + SIGKILL chaos)
(cd tests && python3 -m unittest test_assay_core test_assay_fault_injection test_assay_integration test_assay_e2e -v)

# Run the live 7-probe CLI verifier (add --live-harness codex for Layer 4)
python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py verify

# Run the entire repository test suite
(cd tests && python3 -m unittest discover -q)
```

---

## Versioning & Upgrade Rules

1. Bump `skills/foreman-assay/scripts/assay/VERSION` using SemVer whenever Assay behavior or public contracts change.
2. Before any breaking `schema_version` change to `PolicySnapshot`, verify rollback compatibility (`PolicyStore.activate`) and ship a migration path.
3. All Assay changes must pass `cli.py verify`, `test_assay_e2e.py`, `test_assay_fault_injection.py`, and the full `tests/` suite across Python 3.11–3.13 before merge.

## Related Docs

- [Assay companion skill (`SKILL.md`)](SKILL.md) — thin `/agent-foreman:foreman-assay` entry point for calling `cli.py` from chat
- [Agent Foreman README](../../README.md)
- [Agent Foreman Architecture](../../ARCHITECTURE.md)

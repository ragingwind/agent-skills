---
name: foreman-assay
description: >-
  Run Agent Foreman's Assay verification probes, check harness capability
  compatibility, validate or diff policy snapshots, inspect episode ledger
  accounting, or suspend/roll back a regressed policy using
  `scripts/assay/cli.py`. Use when verifying Foreman health after install or
  upgrade, diagnosing guard/handoff/ledger state, or auditing policy changes.
---

# Assay — Verification & Control CLI

Thin entry point for Agent Foreman's self-contained verification and control
skill (`scripts/assay/`). Core probe and schema checks live in code; this
skill guides calling `cli.py`, enforcing human-approval preconditions before
mutating commands, and interpreting its output. See [ASSAY.md](ASSAY.md)
for architecture and contract details.

Resolve `<assay>` as `scripts/assay/cli.py` relative to this file and run it
with `python3`.

## 1. Verify Foreman health (sandboxed, zero mutation)

Run the 7 live probes (6-process OS claim race, real OS `SIGKILL` & torn-JSONL
recovery, live `hook.py` fail-closed & tamper checks, live `memory.py` /
`session.py` invariants, real bare-Git merge reconciliation, publication &
anti-Goodhart traps, and environment doctor):

```sh
python3 <assay> verify
```

- Pass `--json` for machine-readable output.
- Pass `--store <path>` or `--policy <file>` to audit a live store or policy
  file read-only alongside the sandboxed probes. Note that `P7` exits `0`
  even when `--store` points to a missing, uninitialized, or suspended store
  and records admission status in its detail text (`store_admission=...`);
  always inspect and report `store_admission` explicitly, not just failed
  probes.
- Pass `--live-harness <claude|codex|antigravity>` to also run optional
  probe `P8`. `P8` executes live checks only for binary discovery,
  `--version`, and the `hook.py guard` subprocess; its transcript, handoff,
  and watcher adapter checks are simulated stubs, so `contract=6/6 PASS`
  does not validate live session telemetry, handoff delivery, or watcher
  recovery.

Report any failed probe verbatim with its probe ID (`P1`–`P8`), plus any
non-`ok` `store_admission` detail from `P7`, and stop without modifying
project files.

## 2. Check harness capabilities before running a workflow

```sh
python3 <assay> harness matrix
python3 <assay> harness check <claude|codex|antigravity> \
  --require guard_enforcement=true \
  --require usage_telemetry=MEASURED
```

If a check exits `2`, report the missing capabilities and refuse to silently
downgrade the workflow.

## 3. Validate, compare, suspend, or roll back policy snapshots

```sh
# Validate one PolicySnapshot file atomically
python3 <assay> policy validate <policy.json>

# Deterministic compatibility check (candidate escape outcome is always UNKNOWN)
python3 <assay> policy check-compat <current.json> <candidate.json>

# Inspect complete admission-to-settlement ledger summary and uncensored friction
python3 <assay> ledger summary --store <store-dir>
```

Mutating actions (`policy init`, `policy suspend`, `policy rollback`) require
explicit user confirmation first. Before running them, inspect the store
state directly:

- Use `policy init` only on an empty/uninitialized store—it activates the
  default snapshot without update approval and can overwrite an active store.
- `policy rollback` checks only that `--approval-id` is nonempty (it does not
  independently verify an approval record) and automatically clears
  suspension on the previous snapshot; confirm the exact current digest,
  previous target digest, and whether the target was suspended before running
  it.

```sh
python3 <assay> policy suspend --store <store-dir> --digest <policy@digest> \
  --reason "<reason>" --actor "<person>"

python3 <assay> policy rollback --store <store-dir> --approval-id <apr-id> \
  --actor "<person>" --reason "<reason>"
```

Never fabricate an `--approval-id`, never bypass a failed compatibility check,
and never summarize an offline replay as proving zero escapes on unexecuted
steps.

#!/usr/bin/env python3
"""Standalone CLI for Assay — independent verification & control core for Agent Foreman.

Examples:
  python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py version
  python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py verify
  python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py policy init --store /path/to/store
  python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py policy validate policy.json
  python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py harness matrix
  python3 plugins/agent-foreman/skills/foreman-assay/scripts/assay/cli.py ledger summary --store /path/to/store
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assay import ASSAY_VERSION
from assay.harness import capability_matrix, check_workflow_requirements
from assay.ledger import EpisodeLedger
from assay.outer import deterministic_compatibility_check, summarize_uncensored_friction
from assay.policy import PolicySnapshot, PolicyStore, default_policy_data, validate_policy
from assay.verify import format_report, run_verification


def _print_json(data: object) -> None:
    print(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="assay", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("version", help="Print Assay semantic version")

    p_ver = sub.add_parser("verify", help="Run live end-to-end, SIGKILL, and adversarial verification probes")
    p_ver.add_argument("--json", action="store_true", help="Emit machine-readable JSON report")
    p_ver.add_argument("--store", help="Optional real Assay store to audit read-only")
    p_ver.add_argument("--policy", help="Optional real policy JSON file to validate read-only")
    p_ver.add_argument("--harness", choices=("claude", "codex", "antigravity"), help="Optional harness to inspect")
    p_ver.add_argument(
        "--live-harness",
        choices=("claude", "codex", "antigravity"),
        help="Opt-in Layer 4 live smoke check against an installed harness CLI binary",
    )

    p_pol = sub.add_parser("policy", help="Inspect, initialize, validate, diff, suspend, or rollback policies")
    pol_sub = p_pol.add_subparsers(dest="policy_cmd", required=True)

    p_init = pol_sub.add_parser("init", help="Initialize store with a default validated PolicySnapshot")
    p_init.add_argument("--store", required=True)
    p_init.add_argument("--version", default="1.0.0")

    p_val = pol_sub.add_parser("validate", help="Validate a policy JSON file atomically")
    p_val.add_argument("file")

    p_diff = pol_sub.add_parser("check-compat", help="Deterministic compatibility check between two policies")
    p_diff.add_argument("current")
    p_diff.add_argument("candidate")

    p_susp = pol_sub.add_parser("suspend", help="Suspend new admissions to a policy digest")
    p_susp.add_argument("--store", required=True)
    p_susp.add_argument("--digest", required=True)
    p_susp.add_argument("--reason", required=True)
    p_susp.add_argument("--actor", required=True)

    p_rb = pol_sub.add_parser("rollback", help="Rollback to the previous approved policy snapshot")
    p_rb.add_argument("--store", required=True)
    p_rb.add_argument("--approval-id", required=True)
    p_rb.add_argument("--actor", required=True)
    p_rb.add_argument("--reason", default="rollback")

    p_har = sub.add_parser("harness", help="Inspect cross-harness capability matrix")
    har_sub = p_har.add_subparsers(dest="harness_cmd", required=True)
    har_sub.add_parser("matrix", help="Print declared capabilities per harness")
    p_hchk = har_sub.add_parser("check", help="Check whether a harness meets required capabilities")
    p_hchk.add_argument("harness")
    p_hchk.add_argument("--require", action="append", default=[], help="key=value (e.g. guard_enforcement=true)")

    p_led = sub.add_parser("ledger", help="Inspect admission-to-settlement episode ledger")
    led_sub = p_led.add_subparsers(dest="ledger_cmd", required=True)
    p_lsum = led_sub.add_parser("summary", help="Print complete outcome & total orchestration cost summary")
    p_lsum.add_argument("--store", required=True)

    args = parser.parse_args(argv)

    if args.cmd == "version":
        _print_json({"assay_version": ASSAY_VERSION})
        return 0

    if args.cmd == "verify":
        report = run_verification(
            store_path=args.store,
            policy_path=args.policy,
            harness=args.harness,
            live_harness=args.live_harness,
        )
        if args.json:
            _print_json(report)
        else:
            print(format_report(report))
        return 0 if report["ok"] else 1

    if args.cmd == "policy":
        if args.policy_cmd == "init":
            store = PolicyStore(args.store)
            snap = PolicySnapshot.create(default_policy_data(args.version))
            state = store.activate(snap, actor="cli", reason="init", require_approval_for_update=False)
            _print_json({"digest": snap.digest, "state": state})
            return 0
        if args.policy_cmd == "validate":
            raw = json.loads(Path(args.file).read_text(encoding="utf-8"))
            errors = validate_policy(raw)
            _print_json({"valid": not errors, "errors": errors})
            return 0 if not errors else 2
        if args.policy_cmd == "check-compat":
            cur = PolicySnapshot.from_dict(json.loads(Path(args.current).read_text(encoding="utf-8")))
            cand = PolicySnapshot.from_dict(json.loads(Path(args.candidate).read_text(encoding="utf-8")))
            report = deterministic_compatibility_check(cur, cand)
            _print_json(report)
            return 0 if report["deterministic_checks_passed"] else 2
        if args.policy_cmd == "suspend":
            store = PolicyStore(args.store)
            state = store.suspend_policy(args.digest, reason=args.reason, actor=args.actor)
            _print_json(state)
            return 0
        if args.policy_cmd == "rollback":
            store = PolicyStore(args.store)
            state = store.rollback(approval_id=args.approval_id, actor=args.actor, reason=args.reason)
            _print_json(state)
            return 0

    if args.cmd == "harness":
        if args.harness_cmd == "matrix":
            _print_json(capability_matrix())
            return 0
        if args.harness_cmd == "check":
            req: dict[str, object] = {}
            for item in args.require:
                k, _, v = item.partition("=")
                if v.lower() in ("true", "false"):
                    req[k] = v.lower() == "true"
                else:
                    req[k] = v
            ok, missing = check_workflow_requirements(args.harness, req)
            _print_json({"harness": args.harness, "ok": ok, "missing": missing})
            return 0 if ok else 2

    if args.cmd == "ledger":
        if args.ledger_cmd == "summary":
            ledger = EpisodeLedger(args.store)
            _print_json(
                {
                    "summary": ledger.summary(),
                    "friction": summarize_uncensored_friction(ledger.episodes()),
                }
            )
            return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())

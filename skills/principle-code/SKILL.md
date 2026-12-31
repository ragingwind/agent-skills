---
name: principle-code
description: >-
  Provides code principles by stage (plan, implement, test, wrap up) and additional guides (blockers). Use when planning, writing, editing, or reviewing code, or fixing bugs.
---

# Principle: Code

## Plan

- **Verification criteria**: Define the completion criteria and how to verify the result (tests, commands, or observable outputs) before implementing.
- **Bug and error triage**: Before editing, reproduce any bug or error, trace the data flow to pinpoint the root cause, and write a failing test first.
- **Dependencies and versions**: Prefer native APIs and existing dependencies, and avoid duplicate libraries. Verify version-sensitive APIs against project manifests and installed source instead of relying on memory.
- **Existing code check**: Before deleting unfamiliar existing code, check git history, callers, and tests to confirm why it exists, and report it instead of deleting silently if unsure.

## Implement

- **Root-cause fixes**: Fix the root cause instead of masking symptoms with null guards, casts, sleeps or retries, lowered thresholds, skipped tests, or swallowed exceptions.
- **Scope**: Apply the code principles below only to code changed in the current task, and point out violations in existing code instead of fixing them. When project conventions conflict, follow the project conventions.
- **Simplicity**: Write the simplest code that solves the current requirement. Avoid single-use abstractions, unrequested configuration flags, and defensive code for impossible states. Validate untrusted external input at system boundaries, and do not remove existing error handling, security checks, or tests when simplifying.
- **Minimal system design**: Measure every design decision and change on five points — Need (without it, is there something a user cannot do or a risk nobody can block? If not, remove it), Smallest mechanism (can fewer settings, routes, stored fields, relay layers, or permission kinds do the same job?), Duplication (does the same rule already live somewhere else?), Efficiency (does it add a hop, check, copy, or call to a request path, and is that cost worth its purpose?), and Growth (what did this change add?). Measure again after applying or ruling on review findings (passing review does not make a design minimal).
- **Maintainability limits**: When a function exceeds 3 levels of nesting, 5 branches, or 4 parameters, or a file exceeds 500 lines, check whether its responsibilities can be split. The limits are review thresholds; do not add single-use abstractions just to meet them.
- **Code as SSoT**: Source code itself must be the single source of truth (SSoT). Write no comments (including lint-disable markers), express intent through names, structure, and types, and prioritize removing dead code, comments, files, and tests within the task scope. Keep directives that tools or legal requirements need, such as shebangs, build tags, and license headers.
- **Error handling**: Handle errors at the boundary that can act on them. When the codebase has layers, entry points catch and report errors while business logic converts them to domain errors and propagates them; do not add layers just to fit this split.

## Test

- **Test integrity**: Verify real behavior through public interfaces with concrete expected values, and mock only external boundaries (network, clock, external APIs). Keep all code testable, and call out untested or unfounded code.

## Wrap Up

- **Final direct verification**: Claim completion only from build, lint, and test output and exit codes run **after** the final edit (never stale runs, compile proxies, or unchecked subagent reports), covering invalid input and failure cases. Verify that new code is wired into real callers with no stubs, `TODO`s, or debug output left, and inspect the actual rendered output for visual deliverables such as UI, docs, or rendered media.

## Additional Guides

- **Blockers and hard stops**: If your chosen approach hits a blocker, switch to another approach within scope and keep going. Stop if blocked by user instructions, policy, or a genuine technical dependency, or after 3 consecutive failures on the same problem; add diagnostics and revisit the premise or design with the user. Stop immediately on unexpected file edits, unexplained regressions, or security vulnerabilities.

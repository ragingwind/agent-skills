---
name: foreman-retro
description: >-
  Run an Agent Foreman retrospective for a project: gather finished-task facts,
  escapes, and Foreman token usage, simulate candidate step-rule changes with
  `retro.py replay`, and propose evidence-backed workflow or memory updates.
---

# Retro

Part of Agent Foreman (`../agent-foreman/SKILL.md`); its words and rules apply
here. `<skill>` is the plugin root directory (`../..` from this file).

The foreman improves the loop a little at a time, from what the finished
tasks show. When an epic or a batch of tasks has merged, offer a retro. When
the person asks, run one.

1. **Facts**: `retro.py facts --project <repo> --escapes [--since <the
   last retro's time>]`. It reads the archived task folders and the log,
   and lists each task's escapes: fix or revert pull requests merged within
   14 days on the files it changed. Its output also holds the open items
   the setup left and what the last retro changed, with the rules version
   it adopted, and `handoffs`: how long each handoff waited for you.
   Then the foreman's own token use: `usage.py collect --project <repo>`,
   then `usage.py report --project <repo> [--days <days since the last
   retro>]`. `usage.py` supports only `claude` and `codex`; in an Antigravity
   controller session, report controller usage telemetry as unavailable (and
   name the harnesses/sessions included if reporting historical Claude or
   Codex data).
2. **Judge them against the loop** (`loop.py show --project <repo>`, and
   `--loop check`):
   - **A missing step, check or skill**: the same kind of finding, QA
     mismatch or gate block in several tasks. The fix is something earlier
     that catches it: a step, a skill added to a step, a project gate check,
     or a rule in `memory.md`.
   - **A skill that does not do its step**: in many tasks, the task goes back
     to its step, or the step stalls. The fix is another skill, or the setup's
     fit for that step again (`../../setup/loop.md`).
   - **A step that finds nothing**: its role approves at once in every task
     of a difficulty. Run it less there (`run`). A step whose verdict the
     gate reads always stays.
   - **Time and stops**: the slowest steps, the stalls, the decision stops
     a brief could have settled.
   - **The foreman's own context**: the report's top candidates, the
     largest categories and tool or command families with their share and
     evidence. The fix keeps the source out of later calls: a script that
     prints less, a narrower read, fewer wake-ups. The shares are an
     estimate; give the fit's error with them.
   - **The setup's open items**, and the last retro's changes: check
     whether each change moved the fact it was expected to move. If it did
     not, propose to keep it or to undo it.
3. **Propose** each change with its evidence (task ids and counts). A
   change is the settings it writes (`config.py save project --dry-run`), a
   line for `memory.md`, or a note for a skill's owner. Name the fact each
   change should move by the next retro. The project and personal skill files
   belong to their owners. For a change to the `difficulty` settings, a step's
   `run` or `ops.qa`, write the project settings it would leave to a scratch
   file and run `retro.py replay --project <repo> --settings <file> [--since
   <time>]`. Put its numbers with the proposal: the baseline's and the
   candidate's changed tasks, misses (task ids and must-fix counts), minutes
   saved and added, and **historical** escapes among affected tasks—always
   include `candidate_escape_outcome` (`UNKNOWN`) and
   `requires_prospective_evaluation`, and never present offline replay as
   proving zero escapes for dropped checks. Note also that replay keeps saved
   explicit `qa` routing decisions and only re-evaluates candidate eligibility
   constraints (difficulty, branch, staging environment); it does not simulate
   how changing `ops.qa.default` would change future Foreman timing choices,
   so report that counterfactual as unevaluated. Leave `hindsight` out of the
   case for it.
4. **Ask** with AskUserQuestion (or the harness question tool), one question
   per change, up to four per call, the recommended option first. Save the
   ones the person picks (`../foreman-setup/SKILL.md` saves).
5. **Log** it: `log.py add --project <repo> --event retro --text "<one
   line>" --data '{"changes": [...], "expect": [...], "rules": "<version>"}'`,
   with `rules` the version the step rules now have: the replay's
   `candidate.rules` when the person adopted it, else `baseline.rules`. The
   next retro reads it as `previous` and compares tasks scored under that
   version (`rules` in each `triage.json`) with the ones before.

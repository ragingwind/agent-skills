# Brief

Part of the `agent-foreman` skill (`../skills/agent-foreman/SKILL.md`); its words and rules apply here.

## Brief

Write the files in the task folder on the lead's machine. For a remote
machine, follow the CLI guide's brief delivery procedure.

- `task.md` from "Register".
- `loop.json`: `loop.py render --project <repo> --task <task> --difficulty
  <d> --machine <machine> --base <base> --lead <profile> --triage
  <triage.json> [--trivial] --json`. A chore has no issue to triage: pass
  `--chore` instead of `--triage`. Without either, `render --json` refuses.
  The task's whole loop, the lead's profile and each role's prompt and
  profiles: `status.py note`, `loop.py prompt` and the gate read it, so the
  task keeps the settings it started with.
- `gate.json`: `gate.py template --loop <loop.json>`. It holds the steps the
  lead must end, the verdicts required by roles in the task's
  work and check steps, the task's saved profile-sharing policy, the
  project's own checks (`gate` in its settings), and the hash of
  `loop.json`. Add a `command` check for what must pass that the gate
  does not know, and an `allow` on `tests-weakened` only for what the task
  asks. Then `gate.py hash <gate.json>`: the hash goes in the item's `run`
  (`work.py update --data '{"gate_hash": "<hash>"}'`), and
  every gate run of yours passes it with `--sha`. The lead can write in its
  task folder; the hash is how a changed gate or loop file is caught.
- `brief.md`, in this order:
  1. The removal rule: "Run commands from outside any directory you remove;
     a refused removal is reported, never retried or worked around."
  2. The task: "Read `<task folder>/task.md`.", the base branch, the
     importance and difficulty with their reasons, launch mode, graph
     requirement, and trivial or not.
  3. `repo`, `task`, the assigned machine (and that the lead uses no other
     machine, VM or container host, reporting tests it cannot run there as
     `not run`), and the task folder, as `clone.py` and `status.py` take
     them.
  4. "Follow `<bundle>/loop.md`." (absolute path)
  5. The loop: `loop.py render` with the same arguments, without `--json`,
     as printed.
  6. The gate: "In finalize, run `<bundle>/scripts/gate.py run <task
     folder>/gate.json --pr <N> --cwd <your clone> --task-dir <task folder>
     --before-ready`." Use `--before-qa` for a task that saved
     `"tests_full_mode": "qa-replay"`.
  7. The test scope: "Each round runs the tests that reach the lines it
     changed. In a layer below the top of a stack, run no journey or full
     tests; they run once, in the top layer or in CI."
  8. "This brief confirms the whole loop."

For a rebrief, keep the base and bundle path from the old brief. The
renderer keeps the approved workflow but not the trivial mark: pass
`--trivial` again only when the revised diff still changes no behavior.
A task that lost the mark cannot get it back.
Pass `--from-task <old loop.json>` to both render commands. Use a
temporary copy of the old snapshot until both succeed, so a newly enabled
step uses the approved instructions captured when the task started. The
saved triage follows the task. Pass `--triage <triage.json>` when updating
the decision; an older `triage.json` with no repository is refused, so
estimate the issue again. Preserve any task-specific checks when replacing the gate and
record its new hash. If the old snapshot has no saved `workflow`, rebrief
it with the release and settings that started the task.

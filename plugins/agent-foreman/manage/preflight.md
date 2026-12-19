# Preflight and resume

Part of the `agent-foreman` skill (`../skills/agent-foreman/SKILL.md`); its words and rules apply here.

## Preflight, per project

1. **Project**: the person names the repository as `owner/name`; inside a
   checkout, `gh repo view --json nameWithOwner -q .nameWithOwner`.
2. **Check**: `config.py check --project <repo>`. Exit 3: run the `setup`
   skill (`skills/foreman-setup/SKILL.md`), then continue.
3. **Settings and memory**: `config.py show --project <repo>`; read
   `memory.md`. Read the work record: `work.py show --project <repo>`.
   When the project still has `ledger.md` or `issue-graph.json` and no work
   record, run `work.py migrate --project <repo>`. Show the person its notes
   and conflicts, settle each conflict with them (`--resolve`), then run it
   again with `--write`.
4. **Machines**: for each, `config.py check-machine <machine> <path>
   --project <repo>`. The terminal CLI opens the first task tab in the configured workspace.
   A machine that fails gets no task; tell the person why.
5. **Bundle**: `bundle.py push <machine> --project <repo>` for each machine;
   record its `hash`, `path` and `cache`. A `missing` skill is named to the
   person with its fix (`setup`, loop).
6. **Reconcile** the work record with live state before acting: `work.py
   check --project <repo> --batch <ops.batch> --gh`, `status.py read
   --project <repo>`, `terminal.py list --project <repo>` and `inspect` for
   active pane tasks, and `gh pr list --repo <repo> --state open`. First fix
   an item whose pane agent is gone or whose pull request merged (Cleanup),
   and adopt a running lead the record does not list (`work.py adopt`).
   Reconcile a prompt lead from its saved launch event, result and journal.
7. **Project watch**: arm one background `status.py watch --project <repo>`
   as in `manage/watch.md`. Keep a `pr_wait.py` wait for each open PR you follow.
   A recurring `CronCreate` at `ops.check_minutes` is optional recovery for
   a lost watch. In Codex the optional fallback is `codex_timer.py start
   --project <repo>`. Avoid duplicate checks when the watcher is healthy.

## Resume

In Codex Foreman, identify legacy worker rows as described in
`terminals/codex.md` before reconciling saved panes.

When this session ends, what ran inside it ends too: the project watcher, the
waits on the agents, and the red team's and QA's runs. Leads and pairs run
in their own panes and keep going. The work record and the task folders hold the
rest. A new session opens with the earlier foreman's last exchanges (the
plugin's start hook adds them, `scripts/session.py`): read them first, for
what the person asked and what waits on them; the whole conversation is in
the file they name. Then, at the start of every session, one resumed with
`--resume` included, and after losing the project watcher:

1. `config.py projects`. For each project with a work record, or an old
   `ledger.md` or `issue-graph.json`, run **Preflight, per project**: it
   checks the machines and reconciles the work record with live state.
2. For each active item, read the saved brief in its `run.task_folder` to get the task's absolute bundle
   path. Use that bundle for its lead and role commands. Read the saved
   `loop.json` and gate rather than rebuilding them from the current setup.
   Then act on what the live state shows:
   - **Prompt lead** (`loop.json` has `triage.mode: prompt`): use the saved
     attempt path and the procedure in `terminals/prompt.md`. Recover the
     result or continue waiting. A prompt lead has no pane to reattach.
   - **The lead works**: start a new background wait as in `manage/watch.md`.
   - **The lead is at a stop point** (`status.py read` shows it `stopped`):
     act on its report as `manage/watch.md` says.
   - **Pane lead with a terminal record**: run `terminal.py inspect` for the
     project and task. On disconnection restore access to the saved server.
     On exit, tell the person. With their approval, run `terminal.py close`
     followed by `terminal.py resume --initial-prompt "Read the last entries
     in status.jsonl and continue."` for the same project and task.
   - **Legacy pane lead**: follow the saved bundle's resume procedure in
     the original clone and conversation.
   - **A check step has a `start` line and no `end`** (the verification
     session): when `reviews/` holds that role's answer at the head (its
     `.json` and `.meta.json`), verify the agent, head, step, round and
     evidence before recording its outcome with `status.py note --file
     <journal> --event end --stage <stage> --step <step> --outcome <outcome>
     --done <evidence>`. Follow `manage/verification.md` for posting.
     If no answer exists, confirm the previous run exited before retrying
     with `loop.py run`.
   - **It waits on the person**: ask again.
3. Run `log.py pending-testers --project <repo>` for unresolved staging handoffs,
   including projects with no active item. When a handoff is
   pending, load `foreman-tester` (`skills/foreman-tester/SKILL.md`) and follow **Test a merged change**.
4. Restore the project and PR watches (Preflight 7).
5. Report once: each task, where it was, and what you resumed.
6. Reclaim the items your earlier session held (`work.py claim --reclaim`)
   and continue the queue under `manage/work-guide.md`.

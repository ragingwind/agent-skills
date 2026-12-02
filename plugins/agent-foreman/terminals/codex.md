# Foreman in Codex

Use this guide when the person starts Foreman in Codex, including with
`codex-foreman`. Use the shared task stages and `terminals/herdr.md` to
start each Codex lead in a dedicated checkout in a separate terminal.
Reopen the Foreman conversation with Codex's `/resume` or `codex resume`.

Use the checkout named by `AF_FOREMAN_CHECKOUT` when it is set. Otherwise
resolve it with `git rev-parse --show-toplevel`. Set it for each Foreman shell
call that runs the skill's scripts so those calls use the same state, cache
and skill discovery paths.

## Setup

Read the setup pages and ask for decisions in chat. Read the project guides
and inventory of skills, including Codex-native skills. If the provider file
is absent, show the proposal from
`config.py providers --agent codex --init --dry-run` and check the models
available in the user's Codex installation.

Use `config.py machines --agent codex` and the project settings to propose
the local checkout and any enabled remote machines with their checkout paths.
Check each proposed machine with `config.py check-machine`. From a Herdr
pane, verify the terminal connection on that machine. Show which machines can run Codex leads and which
need attention. Include the providers, full test command, stages, actors, and
proposed skills and prompts. When editing, show existing settings first.

Ask the person to save, revise, or keep the current settings. Keep proposals
in chat or scratch files until approval. After approval, initialize the
approved provider sample if needed with
`config.py providers --agent codex --init`. Apply the approved project
settings to a draft from `config.py show --project`, dry-run the save, then
save on a passing result. Ask again if validation changes an approved
choice. Run `config.py check --project` and the setup test-command check
when approved.

## Start a lead

These steps are for a lead assigned to a pane. Use **Lead** in
`terminals/prompt.md` when the saved triage selects prompt mode.

1. Run the controller from a Herdr pane (`HERDR_ENV=1`). If the Foreman
   started outside Herdr, ask the person to resume it from a Herdr pane.
   Use **Place** in the main skill. Honor the person's chosen machine.
   Otherwise use the approved placement policy. Use `herdr` for local and
   `herdr --machine <label>` for a saved remote machine. Confirm the selected
   machine and Herdr connection in preflight. Report an unavailable machine
   and wait for the person's decision on placement.
2. Pick a lead with `config.py tier --project "$repo" --difficulty "$difficulty"
   --role lead --kind codex`. If there is no candidate, ask the person to add
   a Codex profile to the tier. Keep the eligible profiles for pair review,
   Redteam review, and QA.
3. Follow **Brief** in the main skill with the selected machine throughout.
   Run `bundle.py push <machine>` and use its returned path for the agent.
   Get the evidence path with `status.py dir --machine <machine>`. Pass
   `--agent codex --lead <profile>` to both forms of `loop.py render`.
   Write the brief, task, loop, and gate on that machine before prompting.
   Resolve the leading tilde of a remote task folder on the remote machine.
4. Follow **Open a task tab** in `terminals/herdr.md` for that machine.
   Start the Codex lead in the task's dedicated checkout and pane with
   `python3 <bundle>/scripts/launch.py <profile> --name <task> --session-id <alias>
   --task-dir <task-folder> --managed-turn`. Use a UUID for the alias. Follow
   the Codex adapter's trust step, then confirm readiness with
   `H agent get <pane>`. Use the pane ID as the target.
5. Before the first work prompt, record the machine, tab, pane, alias,
   profile, clone, task folder, and gate hash with `ledger.py upsert`
   (see **Ledger** in the main skill). Log the launch.
   The session hook can record Codex's native conversation ID after the
   first prompt. Send the brief with `H agent prompt <pane> "<prompt>"
   --wait --timeout 3600000` using the same machine prefix.

## Wait and resume

Use the Codex shell tool for `H agent prompt --wait`, `H agent wait`, and
long-running verification commands. Let the call yield and keep its
execution session handle. Continue reading that same handle for its result.
Use event-driven terminal waits for lead turns. Start a standalone wait
when an existing turn is working. Use the task journal and transcript to
confirm the result of the intended prompt. A timeout or lost connection
calls for inspecting the same machine and pane, and reconciling the journal
and transcript before any retry.

Use a separate execution session for the one-shot `status.py watch`
command in **Watch**. Read its result from that session handle and rearm
with its alert ID. The journal waiter owns the inactivity deadline, so an
alert can arrive between normal project status checks.

Follow **Watch** and **Resume** in the main skill for pane tasks. Use the
saved machine, pane, and bundle for each task. Reattach to working panes.
If a pane's agent exited, get the person's approval to resume the recorded
alias in the same checkout on that machine. Use the original launch
options with `--resume <alias>` in place of `--session-id`. Ask the person
in chat for decisions. Relay native approval prompts with the machine and
pane where they appear. Substitute these shell waits for Claude's background
tool and run reconciliation on startup, on terminal results, and when the
person asks for status.

A legacy task may record a local worker request UUID and a `worker.json`
instead of a pane. Read its saved turn with `codex_worker.py inspect` and
attach with `wait` if it is still active. Consume its existing evidence.
If it needs another turn, report that its saved bundle predates the
interactive lead path. Preserve the task and its recorded conversation.

After a lead reports ready, follow **Verification session** with the saved
bundle, machine, and loop. The pair review, Redteam review, and QA use their
existing prompt and result files.

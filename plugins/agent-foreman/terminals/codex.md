# Foreman in Codex

Use this guide when the person starts Foreman in Codex, including with
`codex-foreman`. Follow the shared task stages and use the backend guide in
the [terminal command layer](../ARCHITECTURE.md#terminal-command-layer) for
interactive sessions. Start each Codex lead in its own checkout.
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

Use `config.py machines --project <repo> --agent codex` for saved projects and the setup guide for new projects to propose
the local checkout and any enabled remote machines with their checkout paths.
Check each proposed machine with `config.py check-machine`. Verify its
terminal connection as the backend guide describes. Show which machines
can run Codex leads and which need attention. Include the providers, full
test command, stages, actors, and proposed skills and prompts. When editing,
show existing settings first.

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

1. Select the machine as in **Place**. Check its saved terminal connection
   and checkout. For Rex, the controller connects to the configured server
   from its current shell.
   Report an unavailable machine and wait for the person's placement decision.
2. Pick a lead with `config.py tier --project "$repo" --difficulty "$difficulty"
   --role lead --kind codex`. If there is no candidate, ask the person to add
   a Codex profile to the tier. Keep the eligible profiles for pair review,
   Redteam review, and QA.
3. Follow **Brief** in the main skill with the selected machine throughout.
   Run `bundle.py push <machine> --project <repo>` and use its returned path for the agent.
   Get the evidence path with `status.py dir --machine <machine> --project <repo> --task <task>`. Pass
   `--agent codex --lead <profile>` to both forms of `loop.py render`.
   Write the brief, task, loop, and gate on that machine before prompting.
   Resolve the leading tilde of a remote task folder on the remote machine.
4. Record the machine, task folder, clone, bundle, profile, gate hash and
   session UUID before the first turn. Use `terminal.py start` as shown in
   **Terminal operations** in the main skill. Its launcher selects the
   managed Codex options and the session hook records the native ID.
5. Save the returned terminal IDs and log the launch. Use `terminal.py wait`
   for the first result, or `terminal.py trust --wait` if you see the folder
   trust dialog. Use `send --wait` for subsequent turns. For a completed
   turn, read the returned `reply` field.

## Wait and resume

Run `terminal.py send --wait` and `terminal.py wait` through the Codex shell
tool. Use the same tool for long-running verification commands. Let the
call yield and keep its execution session handle. Continue reading that
same handle for its result.
Use event-driven terminal waits for lead turns. Start a standalone wait
when an existing turn is working. Use the task journal and transcript to
confirm the result of the intended prompt. A timeout or lost connection
calls for inspecting the same machine and pane, and reconciling the journal
and transcript before any retry.

Use a separate execution session for the one-shot `status.py watch`
command in **Watch**. Read its result from that session handle and rearm
with its alert ID. The journal waiter owns the inactivity deadline, so an
alert can arrive between normal project status checks.

**Check timer.** `codex_foreman.py` keeps the check timer while the Foreman
runs. Every `ops.check_minutes` it queues a "Check timer:" message into this
conversation (`codex queue`), which starts a turn when the current one ends
or right away when the Foreman is idle. Run the periodic check in **Watch**
on each one. It queues the next check only after you take the last, and it
stops when the Foreman exits. A Foreman started another way has no timer:
reconcile on startup, on terminal results and when the person asks. Its
state is the record's `.timer.json` (`pending`, `taken`, `error`); at
**Resume**, tell the person an `error`.

Follow **Watch** and **Resume** in the main skill for pane tasks. Use the
saved machine, pane, and bundle for each task. Reattach to working panes.
If a pane's agent exited, get the person's approval to resume the recorded
alias in the same checkout on that machine. For tasks with a saved terminal record, use `terminal.py close` on the
ended terminal and `terminal.py resume` with the same project and task. Ask the person
in chat for decisions. Relay native approval prompts with the machine and
pane where they appear. Substitute these shell waits for Claude's background
tool.

A legacy task may record a local worker request UUID and a `worker.json`
instead of a pane. Read its saved turn with `codex_worker.py inspect` and
attach with `wait` if it is still active. Consume its existing evidence.
If it needs another turn, report that its saved bundle predates the
interactive lead path. Preserve the task and its recorded conversation.

After a lead reports ready, follow **Verification session** with the saved
bundle, machine, and loop. The pair review, Redteam review, and QA use their
existing prompt and result files.

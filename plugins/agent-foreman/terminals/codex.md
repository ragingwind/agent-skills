# Foreman in Codex

This applies to sessions started by `scripts/codex_foreman.py`. Its launcher
provides `AF_FOREMAN_CHECKOUT`. Use the checkout it names and the Foreman skill
directory for the commands below. Use local Codex lead turns. The pair,
Redteam reviewer, and QA use the existing prompt and result files and can
use any configured provider other than the lead's.

## Start and resume

On startup, check the project's saved settings, ledger, and memory. For each
local task, read its saved brief, loop and gate. A ledger row for a local
Codex lead records the task folder and submitted turn UUID. Use
`codex_worker.py inspect` with those values. Attach to a live turn with
`wait`. Read a completed turn's result and consume its stop or evidence from
`status.jsonl`. Ask again if the latest turn still needs the user's decision.
When no tasks exist, wait for the user's request.

Use the setup section below for a setup request or when `config.py check`
reports missing settings. Skip the Herdr preflight, workspace, pane and timer
instructions in the main skill for this local path. Use its task registration,
difficulty, evidence, reviews, verification and reporting instructions.
Check only the configured local machine before building its bundle.
Never choose a different conversation because an exact session cannot resume.

## Setup

Read the setup pages for what to configure. Ask in chat and end the turn
when an answer is needed. A selection in chat is sufficient. Do not invoke
Claude-specific tools. Read project guides, native skills, and the full test
command. If the provider file is absent, show the proposal from
`config.py providers --agent codex --init --dry-run`. The launcher supplies
the visible models from the user's Codex installation. Include the providers,
local checkout, full test command, workflow stages, each step's actor and
the proposed skills and prompts. Show the current choices first when editing
existing settings. Recommend a short project-specific prompt when no skill fits.

Ask the user to save, revise an item, or keep the current settings. On revision,
adjust the proposal and ask again. Before the user approves, keep proposals
in the conversation or scratch files. After approval, initialize the proposed
Codex provider sample if needed with `config.py providers --agent codex --init`.
Start the saved draft from `config.py show --project` so it uses the approved
provider file. Apply the approved project settings, dry-run the save, then
save on a passing result. If validation would change the approved choices,
show the change and ask again. Run `config.py check --project` and summarize
what the user approved. Use the normal setup test-command check if the user
agreed to run it.

## Start a task

1. Get the first eligible Codex lead with `config.py tier --project "$repo"
   --difficulty "$difficulty" --role lead --kind codex`. If it returns no
   candidate, ask the user to add a Codex profile to this tier. Preserve the
   full candidate lists for the pair, Redteam reviewer, and QA.
2. Build the local bundle with `bundle.py push local --project "$repo"`.
   Use `status.py dir --project "$repo" --task "$task" --machine local` for
   the evidence folder. Expand a leading tilde using the local user home.
   Write the task files as in Brief. Pass `--agent codex --lead "$profile"` to
   `loop.py render` so the brief uses Codex skill names and the roles exclude
   the actual lead profile. Use both the task's `loop.json` and its gate.
3. Make a dedicated lead clone with `clone.py make --project "$repo" --task
   "$task" --agent lead --ref "origin/$base" --machine local`. Use the
   returned checkout. Put a prompt in the task folder asking the lead to
   read and follow the absolute path of its `brief.md`. If the user asked
   for a specific stop point, include it in this prompt.
4. Record a stable UUID in the ledger **before** submission. Submit the
   turn through the shell tool's normal approval path when it runs in a
   sandbox that cannot initialize another Codex. Request approval for the
   specific worker submission, with the task and checkout in the question.
   The approved submission starts a lead with its own scoped sandbox.

   ```sh
   python3 "$skill/scripts/codex_worker.py" start --task-dir "$task_dir" \
     --turn "$turn" --cwd "$lead_clone" --launcher "$bundle/scripts/launch.py" \
     --profile "$profile" --prompt-file "$prompt_file"
   ```

   The command returns after it queues the turn. If the response gets lost,
   reuse that UUID. To send a new prompt use a fresh UUID, record it first,
   and run `codex_worker.py send --task-dir "$task_dir" --turn "$turn"
   --prompt-file "$prompt_file"`. The worker resumes in the same checkout
   and conversation. Do not start a second turn while the first runs.

## Wait and act

```sh
python3 "$skill/scripts/codex_worker.py" wait --task-dir "$task_dir" --turn "$turn"
```

Run the waiter using the Codex shell tool. If it yields an execution session,
continue waiting on that same execution session. On timeout the lead remains
active. If the Foreman session closes, wait again using the saved UUID when
it reopens. Use `inspect` for a one-time snapshot. The journal handles both
events that already happened and new events.

- `completed`: read the answer and the evidence written to `status.jsonl`.
  Check the plan at `plan-check` when the loop requires it. Its decision uses
  the plan end's round. When the user asked to stop there, show the evidence
  and wait for the user's next message. Otherwise follow the configured loop.
- `decision` or `blocked`: read the report. Ask the user in chat if a person
  must decide. Resume with a new turn after the answer. The headless lead
  reports a decision or block in its final `REPORT:`. The lead can write in
  its clone, Git directory and task folder. The project's launch permission
  controls whether the lead has network access. Codex's native
  confirmation dialogs are handled in the interactive Foreman window.
- `failed` or `interrupted`: show the error and task evidence. Check existing
  artifacts before submitting a new turn. An app-server initialization
  permission error means the child did not start. With the user's approval,
  submit a fresh UUID through the shell tool's approval path. A completed turn is never resubmitted
  on reconnect.

When the lead reports ready, follow Verification session and the gate with
the task's saved bundle and loop. Launch reviewers and QA from separate clones
using `loop.py prompt` and the resulting one-shot commands. Use the normal
shell approval path for commands that start another Codex process. Report the pull
request and its evidence for the user.

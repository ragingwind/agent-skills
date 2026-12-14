# Runbook for Herdr and Rex terminal backends

Use the [terminal CLI](../plugins/agent-foreman/manage/terminal-ops.md#terminal-operations)
to start a pane task, send a prompt and recover the same task after reconnecting.
The [project setup guide](../plugins/agent-foreman/setup/project.md#interactive-terminal)
shows how to select a server.

## Verify the implementation

Run these commands from the repository root. The second command requires
an installed Rex CLI and starts a disposable local server and offline harness.

```sh
python3 -m unittest discover -s tests
FOREMAN_LIVE_REX=1 PYTHONPATH=tests python3 -m unittest -v test_rex_terminal_live
```

| Environment | Observed through the task CLI |
| --- | --- |
| Rex 0.1.0-preview.27, offline harness | Submit a prompt, block for approval, resume the same turn from its journal offset, rename the window, close the task and detect a dropped server |
| Rex with Claude Code 2.1.335 and a local model endpoint | Receive a startup reply and a second reply from the same agent, then close. On an owned clone, `trust --wait` returned the first reply text, repeating the command returned the same text without sending keys, and `send --wait` returned the second reply before any screen read |
| Herdr 0.9.5 with Codex 0.172.0 and a local model endpoint | Receive two turns, send a multiline prompt, exit and resume the same conversation. Two turns returned the Stop hook’s reply text without reading the pane. An isolated native wait also detected server loss |
| Rex and a separate OpenSSH daemon on loopback | A remote machine label selected its own Rex endpoint and SSH host. The task reference and journal crossed SSH. The waiter received the matching turn after approval and closed the task. |

The first row is reproducible with the opt-in test above. The other
rows are manual integration checks using disposable harness settings.
The earlier probes below document how the journal and native waits were
chosen.

## Scope

[Issue #53](https://github.com/ragingwind/agent-skills/issues/53) specifies the
terminal command mapping. The long-lived lead uses a selectable terminal
backend. Review and QA continue to use prompt files and JSON results.

## Initial investigation

- `terminals/herdr.md` and `SKILL.md` define the current launch, trust, wait,
  reconciliation, and shutdown procedures.
- `scripts/heartbeat.py` and `scripts/status.py` write the task's existing
  status journal. Both agent adapters install `Stop` hooks.
- The Herdr socket API exposes event-driven agent waits. The pane output
  matcher samples screens. Rex exposes a session event stream and uses
  process exit for its own wait command.
- Claude's documented terminal notification hook does not accept OSC 7501.
  Codex does not document an equivalent hook output field. Use the task
  journal for turn and stage events from both agents.
- No tracked repository CI configuration was found. The root README lists
  unittest discovery and the two Claude plugin manifest validations.
- The current shell is outside Herdr. The Rex CLI shipped inside
  `/Applications/Rex.app` ran a separate server on a temporary Unix socket.

## Required behavior

1. Hooks publish new journal records to a waiter as they arrive. Waiters can
   resume from a saved byte offset and journal generation. A waiter can filter
   by event, launch, and native turn ID when the agent provides one.
2. The backend adapter starts, inspects, sends to, reads from, renames, and
   closes the terminal associated with the saved task reference. It reports
   disconnection separately from exit and verifies input is ready before
   submitting.
3. Native backend events describe terminal and process state. Agent hooks
   describe turn and task state. Foreman reconciles with one read at attach
   and consumes events thereafter.
4. Both real backends pass a two-turn execution, an approval wait, a process
   exit, and a connection-loss scenario.

## Steps

1. Add `scripts/events.py` for journal subscriptions. Use one private FIFO per
   subscriber, beside the task directories so archives contain regular files.
   Open the FIFO before taking the initial snapshot. Append a complete JSONL
   record before notifying subscribers. Block on FIFO readability or the
   reader disconnecting. Pass `--after` and `--generation` to resume.
2. Confirm startup and approval events against installed versions of Claude
   Code, Codex, Herdr, and Rex. For trust, inspect the owned clone once after
   the backend signals a dialog. For Rex, verify how the installed client
   acknowledges a subscription before sending. Record the exact commands
   and response fields from these trials.
3. Implement the terminal CLI and per-backend operations from the issue.
   Keep terminal IDs and connection prefixes in the adapter. Persist the
   backend and terminal IDs with the task. Forward journal events from
   remote machines on a streaming SSH invocation.
4. Switch Foreman to the CLI and remove its periodic terminal state checks.
   Keep the current task records and the one-shot review pipeline.

## Earlier journal and native CLI probes

For the implemented journal subscription, use
`python3 plugins/agent-foreman/scripts/events.py <task-folder>/status.jsonl`.
A `subscribed` record gives the initial cursor and journal generation. The
reader can use `--until turn-end --launch-id <id> --turn-id <id>` to finish
after one matching event. The timeout covers waiting for journal records.
The caller drains the output stream and terminates its waiter on shutdown.

| Run | Expect | Agent | Person |
| --- | --- | --- | --- |
| `PYTHONPATH=tests python3 -m unittest test_events` | Both readers receive new records. A late reader can replay. Stale IDs, invalid cursors, timeout, and a dropped reader have distinct behavior. | See targeted suite below. | |
| `PYTHONPATH=tests python3 -m unittest test_status test_adapters test_bundle test_launch` | Existing status, launch hooks, and bundle tests pass. | See targeted suite below. | |
| On an isolated Rex server, start a synthetic input loop with `rex new`. Send two inputs and an approval marker with `rex send` and `rex send-key enter`. Then send the exit input and collect `rex wait`. | The journal subscription emits two `turn-end` records and one synthetic `blocked` record. Rex reports exit separately. | Observed all four events. | |
| In isolated Rex, start Codex with an initial prompt and the Foreman hook arguments. Send a second prompt with Rex to the same block. | Both `turn-end` events have the matching native `turn_id` from `turn-start`. | `Two real Codex turns matched their hook IDs on Rex.` | |
| In isolated Rex, ask Codex to request approval for creating a file in its disposable working directory. Wait for `permission-requested` and capture the block once. | The real approval dialog is visible. The requested file remains absent while the dialog is open. | Observed `permission-requested` and `Would you like to run the following command?`. The file remained absent. | |
| Run two instructions on each real backend, with the same Claude Code lead and a subscribed waiter. Repeat with an approval dialog and an interrupted connection. | Both replies arrive. Blocking, exit, and disconnection produce distinct outcomes. | Claude API returned HTTP 429 (`usage_limit_reached`). This early probe stopped before Herdr integration; see the subsequent checks above. | |

The installed interactive Codex did not emit `SessionStart` before the first
prompt in the idle startup trial. A prompt passed at launch produced the
startup and turn records. `launch.py --initial-prompt` passes a short initial
instruction as one argument. Resolve startup readiness separately in the
adapter, especially when terminal trust blocks an agent before its hooks run.
Codex 0.174.0, idle in a trusted folder, showed `› Ask Codex to do anything`
and ended its screen with `← for agents · ? for shortcuts` (checked
2026-12-07 in tmux). The Codex adapter's `INPUT_SCREEN` is that footer text.
On local Rex 0.1.0-preview.25 the same idle Codex, read through
`rex_terminal.read_visible`, ended with that footer, showed no trust screen,
and `inspect_terminal` reported `running` in its working directory
(checked 2026-12-07).
Rex's CLI event stream has no documented subscription acknowledgment line.
The journal stream acknowledges subscription before a prompt can be sent and
can replay completed records after reconnect.

The approval probe observed an open Codex dialog for one request. A
`permission-requested` record by itself means Codex requested approval.
Another hook or the user can resolve the request.

## Machine evidence

```text
# Python 3.12.8 unittest discovery, excluding ModelLists
Ran 331 tests in 77.438s
OK

# PYTHONPATH=tests python3 -m unittest test_config.ModelLists
Ran 2 tests in 2.762s
OK

# Independent journal regression rerun
Ran 7 tests in 0.458s
OK
```

```text
# claude plugin validate .
✔ Validation passed

# claude plugin validate --strict plugins/agent-foreman
⚠ Found 1 plugin directory warning: icon
✔ Validation passed
```

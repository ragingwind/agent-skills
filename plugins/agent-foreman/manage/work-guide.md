# Sequence issues from a work guide

Part of the `agent-foreman` skill (`../skills/agent-foreman/SKILL.md`); its words and rules apply here.

## Sequence issues from a work guide

All work runs through the work record, one per project. A single request
is one item; a guide, several issues or named milestones are many. For a
guide, read it and the matching GitHub issues first. Take the remaining
issue set from that scope and use the guide to identify each issue's
milestone. Add each issue with `--from-issue`: it links the items its
"Depends on" lines name. Its `from_issue` output lists what it could not
link. Add a `missing` prerequisite as an item (blocked, with evidence, when
it is outside the requested scope) and `link` it; settle `external` and
`unread` lines with the person or the guide. Add the guide's own order with
`link`. Use the guide's completion criteria and the
issue's scope in each brief. Resolve conflicting requirements before
starting the affected issue.

Pass the guide with `--guide` and the priority milestones in the requested
order with `--priority` (repeat it) on the first `add`. The order items were
added breaks ties within a milestone. Prerequisites inherit the highest
milestone priority they unblock. Priority only ranks eligible items, so
dependencies still go first.

```bash
python3 <skill>/scripts/work.py add --project <repo> --id 42 --kind issue --from-issue \
  --milestone 'M5 Observability and Monitoring' --guide docs/work-guide.md \
  --priority 'M5 Observability and Monitoring' --priority 'M7 External channels'
python3 <skill>/scripts/work.py add --project <repo> --id 57 --kind issue \
  --milestone 'M7 External channels' --from-issue
python3 <skill>/scripts/work.py read --project <repo> --batch <ops.batch or none>
python3 <skill>/scripts/work.py claim --project <repo> --owner <foreman-session> \
  --batch <ops.batch or none> [--id <item>]
python3 <skill>/scripts/work.py update --project <repo> --id 42 --claim-id <claim ID> \
  --data '{"machine": "<machine>", "clone": "<clone>", "task_folder": "<task folder>", "base": "main"}'
python3 <skill>/scripts/work.py record --project <repo> --id 42 --claim-id <claim ID> \
  --state done --evidence '<merged PR URL and verified base, or guide acceptance link>'
python3 <skill>/scripts/work.py link --project <repo> --id 57 --depends-on 42 \
  --evidence '<ruling, PR or file overlap that orders them>'
```

`read` shows the projected remaining order, the active, verifying, ready
and waiting items, and the claims. `claim` stores the next eligible item as
active and returns it as `claimed`; `--id` claims a named ready item. Pass
the project's `ops.batch` as `--batch` (`none` for `null`): `claim` takes
items until that many are active, and `next` is empty when the batch is
full. Claim again for each further lead, and start a lead only for a claimed
item. Use a stable identifier for your Foreman session as `--owner`. On
resume, take over your earlier session's claims with `claim --owner
<your-session> --reclaim <prior-claim-id>`. A lead that started outside a
claim enters the record with `work.py adopt --id <item> --owner
<your-session> --evidence '<what started it>'`.

Change the record only through `work.py`. `link` refuses an item outside
the record and an edge that makes a cycle, and leaves the file unchanged.
An edge that already exists is left as it is. When **Place** finds that a
claimed item must wait for a running one, release the claim and add the
edge in one command: `record --id 57 --claim-id <its claim ID> --state
pending --depends-on 42 --evidence '<the overlap>'`.

Send the lead the work guide reference, when there is one, and the
applicable requirements in its task brief. Run each item through Register,
Triage, Launch, Watch and its configured verification and handoff. Record
`done` after verifying merge to the intended base or another completion
rule in the guide, with evidence. For a merge, **Cleanup** records it. With
after-merge QA, record `verifying` at the merge and `done` after the
Tester's passing result; dependents wait until then. A failed staging
result keeps the item `verifying` and its dependents waiting; add the
issue the Tester opens with `work.py add --from-issue` and `link` the item
to it. A draft, a ready PR, an
unmerged closed PR or an issue closure alone leaves prerequisites
unresolved. Record `blocked` only when the task has stood down and include
what must change. Return it to `pending` when the blocker is cleared. Keep
claiming and completing items without a new request until the record is
`complete` or a real blocker prevents progress. Report each blocker with its
issue or PR link and continue on its resolution.

Example request:

```text
Follow our work guide. Prioritize issues aligned with M5 Observability and Monitoring
and M7 External channels. Build the dependency graph for everything remaining in
scope, then assign and finish eligible issues.
```

# Work record

Part of the `agent-foreman` skill (`../skills/agent-foreman/SKILL.md`); its words and rules apply here.

## Work record

The work record (`work.json`, from `config.py paths`) holds every item of
work in the project and what a new foreman needs to resume it: its order,
state and claim, where it runs, what it waits on and the next action. Change
it only with `work.py` on the Foreman's machine, in the same turn as the
event, and record the event with `log.py add`. Keep decisions, specs,
findings and briefs in the task folder, the step and round in the task's
journal, the tab, pane and session in the terminal record, and free disk in
`status.py read`.

```bash
python3 <skill>/scripts/work.py read --project <repo>
python3 <skill>/scripts/work.py show --project <repo>
python3 <skill>/scripts/work.py update --project <repo> --id 1228 --claim-id <claim ID> \
  --data '{"pr": 1234, "waits_on": "the person: plan approval", "next_action": "Read the QA result"}'
python3 <skill>/scripts/work.py check --project <repo> --batch <ops.batch or none> --gh
```

`read` returns the schedule and a `runs` map keyed by item ID. Only active
items with saved run fields appear in the map. `runs["1228"].gate_hash` is
the recorded hash. Reading it does not verify the gate file.

`show` prints the items not yet done as a table for the person. `update`
sets the `run` fields (`machine`, `clone`, `task_folder`, `base`, `pr`,
`gate_hash`) of an active item and the notes `waits_on` and `next_action`;
`null` clears one. `check` exits 1 with a list when work runs off the DAG: a
lead outside the record, an item started before its dependencies were done,
a ready item left unclaimed with room in the batch, a finished item whose
lead ran but whose cleanup was never logged, or, with `--gh`, an active
item whose pull request merged. Fix each with the command it names.
Run it on Preflight, on each `pr_wait.py` result, when a task stops, and on
each project-check alert.

The plugin holds you to this. Its PreToolUse hook refuses a tool call that
touches `work.json`, or the `ledger.md` and `issue-graph.json` it replaced,
outside `work.py`. Its Stop hook runs the local part of `check` at the end
of each turn and keeps the turn going once with what is off the DAG: fix it,
or tell the person why it stays. `clone.py archive` and `clone.py remove`
refuse a task whose item is still active, so record its state first.

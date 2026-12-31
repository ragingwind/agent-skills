"""Measure work and actionable waits from a task's status journal.

Besides stops, blocks and stalls, a handoff the foreman acts on alerts at
once: `verify-ready` on each check step the ended work loop opens,
`sent-back` on the work step a check returns the task to, and
`merge-ready` when every check step that ran passed."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
import re


STATUS_EVENTS = {"start", "progress", "end", "stop"}
ACTIVITY = {"heartbeat", "session-start", "turn-start", "turn-end", "permission-requested", "input-needed"}
STOP_KIND = re.compile(r"^(?:REPORT:\s*)?(blocked|waiting|decision|ready)\b", re.I)


def parse_time(text):
    if not isinstance(text, str) or not text.endswith("Z"):
        return None
    try:
        return datetime.fromisoformat(text[:-1] + "+00:00").timestamp()
    except ValueError:
        return None


def stamp(at):
    if at is not None:
        return datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z")


def delta(end, start):
    return None if start is None else round(max(0, end - start), 3)


def workflow_steps(task_loop):
    task_loop = task_loop if isinstance(task_loop, dict) else {}
    steps = {}
    for phase in ("work", "check"):
        entries = task_loop.get(phase, [])
        if not isinstance(entries, list):
            continue
        for step in entries:
            if not isinstance(step, dict) or not all(isinstance(step.get(key), str) for key in ("id", "stage", "actor")):
                continue
            steps[step["id"]] = {"stage": step["stage"], "actor": step["actor"], "phase": phase}
    return steps


@dataclass
class Step:
    stage: str
    step: str
    actor: str
    round: int | None
    updated: float
    revision: int
    started: float | None = None
    started_revision: int = 0
    ended: float | None = None
    state: str = "pending"
    launch_id: str = ""
    agent: str = ""
    profile: str = ""
    harness: str = ""
    head: str | None = None
    headless: bool = False
    pair_counted: bool = False
    turn_ended_at: float | None = None
    turn_ended_revision: int = 0
    problem: dict | None = None

    def context(self):
        return {"stage": self.stage, "step": self.step, "actor": self.actor, "round": self.round}

    def newer_than(self, round_number):
        return type(self.round) is int and type(round_number) is int and self.round > round_number

    def report(self, now):
        return {**self.context(), "state": self.state, "started_at": stamp(self.started),
                "ended_at": stamp(self.ended), "updated_at": stamp(self.updated),
                "elapsed_seconds": delta(self.ended if self.ended is not None else now, self.started),
                "seconds_since_update": delta(now, self.updated),
                "agent": self.agent or None, "profile": self.profile or None, "harness": self.harness or None}


def elapsed_union(spans):
    total, end = 0, None
    for first, last in sorted(spans):
        if end is None or first >= end:
            total += max(0, last - first)
            end = max(first, last)
        elif last > end:
            total += last - end
            end = last
    return round(total, 3)


class Timing:
    def __init__(self, steps=None, task="", launched_at=None):
        self.steps = steps or {}
        self.task = task
        self.launched_at = launched_at
        self.live = {}
        self.passed = {}  # check step -> the commit its last run passed, if any
        self.checks_ok = {}  # check step -> whether its last end passed
        self.end_alert = None  # a finished step can still need a report or merge
        self.history = []
        # Interactive leads may emit only terminal hooks, without workflow steps.
        self.turn = None
        self.turn_id = None
        self.revision = 0
        self.updated = None
        self.first_at = None
        self.first_revision = 0
        self.cancelled = False
        self.held = None
        self.pair_runs = []
        self.replan = None
        self.replan_seen = False

    def add(self, row):
        at = parse_time(row.get("time"))
        event = row.get("event")
        if at is None or not isinstance(event, str):
            return
        if self.cancelled:
            if event != "start" or at < self.updated:
                return
            self.cancelled = False
        self.revision += 1
        if self.first_at is None:
            self.first_at = at
            self.first_revision = self.revision
        if event == "hold":
            self.held = {"at": at, "reason": str(row.get("reason") or "")}
            return
        if event == "unhold":
            self.held = None
            return
        if event == "replan":
            self.replan_seen = True
            self.replan = {
                "revision": self.revision, "at": at, "reason": "replan",
                "step": row.get("step") or "build", "stage": row.get("stage") or "build",
                "changed_lines": row.get("changed_lines"), "max_lines": row.get("max_lines"),
                "evidence": str(row.get("evidence") or "git diff"),
            }
            return
        self.updated = at if self.updated is None else max(at, self.updated)
        if event in STATUS_EVENTS or event in ACTIVITY:
            if self.held is not None:
                self.held = None
                for live_step in self.live.values():
                    if live_step.state in ("running", "pending"):
                        self.touch(live_step, at)
        if event in STATUS_EVENTS:
            self.note(row, at)
        elif event in ("role-run-start", "role-run-end"):
            self.role_run(row, at)
        elif event in ACTIVITY:
            self.activity(row, at)
        elif event in ("cancelled", "task-cancelled"):
            self.cancel(row, at)

    def cancel(self, row, at):
        agent, launch_id = row.get("agent"), row.get("launch_id")
        if row["event"] == "task-cancelled" or not (agent or launch_id):
            self.cancelled = True
            for step in list(self.live.values()):
                self.close(step, at, "cancelled")
            return
        for step in self.live.values():
            matches = step.launch_id == launch_id if launch_id else step.agent == agent
            if matches and at >= step.updated and step.state in ("running", "waiting"):
                self.touch(step, at)
                self.block(step, at, {"reason": "agent-cancelled", "evidence": "status.jsonl"})

    def touch(self, step, at):
        step.updated = max(at, step.updated)
        step.revision = self.revision

    def open_step(self, name, round_number, at, stage="", actor=""):
        step = self.live.get(name)
        if step is not None and (round_number is None or step.round == round_number):
            return step
        if step is not None:
            self.close(step, at, "superseded")
        settings = self.steps.get(name, {})
        stage_name = stage if isinstance(stage, str) and stage else settings.get("stage", name)
        actor_name = actor if isinstance(actor, str) and actor else settings.get("actor", "")
        step = Step(stage_name, name, actor_name, round_number, at, self.revision)
        self.live[name] = step
        self.history.append(step)
        return step

    def close(self, step, at, state):
        self.touch(step, at)
        step.ended = max(at, step.started) if step.started is not None else at
        step.state = state
        self.live.pop(step.step, None)

    def note(self, row, at):
        name = row.get("step") or row.get("stage")
        if not isinstance(name, str) or not name:
            return
        event, round_number = row["event"], row.get("round")
        current = self.live.get(name)
        # A handoff's round is a guess until the step starts; a start replaces it.
        # An explicit stop report always surfaces even if its round lags behind.
        if current is not None and current.newer_than(round_number) and not (
                (event == "start" and current.started is None)
                or (event == "stop" and at >= current.updated)):
            return
        stop = STOP_KIND.match(str(row.get("done") or "").strip()) if event == "stop" else None
        blocked = bool(row.get("blocked")) or (stop is not None and stop[1].lower() == "blocked")
        if current is None and event == "stop" and not blocked:
            # Waiting after its handoff: the step handed to has not started on purpose.
            for step in self.live.values():
                if step.started is None and step.state == "pending":
                    self.touch(step, at)
                    step.state = "waiting"
        step = self.open_step(name, round_number, at, row.get("stage"), row.get("actor"))
        if isinstance(row.get("stage"), str):
            step.stage = row["stage"] or step.stage
        if isinstance(row.get("actor"), str):
            step.actor = row["actor"] or step.actor
        self.touch(step, at)
        phase = self.steps.get(name, {}).get("phase")
        if (event in ("start", "end") and phase == "work") or (event == "start" and phase == "check"):
            # The lead works one step at a time, and a check runs only after its loop ends:
            # a work handoff nobody started is over. A check start leaves the other checks.
            for other in [s for s in self.live.values() if s is not step
                          and s.state in ("pending", "waiting") and s.started is None
                          and not (phase == "check" and self.steps.get(s.step, {}).get("phase") == "check")]:
                self.close(other, at, "superseded")
        if event == "stop" or (event in ("start", "end") and phase == "work"):
            self.end_alert = None
        if event == "end":
            if step.actor == "pair" and not step.pair_counted:
                self.pair_runs.append((self.revision, at))
                step.pair_counted = True
            self.close(step, at, "finished")
            target = row.get("to")
            capped = bool(row.get("cap_reached"))
            if phase == "check":
                passed = target == "stop" and not capped
                self.passed[name] = step.head if passed else None
                self.checks_ok[name] = passed
            if capped:
                self.end_alert = (step, {"revision": self.revision, "at": at, "reason": "reported",
                                         "done": str(row.get("done") or ""), "cap_reached": row["cap_reached"],
                                         "evidence": "status.jsonl"})
            elif isinstance(target, str) and target and target != "stop":
                opened = self.open_step(target, round_number, at)
                if phase == "check" and self.steps.get(target, {}).get("phase") == "work":
                    self.end_alert = None
                    self.handoff(opened, at, "sent-back", sent_by=name)
            elif target == "stop" and phase == "work":
                head = row.get("head")
                if not any(settings["phase"] == "check" for settings in self.steps.values()):
                    self.end_alert = (step, {"revision": self.revision, "at": at, "reason": "reported",
                                             "done": str(row.get("done") or ""), "evidence": "status.jsonl"})
                for successor, settings in self.steps.items():
                    # A check that passed at the commit handed on keeps its verdict.
                    if settings["phase"] == "check" and not (head and self.passed.get(successor) == head):
                        self.handoff(self.open_step(successor, round_number, at), at, "verify-ready")
            if (phase == "check" and target == "stop" and not capped and self.checks_ok
                    and all(self.checks_ok.values())
                    and not any(self.steps.get(s, {}).get("phase") == "check" for s in self.live)):
                self.end_alert = (step, {"revision": self.revision, "at": at, "reason": "merge-ready",
                                         "evidence": "status.jsonl"})
        elif blocked:
            self.block(step, at, {"reason": "blocked", "evidence": "status.jsonl"}, preserve=(event != "stop"))
        elif event == "stop":
            self.reported(step, at, row)
        else:
            step.turn_ended_at = None
            if event == "start" and step.started is None:
                step.started = at
                step.started_revision = self.revision
            if event == "start":
                step.headless = False
            if row.get("agent"):
                step.agent = row["agent"]
            if row.get("launch_id"):
                step.launch_id = row["launch_id"]
            if event == "start" or not step.problem or step.problem["reason"] in (
                "blocked", "reported", "permission-requested", "input-needed",
            ):
                step.state, step.problem = "running", None

    def handoff(self, step, at, reason, **fields):
        """A step the foreman must start now: it alerts once, at once, until the step starts."""
        if step.started is None:
            step.problem = {"revision": self.revision, "at": at, "reason": reason, "evidence": "status.jsonl",
                            **fields}

    def reported(self, step, at, row):
        """A stop report: the foreman acts on it, so it alerts once, at once."""
        step.state = "waiting"
        step.problem = {"revision": self.revision, "at": at, "reason": "reported",
                        "done": str(row.get("done") or ""), "evidence": "status.jsonl"}

    def block(self, step, at, problem, preserve=False):
        step.state = "blocked"
        if not preserve or step.problem is None:
            step.problem = {"revision": self.revision, "at": at, **problem}

    def role_run(self, row, at):
        name = row.get("step")
        step = self.live.get(name) if isinstance(name, str) else None
        launch_id = row.get("launch_id")
        if not launch_id:
            return
        if row["event"] == "role-run-start":
            if not isinstance(name, str) or not name:
                matches = [s for s in self.live.values() if s.actor == row.get("role")]
                if len(matches) != 1:
                    return
                name = matches[0].step
                step = matches[0]
            if step is not None and step.newer_than(row.get("round")):
                return
            step = self.open_step(name, row.get("round"), at, actor=row.get("role"))
            step.state, step.problem, step.headless = "running", None, True
            step.turn_ended_at = None
            if step.started is None:
                step.started = at
                step.started_revision = self.revision
            if (row.get("role") or step.actor) == "pair":
                self.pair_runs.append((self.revision, at))
                step.pair_counted = True
            step.launch_id, step.agent = launch_id, row.get("agent", "")
            step.profile, step.harness = row.get("profile", ""), row.get("harness", "")
            step.head = row.get("head")
            self.touch(step, at)
            return
        if row["event"] != "role-run-end":
            return
        if step is None and not name:
            step = next((s for s in self.live.values() if s.launch_id == launch_id), None)
        if step is not None and step.launch_id == launch_id:
            self.touch(step, at)
            step.headless = False
            if row.get("ok"):
                step.state, step.problem = "pending", None
            else:
                problem = {key: row[key] for key in ("reason", "agent", "profile", "harness", "limit_period",
                                                     "resets", "evidence") if key in row}
                problem.setdefault("reason", "role-failed")
                self.block(step, at, problem)

    def activity(self, row, at):
        launch_id = row.get("launch_id")
        step = next((s for s in self.live.values() if s.launch_id and s.launch_id == launch_id), None)
        agent = row.get("agent")
        if step is None and isinstance(agent, str) and agent:
            candidates = [s for s in self.live.values() if not s.launch_id and (
                (s.actor == "lead" and agent == (s.agent or self.task)) or
                (s.actor and re.fullmatch(re.escape(s.actor) + r"-\d+", agent))
            )]
            if len(candidates) == 1:
                step = candidates[0]
        if not self.history and agent and agent == self.task:
            event = row["event"]
            turn_id = row.get("turn_id")
            if self.launched_at is not None and at < int(self.launched_at):
                return
            if event == "turn-start" and self.turn and turn_id and turn_id == self.turn_id:
                return
            if event == "turn-start" or (self.turn is None and event == "turn-end"):
                self.turn = Step("terminal", "turn", "lead", None, at, self.revision,
                                 started=at if event == "turn-start" else None,
                                 state="running", agent=agent, launch_id=launch_id or "")
                self.turn_id = turn_id
            step = self.turn
            if (step is None or step.ended is not None or event == "session-start"
                    or (turn_id and self.turn_id and turn_id != self.turn_id)
                    or (launch_id and step.launch_id and launch_id != step.launch_id)):
                return
            if event == "turn-end":
                if not step.problem or step.problem["reason"] != "input-needed":
                    step.state, step.problem = "idle", None
                step.ended = at
                self.touch(step, at)
                return
        if step is None or step.state not in ("running", "waiting"):
            return
        self.touch(step, at)
        event = row["event"]
        if event == "turn-end" and step.problem and step.problem["reason"] == "permission-requested":
            step.state, step.problem = "running", None
        if event == "turn-end" and step.actor == "lead" and step.state == "running":
            step.turn_ended_at = at
            step.turn_ended_revision = self.revision
        elif event in ("turn-start", "heartbeat"):
            step.turn_ended_at = None
        if event in ("permission-requested", "input-needed"):
            if event == "permission-requested" and (step.headless or row.get("headless")):
                return
            if (step.problem and step.problem["reason"] == event
                    and step.problem.get("launch_id", "") == (launch_id or "")):
                return
            step.state = "waiting"
            step.problem = {"revision": self.revision, "at": at, "reason": event,
                            "agent": row.get("agent", ""), "evidence": "status.jsonl",
                            **({"launch_id": launch_id} if launch_id else {})}
        elif event == "turn-start" and step.problem and step.problem["reason"] != "reported":
            step.state, step.problem = "running", None
        elif event == "heartbeat" and step.problem and step.problem["reason"] == "permission-requested":
            step.state, step.problem = "running", None

    def attention(self, stall_seconds, now, ignore=(), start_seconds=None, step_seconds=None,
                  budget_seconds=None, turn_idle_seconds=None, pair_round_limit=None):
        pending = []

        def add(step, problem):
            # A single work end can open several checks at the same revision.
            suffix = f":{stamp(problem['at'])}" if problem["reason"] in ("reported", "blocked") else ""
            identifier = f"{problem['revision']}:{problem['reason']}:{step.step}{suffix}"
            if identifier not in ignore:
                fields = {k: v for k, v in problem.items() if k not in ("at", "revision", "launch_id")}
                pending.append((problem["at"], {"alert_id": identifier, **step.report(now), **fields}))

        for step in self.live.values():
            if step.problem:
                add(step, step.problem)
            elif step.state in ("running", "pending") and not self.held:
                add(step, {"revision": step.revision, "reason": "stalled", "at": step.updated + stall_seconds})
                if (turn_idle_seconds is not None and step.state == "running"
                        and step.turn_ended_at is not None):
                    add(step, {"revision": step.turn_ended_revision, "reason": "idle-after-turn",
                               "at": step.turn_ended_at + turn_idle_seconds, "evidence": "status.jsonl"})
            if (step_seconds is not None and not self.held and step.state == "running"
                    and step.started is not None):
                add(step, {"revision": step.started_revision or step.revision, "reason": "step-age",
                           "at": step.started + step_seconds, "limit_seconds": step_seconds,
                           "evidence": "status.jsonl"})
        if self.end_alert and not self.cancelled:
            add(*self.end_alert)
        if not self.history and self.turn and not self.cancelled and not self.held:
            step = self.turn
            if step.problem:
                add(step, step.problem)
            elif step.ended is None:
                add(step, {"revision": step.revision, "reason": "stalled", "at": step.updated + stall_seconds})
            elif turn_idle_seconds is not None:
                add(step, {"revision": step.revision, "reason": "idle-after-turn",
                           "at": step.ended + turn_idle_seconds, "evidence": "status.jsonl"})
        elif not self.history and not self.cancelled and not self.held and start_seconds is not None:
            anchor = self.updated if self.updated is not None else self.launched_at
            if anchor is not None:
                started = self.launched_at if self.launched_at is not None else anchor
                step = Step("launch", "launch", "lead", None, anchor, self.revision, started=started, state="starting")
                add(step, {"revision": self.revision, "reason": "silent-start",
                           "at": anchor + start_seconds, "evidence": "status.jsonl"})
        if budget_seconds is not None and not self.cancelled and not self.held:
            origin = self.launched_at if self.launched_at is not None else self.first_at
            rev = 0 if self.launched_at is not None else self.first_revision
            active = (any(s.state in ("running", "pending") for s in self.live.values())
                      if self.history else self.turn is None or self.turn.state == "running")
            if origin is not None and active:
                step = Step("task", "task", "lead", None, origin, rev, started=origin, state="running")
                add(step, {"revision": rev, "reason": "over-budget",
                           "at": origin + budget_seconds, "budget_seconds": budget_seconds,
                           "evidence": "status.jsonl"})
        if pair_round_limit is not None and pair_round_limit > 0 and not self.cancelled and len(self.pair_runs) > pair_round_limit:
            rev, at = self.pair_runs[pair_round_limit]
            step = Step("review", "review", "pair", None, at, rev, started=at, state="waiting")
            add(step, {"revision": rev, "reason": "round-limit", "at": at,
                       "pair_rounds": len(self.pair_runs), "limit": pair_round_limit,
                       "evidence": "status.jsonl"})
        if self.replan and not self.cancelled:
            step = Step(self.replan["stage"], self.replan["step"], "lead", None, self.replan["at"],
                        self.replan["revision"], started=self.replan["at"], state="waiting")
            add(step, {k: v for k, v in self.replan.items() if k not in ("step", "stage")})
        return sorted(pending, key=lambda item: item[0])

    def report(self, now, stall_seconds, start_seconds=None, step_seconds=None,
               budget_seconds=None, turn_idle_seconds=None, pair_round_limit=None):
        stages = defaultdict(list)
        for step in self.history:
            if step.started is not None:
                end = step.ended if step.ended is not None else now
                stages[step.stage].append((step.started, end))
        return {**({"lead_turn": self.turn.report(now)} if self.turn and not self.history else {}),
                "updated_at": stamp(self.updated), "seconds_since_update": delta(now, self.updated),
                "cancelled": self.cancelled,
                "held": self.held["reason"] if self.held else None,
                "step_timings": [step.report(now) for step in self.history],
                "stage_timings": {stage: elapsed_union(spans) for stage, spans in stages.items()},
                "attention": [alert for due, alert in self.attention(
                    stall_seconds, now, start_seconds=start_seconds, step_seconds=step_seconds,
                    budget_seconds=budget_seconds, turn_idle_seconds=turn_idle_seconds,
                    pair_round_limit=pair_round_limit) if due <= now]}

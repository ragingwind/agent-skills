"""retro.py: each task's outcome after merge (escapes) and the replay of
step rules over archived tasks."""
import calendar
import json
import os
import time
import unittest
from pathlib import Path

from helpers import TempHome, run, task_loop

import config
import retro
import score

PROJECT = "state/agent-foreman/projects/o-r"
TASKS = f"{PROJECT}/tasks"
# A gh that prints $FAKE_GH_PRS and notes each call in $FAKE_GH_PRS.calls.
GH = """#!/bin/sh
echo "$*" >> "$FAKE_GH_PRS.calls"
[ -n "$FAKE_GH_FAIL" ] && { echo "HTTP 502" >&2; exit 1; }
cat "$FAKE_GH_PRS"
"""


def at(day, hour=0):
    return f"2026-11-{day:02d}T{hour:02d}:00:00Z"


def seconds(text):
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))


def lines(*rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


def steps(day, *spans):
    """Status lines: each (step, minutes) runs after the one before."""
    rows, clock = [], seconds(at(day))
    for step, minutes in spans:
        rows.append({"time": retro.stamp(clock), "step": step, "event": "start", "round": 1})
        clock += minutes * 60
        rows.append({"time": retro.stamp(clock), "step": step, "event": "end", "outcome": "done", "round": 1})
    return lines(*rows)


def pr(number, merged, files, title="feat: a change", labels=(), closes=()):
    return {"number": number, "title": title, "labels": [{"name": n} for n in labels], "mergedAt": merged,
            "files": [{"path": f} for f in files], "additions": 10, "deletions": 2, "changedFiles": len(files),
            "closingIssuesReferences": [{"number": n} for n in closes]}


class Replay(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        gh = self.home.write("bin/gh", GH)
        Path(gh).chmod(0o755)
        self.prs = self.home.write("prs.json", [
            pr(101, at(2, 12), ["tests/test_x.py"], closes=[21]),
            pr(102, at(5), ["tests/test_x.py", "src/other.py"], title="fix: the x test"),  # escape of 21
            pr(103, at(25), ["tests/test_x.py"], title='Revert "feat: a change"'),  # after 14 days
            pr(104, at(3), ["tests/test_x.py"]),  # not a fix
            pr(105, at(4), ["src/app.py"], labels=["type:bug"]),  # a bug label: escape of 22
            pr(106, at(6), ["src/feature.py"], closes=[24]),
            pr(107, at(3), ["src/app.py"], closes=[22]),
            pr(108, at(4), ["src/auth/login.py"]),
        ])
        saved = {k: os.environ.get(k) for k in ("PATH", "FAKE_GH_PRS", "FAKE_GH_FAIL")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])
        os.environ.update(PATH=str(Path(gh).parent) + os.pathsep + os.environ["PATH"], FAKE_GH_PRS=self.prs)
        os.environ.pop("FAKE_GH_FAIL", None)
        cfg = config.load()
        self.home.write(f"{PROJECT}/project.json", {"repo": "o/r"})
        self.home.write(f"{PROJECT}/log.jsonl", lines(
            {"time": at(4), "event": "merged", "task": "23", "text": "merged", "data": {"pr": 108}}))
        # 21: low, its review found a must-fix; 22: mid; 23: high; 24: no estimate (hindsight)
        self.task("21", cfg, "low", ["tests/test_x.py"], steps(1, ("plan", 4), ("build", 20), ("review", 5),
                                                              ("simplify", 10), ("recheck", 3)))
        self.home.write(f"{TASKS}/21/reviews/pair-1-1.meta.json", {"role": "pair", "step": "review", "ok": True,
                                                                   "verdict": "changes"})
        self.home.write(f"{TASKS}/21/reviews/pair-1-1.json", {"result": "must-fix: drops a row\n"
                                                                     "should-fix: a long line\nVerdict: changes"})
        self.home.write(f"{TASKS}/21/reviews/pair-1-2.meta.json", {"role": "pair", "step": "recheck", "ok": True,
                                                                   "verdict": "approved"})
        self.home.write(f"{TASKS}/21/reviews/redteam-1-1.meta.json", {"role": "redteam", "ok": True,
                                                                      "verdict": "changes"})  # no step: its role's
        self.home.write(f"{TASKS}/21/reviews/redteam-1-1.json", {"result": "must-fix: a hole\nVerdict: changes"})
        self.home.write(f"{TASKS}/21/reviews/pair-1-2.json", {"result": "should-fix: a name\nVerdict: approved"})
        self.task("22", cfg, "mid", ["src/app.py"], steps(2, ("plan", 6), ("build", 30), ("simplify", 2)))
        self.task("23", cfg, "high", ["src/auth/login.py"], steps(2, ("plan", 2), ("plan-check", 8), ("build", 9)))
        self.home.write(f"{TASKS}/24/loop.json", task_loop(cfg, difficulty="mid", task="24"))
        self.home.write(f"{TASKS}/24/status.jsonl", steps(3, ("plan", 1)))
        self.candidate = self.home.write("candidate.json", {"loop": {"work": [
            {"id": "review", "run": {"low": "never"}}, {"id": "plan-check", "run": {"mid": "always"}}]}})
        self.same = self.home.write("same.json", {})

    def task(self, name, cfg, difficulty, paths, status):
        metrics = {"paths": paths, "lines": 20, "files": len(paths), "dirs": 1, "bug": False}
        estimate = score.assess(metrics, [], cfg["difficulty"], "o/r", int(name))
        self.assertEqual(estimate["difficulty"], difficulty)
        self.home.write(f"{TASKS}/{name}/triage.json", estimate)
        self.home.write(f"{TASKS}/{name}/loop.json", task_loop(cfg, difficulty=difficulty, task=name))
        self.home.write(f"{TASKS}/{name}/status.jsonl", status)

    def calls(self):
        path = self.prs + ".calls"
        return Path(path).read_text().splitlines() if os.path.exists(path) else []

    def test_escapes_are_later_fixes_and_reverts_on_the_same_files(self):
        f = retro.facts("o/r", escapes=True, now=seconds(at(30)))
        out = {t["task"]: t["outcome"] for t in f["tasks"]}
        self.assertEqual((out["21"]["pr"], out["21"]["pr_from"], out["21"]["merged"]), (101, "closes", at(2, 12)))
        self.assertEqual(out["21"]["escapes"], [{"pr": 102, "kind": "fix", "merged": at(5),
                                                 "files": ["tests/test_x.py"]}])
        self.assertEqual([e["pr"] for e in out["22"]["escapes"]], [105])
        self.assertEqual((out["23"]["pr"], out["23"]["pr_from"], out["23"]["escapes"]), (108, "log", []))
        self.assertEqual(f["gh_calls"], 1)
        self.assertEqual(len(self.calls()), 1)
        self.assertIn("merged:>=2026-11-01", self.calls()[0])
        self.assertEqual(f["tasks"][0]["step_findings"], {"review": {"must-fix": 1, "should-fix": 1},
                                                          "recheck": {"should-fix": 1},
                                                          "redteam-review": {"must-fix": 1}})
        self.assertEqual(retro.pr_kind("Revert \"x\"", []), "revert")
        self.assertEqual([retro.pr_kind(t, []) for t in ("Fixes the flag", "fix(ui): x", "fixture data")],
                         ["fix", "fix", None])

    def test_settled_outcomes_are_cached_and_hold_no_text(self):
        retro.facts("o/r", escapes=True, now=seconds(at(30)))
        cache = Path(self.home.root, PROJECT, "outcomes.json").read_text()
        for text in ("a change", "the x test", "Revert", "type:bug"):
            self.assertNotIn(text, cache)
        again = retro.facts("o/r", escapes=True, now=seconds(at(30)))
        self.assertEqual((again["gh_calls"], len(self.calls())), (0, 1))
        self.assertEqual(again["tasks"][0]["outcome"]["escapes"][0]["pr"], 102)

    def test_unsettled_tasks_ask_again(self):
        early = seconds(at(10))  # 21 merged on the 2nd: not settled until the 16th
        retro.facts("o/r", escapes=True, now=early)
        self.assertFalse(os.path.exists(os.path.join(self.home.root, PROJECT, "outcomes.json")))
        retro.facts("o/r", escapes=True, now=early)
        self.assertEqual(len(self.calls()), 2)

    def test_a_broken_cache_is_named_and_read_again(self):
        self.home.write(f"{PROJECT}/outcomes.json", "[1, 2")
        f = retro.facts("o/r", escapes=True, now=seconds(at(30)))
        self.assertEqual(f["gh_calls"], 1)
        self.assertTrue(any(u.endswith("outcomes.json") for u in f["unreadable"]))

    def test_unchanged_settings_replay_what_ran(self):
        r = retro.replay("o/r", self.same, now=seconds(at(30)))
        for side in ("baseline", "candidate"):
            self.assertEqual((r[side]["tasks"], r[side]["changed"], r[side]["misses"]), (3, 0, []))
        self.assertEqual(r["baseline"]["rules"], r["candidate"]["rules"])
        self.assertEqual(r["baseline"]["difficulty"], {"low": 1, "mid": 1, "high": 1})

    def test_an_epic_deferral_drops_the_checks_of_epic_children_only(self):
        data = json.loads(Path(self.home.root, TASKS, "22", "loop.json").read_text())
        self.home.write(f"{TASKS}/22/loop.json", dict(data, base="epic/feature"))
        candidate = self.home.write("epic.json", {"loop": {"epic": {"branch": "epic/*",
                                                                    "defer": ["deep-review", "user-scenario"]}}})
        r = retro.replay("o/r", candidate, now=seconds(at(30)))
        self.assertNotEqual(r["baseline"]["rules"], r["candidate"]["rules"])
        dropped = {row["task"]: row["candidate"]["dropped"] for row in r["tasks"]}
        self.assertEqual(sorted(dropped["22"]), ["redteam-review", "test"])
        self.assertTrue(all(not d for task, d in dropped.items() if task != "22"))

    def test_a_difficulty_the_foreman_raised_stays(self):
        cfg = config.load()
        self.task("28", cfg, "mid", ["src/app.py"], steps(3, ("plan", 1)))
        self.home.write(f"{TASKS}/28/loop.json", task_loop(cfg, difficulty="high", task="28"))
        r = retro.replay("o/r", self.same, now=seconds(at(30)))
        self.assertEqual(r["baseline"]["changed"], 0)
        self.assertEqual(next(t for t in r["tasks"] if t["task"] == "28")["baseline"]["difficulty"], "high")

    def test_candidate_misses_additions_minutes_and_escapes(self):
        r = retro.replay("o/r", self.candidate, now=seconds(at(30)))
        c = r["candidate"]
        self.assertNotEqual(c["rules"], r["baseline"]["rules"])
        self.assertEqual((c["changed"], c["dropped"], c["added"]), (2, {"review": 1}, {"plan-check": 1}))
        self.assertEqual(c["misses"], [{"task": "21", "step": "review", "must-fix": 1}])
        self.assertEqual((c["minutes_saved"], c["minutes_added"]), (5.0, 8.0))  # plan-check's median: task 23's
        self.assertEqual(c["escapes"], {"tasks": ["21", "22"], "prs": 2})
        self.assertEqual(r["baseline"]["changed"], 0)
        by_task = {t["task"]: t for t in r["tasks"]}
        self.assertEqual(by_task["22"]["candidate"], {"difficulty": "mid", "dropped": [], "added": ["plan-check"]})
        self.assertEqual(by_task["21"]["pr"], 101)

    def test_hindsight_tasks_stay_out_of_the_headline(self):
        r = retro.replay("o/r", self.candidate, now=seconds(at(30)))
        self.assertEqual(r["hindsight"]["tasks"], ["24"])
        self.assertEqual(r["hindsight"]["candidate"]["tasks"], 1)
        self.assertEqual(r["hindsight"]["candidate"]["added"], {"plan-check": 1})
        self.assertNotIn("24", [t["task"] for t in r["tasks"]])
        self.assertEqual(r["candidate"]["tasks"], 3)

    def test_malformed_task_files_are_skipped_and_named(self):
        self.home.write(f"{TASKS}/25/loop.json", task_loop(difficulty="mid", task="25"))
        self.home.write(f"{TASKS}/25/triage.json", "{not json")
        self.home.write(f"{TASKS}/25/status.jsonl", steps(3, ("plan", 1)))
        self.home.write(f"{TASKS}/26/loop.json", task_loop(difficulty="mid", task="26"))
        self.home.write(f"{TASKS}/26/triage.json", {"difficulty": "mid", "triage": {}})
        self.home.write(f"{TASKS}/26/status.jsonl", steps(3, ("plan", 1)))
        self.home.write(f"{TASKS}/27/loop.json", {"difficulty": "extreme"})
        self.home.write(f"{TASKS}/27/triage.json", {})
        r = retro.replay("o/r", self.candidate, now=seconds(at(30)))
        self.assertEqual(r["candidate"]["tasks"], 3)
        self.assertEqual([s.split(":")[0] for s in r["skipped"]], ["25", "26", "27"])
        self.assertTrue(any(u.endswith("25/triage.json") for u in r["unreadable"]))

    def test_cli(self):
        env = {"FAKE_GH_PRS": self.prs}
        r = run("retro.py", "facts", "--project", "o/r", "--escapes", env={**env, "FAKE_GH_FAIL": "1"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("502", r.stderr)
        r = run("retro.py", "replay", "--project", "o/r", "--settings", self.candidate, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["candidate"]["dropped"], {"review": 1})
        self.assertEqual(run("retro.py", "replay", "--project", "o/r").returncode, 2)
        self.assertEqual(run("retro.py", "replay", "--project", "o/r", "--settings",
                             self.home.write("list.json", [])).returncode, 2)
        broken = self.home.write("broken.json", {"loop": {"work": [{"id": "review", "run": {"low": "sometimes"}}]}})
        r = run("retro.py", "replay", "--project", "o/r", "--settings", broken)
        self.assertEqual(r.returncode, 2)
        self.assertIn("run for low", r.stderr)
        self.assertEqual(run("retro.py", "facts", "--project", "o/r", "--settings", self.same).returncode, 2)


if __name__ == "__main__":
    unittest.main()

import json
import os
from pathlib import Path
import select
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

from helpers import SCRIPTS, run
import events
from timing import stamp


class JournalEvents(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "task", "status.jsonl")
        self.path.parent.mkdir()

    def subscribe(self, *args):
        process = subprocess.Popen([sys.executable, os.path.join(SCRIPTS, "events.py"), str(self.path),
                                    "--timeout", "5", *args], stdout=subprocess.PIPE, bufsize=0)
        self.addCleanup(process.stdout.close)
        self.addCleanup(self.stop, process)
        return process, self.receive(process)

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=5)

    def receive(self, process):
        self.assertTrue(select.select([process.stdout], [], [], 3)[0], "no event arrived")
        line = process.stdout.readline()
        self.assertTrue(line, f"subscription closed with exit {process.poll()}")
        return json.loads(line)

    def watcher(self, minutes, *args):
        process = subprocess.Popen([sys.executable, os.path.join(SCRIPTS, "status.py"), "watch",
                                    "--file", str(self.path), "--stall", str(minutes), *args],
                                   stdout=subprocess.PIPE, bufsize=0)
        self.addCleanup(process.stdout.close)
        self.addCleanup(self.stop, process)
        return process

    def test_status_watcher_alerts_on_an_explicit_stop_before_its_deadline(self):
        watch = self.watcher(30)
        directory, key = events.listeners(self.path.resolve())
        deadline = time.monotonic() + 3
        while not list(directory.glob(f"{key}.*")) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(list(directory.glob(f"{key}.*")), "watcher did not attach")
        events.append(self.path, {"time": stamp(time.time()), "event": "stop", "step": "review",
                                  "stage": "review", "actor": "pair", "done": "REPORT: blocked — needs reviewer"})
        report = self.receive(watch)
        self.assertEqual((report["reason"], report["step"], report["actor"]), ("blocked", "review", "pair"))
        self.assertEqual(watch.wait(timeout=3), 0)
        self.assertEqual(list(directory.glob(f"{key}.*")), [])

    def test_rearm_after_hook_only_reply_does_not_repeat_or_report_silent_start(self):
        for offset, event in enumerate(("turn-start", "permission-requested", "turn-end")):
            events.append(self.path, {"time": stamp(time.time() - 600 + offset), "event": event,
                                      "agent": "task", "turn_id": "a", "launch_id": "L"})
        args = ("--turn-idle", "0.5", "--start-timeout", "1", "--task-budget", "2")
        watch = self.watcher(30, *args)
        alert = self.receive(watch)
        self.assertEqual(watch.wait(timeout=3), 0)
        self.assertEqual((alert["reason"], alert["state"]), ("idle-after-turn", "idle"))
        ack = run("status.py", "ack", "--file", str(self.path), "--alert", alert["alert_id"])
        self.assertEqual(ack.returncode, 0, ack.stderr)
        rearmed = self.watcher(30, *args)
        self.assertFalse(select.select([rearmed.stdout], [], [], 0.3)[0])
        self.stop(rearmed)

    def test_status_watcher_alerts_on_silent_start_and_acknowledges_it(self):
        term = self.path.with_name("terminal.json")
        term.write_text(json.dumps({"backend": "rex", "state": "open", "launched_at": stamp(time.time() - 600)}))
        watch = self.watcher(30, "--start-timeout", "5")
        alert = self.receive(watch)
        self.assertEqual((alert["reason"], alert["step"], alert["actor"]), ("silent-start", "launch", "lead"))
        self.assertGreaterEqual(alert["elapsed_seconds"], 590)
        self.assertEqual(watch.wait(timeout=3), 0)
        ack = run("status.py", "ack", "--file", str(self.path), "--alert", alert["alert_id"])
        self.assertEqual(ack.returncode, 0, ack.stderr)
        rearmed = self.watcher(30, "--start-timeout", "5")
        self.assertFalse(select.select([rearmed.stdout], [], [], 0.3)[0], "repeated an acknowledged silent-start")
        self.stop(rearmed)
        # A status line ends silent-start and hands off to normal step tracking.
        events.append(self.path, {"time": stamp(time.time()), "event": "start", "stage": "plan", "step": "plan",
                                  "actor": "lead"})
        quiet = self.watcher(30, "--start-timeout", "0.001")
        self.assertFalse(select.select([quiet.stdout], [], [], 0.3)[0], "alerted silent-start after a status line")
        self.stop(quiet)

    def test_ack_accepts_silent_start_even_after_new_lines_arrive(self):
        term = self.path.with_name("terminal.json")
        term.write_text(json.dumps({"backend": "rex", "state": "open", "launched_at": stamp(time.time() - 600)}))
        watch = self.watcher(30, "--start-timeout", "5")
        alert = self.receive(watch)
        self.assertEqual(watch.wait(timeout=3), 0)
        events.append(self.path, {"time": stamp(time.time()), "event": "start", "stage": "plan", "step": "plan",
                                  "actor": "lead"})
        ack = run("status.py", "ack", "--file", str(self.path), "--alert", alert["alert_id"])
        self.assertEqual(ack.returncode, 0, ack.stderr)

    def test_second_stop_report_in_same_step_gets_its_own_alert_id(self):
        for done_pair in (
            ("REPORT: ready — first", "REPORT: ready — second"),
            ("REPORT: blocked — first", "REPORT: blocked — second"),
        ):
            with self.subTest(done_pair=done_pair):
                if self.path.exists():
                    self.path.unlink()
                t1 = time.time() - 10
                events.append(self.path, {"time": stamp(t1), "event": "stop", "stage": "review", "step": "recheck",
                                          "actor": "lead", "round": 2, "done": done_pair[0]})
                first_watch = self.watcher(30)
                first = self.receive(first_watch)
                self.assertEqual(first_watch.wait(timeout=3), 0)
                self.assertEqual(run("status.py", "ack", "--file", str(self.path), "--alert", first["alert_id"]).returncode, 0)
                events.append(self.path, {"time": stamp(t1 + 5), "event": "stop", "stage": "review", "step": "recheck",
                                          "actor": "lead", "round": 1, "done": done_pair[1]})
                second_watch = self.watcher(30)
                second = self.receive(second_watch)
                self.assertEqual(second_watch.wait(timeout=3), 0)
                self.assertNotEqual(second["alert_id"], first["alert_id"])
                self.assertEqual(second["step"], "recheck")

    def test_headless_permission_lines_raise_no_watch_alert_and_pane_duplicates_fold(self):
        now = time.time()
        events.append(self.path, {"time": stamp(now - 20), "event": "start", "stage": "review", "step": "review",
                                  "actor": "pair"})
        events.append(self.path, {"time": stamp(now - 18), "event": "role-run-start", "step": "review", "role": "pair",
                                  "launch_id": "headless-1", "agent": "pair-1", "harness": "codex"})
        for offset in (15, 8, 1):
            events.append(self.path, {"time": stamp(now - offset), "event": "permission-requested",
                                      "launch_id": "headless-1", "agent": "pair-1", "tool": "Bash"})
        quiet = self.watcher(30)
        self.assertFalse(select.select([quiet.stdout], [], [], 0.3)[0], "headless role raised a permission alert")
        self.stop(quiet)
        # Interactive pane duplicates for the same launch fold into one alert id.
        events.append(self.path, {"time": stamp(now), "event": "start", "stage": "build", "step": "build",
                                  "actor": "lead", "launch_id": "pane-1", "agent": "7"})
        events.append(self.path, {"time": stamp(now + 1), "event": "permission-requested",
                                  "launch_id": "pane-1", "agent": "7", "tool": "Bash"})
        first_watch = self.watcher(30)
        first = self.receive(first_watch)
        self.assertEqual((first["reason"], first["step"]), ("permission-requested", "build"))
        self.assertEqual(first_watch.wait(timeout=3), 0)
        self.assertEqual(run("status.py", "ack", "--file", str(self.path), "--alert", first["alert_id"]).returncode, 0)
        events.append(self.path, {"time": stamp(now + 2), "event": "permission-requested",
                                  "launch_id": "pane-1", "agent": "7", "tool": "Bash"})
        folded = self.watcher(30)
        self.assertFalse(select.select([folded.stdout], [], [], 0.3)[0], "repeated permission line created a new alert")
        self.stop(folded)

    def test_hold_silences_stall_until_lead_writes_again(self):
        step = {"stage": "verify", "step": "verify", "actor": "lead"}
        events.append(self.path, {"time": stamp(time.time() - 600), "event": "start", **step})
        held = run("status.py", "hold", "--file", str(self.path), "--reason", "waiting for Linux machine")
        self.assertEqual(held.returncode, 0, held.stderr)
        quiet = self.watcher(0.01)
        self.assertFalse(select.select([quiet.stdout], [], [], 0.4)[0], "held task raised a stalled alert")
        self.stop(quiet)
        events.append(self.path, {"time": stamp(time.time()), "event": "progress", **step, "done": "resumed"})
        resumed = self.watcher(0.01)
        alert = self.receive(resumed)
        self.assertEqual(alert["reason"], "stalled")
        self.assertEqual(resumed.wait(timeout=3), 0)

    def test_step_age_and_task_budget_alerts_fire_once_and_ack_silences_them(self):
        old = time.time() - 7200
        self.path.with_name("terminal.json").write_text(json.dumps({"backend": "rex", "state": "open",
                                                                    "launched_at": stamp(old)}))
        events.append(self.path, {"time": stamp(old + 60), "event": "start", "stage": "build", "step": "build",
                                  "actor": "lead", "agent": "lead"})
        events.append(self.path, {"time": stamp(time.time()), "event": "heartbeat", "agent": "lead"})
        watch = self.watcher(30, "--step-alert", "60", "--task-budget", "90")
        self.assertEqual(watch.wait(timeout=3), 0)
        alerts = [json.loads(line) for line in watch.stdout.read().splitlines()]
        by_reason = {a["reason"]: a for a in alerts}
        self.assertEqual(set(by_reason), {"step-age", "over-budget"})
        ack = run("status.py", "ack", "--file", str(self.path),
                  "--alert", by_reason["step-age"]["alert_id"],
                  "--alert", by_reason["over-budget"]["alert_id"])
        self.assertEqual(ack.returncode, 0, ack.stderr)
        events.append(self.path, {"time": stamp(time.time()), "event": "heartbeat", "agent": "lead"})
        rearmed = self.watcher(30, "--step-alert", "60", "--task-budget", "90")
        self.assertFalse(select.select([rearmed.stdout], [], [], 0.3)[0], "repeated acknowledged step-age/over-budget")
        self.stop(rearmed)

    def test_idle_after_turn_mid_step_alerts_within_short_limit(self):
        now = time.time()
        events.append(self.path, {"time": stamp(now - 120), "event": "start", "stage": "build", "step": "build",
                                  "actor": "lead", "launch_id": "L1", "agent": "lead"})
        events.append(self.path, {"time": stamp(now - 60), "event": "turn-end", "launch_id": "L1", "agent": "lead"})
        watch = self.watcher(30, "--turn-idle", "0.5")
        alert = self.receive(watch)
        self.assertEqual((alert["reason"], alert["step"]), ("idle-after-turn", "build"))
        self.assertEqual(watch.wait(timeout=3), 0)
        self.assertEqual(run("status.py", "ack", "--file", str(self.path), "--alert", alert["alert_id"]).returncode, 0)

    def test_pair_round_limit_raises_round_limit_once(self):
        now = time.time()
        for i in range(1, 4):
            events.append(self.path, {"time": stamp(now - 30 + i), "event": "role-run-start",
                                      "step": "recheck", "role": "pair", "launch_id": f"p{i}", "agent": "pair-1"})
            events.append(self.path, {"time": stamp(now - 20 + i), "event": "role-run-end",
                                      "step": "recheck", "role": "pair", "launch_id": f"p{i}", "ok": True})
        watch = self.watcher(30, "--pair-round-limit", "2")
        alert = self.receive(watch)
        self.assertEqual((alert["reason"], alert["pair_rounds"], alert["limit"]), ("round-limit", 3, 2))
        self.assertEqual(watch.wait(timeout=3), 0)
        self.assertEqual(run("status.py", "ack", "--file", str(self.path), "--alert", alert["alert_id"]).returncode, 0)
        rearmed = self.watcher(30, "--pair-round-limit", "2")
        self.assertFalse(select.select([rearmed.stdout], [], [], 0.3)[0], "repeated acknowledged round-limit")
        self.stop(rearmed)

    def test_replan_alert_fires_once_when_diff_passes_max_lines_during_build(self):
        clone = self.path.parent / "clone"
        clone.mkdir()
        git = lambda *args: subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(clone), *args],
            check=True, capture_output=True, text=True)
        git("init", "-q", "-b", "main")
        (clone / "a.txt").write_text("base\n")
        git("add", "a.txt")
        git("commit", "-q", "-m", "base")
        git("switch", "-q", "-c", "fix-1")
        (clone / "a.txt").write_text("".join(f"line {i}\n" for i in range(25)))
        git("commit", "-q", "-am", "grow")
        self.path.with_name("loop.json").write_text(json.dumps({"base": "main", "max_lines": 10, "work": [
            {"id": "build", "stage": "build", "actor": "lead"}]}))
        self.path.with_name("terminal.json").write_text(json.dumps({"backend": "rex", "state": "open",
                                                                    "cwd": str(clone)}))
        events.append(self.path, {"time": stamp(time.time()), "event": "start", "stage": "build", "step": "build",
                                  "actor": "lead"})
        watch = self.watcher(30)
        alert = self.receive(watch)
        self.assertEqual((alert["reason"], alert["max_lines"]), ("replan", 10))
        self.assertGreater(alert["changed_lines"], 10)
        self.assertEqual(watch.wait(timeout=3), 0)
        self.assertEqual(run("status.py", "ack", "--file", str(self.path), "--alert", alert["alert_id"]).returncode, 0)
        rearmed = self.watcher(30)
        self.assertFalse(select.select([rearmed.stdout], [], [], 0.3)[0], "repeated acknowledged replan")
        self.stop(rearmed)

    def test_status_watcher_ignores_stall_until_new_progress_stalls_again(self):
        step = {"stage": "build", "step": "build", "actor": "lead"}
        events.append(self.path, {"time": stamp(time.time()), "event": "start", **step})
        watch = self.watcher(0.01)
        first = self.receive(watch)
        self.assertEqual(first["reason"], "stalled")
        self.assertGreaterEqual(first["seconds_since_update"], 0.6)
        self.assertEqual(watch.wait(timeout=3), 0)
        next_watch = self.watcher(0.01, "--ignore-alert", first["alert_id"])
        events.append(self.path, {"time": stamp(time.time()), "event": "progress", **step})
        second = self.receive(next_watch)
        self.assertEqual(second["reason"], "stalled")
        self.assertNotEqual(second["alert_id"], first["alert_id"])
        self.assertGreaterEqual(second["seconds_since_update"], 0.6)

    def test_status_watcher_returns_every_due_alert_at_once(self):
        now = stamp(time.time())
        events.append(self.path, {"time": now, "event": "start", "stage": "test", "step": "redteam-review",
                                  "actor": "redteam"})
        events.append(self.path, {"time": now, "event": "start", "stage": "test", "step": "test", "actor": "qa"})
        watch = self.watcher(0.01)
        self.assertEqual(watch.wait(timeout=5), 0)
        alerts = [json.loads(line) for line in watch.stdout.read().splitlines()]
        self.assertEqual(sorted(a["step"] for a in alerts), ["redteam-review", "test"])
        rearmed = self.watcher(0.01, *[arg for a in alerts for arg in ("--ignore-alert", a["alert_id"])])
        self.assertFalse(select.select([rearmed.stdout], [], [], 1)[0], "repeated a handled alert")

    def test_ack_persists_per_step_and_only_for_the_same_journal(self):
        loop = {"work": [{"id": "publish", "stage": "finalize", "actor": "lead"}],
                "check": [{"id": name, "stage": "test", "actor": name} for name in ("qa", "redteam")]}
        self.path.with_name("loop.json").write_text(json.dumps(loop))
        end = {"time": stamp(time.time()), "event": "end", "step": "publish", "to": "stop"}
        events.append(self.path, end)

        def pending():
            watch = self.watcher(30)
            self.assertEqual(watch.wait(timeout=3), 0)
            return {a["step"]: a["alert_id"] for a in map(json.loads, watch.stdout.read().splitlines())}

        def ack(*ids):
            return run("status.py", "ack", "--file", str(self.path), *[arg for i in ids for arg in ("--alert", i)])

        first = pending()
        self.assertEqual(set(first), {"qa", "redteam"})
        self.assertEqual(ack().returncode, 2)
        self.assertNotEqual(ack(first["qa"], "bad-id").returncode, 0)
        self.assertNotEqual(ack(first["qa"] + "-unknown").returncode, 0)
        self.assertEqual(pending(), first)
        self.assertEqual(ack(first["qa"]).returncode, 0)
        self.assertEqual(pending(), {"redteam": first["redteam"]})
        # An action can resolve the alert before its acknowledgement arrives.
        events.append(self.path, {"time": stamp(time.time()), "event": "start", "step": "redteam"})
        self.assertEqual(ack(*first.values()).returncode, 0)
        rearmed = self.watcher(30)
        self.assertFalse(select.select([rearmed.stdout], [], [], 0.5)[0])
        self.stop(rearmed)
        self.assertEqual({p.name for p in self.path.parent.iterdir()}, {"status.jsonl", "loop.json"})
        self.path.rename(self.path.with_suffix(".old"))
        events.append(self.path, end)
        self.assertNotEqual(ack(first["qa"]).returncode, 0)
        self.assertEqual(set(pending()), {"qa", "redteam"})

    def test_status_watcher_skips_obsolete_failure_on_attach_and_cleans_up_on_exit(self):
        review = {"time": stamp(time.time()), "step": "review"}
        events.append(self.path, {**review, "event": "start", "stage": "review", "actor": "pair"})
        events.append(self.path, {**review, "event": "role-run-start", "role": "pair", "launch_id": "old"})
        events.append(self.path, {**review, "event": "role-run-end", "launch_id": "old",
                                  "ok": False, "reason": "usage-limit"})
        events.append(self.path, {**review, "event": "role-run-start", "role": "pair", "launch_id": "fallback"})
        watch = self.watcher(30)
        directory, key = events.listeners(self.path.resolve())
        deadline = time.monotonic() + 3
        while not list(directory.glob(f"{key}.*")) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(list(directory.glob(f"{key}.*")))
        self.assertFalse(select.select([watch.stdout], [], [], 0.2)[0], "replayed an obsolete failure")
        watch.terminate()
        watch.wait(timeout=3)
        self.assertEqual(list(directory.glob(f"{key}.*")), [])

    def test_status_and_stop_hook_wake_each_subscriber(self):
        first, ready = self.subscribe()
        second, also_ready = self.subscribe()
        self.assertEqual((ready["event"], ready["offset"]), ("subscribed", 0))
        self.assertEqual(also_ready, ready)

        note = run("status.py", "note", "--file", str(self.path), "--stage", "build", "--event", "start")
        self.assertEqual(note.returncode, 0, note.stderr)
        start = self.receive(first)
        self.assertEqual(start["entry"]["event"], "start")
        self.assertEqual(self.receive(second), start)

        stop = run("heartbeat.py", "stop",
                   env={"AF_STATUS_FILE": str(self.path), "AF_AGENT": "lead", "AF_LAUNCH_ID": "run-2"},
                   stdin=json.dumps({"session_id": "conversation", "turn_id": "turn-1", "secret": "ignored"}))
        self.assertEqual(stop.returncode, 0, stop.stderr)
        ended = self.receive(first)
        self.assertEqual(ended["entry"]["event"], "turn-end")
        self.assertEqual(ended["entry"]["agent"], "lead")
        self.assertEqual([ended["entry"][key] for key in ("launch_id", "session_id", "turn_id")],
                         ["run-2", "conversation", "turn-1"])
        self.assertNotIn("secret", ended["entry"])
        self.assertEqual(self.receive(second), ended)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_only_managed_terminal_stop_records_the_reply(self):
        data = json.dumps({"turn_id": "t", "last_assistant_message": "one\ntwo", "secret": "ignored"})
        env = {"AF_STATUS_FILE": str(self.path), "AF_LAUNCH_ID": "launch"}
        for op, managed in [("stop", ""), ("prompt", "1"), ("stop", "1")]:
            result = run("heartbeat.py", op, env={**env, "AF_TERMINAL_REPLIES": managed}, stdin=data)
            self.assertEqual(result.returncode, 0, result.stderr)
        rows = [json.loads(line) for line in self.path.read_text().splitlines()]
        self.assertEqual([row.get("reply") for row in rows], [None, None, "one\ntwo"])
        self.assertTrue(all("secret" not in row for row in rows))

    def test_replay_and_invalid_cursor(self):
        events.append(self.path, {"event": "start", "step": "계획"})
        cursor = self.path.stat().st_size
        events.append(self.path, {"event": "turn-end"})
        client, ready = self.subscribe("--after", str(cursor))
        self.assertEqual(ready["offset"], cursor)
        replay = self.receive(client)
        self.assertEqual(replay["entry"], {"event": "turn-end"})
        self.assertEqual(replay["offset"], self.path.stat().st_size)
        for invalid in (cursor - 1, replay["offset"] + 1):
            result = run("events.py", str(self.path), "--after", str(invalid))
            self.assertEqual(result.returncode, 2)
            self.assertIn("cursor", result.stderr)

    def test_timeout_and_partial_line(self):
        self.path.write_bytes(b'{"event":"incomplete"}')
        result = run("events.py", str(self.path), "--after", "0", "--timeout", "0.01")
        self.assertEqual(result.returncode, 124)
        self.assertEqual([(row["event"], row["offset"]) for row in map(json.loads, result.stdout.splitlines())],
                         [("subscribed", 0), ("timeout", 0)])
        client, ready = self.subscribe()
        self.assertEqual(ready["offset"], 0)
        with self.path.open("ab") as journal:
            journal.write(b"\n")
        events.append(self.path, {"event": "turn-end"})
        self.assertEqual(self.receive(client)["entry"]["event"], "incomplete")
        self.assertEqual(self.receive(client)["entry"]["event"], "turn-end")

    def test_two_fast_appends_are_both_delivered(self):
        client, _ = self.subscribe()
        events.append(self.path, {"event": "progress"})
        events.append(self.path, {"event": "turn-end"})
        self.assertEqual(self.receive(client)["entry"]["event"], "progress")
        self.assertEqual(self.receive(client)["entry"]["event"], "turn-end")

    def test_wait_ignores_other_launches_and_turns(self):
        client, _ = self.subscribe("--until", "turn-end", "--launch-id", "current", "--turn-id", "42")
        for launch, turn in (("old", "42"), ("current", "41"), ("current", "42")):
            events.append(self.path, {"event": "turn-end", "launch_id": launch, "turn_id": turn})
        self.assertEqual(self.receive(client)["entry"],
                         {"event": "turn-end", "launch_id": "current", "turn_id": "42"})
        self.assertEqual(client.wait(timeout=3), 0)

    def test_disconnect_and_termination_remove_the_fifo(self):
        directory, _ = events.listeners(self.path)
        client, _ = self.subscribe()
        self.assertEqual(len(list(directory.iterdir())), 1)
        client.stdout.close()
        self.assertEqual(client.wait(timeout=3), 0)
        self.assertEqual(list(directory.iterdir()), [])
        client, _ = self.subscribe()
        self.stop(client)
        self.assertEqual(list(directory.iterdir()), [])

    def test_replay_rejects_a_cursor_from_a_replaced_journal(self):
        events.append(self.path, {"event": "old"})
        client, ready = self.subscribe()
        self.path.rename(self.path.with_suffix(".old"))
        events.append(self.path, {"event": "new"})
        self.assertEqual(client.wait(timeout=3), 2)
        replay = run("events.py", str(self.path), "--after", str(ready["offset"]),
                     "--generation", ready["generation"])
        self.assertEqual(replay.returncode, 2)
        self.assertIn("journal was replaced", replay.stderr)

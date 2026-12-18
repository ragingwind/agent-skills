import asyncio
import json
from pathlib import Path
import time
import unittest
from unittest.mock import AsyncMock, patch

from helpers import TempHome, run
import config
import events
import project_watch as project
from timing import stamp


class ProjectWatch(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.path = Path(self.home.root, "task with spaces", "status.jsonl")
        self.item = dict(id="7", kind="chore", state="active", evidence="started",
                         claim=dict(id="claim", owner="me"),
                         run=dict(machine="local", task_folder=str(self.path.parent)))
        self.save()

    def save(self, *items):
        config.write_json(config.work_path("o/r"), dict(repo="o/r", items=items))

    def report(self, text):
        events.append(self.path, dict(time=stamp(time.time()), event="stop", step="review",
                                     stage="review", actor="pair", done=text))

    async def test_discovery_ack_and_rearm(self):
        with patch.object(project, "DISCOVERY_SECONDS", 0.02):
            watcher = asyncio.create_task(project.watch("o/r", 30, 5))
            await asyncio.sleep(0.04)
            self.report("REPORT: waiting for approval")
            self.save(self.item)
            alert, = await watcher
        self.assertEqual((alert["task"], alert["machine"], alert["reason"]), ("7", "local", "reported"))
        args = ["ack", "--project", "o/r", "--task", "7", "--alert", alert["alert_id"], "--machine"]
        wrong = await asyncio.to_thread(run, "status.py", *args, "wrong")
        self.assertNotEqual(wrong.returncode, 0)
        result = await asyncio.to_thread(run, "status.py", *args, "local")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(await project.watch("o/r", 30, 0.4), [dict(project="o/r", reason="project-check")])
        self.report("REPORT: waiting for a new decision")
        again, = await project.watch("o/r", 30, 4)
        self.assertNotEqual(again["alert_id"], alert["alert_id"])

    async def test_removed_task_cancels_wait_and_verifying_has_no_run(self):
        self.save(self.item)
        listening, cancelled = asyncio.Event(), asyncio.Event()

        async def wait(*args):
            listening.set()
            try:
                await asyncio.sleep(10)
            finally:
                cancelled.set()

        with patch.object(project, "DISCOVERY_SECONDS", 0.01), patch.object(project, "follow", wait):
            watcher = asyncio.create_task(project.watch("o/r", 30, 0.2))
            await asyncio.wait_for(listening.wait(), 1)
            self.item.pop("run")
            self.item["state"] = "verifying"
            self.save(self.item)
            await asyncio.wait_for(cancelled.wait(), 1)
            self.assertEqual((await watcher)[0]["reason"], "project-check")

    async def test_current_bundle_shared_by_remote_tasks(self):
        execute = AsyncMock(side_effect=[['{"path":"/current","target":"host"}'], ['{"alert_id":"a","reason":"blocked"}'],
                                         ['{"alert_id":"b","reason":"reported"}']])
        with patch.object(project, "execute", execute):
            monitors = {}
            for task in ("7", "8"):
                await project.follow("o/r", task, ("dev", f"/tasks/{task}/status.jsonl"), 15, monitors)
        push, first, second = [c.args[0] for c in execute.call_args_list]
        self.assertEqual(push[-4:], ["push", "dev", "--project", "o/r"])
        for ssh in (first, second):
            self.assertIn("/current/scripts/status.py", ssh[-1])
            self.assertIn("watch --stall 15", ssh[-1])

    async def test_retry_and_surface_failure(self):
        with patch.object(project, "file_command", side_effect=RuntimeError("offline")) as cmd, \
                patch.object(project.asyncio, "sleep", AsyncMock()):
            error, = await project.follow("o/r", "7", ("local", "/task/status.jsonl"), 30, {})
        self.assertEqual(cmd.await_count, 3)
        self.assertEqual((error["reason"], error["error"]), ("watch-error", "offline"))

    async def test_invalid_folder(self):
        self.item["run"]["task_folder"] = "relative"
        self.save(self.item)
        with self.assertRaisesRegex(ValueError, "absolute"):
            project.targets("o/r")

    async def test_silent_start_alerts_and_shows_the_saved_pane(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.with_name("terminal.json").write_text(json.dumps({
            "backend": "rex", "state": "open", "launched_at": stamp(time.time() - 600)}))
        term_ref = Path(config.project_dir("o/r")) / "terminals" / "7.json"
        config.write_json(str(term_ref), {"backend": "rex", "server": "s", "workspace": "session:1",
                                          "tab": "window:1", "pane": "block:1", "state": "open"})
        self.save(self.item)
        screen = "Trust this folder?\n\n/clone\n\n❯ No, exit\n  Yes, I trust this folder\nenter to confirm · esc to cancel"
        fake_backend = unittest.mock.Mock()
        fake_backend.read_visible.return_value = screen
        with patch.object(project, "DISCOVERY_SECONDS", 0.02), patch("terminal.backend", return_value=fake_backend):
            alert, = await project.watch("o/r", 30, 5, start_timeout=5)
        self.assertEqual((alert["task"], alert["machine"], alert["reason"]), ("7", "local", "silent-start"))
        self.assertIn("Trust this folder?", alert["screen"])
        self.assertIn("Yes, I trust this folder", alert["screen"])
        result = await asyncio.to_thread(run, "status.py", "ack", "--project", "o/r", "--task", "7",
                                         "--machine", "local", "--alert", alert["alert_id"])
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_silent_start_survives_unreadable_pane_and_forwards_start_timeout(self):
        term_ref = Path(config.project_dir("o/r")) / "terminals" / "7.json"
        config.write_json(str(term_ref), {"backend": "rex", "server": "s", "workspace": "session:1",
                                          "tab": "window:1", "pane": "block:1", "state": "open"})
        fake_backend = unittest.mock.Mock()
        fake_backend.read_visible.side_effect = ConnectionError("server down")
        execute = AsyncMock(return_value=[json.dumps({"alert_id": "g:0:silent-start:launch", "reason": "silent-start"})])
        with patch.object(project, "execute", execute), patch("terminal.backend", return_value=fake_backend):
            alert, = await project.follow("o/r", "7", ("local", str(self.path)), 30, {}, start_timeout=5)
        self.assertEqual(alert["reason"], "silent-start")
        self.assertEqual(alert["screen_error"], "server down")
        self.assertIn("--start-timeout", execute.call_args.args[0])
        self.assertIn("5", execute.call_args.args[0])

    async def test_missing_task_folder_reports_watch_error_and_keeps_watching_others(self):
        missing_folder = Path(self.home.root, "archived-task")
        missing_item = dict(id="8", kind="chore", state="active", evidence="started",
                            claim=dict(id="claim-8", owner="me"),
                            run=dict(machine="local", task_folder=str(missing_folder)))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.save(missing_item, self.item)
        with patch.object(project, "DISCOVERY_SECONDS", 0.02):
            watcher = asyncio.create_task(project.watch("o/r", 30, 5))
            await asyncio.sleep(0.2)
            self.assertFalse(watcher.done(), "missing folder ended the whole project watch early")
            self.report("REPORT: ready — healthy task")
            alerts = await watcher
        by_task = {a["task"]: a for a in alerts}
        self.assertEqual(by_task["8"]["reason"], "watch-error")
        self.assertEqual(by_task["7"]["reason"], "reported")
        # When the only active task is missing its folder, return watch-error right away.
        self.save(missing_item)
        solo, = await project.watch("o/r", 30, 5)
        self.assertEqual((solo["task"], solo["reason"]), ("8", "watch-error"))

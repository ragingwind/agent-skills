from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import unittest

from helpers import TempHome, run

import config


class Ledger(unittest.TestCase):
    def setUp(self):
        home = TempHome()
        self.addCleanup(home.close)
        self.path = Path(config.ledger_path("o/r"))

    def cli(self, *args):
        return run("ledger.py", *args, "--project", "o/r")

    def call(self, *args):
        result = self.cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def upsert(self, task, **fields):
        return self.call("upsert", "--task", task, "--data", json.dumps(fields))

    def test_init_and_partial_upsert_control_the_column_order(self):
        self.call("init")
        first = self.path.read_bytes()
        self.call("init")
        self.assertEqual(self.path.read_bytes(), first)
        self.assertEqual(self.call("read"), [])
        row = self.upsert("1228", round=1, stage_step="test · QA", state="working",
                          profile="sonnet", next_action="Inspect output | then report")
        self.assertEqual(list(row), ["task", "difficulty", "pr", "machine", "tab", "pane", "profile",
                                     "model", "session", "clone", "task_folder", "gate_hash", "stage_step",
                                     "round", "state", "waits_on", "next_action"])
        self.assertIn("| Stage · step | Round | State | Waits on | Next action |", self.path.read_text())
        self.assertIn(r"Inspect output \| then report", self.path.read_text())
        updated = self.upsert("1228", profile=None, state="waiting")
        self.assertEqual(updated, {**row, "profile": "", "state": "waiting"})
        self.assertEqual(self.call("read", "--task", "1228"), updated)
        self.assertEqual(self.call("remove", "--task", "1228"), updated)
        self.assertIsNone(self.call("remove", "--task", "1228"))
        self.assertEqual(self.call("read"), [])

    def test_preserves_notes_other_tables_and_unmodified_rows_in_legacy_markdown(self):
        self.path.parent.mkdir(parents=True)
        notes = "# Ledger: o/r\r\n\r\n## Past gate decisions\r\n\r\n| Task | Result |\r\n| --- | --- |\r\n| 7 | Passed |\r\n"
        self.path.write_bytes(notes.encode())
        self.call("init")
        self.upsert("7", state="working")
        self.upsert("8", state="ready")
        tail = b"\r\n## Waiting on the person\r\n\r\n- Review #8\r\n"
        original = self.path.read_bytes() + tail
        self.path.write_bytes(original)
        self.upsert("7", state="waiting", waits_on="PR | QA")
        self.assertEqual(self.call("read", "--task", "7")["waits_on"], "PR | QA")
        result = self.path.read_bytes()
        self.assertTrue(result.startswith(notes.encode() + b"\r\n## Tasks\r\n"))
        self.assertTrue(result.endswith(tail))
        self.assertIn(next(line for line in original.splitlines(keepends=True) if line.startswith(b"| 8 |")), result)

    def test_rejects_invalid_patches_and_damaged_tables_without_rewriting(self):
        self.call("init")
        self.upsert("7", state="ready")
        original = self.path.read_bytes()
        for value in ('{"states":"ready"}', '{"state":"ready\\nwrong"}', '{"task":"8"}'):
            with self.subTest(value=value):
                self.assertEqual(self.cli("upsert", "--task", "7", "--data", value).returncode, 2)
                self.assertEqual(self.path.read_bytes(), original)
        for damaged, error in ((original.replace(b"| Task | Difficulty |", b"| Difficulty | Task |"), "task columns"),
                               (original + original.splitlines(keepends=True)[-1], "duplicate task"),
                               (original + b"| 8 | broken |\n", "17 columns")):
            with self.subTest(error=error):
                self.path.write_bytes(damaged)
                result = self.cli("remove", "--task", "7")
                self.assertEqual(result.returncode, 2)
                self.assertIn(error, result.stderr)
                self.assertEqual(self.path.read_bytes(), damaged)

    def test_parallel_updates_keep_both_fields(self):
        self.call("init")
        with ThreadPoolExecutor(max_workers=2) as pool:
            state = pool.submit(self.upsert, "7", state="working")
            round_number = pool.submit(self.upsert, "7", round=2)
            state.result()
            round_number.result()
        row = self.call("read", "--task", "7")
        self.assertEqual((row["state"], row["round"]), ("working", "2"))

import ast
import os
import pathlib
import re
import unittest

from helpers import SCRIPTS, TempHome

import bundle
import common


class Common(unittest.TestCase):
    def test_common_has_no_internal_script_imports_and_is_bundled(self):
        self.assertIn("common.py", bundle.BUNDLED)
        scripts = pathlib.Path(SCRIPTS)
        names = {p.stem for p in scripts.glob("*.py")} | {"adapters"}
        tree = ast.parse((scripts / "common.py").read_text(encoding="utf-8"))
        internal = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                internal.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                internal.add(node.module.split(".")[0])
        self.assertEqual(internal & (names - {"common"}), set())

    def test_utc_now_formats(self):
        self.assertEqual(common.utc_now(0), "1970-01-01T00:00:00Z")
        self.assertEqual(common.utc_now(0, microsecond=True), "1970-01-01T00:00:00.000000Z")
        self.assertRegex(common.utc_now(), r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertRegex(common.utc_now(microsecond=True), r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$")

    def test_read_write_json_and_project_collision(self):
        home = TempHome()
        self.addCleanup(home.close)
        path = os.path.join(home.root, "nested", "data.json")
        self.assertEqual(common.read_json(path, {"default": True}), {"default": True})
        common.write_json(path, {"k": "값"})
        self.assertEqual(common.read_json(path), {"k": "값"})
        home.write("state/agent-foreman/projects/acme-core-api/project.json", {"repo": "acme-core/api"})
        self.assertTrue(common.project_dir("acme-core/api").endswith("acme-core-api"))
        with self.assertRaises(SystemExit):
            common.project_dir("acme/core-api")


if __name__ == "__main__":
    unittest.main()

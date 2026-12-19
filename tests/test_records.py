"""Check the lead guide, role instructions, and their record examples."""
import os
import re
import unittest

from helpers import ROOT, TempHome

import config
import gate

PLUGIN = os.path.join(ROOT, "plugins", "agent-foreman")
REF = re.compile(r'`([\w/.-]+\.md)` "([^"]+)"')


def record(first_line):
    with open(os.path.join(PLUGIN, "skills", "agent-foreman", "loop.md"), encoding="utf-8") as f:
        return next(b for b in re.findall(r"````markdown\n(.*?)````", f.read(), re.S) if b.startswith(first_line))


class RoleInstructions(unittest.TestCase):
    def test_verdict_format(self):
        self.assertEqual(gate.last_verdict("- must-fix: x\n- Verdict: pass"), "")
        prompts = config.standard()["loop"]["prompts"]
        for role in ("review", "redteam", "qa"):
            self.assertIn("one plain line that is not a list item", prompts[role], role)
        self.assertIn("`- must-fix [F1]:`", prompts["redteam"])


class Documents(unittest.TestCase):
    def test_every_section_a_document_names_exists(self):
        """A reference such as `setup.md` "4. Save" names a heading of that file."""
        for folder, _, files in os.walk(PLUGIN):
            for name in files:
                if not name.endswith(".md"):
                    continue
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    text = f.read()
                for target, heading in REF.findall(text):
                    path = next((p for p in (os.path.join(folder, target), os.path.join(PLUGIN, target),
                                             os.path.join(PLUGIN, "skills", "agent-foreman", target),
                                             os.path.join(PLUGIN, "setup", target)) if os.path.isfile(p)), None)
                    where = os.path.relpath(os.path.join(folder, name), PLUGIN)
                    self.assertIsNotNone(path, f"{where}: no file {target}")
                    with open(path, encoding="utf-8") as f:
                        heads = [h.strip() for h in re.findall(r"^#+ (.+)$", f.read(), re.M)]
                    self.assertIn(heading, heads, f"{where}: {target} has no section {heading!r}")

    def test_the_foreman_agent_loads_its_skill_itself(self):
        with open(os.path.join(PLUGIN, "agents", "agent-foreman.md"), encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("initialPrompt", text)  # ignored for a plugin's agent: the session waits for a line
        self.assertIn("/agent-foreman:agent-foreman", text)


class RecordsMeetTheGate(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()

    def tearDown(self):
        self.home.close()

    def docs(self, plan, handoff, scenario):
        for name, text in (("plan.md", plan), ("handoff.md", handoff), ("scenario.md", scenario)):
            self.home.write(f"task/{name}", text)
        return gate.check_docs({}, {"check": "docs"}, {"task_dir": os.path.join(self.home.root, "task")})

    def test_only_when_filled_in(self):
        plan = record("# Plan:")
        handoff = record("# Handoff:")
        scenario = record("# Scenario:")
        ok, evidence = self.docs(plan, handoff, scenario)
        self.assertFalse(ok)
        self.assertIn("work items not done: W1", evidence)
        self.assertIn("closing verdict is not pass", evidence)  # the template is not a pass
        done = plan.replace("| todo |", "| done |")
        passed = scenario.replace("Verdict: <filled by scenario.py>", "Verdict: pass")
        ok, evidence = self.docs(done, handoff, passed)
        self.assertIn("1 Agent block(s) with no output", evidence)  # the template's Agent block is not output
        ok, evidence = self.docs(done, handoff, passed.replace("```\n<filled by scenario.py>\n```", "```\nok\n```"))
        self.assertTrue(ok, evidence)


if __name__ == "__main__":
    unittest.main()

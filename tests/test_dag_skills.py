"""A project's DAG skill feeds the work record: a compatible planner is bound
to Register, a planner with its own runner gives up only its dependency
analysis, and that extraction is checked again only when its section changes."""
import json
import os
import unittest

from helpers import TempHome, run

PLANNER = """---
name: dag-plan
description: Order an epic's sub-issues by their dependencies.
---
# DAG plan

Read each sub-issue's "Depends on" line and print the issues in dependency order.
"""

WAVES = """---
name: wave-runner
description: Plan and run an epic's sub-issues in waves.
---
# Wave runner

## Dependency analysis

Parse each sub-issue's "Depends on" line. Build the graph and report cycles.

```text
## Not a heading inside a fence
```

### Splitting

Split an issue that spans two packages.

## Run the waves

Make a worktree per issue, start a reviewer, and merge each wave with `gh pr merge`.
"""


class DagSkills(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.close)
        self.repo = os.path.join(self.home.root, "repo")
        self.home.write("repo/.claude/skills/dag-plan/SKILL.md", PLANNER)
        self.wave = self.home.write("repo/.claude/skills/wave-runner/SKILL.md", WAVES)
        self.settings = {"repo": "o/r", "machines": {"local": self.repo}}
        self.save()

    def save(self, register=None):
        settings = dict(self.settings)
        if register:
            settings["loop"] = {"manage": [{"id": "register", **register}]}
        self.home.write("state/agent-foreman/projects/o-r/project.json", settings)

    def loop(self, *args):
        return run("loop.py", *args, "--project", "o/r", "--machine", "local")

    def sources(self):
        r = self.loop("sources")
        return r.returncode, [s["state"] for s in json.loads(r.stdout)["sources"]]

    def test_a_compatible_planner_is_bound_to_register(self):
        self.save({"skills": ["dag-plan"], "does": "Use dag-plan on the epic, then add each sub-issue with "
                                                   "work.py add --from-issue and each order it finds with work.py link."})
        r = self.loop("skills")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["skills"]["dag-plan"]["source"], "project")
        self.assertEqual(self.sources(), (0, []))

    def test_a_planner_with_its_own_runner_gives_up_only_its_analysis(self):
        r = self.loop("sources", "--file", ".claude/skills/wave-runner/SKILL.md", "--heading", "## Dependency analysis")
        self.assertEqual(r.returncode, 0, r.stderr)
        part = json.loads(r.stdout)
        self.assertIn("### Splitting", part["text"])  # a subsection stays with its section
        self.assertIn("## Not a heading inside a fence", part["text"])
        self.assertNotIn("worktree", part["text"])  # the runner stays behind
        source = {"skill": "wave-runner", "file": ".claude/skills/wave-runner/SKILL.md",
                  "heading": "## Dependency analysis", "sha256": part["sha256"]}
        self.save({"does": "Parse each issue's Depends on lines with work.py add --from-issue; report cycles.",
                   "source": source})
        self.assertEqual(run("config.py", "check", "--project", "o/r").returncode, 0)
        self.assertEqual(self.sources(), (0, ["same"]))

        with open(self.wave, "a") as f:  # a vendored sync that changes another section
            f.write("\nRun at most three waves at once.\n")
        self.assertEqual(self.sources(), (0, ["same"]))
        with open(self.wave, "w") as f:
            f.write(WAVES.replace("report cycles.", "report cycles and drop closed issues."))
        self.assertEqual(self.sources(), (1, ["changed"]))
        with open(self.wave, "w") as f:
            f.write(WAVES.replace("## Dependency analysis", "## Dependencies"))
        self.assertEqual(self.sources(), (1, ["missing"]))

    def test_bad_sources_are_refused(self):
        self.save({"does": "x", "source": {"skill": "wave-runner", "file": "f", "heading": "## H", "sha256": "abc"}})
        r = run("config.py", "check", "--project", "o/r")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("source needs skill, file, heading and a sha256", r.stdout + r.stderr)
        r = self.loop("sources", "--file", ".claude/skills/wave-runner/SKILL.md", "--heading", "## Nowhere")
        self.assertEqual(r.returncode, 3)  # the saved settings need setup first
        self.save()
        r = self.loop("sources", "--file", ".claude/skills/wave-runner/SKILL.md", "--heading", "## Nowhere")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.loop("show", "--file", "x", "--heading", "## H").returncode, 2)
        self.assertEqual(self.loop("sources", "--file", "x").returncode, 2)


if __name__ == "__main__":
    unittest.main()

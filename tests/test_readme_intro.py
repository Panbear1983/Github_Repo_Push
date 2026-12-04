"""C. README intro: missing -> generated with what/how/status/Screenshots;
present -> every hand-written word kept, only the ghrp-marked block refreshed,
and only when the code changed since it was written."""

import unittest
from datetime import datetime, timedelta

from _loop_fakes import FakeClock, FakeGitHub, Workspace, git
from github_repo_push import readme_intro, screenshots
from github_repo_push.git_ops import GitRepo
from github_repo_push.loop import Loop
from github_repo_push.registry import Registry
from github_repo_push.syncer import Syncer


class ReadmeLoopBase(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace.create()
        # git stamps commits with the real time; start the fake clock a day
        # earlier so commits made during a test count as "newer than the README"
        self.clock = FakeClock(datetime.now().astimezone() - timedelta(days=1))

    def tearDown(self):
        self.ws.cleanup()

    def run_loop(self, dry_run=False):
        registry = Registry(self.ws.config_dir)
        registry.load()
        syncer = Syncer(registry, self.ws.data_dir)
        syncer.github_api = FakeGitHub()
        result = Loop(registry, syncer, self.ws.data_dir, self.ws.reports_dir, self.ws.base,
                      now=self.clock, scan=lambda _r: [], dry_run=dry_run).run()
        return {o.repo: o for o in result.outcomes}


class MissingReadmeTests(ReadmeLoopBase):
    def test_missing_readme_is_generated_with_screenshots_section(self):
        work = self.ws.make_repo("No_Readme", files={
            "pyproject.toml": '[project]\nname = "nr"\n[project.scripts]\nnr = "nr.cli:main"\n',
            "src/nr/cli.py": "def main():\n    pass\n",
            "tests/test_cli.py": "def test_x():\n    assert True\n",
        })
        out = self.run_loop()
        text = (work / "README.md").read_text()
        self.assertTrue(text.startswith("# No Readme\n"))
        for heading in ("## What it is", "## How to run it", "## Status", "## Screenshots"):
            self.assertIn(heading, text)
        self.assertIn("pip install -e .\nnr --help", text)
        self.assertIn("It is written mainly in Python, and its main folders are `src` and `tests`.", text)
        self.assertIn("It has automated tests.", text)
        self.assertIn(screenshots.BLOCK_START, text)
        self.assertIn(readme_intro.INTRO_START, text)
        # committed and pushed, working tree clean
        self.assertEqual(git(work, "status", "--porcelain"), "")
        self.assertEqual(self.ws.origin_head("No_Readme"), git(work, "rev-parse", "HEAD"))
        self.assertIn("README committed", " ".join(out["No_Readme"].lines))

    def test_dry_run_only_says_it_would_create_one(self):
        work = self.ws.make_repo("Dry_Readme", files={"main.py": "print(1)\n"})
        out = self.run_loop(dry_run=True)
        self.assertFalse((work / "README.md").exists())
        self.assertIn("would create README.md", " ".join(out["Dry_Readme"].lines))


class PresentReadmeTests(ReadmeLoopBase):
    HAND = "# My Tool\n\nI wrote this myself.\n\n## Usage\n\nRun `make` and wait.\n"

    def test_hand_written_text_is_preserved(self):
        work = self.ws.make_repo("Hand_Made", files={"README.md": self.HAND, "tool.py": "x = 1\n"})
        self.run_loop()
        text = (work / "README.md").read_text()
        # every original line is still there, in order, untouched
        self.assertIn("# My Tool\n\nI wrote this myself.\n\n", text)
        self.assertIn("## Usage\n\nRun `make` and wait.\n", text)
        # no intro block is forced into a README that never had one
        self.assertNotIn(readme_intro.INTRO_START, text)
        # only ghrp-marked text was added
        stripped = text.replace(screenshots.extract_block(text) or "", "")
        self.assertEqual(stripped.replace("\n", ""), self.HAND.replace("\n", ""))

    def test_managed_intro_refreshes_only_after_a_code_change(self):
        work = self.ws.make_repo("Iterates", files={"main.py": "print(1)\n"})
        self.run_loop()                                   # generates README
        first = (work / "README.md").read_text()
        hand = first.replace("_Write your own notes here.", "My own note stays.\n\n_Write your own notes here.")
        (work / "README.md").write_text(hand)
        git(work, "commit", "-qam", "my note", "--no-verify")
        self.clock.advance(hours=1)
        self.run_loop()                                   # no code change: untouched
        self.assertEqual((work / "README.md").read_text(), hand)

        # code changes: a new run command appears in the managed block
        (work / "run.sh").write_text("#!/bin/bash\n")
        (work / "main.py").unlink()
        git(work, "add", "-A")
        git(work, "commit", "-qm", "switch entry point", "--no-verify")
        self.clock.advance(hours=1)
        self.run_loop()
        text = (work / "README.md").read_text()
        self.assertIn("./run.sh", text)
        self.assertNotIn("python3 main.py", text)
        self.assertIn("My own note stays.", text)
        self.assertEqual(readme_intro.intro_refreshed_at(text), self.clock().replace(microsecond=0))

    def test_unsaved_readme_edits_are_left_alone(self):
        work = self.ws.make_repo("Editing", files={"README.md": self.HAND, "a.py": ""})
        (work / "README.md").write_text(self.HAND + "\nhalf-written thought")
        out = self.run_loop()
        self.assertTrue((work / "README.md").read_text().endswith("half-written thought"))
        self.assertIn("unsaved edits", " ".join(out["Editing"].lines))


class FactsTests(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace.create()

    def tearDown(self):
        self.ws.cleanup()

    def test_private_records_repo_names_no_folders(self):
        work = self.ws.make_repo("Ledger", files={"accounts/x.py": "", "reports/y.py": ""})
        facts = readme_intro.collect_facts(GitRepo(work), "Ledger", "A ledger tool.", private_records=True)
        self.assertEqual(facts.top_dirs, [])
        block = readme_intro.intro_block(facts, datetime(2026, 12, 4).astimezone())
        self.assertNotIn("accounts", block)
        self.assertIn("It is written mainly in Python.", block)

    def test_run_command_detection(self):
        cases = {
            "npm": ({"package.json": '{"scripts": {"start": "node x"}}'}, ["npm install", "npm start"]),
            "module": ({"src/pkg/__main__.py": ""}, ["PYTHONPATH=src python3 -m pkg"]),
            "reqs": ({"requirements.txt": "", "app.py": ""}, ["pip install -r requirements.txt", "python3 app.py"]),
            "nothing": ({"notes.md": "x"}, []),
        }
        for name, (files, expected) in cases.items():
            work = self.ws.make_repo(f"Run_{name}", files=files, origin=False, register=False)
            facts = readme_intro.collect_facts(GitRepo(work), name, "d", private_records=False)
            self.assertEqual(facts.run_lines, expected, name)


if __name__ == "__main__":
    unittest.main()

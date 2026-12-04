"""E. Pictures, always and safely: every README gets one; nothing that could
show real data is ever drawn; no approval wait for safe pictures."""

import unittest
from pathlib import Path
from unittest import mock

from _loop_fakes import FakeClock, FakeGitHub, Workspace, git
from github_repo_push import project_card, screenshots
from github_repo_push.loop import Loop, choose_pictures
from github_repo_push.models import RepoConfig
from github_repo_push.registry import Registry
from github_repo_push.syncer import Syncer

FINANCE_FILES = {  # all figures below are made up for the test
    "README.md": "# Balance $12,345 — holdings\n\nCash 9,876 and AAPL 120 shares (made-up).\n\n## Usage\n\nRun it.\n",
    "accounts/acct_12345678/positions.py": "x = 1\n",
    "reports/2025_tax/summary.md": "refund\n",
    "strategy/rules.py": "y = 2\n",
    "holdings_snapshot.json": '{"cash": 9876}\n',
}


class PictureLoopBase(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace.create()
        self.clock = FakeClock()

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

    def config(self, work: Path) -> RepoConfig:
        return RepoConfig(name=work.name, local_path=str(work), remote=f"Panbear1983/{work.name}")


class FinanceRepoTests(PictureLoopBase):
    def test_finance_repo_gets_no_real_data_picture(self):
        work = self.ws.make_repo("Alpaca_Paper_Trader", files=FINANCE_FILES)
        self.assertEqual(choose_pictures(self.config(work)), ("project-map", None))
        out = self.run_loop()
        svg = (work / "docs/screenshots/project-map.svg").read_text()
        # only the repo name and top-level folder names
        self.assertIn("Alpaca Paper Trader", svg)
        for folder in ("accounts/", "reports/", "strategy/"):
            self.assertIn(folder, svg)
        for leaked in ("12345678", "acct_", "2025_tax", "12,345", "9,876", "9876", "holdings", "AAPL",
                       "positions.py", "summary.md", "rules.py", "Cash", "refund", "Balance"):
            self.assertNotIn(leaked, svg, leaked)
        readme = (work / "README.md").read_text()
        self.assertIn("![Project map", readme)
        self.assertIn("(docs/screenshots/project-map.svg)", readme)
        self.assertIn("pictures: project-map card (folder names only, top level only: private records)",
                      " ".join(out["Alpaca_Paper_Trader"].lines))
        # committed and pushed straight away — no approval gate
        self.assertEqual(git(work, "status", "--porcelain"), "")
        self.assertEqual(self.ws.origin_head("Alpaca_Paper_Trader"), git(work, "rev-parse", "HEAD"))
        self.assertEqual(screenshots.pending(self.ws.data_dir), {})

    def test_scene_script_that_reads_real_data_is_refused(self):
        files = dict(FINANCE_FILES)
        files[".ghrp/screenshots.py"] = "import os\nKEY = os.environ['APCA_API_KEY_ID']\n"
        work = self.ws.make_repo("Financial_Reporting_Bot", files=files)
        kind, problem = choose_pictures(self.config(work))
        self.assertEqual(kind, "project-map")
        self.assertIn("environment variables", problem)
        with mock.patch.object(screenshots, "capture") as capture:
            out = self.run_loop()
        capture.assert_not_called()
        self.assertTrue((work / "docs/screenshots/project-map.svg").exists())
        self.assertIn("scene script refused", " ".join(out["Financial_Reporting_Bot"].lines))


class SafeRepoTests(PictureLoopBase):
    def test_repo_with_demo_scenes_publishes_them_without_approval(self):
        work = self.ws.make_repo("Demo_Dashboard", files={
            "README.md": "# Demo Dashboard\n\nShows a dashboard.\n\n## Usage\n\nRun it.\n",
            ".ghrp/screenshots.py": "# builds DEMO data only\n",
            "app.py": "print(1)\n",
        })
        self.assertEqual(choose_pictures(self.config(work)), ("demo-scenes", None))

        def fake_capture(config, out_dir):
            png = Path(out_dir) / "1_main.png"
            png.write_bytes(b"\x89PNG demo")
            return [screenshots.Shot("1_main", "The main screen on demo data.", str(png))]

        with mock.patch.object(screenshots, "capture", side_effect=fake_capture):
            out = self.run_loop()
        self.assertEqual((work / "docs/screenshots/1_main.png").read_bytes(), b"\x89PNG demo")
        readme = (work / "README.md").read_text()
        self.assertIn(screenshots.LOOP_NOTE, readme)
        self.assertIn("![The main screen on demo data.](docs/screenshots/1_main.png)", readme)
        self.assertIn("Shows a dashboard.", readme)
        self.assertEqual(screenshots.pending(self.ws.data_dir), {})        # nothing waits for approval
        self.assertEqual(self.ws.origin_head("Demo_Dashboard"), git(work, "rev-parse", "HEAD"))
        self.assertIn("published 1 demo-data scenes", " ".join(out["Demo_Dashboard"].lines))

    def test_every_repo_without_scenes_gets_the_card_and_it_is_stable(self):
        work = self.ws.make_repo("Plain_Tool", files={
            "README.md": "# Plain **Tool** 🔧\n\nDoes a thing.\n",
            "src/plain/core.py": "", "src/plain/cli.py": "", "tests/test_core.py": "",
        })
        self.run_loop()
        svg = (work / "docs/screenshots/project-map.svg").read_text()
        self.assertIn("Plain Tool", svg)               # README headline, markdown stripped
        self.assertIn("src/", svg)
        self.assertIn("plain/", svg)                   # second level for ordinary repos
        self.assertNotIn("core.py", svg)               # never file names
        head = git(work, "rev-parse", "HEAD")
        self.clock.advance(hours=3)
        self.run_loop()
        self.assertEqual(git(work, "rev-parse", "HEAD"), head)  # byte-stable: no churn

    def test_dry_run_reports_the_choice_and_writes_nothing(self):
        work = self.ws.make_repo("Dry_Pics")
        out = self.run_loop(dry_run=True)
        self.assertIn("pictures: would draw the project-map card", " ".join(out["Dry_Pics"].lines))
        self.assertFalse((work / "docs").exists())


class GuardAndCardUnitTests(unittest.TestCase):
    def test_scene_guard_patterns(self):
        ws = Workspace.create()
        try:
            bad = {
                "env": "open('.env')", "home": "Path.home() / 'x'", "users": "open('/Users/peter/a')",
                "db": "import sqlite3", "csv": "pd.read_csv(p)", "net": "requests.get(u)",
                "registry": "os.getenv('GHRP_CONFIG_DIR')",
            }
            for name, line in bad.items():
                work = ws.make_repo(f"G_{name}", files={".ghrp/screenshots.py": line + "\n"},
                                    origin=False, register=False)
                cfg = RepoConfig(name=work.name, local_path=str(work), remote=f"x/{work.name}")
                self.assertIsNotNone(screenshots.scene_script_problem(cfg), name)
            ghrp_own = RepoConfig(name="ghrp", local_path=str(Path(__file__).resolve().parents[1]),
                                  remote="Panbear1983/Github_Repo_Push")
            self.assertIsNone(screenshots.scene_script_problem(ghrp_own))
        finally:
            ws.cleanup()

    def test_card_never_shows_numbered_folder_names_or_files(self):
        tree = project_card.folder_tree(["acct_1234567/a.py", "src/x.py", "src/mod/y.py", "top.txt",
                                         ".hidden/z", "docs/screenshots/project-map.svg"], depth=2)
        text = "\n".join(tree)
        self.assertNotIn("1234567", text)
        self.assertNotIn(".hidden", text)
        self.assertNotIn("screenshots", text)
        self.assertNotIn("top.txt", text)
        self.assertIn("src/", text)
        self.assertIn("mod/", text)

    def test_headline_falls_back_when_it_carries_numbers(self):
        self.assertEqual(project_card.headline("# Account 98765432 report\n", "Repo"), "Repo")
        self.assertEqual(project_card.headline("# [Nice](http://x) *Tool*\n", "Repo"), "Nice Tool")


if __name__ == "__main__":
    unittest.main()

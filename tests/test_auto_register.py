"""A. Auto-register: every git repo under ~/GitHub joins the registry, private
by default, and nothing already registered is ever changed."""

import subprocess
import unittest

import yaml

from _loop_fakes import FakeGitHub, Workspace, git
from github_repo_push import discover, sensitive
from github_repo_push.registry import Registry


class AutoRegisterTests(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace.create()

    def tearDown(self):
        self.ws.cleanup()

    def _registry(self):
        r = Registry(self.ws.config_dir)
        r.load()
        return r

    def test_unregistered_repo_gets_registered_private(self):
        self.ws.make_repo("New_Tool", files={"tool.py": "x = 1\n", "README.md": "# New Tool\n\nSecret plans.\n"},
                          origin=False, register=False)
        result = discover.auto_register(self._registry(), self.ws.base, FakeGitHub())
        self.assertEqual([c.name for c in result.added], ["New_Tool"])
        saved = self._registry().get_repo("New_Tool")
        self.assertEqual(saved.visibility, "private")
        self.assertEqual(saved.remote, "Panbear1983/New_Tool")
        self.assertEqual(saved.push_branch, "main")
        self.assertIn(discover.AUTO_TAG, saved.tags)
        self.assertIsNone(saved.profile_section)
        # repos.yaml is public: a private repo's README text must not be copied into it
        self.assertNotIn("Secret plans", saved.profile_description)
        self.assertTrue(saved.profile_description)

    def test_existing_settings_are_never_touched(self):
        self.ws.make_repo("Old_Public", register=True, visibility="public")
        self.ws.make_repo("Old_Private", register=True, visibility="private")
        before = (self.ws.config_dir / "repos.yaml").read_text()
        # GitHub disagreeing with the registry changes nothing for registered repos
        gh = FakeGitHub(repos={"Old_Public": True, "Old_Private": False})
        result = discover.auto_register(self._registry(), self.ws.base, gh)
        self.assertEqual(result.added, [])
        self.assertEqual((self.ws.config_dir / "repos.yaml").read_text(), before)

    def test_public_only_when_github_already_says_public(self):
        self.ws.make_repo("Shown_Off", files={"README.md": "# Shown Off\n\nA small public demo.\n"},
                          origin=False, register=False)
        result = discover.auto_register(self._registry(), self.ws.base, FakeGitHub(repos={"Shown_Off": False}))
        cfg = result.added[0]
        self.assertEqual(cfg.visibility, "public")
        self.assertEqual(cfg.profile_description, "A small public demo.")
        self.assertEqual(cfg.profile_section, "Applied Automation")

    def test_never_public_when_github_lookup_fails(self):
        class Broken(FakeGitHub):
            def get_repo(self, name):
                raise RuntimeError("network down")
        self.ws.make_repo("Offline", origin=False, register=False)
        result = discover.auto_register(self._registry(), self.ws.base, Broken())
        self.assertEqual(result.added[0].visibility, "private")

    def test_skips_archive_worktrees_non_repos_and_empty_repos(self):
        main = self.ws.make_repo("Real_One", origin=False, register=False)
        (self.ws.base / "_archive").mkdir()
        (self.ws.base / "Notes With Spaces").mkdir()  # not a repo
        wt_container = self.ws.base / "Real_One-wt"
        wt_container.mkdir()
        git(main, "worktree", "add", "-q", str(wt_container / "card1"), "-b", "card1")
        empty = self.ws.base / "Empty_Repo"
        empty.mkdir()
        git(empty, "init", "-qb", "main")
        linked = self.ws.base / "Linked_Copy"
        git(main, "worktree", "add", "-q", str(linked), "-b", "linked")

        result = discover.auto_register(self._registry(), self.ws.base, FakeGitHub())
        self.assertEqual([c.name for c in result.added], ["Real_One"])
        reasons = {s.folder: s.reason for s in result.skipped}
        self.assertEqual(reasons["_archive"], "archive")
        self.assertEqual(reasons["Real_One-wt"], "worktree copies")
        self.assertEqual(reasons["Notes With Spaces"], "not a git repo")
        self.assertEqual(reasons["Empty_Repo"], "no commits yet")
        self.assertEqual(reasons["Linked_Copy"], "linked worktree of another repo")

    def test_folder_with_spaces_that_is_a_repo_gets_a_github_safe_name(self):
        self.ws.make_repo("My Site (draft)", origin=False, register=False)
        cfg = discover.auto_register(self._registry(), self.ws.base, FakeGitHub()).added[0]
        self.assertEqual(cfg.remote, "Panbear1983/My-Site-draft")
        self.assertEqual(cfg.name, "My-Site-draft")
        self.assertEqual(cfg.local_path, str(self.ws.base / "My Site (draft)"))

    def test_clone_of_someone_elses_repo_is_skipped(self):
        work = self.ws.make_repo("Their_Thing", origin=False, register=False)
        git(work, "remote", "add", "origin", "https://github.com/someone-else/their-thing.git")
        result = discover.auto_register(self._registry(), self.ws.base, FakeGitHub())
        self.assertEqual(result.added, [])
        self.assertIn("someone-else", {s.folder: s.reason for s in result.skipped}["Their_Thing"])

    def test_non_github_origin_is_skipped(self):
        self.ws.make_repo("Local_Mirror", origin=True, register=False)  # file:// origin
        result = discover.auto_register(self._registry(), self.ws.base, FakeGitHub())
        self.assertEqual(result.added, [])
        self.assertEqual({s.folder: s.reason for s in result.skipped}["Local_Mirror"], "origin is not on GitHub")

    def test_origin_name_is_used_when_it_differs_from_the_folder(self):
        work = self.ws.make_repo("Local_Name", origin=False, register=False)
        git(work, "remote", "add", "origin", "git@github.com:Panbear1983/Remote_Name.git")
        cfg = discover.auto_register(self._registry(), self.ws.base, FakeGitHub()).added[0]
        self.assertEqual(cfg.remote, "Panbear1983/Remote_Name")

    def test_dry_run_saves_nothing(self):
        self.ws.make_repo("Maybe", origin=False, register=False)
        before = (self.ws.config_dir / "repos.yaml").read_text()
        result = discover.auto_register(self._registry(), self.ws.base, FakeGitHub(), dry_run=True)
        self.assertEqual([c.name for c in result.added], ["Maybe"])
        self.assertEqual((self.ws.config_dir / "repos.yaml").read_text(), before)

    def test_second_pass_adds_nothing(self):
        self.ws.make_repo("Once", origin=False, register=False)
        discover.auto_register(self._registry(), self.ws.base, FakeGitHub())
        again = discover.auto_register(self._registry(), self.ws.base, FakeGitHub())
        self.assertEqual(again.added, [])
        # A newly added repo goes to the git-ignored local file, never the public repos.yaml.
        data = yaml.safe_load((self.ws.config_dir / "repos.local.yaml").read_text())
        self.assertEqual([r["name"] for r in data["repos"]], ["Once"])
        public = yaml.safe_load((self.ws.config_dir / "repos.yaml").read_text())
        self.assertEqual(public["repos"], [])

    def test_sensitive_public_repo_keeps_generic_description_and_stays_off_profile(self):
        self.ws.make_repo("Tax_Helper", files={"README.md": "# Tax\n\nMy 2025 refund details.\n", "a.py": ""},
                          origin=False, register=False)
        cfg = discover.auto_register(self._registry(), self.ws.base,
                                     FakeGitHub(repos={"Tax_Helper": False})).added[0]
        self.assertNotIn("refund", cfg.profile_description)
        self.assertIsNone(cfg.profile_section)


class SensitiveNameTests(unittest.TestCase):
    def test_named_finance_repos_and_patterns(self):
        for name in ["Alpaca_Paper_Trader", "Travel_Agent", "Job_Search_Engine", "Company_Scoreboard",
                     "CHC_Rental", "Kash_Realestate_Property_Database", "my_tax_2025", "Home_Budget"]:
            self.assertTrue(sensitive.is_sensitive_name([name]), name)
        for name in ["Github_Repo_Push", "Machine_Learning_Projects", "Mac_Health_Guard"]:
            self.assertFalse(sensitive.is_sensitive_name([name]), name)

    def test_config_can_add_but_not_remove(self):
        class Rules:
            defaults = {"sensitive_repos": ["Extra_Ledger"], "sensitive_name_patterns": ["ledger"]}
        self.assertTrue(sensitive.is_sensitive_name(["Extra_Ledger"], Rules()))
        self.assertTrue(sensitive.is_sensitive_name(["Alpaca_Paper_Trader"], Rules()))


if __name__ == "__main__":
    unittest.main()

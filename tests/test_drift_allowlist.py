"""`ghrp drift` (the 09:00 launchd job) obeys the loop's allowlist (card t_f00beeb9).

Before this, drift pushed every *registered* repo that was ahead — including
the twelve the loop had registered on its own on 2026-12-04 — and a repo with
no origin counted as "ahead", so push_repo could even create it on GitHub.
Now only repos named in config/loop_allowlist.txt (or its git-ignored .local
companion; same loader as the loop) are looked at or pushed, with the same
stricter-scan rule; everything else is reported as "left alone".

Fakes: real git repos with file:// origins stand in for GitHub; the secret
scan is the real scanner.
"""

import os
import unittest
from pathlib import Path
from unittest import mock

from click.testing import CliRunner

from _loop_fakes import FakeGitHub, Workspace, git
from github_repo_push import allowlist as allowlist_mod
from github_repo_push.notify import format_report
from github_repo_push.registry import Registry
from github_repo_push.syncer import Syncer

# Personal data the stricter (public-repo) scan blocks and the normal scan lets through.
EMAIL = "sam.rivera" + "@" + "fastmail.com"


class DriftTestBase(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace.create()
        self.gh = FakeGitHub()

    def tearDown(self):
        self.ws.cleanup()

    def syncer(self):
        registry = Registry(self.ws.config_dir)
        registry.load()
        syncer = Syncer(registry, self.ws.data_dir)
        syncer.github_api = self.gh
        syncer.alerts = False
        return syncer

    def sweep(self, dry_run=False, push=True):
        return {e.repo: e for e in self.syncer().drift_sweep(dry_run=dry_run, push=push)}

    def commit_ahead(self, work: Path, name="change.txt", text="new\n", subject=None):
        (work / name).write_text(text)
        git(work, "add", "-A")
        git(work, "commit", "-qm", subject or f"add {name}", "--no-verify")
        return git(work, "rev-parse", "HEAD")


class AllowlistGateTests(DriftTestBase):
    def test_only_the_allowlisted_repo_is_pushed(self):
        listed = self.ws.make_repo("Listed_Tool")
        other = self.ws.make_repo("Auto_Registered", listed=False)
        listed_head = self.commit_ahead(listed)
        other_before = self.ws.origin_head("Auto_Registered")
        self.commit_ahead(other)

        out = self.sweep()
        self.assertTrue(out["Listed_Tool"].pushed)
        self.assertEqual(self.ws.origin_head("Listed_Tool"), listed_head)
        self.assertTrue(out["Auto_Registered"].left_alone)
        self.assertFalse(out["Auto_Registered"].pushed)
        self.assertEqual(self.ws.origin_head("Auto_Registered"), other_before)

    def test_a_repo_off_the_list_is_not_even_fetched(self):
        self.ws.make_repo("Off_List", listed=False)
        syncer = self.syncer()
        with mock.patch.object(Syncer, "check_repo_state", side_effect=AssertionError("looked at")) as check:
            entries = syncer.drift_sweep()
        check.assert_not_called()
        self.assertEqual([(e.repo, e.left_alone) for e in entries], [("Off_List", True)])

    def test_no_allowlist_file_means_nothing_is_pushed(self):
        work = self.ws.make_repo("Some_Repo", listed=False)
        before = self.ws.origin_head("Some_Repo")
        self.commit_ahead(work)
        self.assertFalse((self.ws.config_dir / "loop_allowlist.txt").exists())
        out = self.sweep()
        self.assertTrue(out["Some_Repo"].left_alone)
        self.assertEqual(self.ws.origin_head("Some_Repo"), before)

    def test_the_local_allowlist_file_counts_too(self):
        work = self.ws.make_repo("Private_Tool", listed=False)
        (self.ws.config_dir / "loop_allowlist.local.txt").write_text("Private_Tool\n")
        head = self.commit_ahead(work)
        out = self.sweep()
        self.assertTrue(out["Private_Tool"].pushed)
        self.assertEqual(self.ws.origin_head("Private_Tool"), head)

    def test_report_names_the_left_alone_repos_once_and_counts_only_listed_ones(self):
        listed = self.ws.make_repo("Listed_Tool")
        self.ws.make_repo("Auto_One", listed=False)
        self.ws.make_repo("Auto_Two", listed=False)
        self.commit_ahead(listed)
        entries = self.syncer().drift_sweep()
        report = format_report(entries)
        self.assertIn("ghrp drift — 1 repos on the allowlist", report)
        self.assertIn("Pushed:\n  Listed_Tool: PUSHED 1 commit", report)
        self.assertIn("Left alone, not on the allowlist (2): Auto_One, Auto_Two", report)
        self.assertIn("1 pushed · 0 need attention · 0 clean", report)


class HoldTests(DriftTestBase):
    def test_no_origin_is_held_and_no_github_repo_is_created(self):
        # No origin ref counts as AHEAD in sync_status; the old drift then went
        # into push_repo, which creates the GitHub repo when it does not exist.
        self.ws.make_repo("Mac_Only", origin=False)
        out = self.sweep()
        self.assertIn("no GitHub copy linked", out["Mac_Only"].held)
        self.assertFalse(out["Mac_Only"].pushed)
        self.assertEqual(self.gh.created, [])
        self.assertTrue(out["Mac_Only"].needs_attention)

    def test_old_wip_auto_commits_are_held(self):
        work = self.ws.make_repo("Has_Wip")
        before = self.ws.origin_head("Has_Wip")
        self.commit_ahead(work, subject="WIP auto-commit 2026-12-05 00:17")
        out = self.sweep()
        self.assertIn("WIP auto-commit", out["Has_Wip"].held)
        self.assertEqual(self.ws.origin_head("Has_Wip"), before)

    def test_other_branch_checked_out_is_held(self):
        work = self.ws.make_repo("Side_Branch")
        before = self.ws.origin_head("Side_Branch")
        git(work, "checkout", "-qb", "experiment")
        self.commit_ahead(work)
        out = self.sweep()
        self.assertIn("checked out on 'experiment'", out["Side_Branch"].held)
        self.assertEqual(self.ws.origin_head("Side_Branch"), before)


class StrictScanTests(DriftTestBase):
    def test_public_mark_in_the_allowlist_gets_the_stricter_scan(self):
        work = self.ws.make_repo("Shown_Off", listed=False)
        self.ws.allow("Shown_Off", public=True)
        before = self.ws.origin_head("Shown_Off")
        self.commit_ahead(work, "contact.py", f'OWNER = "{EMAIL}"\n')
        out = self.sweep()
        self.assertTrue(out["Shown_Off"].strict)
        self.assertFalse(out["Shown_Off"].pushed)
        self.assertIn("Secret-scan guardrail blocked push", out["Shown_Off"].error)
        self.assertNotIn(EMAIL, out["Shown_Off"].error)
        self.assertEqual(self.ws.origin_head("Shown_Off"), before)

    def test_registry_visibility_public_gets_the_stricter_scan(self):
        work = self.ws.make_repo("Public_In_Registry", visibility="public")
        self.commit_ahead(work, "contact.py", f'OWNER = "{EMAIL}"\n')
        out = self.sweep()
        self.assertTrue(out["Public_In_Registry"].strict)
        self.assertFalse(out["Public_In_Registry"].pushed)

    def test_private_repo_gets_the_normal_scan(self):
        work = self.ws.make_repo("Private_Tool")
        head = self.commit_ahead(work, "contact.py", f'OWNER = "{EMAIL}"\n')
        out = self.sweep()
        self.assertFalse(out["Private_Tool"].strict)
        self.assertTrue(out["Private_Tool"].pushed)
        self.assertEqual(self.ws.origin_head("Private_Tool"), head)


class DryRunTests(DriftTestBase):
    def test_dry_run_pushes_nothing_and_says_what_would_push(self):
        work = self.ws.make_repo("Listed_Tool")
        self.ws.make_repo("Auto_Registered", listed=False)
        before = self.ws.origin_head("Listed_Tool")
        self.commit_ahead(work)
        self.commit_ahead(work, "second.txt")
        out = self.sweep(dry_run=True)
        self.assertTrue(out["Listed_Tool"].would_push)
        self.assertFalse(out["Listed_Tool"].pushed)
        self.assertEqual(self.ws.origin_head("Listed_Tool"), before)
        self.assertEqual(out["Listed_Tool"].summary(), "WOULD PUSH 2 commits (secret scan passes)")
        report = format_report(list(out.values()), dry_run=True)
        self.assertIn("DRY RUN — nothing pushed, nothing sent", report)
        self.assertIn("Would push:\n  Listed_Tool:", report)
        self.assertIn("1 would push · 0 need attention · 0 clean", report)
        self.assertIn("Left alone, not on the allowlist (1): Auto_Registered", report)

    def test_dry_run_says_when_the_scan_would_block(self):
        work = self.ws.make_repo("Shown_Off", listed=False)
        self.ws.allow("Shown_Off", public=True)
        self.commit_ahead(work, "contact.py", f'OWNER = "{EMAIL}"\n')
        out = self.sweep(dry_run=True)
        self.assertFalse(out["Shown_Off"].would_push)
        self.assertIn("stricter secret scan would block the push", out["Shown_Off"].error)
        self.assertNotIn(EMAIL, out["Shown_Off"].error)


class SharedRuleTests(unittest.TestCase):
    def test_loop_and_drift_share_one_strict_rule(self):
        from github_repo_push.loop import Loop
        from github_repo_push.models import RepoConfig

        allow = allowlist_mod.Allowlist(path=Path("x"), exists=True, entries={"A": True, "B": False})
        a = RepoConfig(name="A", local_path="/tmp/A", remote="o/A", visibility="private")
        b = RepoConfig(name="B", local_path="/tmp/B", remote="o/B", visibility="private")
        c = RepoConfig(name="C", local_path="/tmp/C", remote="o/C", visibility="public")
        self.assertEqual([allowlist_mod.strict_scan_for(allow, x) for x in (a, b, c)], [True, False, True])
        loop = Loop.__new__(Loop)
        loop.allowlist = allow
        self.assertEqual([loop._strict(x) for x in (a, b, c)], [True, False, True])


class DriftCommandTests(DriftTestBase):
    """The command the launchd job runs: `ghrp drift` (here with --dry-run)."""

    def run_cli(self, *args):
        from github_repo_push import cli

        with mock.patch.object(cli, "CONFIG_DIR", self.ws.config_dir), \
                mock.patch.object(cli, "DATA_DIR", self.ws.data_dir), \
                mock.patch("github_repo_push.syncer.get_github_api", return_value=self.gh), \
                mock.patch("github_repo_push.notify.send", side_effect=AssertionError("sent")):
            return CliRunner().invoke(cli.cli, ["drift", *args])

    def test_dry_run_command_prints_the_plan_and_changes_nothing(self):
        work = self.ws.make_repo("Listed_Tool")
        other = self.ws.make_repo("Auto_Registered", listed=False)
        before = (self.ws.origin_head("Listed_Tool"), self.ws.origin_head("Auto_Registered"))
        self.commit_ahead(work)
        self.commit_ahead(other)
        result = self.run_cli("--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("DRY RUN", result.output)
        self.assertIn("Listed_Tool: WOULD PUSH 1 commit", result.output)
        self.assertIn("Left alone, not on the allowlist (1): Auto_Registered", result.output)
        self.assertEqual((self.ws.origin_head("Listed_Tool"), self.ws.origin_head("Auto_Registered")), before)
        self.assertFalse((self.ws.data_dir / "push_history.jsonl").exists())


if __name__ == "__main__":
    unittest.main()

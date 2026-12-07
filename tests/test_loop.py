"""B. The loop (card t_58047b9c, narrowed by card t_fa6610dd 2026-12-07):
only repos named in config/loop_allowlist.txt, no auto-register, no GitHub
repo ever created, no 'WIP auto-commit' of unfinished work, already-committed
work pushed through the guarded path with the secret scan as a hard gate
(stricter for public repos), failures retried 3 times then marked
needs-repair, and a dry run that says what it would do.

Fakes: real git repos with file:// origins stand in for GitHub, FakeGitHub
for gh, FakeClock for time. The secret scan is the real scanner.
"""

import json
import os
import subprocess
import sys
import unittest
from datetime import timedelta
from pathlib import Path

from _loop_fakes import FakeClock, FakeGitHub, Workspace, git, set_mtime
from github_repo_push import loop as loop_mod
from github_repo_push import loop_routine
from github_repo_push.loop import Loop
from github_repo_push.registry import Registry
from github_repo_push.syncer import Syncer

SRC = Path(__file__).resolve().parents[1] / "src"

# The exact broken hook the fleet installer wrote on 2026-11-26.
BROKEN_PRE_PUSH = """#!/bin/bash
# GHRP_ZERO_TRUST_SECRET_SCAN_HOOK
TOP="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
CHAINED_HP="$(git config --local --get secretscan.chainedHooksPath 2>/dev/null || true)"
[ -n "$CHAINED_HP" ] || exit 0
case "$CHAINED_HP" in
  /* TARGET=$CHAINED_HP/pre-push ;;
  *)  TARGET=$TOP/$CHAINED_HP/pre-push ;;
esac
if [ -x $TARGET ]; then
  exec $TARGET $@
fi
EOF
)
"""


class LoopTestBase(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace.create()
        self.clock = FakeClock()
        self.gh = FakeGitHub()

    def tearDown(self):
        self.ws.cleanup()

    def run_loop(self, dry_run=False):
        registry = Registry(self.ws.config_dir)
        registry.load()
        syncer = Syncer(registry, self.ws.data_dir)
        syncer.github_api = self.gh
        runner = Loop(registry, syncer, self.ws.data_dir, self.ws.reports_dir,
                      now=self.clock, dry_run=dry_run)
        result = runner.run()
        return {o.repo: o for o in result.outcomes}, result

    def state(self):
        path = self.ws.data_dir / "loop_state.json"
        return json.loads(path.read_text()) if path.exists() else None

    def commit_ahead(self, work: Path, name="change.txt", text="new\n"):
        (work / name).write_text(text)
        git(work, "add", "-A")
        git(work, "commit", "-qm", f"add {name}", "--no-verify")
        return git(work, "rev-parse", "HEAD")

    def make_old(self, path: Path, hours=3):
        set_mtime(path, self.clock() - timedelta(hours=hours))


class IndependenceTests(LoopTestBase):
    def test_one_broken_repo_does_not_stop_the_next(self):
        broken = self.ws.make_repo("A_Broken")
        good = self.ws.make_repo("B_Good")
        self.commit_ahead(broken)
        head = self.commit_ahead(good)
        # A's origin disappears (refused/failed push); B comes after it in the registry.
        subprocess.run(["rm", "-rf", str(self.ws.origins / "A_Broken.git")], check=True)

        out, _ = self.run_loop()
        self.assertEqual(out["A_Broken"].status, "retrying")
        self.assertEqual(out["A_Broken"].step, "push")
        self.assertEqual(out["B_Good"].status, "pushed")
        self.assertEqual(self.ws.origin_head("B_Good"), git(good, "rev-parse", "HEAD"))
        self.assertIn(head, git(good, "log", "--format=%H"))

    def test_unexpected_crash_in_one_repo_is_contained(self):
        self.ws.make_repo("A_Crashy")
        good = self.ws.make_repo("B_Fine")
        head = self.commit_ahead(good)
        original = Loop._steps

        def boom(self_, config, out):
            if config.name == "A_Crashy":
                raise ZeroDivisionError("kaboom")
            return original(self_, config, out)

        Loop._steps = boom
        try:
            out, _ = self.run_loop()
        finally:
            Loop._steps = original
        self.assertEqual(out["A_Crashy"].step, "unexpected")
        self.assertIn("kaboom", out["A_Crashy"].error)
        self.assertEqual(self.ws.origin_head("B_Fine"), git(good, "rev-parse", "HEAD"))
        self.assertIn(head, git(good, "log", "--format=%H"))

    def test_missing_folder_is_recorded_not_fatal(self):
        work = self.ws.make_repo("Gone")
        self.ws.make_repo("Still_Here")
        subprocess.run(["rm", "-rf", str(work)], check=True)
        out, _ = self.run_loop()
        self.assertEqual(out["Gone"].step, "check")
        self.assertIn(out["Still_Here"].status, ("ok", "pushed"))


class RetryTests(LoopTestBase):
    def test_hook_syntax_error_is_retried_three_times_then_needs_repair(self):
        work = self.ws.make_repo("Hooked")
        other = self.ws.make_repo("Bystander")
        hook = work / ".git" / "hooks" / "pre-push"
        hook.write_text(BROKEN_PRE_PUSH)
        hook.chmod(0o755)
        # bash reads a script line by line: the error only bites once the hook
        # gets past its early exit, as it does in a repo with chained hooks.
        git(work, "config", "secretscan.chainedHooksPath", "scripts/git-hooks")
        self.commit_ahead(work)

        statuses = []
        out, _ = self.run_loop()                      # first attempt
        statuses.append(out["Hooked"].status)
        self.assertIn("pre-push hook has a shell syntax error at line 7", out["Hooked"].error)
        first_seen = self.state()["repos"]["Hooked"]["first_seen"]

        out, _ = self.run_loop()                      # too soon: waits, does not hammer
        self.assertEqual(out["Hooked"].status, "waiting")
        self.assertEqual(self.state()["repos"]["Hooked"]["attempts"], 1)

        for hours in (1, 2, 4):                       # increasing intervals
            self.clock.advance(hours=hours, minutes=1)
            out, _ = self.run_loop()
            statuses.append(out["Hooked"].status)
            # the other repo keeps being handled every pass
            self.assertIn(out["Bystander"].status, ("ok", "pushed"))

        self.assertEqual(statuses, ["retrying", "retrying", "retrying", "needs-repair"])
        entry = self.state()["repos"]["Hooked"]
        self.assertEqual(entry["attempts"], 4)        # 1 try + 3 retries
        self.assertEqual(entry["step"], "push")
        self.assertEqual(entry["first_seen"], first_seen)
        self.assertEqual(set(entry), {"repo", "step", "error", "first_seen", "attempts",
                                      "last_attempt", "next_retry_at", "status"})

        # once repaired, the next daily recheck pushes it and clears the entry
        hook.write_text("#!/bin/bash\nexit 0\n")
        self.clock.advance(hours=24, minutes=1)
        out, _ = self.run_loop()
        self.assertEqual(out["Hooked"].status, "pushed")
        self.assertNotIn("Hooked", self.state()["repos"])

    def test_behind_repo_is_refused_not_forced(self):
        work = self.ws.make_repo("Behind")
        clone = self.ws.base.parent / "elsewhere"
        git(self.ws.base.parent, "clone", "-q", str(self.ws.origins / "Behind.git"), str(clone))
        git(clone, "config", "user.email", "x@example.com")
        git(clone, "config", "user.name", "x")
        self.commit_ahead(clone, "remote_edit.txt")
        git(clone, "push", "-q", "origin", "main")
        self.commit_ahead(work, "local_edit.txt")      # now diverged
        remote_head = self.ws.origin_head("Behind")
        out, _ = self.run_loop()
        self.assertEqual(out["Behind"].step, "push")
        self.assertIn("diverged", out["Behind"].error)
        self.assertEqual(self.ws.origin_head("Behind"), remote_head)


def fake_key() -> str:
    """Key-shaped, built at runtime so this file never trips the scanner itself."""
    return "sk-or-" + "v1-" + "a1b2c3d4e5f6a7b8c9d0e1f2"


def fake_email() -> str:
    return "sam.rivera" + "@" + "fastmail.com"


class AllowlistTests(LoopTestBase):
    """Card t_fa6610dd (1): the loop touches only the repos named in
    config/loop_allowlist.txt; nothing is registered or created on its own."""

    def test_only_listed_repos_are_touched(self):
        listed = self.ws.make_repo("Listed")
        unlisted = self.ws.make_repo("Unlisted", listed=False)    # registered, not on the allowlist
        self.commit_ahead(listed)
        self.commit_ahead(unlisted)
        unlisted_head = git(unlisted, "rev-parse", "HEAD")
        unlisted_origin = self.ws.origin_head("Unlisted")

        out, result = self.run_loop()
        self.assertEqual(out["Listed"].status, "pushed")
        self.assertNotIn("Unlisted", out)
        self.assertEqual(result.left_alone, ["Unlisted"])
        self.assertEqual(self.ws.origin_head("Unlisted"), unlisted_origin)
        self.assertEqual(git(unlisted, "rev-parse", "HEAD"), unlisted_head)      # no README commit either
        self.assertEqual(git(unlisted, "status", "--porcelain"), "")
        self.assertIn("Not on the allowlist, left alone (1): Unlisted", loop_mod.format_result(result))

    def test_new_folder_in_github_is_never_registered_or_created(self):
        self.ws.make_repo("Known")
        self.ws.make_repo("Brand_New", origin=False, register=False)
        self.gh.origins = self.ws.origins
        repos_yaml = (self.ws.config_dir / "repos.yaml").read_text()
        out, result = self.run_loop()
        self.assertNotIn("Brand_New", out)
        self.assertEqual((self.ws.config_dir / "repos.yaml").read_text(), repos_yaml)
        self.assertEqual(self.gh.created, [])
        self.assertEqual(git(self.ws.base / "Brand_New", "remote"), "")

    def test_no_allowlist_file_means_nothing_is_touched(self):
        work = self.ws.make_repo("Would_Push")
        self.commit_ahead(work)
        origin = self.ws.origin_head("Would_Push")
        (self.ws.config_dir / "loop_allowlist.txt").unlink()
        out, result = self.run_loop()
        self.assertEqual(out, {})
        self.assertEqual(self.ws.origin_head("Would_Push"), origin)
        self.assertIn("no config/loop_allowlist.txt — the loop touched no repo", loop_mod.format_result(result))

    def test_listed_name_missing_from_the_registry_is_reported(self):
        self.ws.make_repo("Real")
        self.ws.allow("Ghost")
        out, result = self.run_loop()
        self.assertEqual(result.not_registered, ["Ghost"])
        self.assertIn("On the allowlist but not in the registry (nothing done): Ghost",
                      loop_mod.format_result(result))

    def test_a_line_with_a_typo_leaves_that_repo_out(self):
        work = self.ws.make_repo("Typo_Repo", listed=False)
        self.commit_ahead(work)
        origin = self.ws.origin_head("Typo_Repo")
        (self.ws.config_dir / "loop_allowlist.txt").write_text("# the only repos the loop touches\nTypo_Repo publc\n")
        out, result = self.run_loop()
        self.assertNotIn("Typo_Repo", out)
        self.assertEqual(self.ws.origin_head("Typo_Repo"), origin)
        self.assertIn("line 2: 'Typo_Repo publc' not understood", loop_mod.format_result(result))

    def test_comments_blank_lines_and_public_mark_are_read(self):
        from github_repo_push import allowlist
        path = self.ws.config_dir / "loop_allowlist.txt"
        path.write_text("# header\n\nAlpha\n  Beta   public   # inline note\nAlpha\n")
        allow = allowlist.load(path)
        self.assertEqual(allow.names(), ["Alpha", "Beta"])
        self.assertTrue(allow.marked_public("Beta"))
        self.assertFalse(allow.marked_public("Alpha"))
        self.assertEqual(allow.problems, [])

    def test_profile_page_is_left_alone_when_not_listed(self):
        self.ws.make_repo("Panbear1983", visibility="public", listed=False)
        self.ws.make_repo("Some_Tool")
        self.gh.readme = None
        _, result = self.run_loop()
        self.assertIn("Profile page: left alone (Panbear1983 is not on the allowlist)", result.notes)


class NoUnfinishedWorkTests(LoopTestBase):
    """Card t_fa6610dd (2): no 'WIP auto-commit'. Uncommitted work is never
    committed or pushed by the loop, however old it is."""

    def test_old_uncommitted_files_are_left_alone(self):
        work = self.ws.make_repo("Wip")
        before = git(work, "rev-parse", "HEAD")
        (work / "notes.md").write_text("draft\n")
        (work / "app.py").write_text("print('v2')\n")
        (work / "debug.log").write_text("noise\n")      # ignored by rule
        for f in ("notes.md", "app.py", "debug.log"):
            self.make_old(work / f, hours=30)
        out, _ = self.run_loop()
        self.assertEqual(git(work, "log", "--all", "--grep=WIP auto-commit", "--format=%H"), "")
        self.assertIn("2 uncommitted file(s) left alone — the loop never commits unfinished work",
                      out["Wip"].lines)
        status = [ln.strip() for ln in git(work, "status", "--porcelain").splitlines()]
        self.assertIn("M app.py", status)
        self.assertIn("?? notes.md", status)
        self.assertEqual(git(self.ws.origins / "Wip.git", "show", "main:app.py"), "print('hi')")
        self.assertEqual(git(self.ws.origins / "Wip.git", "show", "main:notes.md", check=False), "")
        # the only new commit may be the loop's own README text, never the person's files
        subjects = set(git(work, "log", "--format=%s", f"{before}..HEAD").splitlines())
        self.assertLessEqual(subjects, {"Update README (ghrp loop)"})
        changed = set(git(work, "diff", "--name-only", before, "HEAD").splitlines())
        self.assertFalse(changed & {"app.py", "notes.md", "debug.log"})

    def test_hand_staged_files_are_never_committed_or_pushed(self):
        work = self.ws.make_repo("Public_Tool", visibility="public")
        (work / "shot.png").write_bytes(b"\x89PNG")
        (work / ".env").write_text("A=1\n")
        (work / "app.py").write_text("print('mine')\n")
        git(work, "add", "-f", "shot.png", ".env", "app.py")     # a person staged these
        for f in ("shot.png", ".env", "app.py"):
            self.make_old(work / f, hours=30)
        out, _ = self.run_loop()
        tree = git(work, "ls-tree", "-r", "--name-only", "HEAD").split()
        for name in ("shot.png", ".env"):
            self.assertNotIn(name, tree)
        self.assertEqual(git(work, "show", "HEAD:app.py"), "print('hi')")    # the committed version
        status = git(work, "status", "--porcelain").splitlines()
        self.assertIn("A  shot.png", status)
        self.assertIn("A  .env", status)
        self.assertIn("M  app.py", status)
        self.assertEqual(self.ws.origin_head("Public_Tool"), git(work, "rev-parse", "HEAD"))

    def test_old_wip_auto_commits_are_held_not_pushed(self):
        work = self.ws.make_repo("Swept")
        (work / "filter.py").write_text("half = True\n")
        git(work, "add", "filter.py")
        git(work, "commit", "-qm", "WIP auto-commit 2026-12-05 00:17\n\nCommitted by the ghrp loop.", "--no-verify")
        head = git(work, "rev-parse", "HEAD")
        origin = self.ws.origin_head("Swept")
        out, _ = self.run_loop()
        self.assertEqual(out["Swept"].status, "held")
        self.assertIn("'WIP auto-commit' commits the earlier loop made", " ".join(out["Swept"].lines))
        self.assertEqual(self.ws.origin_head("Swept"), origin)
        self.assertEqual(git(work, "rev-parse", "HEAD"), head)        # not even a README commit

    def test_a_repo_without_a_github_copy_is_never_created(self):
        for name, visibility in (("Brand_New", "public"), ("Travel_Agent", "private")):
            self.ws.make_repo(name, origin=False, visibility=visibility)
        self.gh.origins = self.ws.origins
        out, _ = self.run_loop()
        self.assertEqual(self.gh.created, [])
        for name in ("Brand_New", "Travel_Agent"):
            self.assertEqual(out[name].status, "held")
            self.assertIn("the loop never creates GitHub repos", " ".join(out[name].lines))
            self.assertEqual(git(self.ws.base / name, "remote"), "")
            self.assertFalse((self.ws.origins / f"{name}.git").exists())


class SecretGateTests(LoopTestBase):
    """Card t_fa6610dd (4): the secret scan stays a hard gate before every
    push; a repo whose GitHub copy is public gets the stricter scan."""

    def test_secret_in_an_outgoing_commit_blocks_only_that_repo(self):
        leaky = self.ws.make_repo("Leaky")
        clean = self.ws.make_repo("Clean")
        (leaky / "cfg.py").write_text(f'OPENROUTER_API_KEY = "{fake_key()}"\n')
        git(leaky, "add", "cfg.py")
        git(leaky, "commit", "-qm", "add config", "--no-verify")
        self.commit_ahead(clean)
        leaky_origin = self.ws.origin_head("Leaky")

        out, _ = self.run_loop()
        self.assertEqual(out["Leaky"].step, "scan")
        self.assertIn("secret scan blocked the push", out["Leaky"].error)
        self.assertIn("OPENROUTER_KEY in cfg.py", out["Leaky"].error)
        self.assertEqual(self.ws.origin_head("Leaky"), leaky_origin)
        report = (self.ws.reports_dir / "loop_secret_findings_2026-12-04.md").read_text()
        self.assertIn("Leaky · OUTGOING", report)
        self.assertNotIn(fake_key(), report)
        self.assertNotIn(fake_key(), out["Leaky"].error)
        self.assertEqual(out["Clean"].status, "pushed")
        self.assertEqual(self.state()["repos"]["Leaky"]["step"], "scan")

    def _commit_email(self, work):
        (work / "contacts.py").write_text(f'OWNER = "{fake_email()}"\n')
        git(work, "add", "contacts.py")
        git(work, "commit", "-qm", "owner", "--no-verify")

    def test_public_repo_gets_the_stricter_scan(self):
        public = self.ws.make_repo("Public_One", visibility="public")
        private = self.ws.make_repo("Private_One", visibility="private")
        for work in (public, private):
            self._commit_email(work)
        public_origin = self.ws.origin_head("Public_One")
        out, _ = self.run_loop()
        self.assertTrue(out["Public_One"].strict)
        self.assertEqual(out["Public_One"].step, "scan")
        self.assertIn("stricter secret scan (public repo) blocked the push", out["Public_One"].error)
        self.assertIn("EMAIL_ADDRESS in contacts.py", out["Public_One"].error)
        self.assertNotIn(fake_email(), out["Public_One"].error)
        self.assertEqual(self.ws.origin_head("Public_One"), public_origin)
        # the same commit in a private repo passes the normal scan
        self.assertFalse(out["Private_One"].strict)
        self.assertEqual(out["Private_One"].status, "pushed")

    def test_public_mark_in_the_allowlist_turns_on_the_stricter_scan(self):
        work = self.ws.make_repo("Marked", visibility="private", listed=False)
        self.ws.allow("Marked", public=True)
        self._commit_email(work)
        origin = self.ws.origin_head("Marked")
        out, _ = self.run_loop()
        self.assertTrue(out["Marked"].strict)
        self.assertEqual(out["Marked"].step, "scan")
        self.assertEqual(self.ws.origin_head("Marked"), origin)

    def test_stricter_scan_blocks_a_data_file(self):
        work = self.ws.make_repo("Public_Data", visibility="public")
        (work / "statement.csv").write_text("date,amount\n")
        git(work, "add", "statement.csv")
        git(work, "commit", "-qm", "data", "--no-verify")
        origin = self.ws.origin_head("Public_Data")
        out, _ = self.run_loop()
        self.assertEqual(out["Public_Data"].step, "scan")
        self.assertIn("statement.csv", out["Public_Data"].error)
        self.assertEqual(self.ws.origin_head("Public_Data"), origin)

    def test_dry_run_says_the_scan_would_block_and_changes_nothing(self):
        work = self.ws.make_repo("Leaky_Plan")
        (work / "cfg.py").write_text(f'OPENROUTER_API_KEY = "{fake_key()}"\n')
        git(work, "add", "cfg.py")
        git(work, "commit", "-qm", "add config", "--no-verify")
        origin = self.ws.origin_head("Leaky_Plan")
        out, _ = self.run_loop(dry_run=True)
        self.assertEqual(out["Leaky_Plan"].step, "scan")
        self.assertIn("would fail at scan: secret scan would block the push", " ".join(out["Leaky_Plan"].lines))
        self.assertEqual(self.ws.origin_head("Leaky_Plan"), origin)
        self.assertIsNone(self.state())
        self.assertFalse(any(self.ws.reports_dir.iterdir()))


class DryRunTests(LoopTestBase):
    """Card t_fa6610dd (3): a dry run prints what it WOULD do per repo."""

    def test_dry_run_changes_nothing_and_says_what_it_would_do(self):
        work = self.ws.make_repo("Plan_Me")
        self.commit_ahead(work)
        (work / "later.py").write_text("x = 1\n")
        self.make_old(work / "later.py", hours=30)
        self.ws.make_repo("Not_Listed", listed=False)
        self.ws.make_repo("Unregistered_One", origin=False, register=False)
        origin_before = self.ws.origin_head("Plan_Me")
        repos_yaml = (self.ws.config_dir / "repos.yaml").read_text()

        out, result = self.run_loop(dry_run=True)
        lines = " ".join(out["Plan_Me"].lines)
        self.assertIn("1 uncommitted file(s) left alone", lines)
        self.assertIn("secret scan: 1 outgoing commit(s) pass", lines)
        self.assertIn("Would push", lines)
        self.assertNotIn("Unregistered_One", out)
        self.assertNotIn("Not_Listed", out)
        self.assertEqual(result.left_alone, ["Not_Listed"])
        text = loop_mod.format_result(result)
        self.assertIn("ghrp loop DRY RUN — nothing was changed", text)
        self.assertIn("Allowlist: 1 repo(s) in config/loop_allowlist.txt", text)
        self.assertNotIn("Unregistered_One", text)
        self.assertEqual(self.ws.origin_head("Plan_Me"), origin_before)
        self.assertEqual(git(work, "status", "--porcelain"), "?? later.py")
        self.assertEqual((self.ws.config_dir / "repos.yaml").read_text(), repos_yaml)
        self.assertIsNone(self.state())
        self.assertFalse((self.ws.data_dir / "push_history.jsonl").exists())
        self.assertFalse(any(self.ws.reports_dir.iterdir()))

    def test_cli_dry_run_prints_the_plan(self):
        """The real command, as Jarvis will run it, against the temp workspace."""
        work = self.ws.make_repo("Cli_Repo", visibility="public")
        self.commit_ahead(work)
        self.ws.make_repo("Cli_Unlisted", listed=False)
        env = dict(os.environ, PYTHONPATH=str(SRC), GHRP_CONFIG_DIR=str(self.ws.config_dir),
                   GHRP_DATA_DIR=str(self.ws.data_dir), GHRP_REPORTS_DIR=str(self.ws.reports_dir))
        origin = self.ws.origin_head("Cli_Repo")
        done = subprocess.run([sys.executable, "-m", "github_repo_push.cli", "loop", "--dry-run"],
                              env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Cli_Repo [public: stricter scan]: ok", done.stdout)
        self.assertIn("stricter secret scan (public repo): 1 outgoing commit(s) pass", done.stdout)
        self.assertIn("Not on the allowlist, left alone (1): Cli_Unlisted", done.stdout)
        self.assertIn("DRY RUN — nothing was changed", done.stdout)
        self.assertEqual(self.ws.origin_head("Cli_Repo"), origin)
        self.assertFalse((self.ws.data_dir / "loop_state.json").exists())


class LaunchdTemplateTests(unittest.TestCase):
    def test_checked_in_template_matches_generator(self):
        self.assertEqual(loop_routine.TEMPLATE.read_text(), loop_routine.render_template())

    def test_install_text_is_instructions_only(self):
        text = loop_routine.install_text(Path("/repo"), python="/py", home=Path("/home/x"))
        self.assertIn("launchctl bootstrap gui/$(id -u) /home/x/Library/LaunchAgents/com.panbear.ghrp-loop.plist", text)
        self.assertIn("<string>com.panbear.ghrp-loop</string>", text)
        self.assertIn("PYTHONPATH=src '/py' -m github_repo_push.cli loop", text)
        self.assertIn("<key>StartInterval</key>", text)
        self.assertIn("/home/x/.local/bin", text)
        self.assertIn("GIT_TERMINAL_PROMPT", text)


if __name__ == "__main__":
    unittest.main()

"""B. The loop: every repo on its own, stale work committed, everything pushed
through the guarded path, failures retried 3 times then marked needs-repair.

Fakes: real git repos with file:// origins stand in for GitHub, FakeGitHub
for gh, FakeClock for time, and a fake secret scan where the test needs a hit.
"""

import json
import subprocess
import unittest
from datetime import timedelta
from pathlib import Path

from _loop_fakes import FakeClock, FakeGitHub, Workspace, git, set_mtime
from github_repo_push import loop as loop_mod
from github_repo_push import loop_routine
from github_repo_push.loop import Finding, Loop
from github_repo_push.registry import Registry
from github_repo_push.syncer import Syncer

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


def no_hits(_git_repo):
    return []


class LoopTestBase(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace.create()
        self.clock = FakeClock()
        self.gh = FakeGitHub()

    def tearDown(self):
        self.ws.cleanup()

    def run_loop(self, dry_run=False, scan=no_hits):
        registry = Registry(self.ws.config_dir)
        registry.load()
        syncer = Syncer(registry, self.ws.data_dir)
        syncer.github_api = self.gh
        runner = Loop(registry, syncer, self.ws.data_dir, self.ws.reports_dir, self.ws.base,
                      now=self.clock, scan=scan, dry_run=dry_run)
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


class CommitTests(LoopTestBase):
    def test_old_quiet_changes_are_committed_and_pushed(self):
        work = self.ws.make_repo("Wip")
        (work / "notes.md").write_text("draft\n")
        (work / "debug.log").write_text("noise\n")      # ignored by rule
        (work / "app.py").write_text("print('v2')\n")
        for f in ("notes.md", "debug.log", "app.py"):
            self.make_old(work / f, hours=3)
        out, _ = self.run_loop()
        self.assertEqual(out["Wip"].status, "pushed")
        self.assertEqual(out["Wip"].committed_files, 2)
        msg = git(work, "log", "-1", "--grep=WIP auto-commit", "--format=%B")
        self.assertTrue(msg.startswith("WIP auto-commit 2026-12-04 10:00"))
        self.assertIn("- notes.md", msg)
        self.assertIn("- app.py", msg)
        self.assertNotIn("debug.log", msg)
        self.assertEqual(git(work, "status", "--porcelain"), "?? debug.log")
        self.assertEqual(self.ws.origin_head("Wip"), git(work, "rev-parse", "HEAD"))

    def test_changes_younger_than_two_hours_wait(self):
        work = self.ws.make_repo("Fresh")
        (work / "new.py").write_text("x = 1\n")
        set_mtime(work / "new.py", self.clock() - timedelta(minutes=90))
        out, _ = self.run_loop()
        self.assertEqual(out["Fresh"].committed_files, 0)
        self.assertIn("2 hours", " ".join(out["Fresh"].lines))
        self.assertEqual(git(work, "status", "--porcelain"), "?? new.py")

    def test_recently_touched_file_holds_the_whole_commit(self):
        work = self.ws.make_repo("Busy")
        (work / "old.py").write_text("x = 1\n")
        (work / "hot.py").write_text("y = 2\n")
        self.make_old(work / "old.py", hours=5)
        set_mtime(work / "hot.py", self.clock() - timedelta(minutes=10))
        out, _ = self.run_loop()
        self.assertEqual(out["Busy"].committed_files, 0)
        self.assertIn("30 quiet minutes", " ".join(out["Busy"].lines))

    def test_push_still_happens_when_tests_and_build_fail(self):
        work = self.ws.make_repo("Broken_Build", files={
            "app.py": "def broken(:\n",                      # does not even parse
            "tests/test_app.py": "def test_fails():\n    assert False\n",
            "Makefile": "build:\n\tfalse\n",
        })
        (work / "app.py").write_text("def still_broken(:\n")
        self.make_old(work / "app.py")
        out, _ = self.run_loop()
        self.assertEqual(out["Broken_Build"].status, "pushed")
        self.assertEqual(self.ws.origin_head("Broken_Build"), git(work, "rev-parse", "HEAD"))


class SecretHitTests(LoopTestBase):
    def test_secret_hit_blocks_only_that_repo(self):
        leaky = self.ws.make_repo("Leaky")
        clean = self.ws.make_repo("Clean")
        (leaky / "keys.py").write_text("TOKEN = 'pretend'\n")
        (leaky / "fine.py").write_text("print('ok')\n")
        (clean / "work.py").write_text("print('ok')\n")
        for f in (leaky / "keys.py", leaky / "fine.py", clean / "work.py"):
            self.make_old(f)
        leaky_origin = self.ws.origin_head("Leaky")

        def fake_scan(git_repo):
            staged = git_repo.run(["diff", "--cached", "--name-only"]).stdout.split()
            return [Finding("GENERIC_SECRET", "keys.py", "1")] if "keys.py" in staged else []

        out, _ = self.run_loop(scan=fake_scan)
        # Leaky: clean file committed locally, hit file left unstaged, nothing pushed
        self.assertEqual(out["Leaky"].step, "scan")
        self.assertEqual(out["Leaky"].committed_files, 1)
        self.assertEqual(git(leaky, "status", "--porcelain"), "?? keys.py")
        self.assertEqual(self.ws.origin_head("Leaky"), leaky_origin)
        report = (self.ws.reports_dir / "loop_secret_findings_2026-12-04.md").read_text()
        self.assertIn("Leaky · GENERIC_SECRET · keys.py line 1", report)
        self.assertNotIn("pretend", report)
        # Clean: unaffected
        self.assertEqual(out["Clean"].status, "pushed")
        self.assertEqual(self.ws.origin_head("Clean"), git(clean, "rev-parse", "HEAD"))
        self.assertEqual(self.state()["repos"]["Leaky"]["step"], "scan")

    def test_real_scanner_finds_a_staged_key(self):
        work = self.ws.make_repo("Real_Scan")
        secret = "sk-or-" + "v1-" + "a1b2c3d4e5f6a7b8c9d0e1f2"   # built at runtime
        (work / "cfg.py").write_text(f'OPENROUTER_API_KEY = "{secret}"\n')
        git(work, "add", "cfg.py")
        from github_repo_push.git_ops import GitRepo
        findings = loop_mod.scan_staged(GitRepo(work))
        self.assertEqual([f.file for f in findings], ["cfg.py"])
        self.assertNotIn(secret, repr(findings))

    def test_commit_never_includes_an_env_file(self):
        work = self.ws.make_repo("Env_Here")
        (work / ".env").write_text("A=1\n")
        (work / "ok.py").write_text("x = 1\n")
        self.make_old(work / ".env")
        self.make_old(work / "ok.py")
        out, _ = self.run_loop()
        self.assertNotIn(".env", git(work, "show", "--name-only", "--format=", "HEAD").split())


class SensitiveRepoTests(LoopTestBase):
    def test_data_files_in_a_private_records_repo_are_held(self):
        work = self.ws.make_repo("Family_Budget_Dashboard")
        (work / "statement.csv").write_text("date,amount\n")
        (work / "app.py").write_text("print('v2')\n")
        self.make_old(work / "statement.csv")
        self.make_old(work / "app.py")
        out, _ = self.run_loop()
        self.assertTrue(out["Family_Budget_Dashboard"].sensitive)
        self.assertEqual(out["Family_Budget_Dashboard"].committed_files, 1)
        self.assertIn("statement.csv", git(work, "status", "--porcelain"))
        self.assertIn("held back 1 file", " ".join(out["Family_Budget_Dashboard"].lines))

    def test_only_code_is_auto_committed_in_a_private_records_repo(self):
        work = self.ws.make_repo("Investment_Strategy_Research_2026")
        (work / "weekly_report.md").write_text("made-up notes\n")
        (work / "trip.yaml").write_text("when: soon\n")
        (work / "model.py").write_text("x = 1\n")
        for f in ("weekly_report.md", "trip.yaml", "model.py"):
            self.make_old(work / f)
        out, _ = self.run_loop()
        self.assertEqual(out["Investment_Strategy_Research_2026"].committed_files, 1)
        status = git(work, "status", "--porcelain")
        self.assertIn("weekly_report.md", status)
        self.assertIn("trip.yaml", status)
        self.assertNotIn("model.py", status)

    def test_pictures_and_nested_repos_are_never_auto_committed(self):
        work = self.ws.make_repo("Public_Tool", visibility="public")
        (work / "docs").mkdir()
        (work / "docs" / "chat_screenshot.png").write_bytes(b"\x89PNG")
        (work / "notes.md").write_text("ok\n")
        nested = work / ".worktrees" / "card1"
        nested.mkdir(parents=True)
        git(nested, "init", "-qb", "main")
        (nested / "x.py").write_text("x = 1\n")
        for f in (work / "docs" / "chat_screenshot.png", work / "notes.md", nested / "x.py"):
            self.make_old(f)
        out, _ = self.run_loop()
        committed = git(work, "log", "-1", "--grep=WIP", "--name-only", "--format=").split()
        self.assertEqual(committed, ["notes.md"])
        lines = " ".join(out["Public_Tool"].lines)
        self.assertIn("picture/media", lines)
        self.assertIn("nested repo or worktree", lines)

    def test_first_upload_of_a_private_records_repo_waits(self):
        self.ws.make_repo("Travel_Agent", origin=False)
        out, _ = self.run_loop()
        self.assertEqual(out["Travel_Agent"].status, "held")
        self.assertEqual(self.gh.created, [])

    def test_ordinary_repo_without_remote_is_created_private(self):
        work = self.ws.make_repo("Brand_New", origin=False, visibility="public")
        self.gh.origins = self.ws.origins
        out, _ = self.run_loop()
        self.assertEqual(self.gh.created, [("Brand_New", "private")])
        self.assertEqual(out["Brand_New"].status, "pushed")
        self.assertEqual(self.ws.origin_head("Brand_New"), git(work, "rev-parse", "HEAD"))


class DryRunTests(LoopTestBase):
    def test_dry_run_changes_nothing(self):
        work = self.ws.make_repo("Plan_Me")
        self.commit_ahead(work)
        (work / "later.py").write_text("x = 1\n")
        self.make_old(work / "later.py")
        self.ws.make_repo("Unregistered_One", origin=False, register=False)
        origin_before = self.ws.origin_head("Plan_Me")
        repos_yaml = (self.ws.config_dir / "repos.yaml").read_text()

        out, result = self.run_loop(dry_run=True)
        self.assertIn("would auto-commit 1 file(s)", " ".join(out["Plan_Me"].lines))
        self.assertIn("Would push", " ".join(out["Plan_Me"].lines))
        self.assertIn("Unregistered_One", out)                 # planned, shown in the plan
        self.assertEqual([c.name for c in result.registered], ["Unregistered_One"])
        self.assertEqual(self.ws.origin_head("Plan_Me"), origin_before)
        self.assertEqual(git(work, "status", "--porcelain"), "?? later.py")
        self.assertEqual((self.ws.config_dir / "repos.yaml").read_text(), repos_yaml)
        self.assertIsNone(self.state())
        self.assertFalse((self.ws.data_dir / "push_history.jsonl").exists())
        self.assertFalse(any(self.ws.reports_dir.iterdir()))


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

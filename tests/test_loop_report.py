"""F. Report: one plain summary a day, to Jarvis only (wake command), with
pushed, auto-registered and needs-repair (error in one line)."""

import unittest
from unittest import mock

from _loop_fakes import FakeClock, FakeGitHub, Workspace, git
from github_repo_push import loop as loop_mod
from github_repo_push import notify
from github_repo_push.loop import Loop
from github_repo_push.registry import Registry
from github_repo_push.syncer import Syncer


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace.create()
        self.clock = FakeClock()            # 10:00 local
        self.sent = []

    def tearDown(self):
        self.ws.cleanup()

    def run_loop(self, dry_run=False):
        registry = Registry(self.ws.config_dir)
        registry.load()
        syncer = Syncer(registry, self.ws.data_dir)
        syncer.github_api = FakeGitHub(origins=self.ws.origins)
        with mock.patch.object(notify, "send", side_effect=AssertionError("Telegram must not be used")), \
             mock.patch.object(notify, "send_secret_alert", side_effect=AssertionError("no alerts")):
            return Loop(registry, syncer, self.ws.data_dir, self.ws.reports_dir,
                        now=self.clock, wake=self._wake, dry_run=dry_run).run()

    def _wake(self, message):
        self.sent.append(message)
        return True

    def test_one_summary_a_day_with_pushed_held_and_needs_repair(self):
        good = self.ws.make_repo("Good_One")
        broken = self.ws.make_repo("Broken_One")
        (broken / ".git" / "hooks" / "pre-push").write_text("#!/bin/bash\necho 'hook says no' >&2\nexit 1\n")
        (broken / ".git" / "hooks" / "pre-push").chmod(0o755)
        self.ws.make_repo("Fresh_Find", origin=False, register=False)   # never registered, never reported
        self.ws.make_repo("No_Remote", origin=False)                      # listed, no GitHub copy: held
        for work in (good, broken):
            (work / "x.txt").write_text("1\n")
            git(work, "add", "-A")
            git(work, "commit", "-qm", "work", "--no-verify")

        self.run_loop()                      # 10:00: before the report hour, nothing sent
        self.assertEqual(self.sent, [])
        for hours in (1, 2, 4):              # drive Broken_One into needs-repair
            self.clock.advance(hours=hours, minutes=1)
            self.run_loop()
        self.assertEqual(self.sent, [])      # still before 21:00

        self.clock.advance(hours=4)          # 21:03
        self.run_loop()
        self.assertEqual(len(self.sent), 1)
        msg = self.sent[0]
        self.assertIn("Pushed", msg)
        self.assertIn("Good_One", msg)
        self.assertNotIn("Fresh_Find", msg)
        self.assertNotIn("Auto-registered", msg)
        self.assertIn("Held for a person (the loop log says why): No_Remote.", msg)
        self.assertIn("Needs repair (1):", msg)
        repair_line = next(line for line in msg.splitlines() if line.startswith("- Broken_One"))
        self.assertIn("push —", repair_line)
        self.assertIn("hook says no", repair_line)
        self.assertNotIn("\n", repair_line)
        self.assertIn("nothing was sent to anyone else", msg)
        self.assertTrue((self.ws.reports_dir / "loop_summary_2026-12-04.md").exists())

        self.clock.advance(hours=1)          # 22:03 same day: no second message
        self.run_loop()
        self.assertEqual(len(self.sent), 1)

        self.clock.advance(hours=23)         # next day 21:03: a new one
        self.run_loop()
        self.assertEqual(len(self.sent), 2)
        self.assertNotIn("Good_One (", self.sent[1])  # counters were reset after sending

    def test_needs_repair_of_a_repo_taken_off_the_allowlist_is_not_reported(self):
        import json
        self.ws.make_repo("Still_Listed")
        (self.ws.data_dir / "loop_state.json").write_text(json.dumps({"repos": {"Taken_Off": {
            "repo": "Taken_Off", "step": "push", "error": "old", "attempts": 4, "status": "needs-repair",
            "first_seen": "2026-12-04T10:00:00+08:00", "next_retry_at": "2026-12-05T10:00:00+08:00"}}}))
        self.clock.advance(hours=11)         # 21:00
        self.run_loop()
        self.assertEqual(len(self.sent), 1)          # Still_Listed's README commit went up
        self.assertTrue(all("Taken_Off" not in m for m in self.sent))

    def test_dry_run_never_wakes_anyone(self):
        self.ws.make_repo("Quiet")
        self.clock.advance(hours=12)
        self.run_loop(dry_run=True)
        self.assertEqual(self.sent, [])

    def test_default_wake_is_jarvis_via_hermes(self):
        self.assertEqual(loop_mod.DEFAULT_WAKE, ["hermes", "-p", "orchestrator", "-z"])


if __name__ == "__main__":
    unittest.main()

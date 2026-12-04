"""Review round 1 (Kylie, card t_58047b9c): a damaged data/loop_state.json
must never stop a pass. The unreadable file is backed up, a damaged entry is
treated as "due now" with a note on that repo, and every other repo is still
pushed.
"""

import json
import unittest

from _loop_fakes import git
from test_loop import LoopTestBase


class DamagedStateTests(LoopTestBase):
    """Two repos; Bravo is one commit ahead. Whatever shape the state file is
    in, Bravo must still be pushed and the pass must finish."""

    def setUp(self):
        super().setUp()
        self.alpha = self.ws.make_repo("Alpha")
        self.bravo = self.ws.make_repo("Bravo")
        self.commit_ahead(self.bravo)

    def write_state(self, raw: str):
        (self.ws.data_dir / "loop_state.json").write_text(raw)

    def entry(self, **fields):
        base = {"repo": "Alpha", "step": "push", "error": "boom", "first_seen": "2026-12-03T10:00:00+08:00",
                "attempts": 1, "status": "retrying"}
        base.update(fields)
        return base

    def assert_pass_survived(self, out, result):
        self.assertEqual(out["Bravo"].status, "pushed")
        self.assertEqual(self.ws.origin_head("Bravo"), git(self.bravo, "rev-parse", "HEAD"))
        self.assertIn(out["Alpha"].status, ("ok", "pushed"))
        state = self.state()
        self.assertIsInstance(state, dict)
        self.assertIsInstance(state["repos"], dict)
        self.assertIn("last_run", state)

    def backups(self):
        return sorted(p.name for p in self.ws.data_dir.glob("loop_state.json.bak-*"))

    def test_entry_missing_next_retry_at_is_due_now(self):
        self.write_state(json.dumps({"repos": {"Alpha": self.entry()}}))
        out, result = self.run_loop()
        self.assert_pass_survived(out, result)
        self.assertIn("unreadable retry time", " ".join(out["Alpha"].lines))
        self.assertNotIn("Alpha", self.state()["repos"])  # it went through, so it is cleared

    def test_non_iso_retry_time_is_due_now(self):
        self.write_state(json.dumps({"repos": {"Alpha": self.entry(next_retry_at="soon")}}))
        out, result = self.run_loop()
        self.assert_pass_survived(out, result)
        self.assertIn("unreadable retry time", " ".join(out["Alpha"].lines))

    def test_naive_retry_time_is_due_now(self):
        # hand-edited without a time zone, and in the future: still due now
        self.write_state(json.dumps({"repos": {"Alpha": self.entry(next_retry_at="2099-01-01T00:00:00")}}))
        out, result = self.run_loop()
        self.assert_pass_survived(out, result)
        self.assertIn("no time zone", " ".join(out["Alpha"].lines))

    def test_list_shaped_file_is_backed_up_and_replaced(self):
        self.write_state("[1, 2, 3]")
        out, result = self.run_loop()
        self.assert_pass_survived(out, result)
        backups = self.backups()
        self.assertEqual(len(backups), 1)
        self.assertEqual((self.ws.data_dir / backups[0]).read_text(), "[1, 2, 3]")
        self.assertTrue(any("loop state" in n and "backed up" in n for n in result.notes))

    def test_null_repos_is_backed_up_and_replaced(self):
        self.write_state('{"repos": null}')
        out, result = self.run_loop()
        self.assert_pass_survived(out, result)
        self.assertEqual(len(self.backups()), 1)

    def test_not_json_at_all_is_backed_up(self):
        self.write_state("{half a file")
        out, result = self.run_loop()
        self.assert_pass_survived(out, result)
        self.assertEqual((self.ws.data_dir / self.backups()[0]).read_text(), "{half a file")

    def test_bad_attempts_and_non_dict_entry_do_not_crash_a_failure(self):
        # Alpha fails this pass (its origin is gone) while its entry has junk
        # attempts; a stray non-object entry for another name sits there too.
        self.commit_ahead(self.alpha)
        (self.ws.origins / "Alpha.git").rename(self.ws.origins / "Alpha.moved")
        self.write_state(json.dumps({"repos": {"Alpha": self.entry(attempts="many", next_retry_at=None),
                                               "Ghost": [1, 2]}}))
        out, result = self.run_loop()
        self.assertEqual(out["Bravo"].status, "pushed")
        self.assertEqual(out["Alpha"].status, "retrying")
        self.assertEqual(self.state()["repos"]["Alpha"]["attempts"], 1)
        self.assertNotIn("Ghost", self.state()["repos"])
        self.assertEqual(len(self.backups()), 1)

    def test_bad_report_block_does_not_lose_the_report(self):
        self.write_state(json.dumps({"repos": {}, "report": "garbage", "profile_registry": [1]}))
        out, result = self.run_loop()
        self.assert_pass_survived(out, result)
        self.assertIsInstance(self.state()["report"], dict)

    def test_dry_run_never_writes_a_backup(self):
        self.write_state("[1, 2, 3]")
        out, result = self.run_loop(dry_run=True)
        self.assertEqual(self.backups(), [])
        self.assertEqual((self.ws.data_dir / "loop_state.json").read_text(), "[1, 2, 3]")
        self.assertTrue(any("would back it up" in n for n in result.notes))

    def test_a_crash_inside_one_repo_entry_handling_never_stops_the_rest(self):
        from github_repo_push.loop import Loop
        original = Loop._run_repo

        def boom(self_, config, state):
            if config.name == "Alpha":
                raise KeyError("next_retry_at")
            return original(self_, config, state)

        Loop._run_repo = boom
        try:
            out, result = self.run_loop()
        finally:
            Loop._run_repo = original
        self.assertEqual(out["Bravo"].status, "pushed")
        self.assertEqual(out["Alpha"].step, "unexpected")


if __name__ == "__main__":
    unittest.main()

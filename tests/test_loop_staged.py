"""Review round 1 (Kylie, card t_58047b9c): the WIP auto-commit commits ONLY
the files that passed the hold rules and the scan. Something a person staged by
hand (a picture, a .env, or a data file in a private-records repo) stays staged
and out of the commit, and the commit message lists exactly what was committed.
File names are always taken literally, never as patterns.
"""

import unittest
from datetime import timedelta

from _loop_fakes import git, set_mtime
from github_repo_push.loop import Finding
from test_loop import LoopTestBase


def committed_by_wip(work):
    return git(work, "log", "-1", "--grep=WIP auto-commit", "--name-only", "--format=").split()


class StagedByHandTests(LoopTestBase):
    def test_hand_staged_picture_and_env_stay_out_of_the_wip_commit(self):
        work = self.ws.make_repo("Public_Tool", visibility="public")
        (work / "shot.png").write_bytes(b"\x89PNG")
        (work / ".env").write_text("A=1\n")
        git(work, "add", "-f", "shot.png", ".env")          # a person staged these
        (work / "app.py").write_text("print('v2')\n")
        for f in ("shot.png", ".env", "app.py"):
            self.make_old(work / f)

        out, _ = self.run_loop()
        self.assertEqual(committed_by_wip(work), ["app.py"])
        msg = git(work, "log", "-1", "--grep=WIP auto-commit", "--format=%B")
        self.assertIn("- app.py", msg)
        self.assertNotIn("shot.png", msg)
        self.assertNotIn(".env", msg)
        # what the person staged is still staged, untouched
        status = git(work, "status", "--porcelain").splitlines()
        self.assertIn("A  shot.png", status)
        self.assertIn("A  .env", status)
        self.assertEqual(out["Public_Tool"].committed_files, 1)
        self.assertEqual(out["Public_Tool"].status, "pushed")
        self.assertNotIn("shot.png", git(work, "ls-tree", "-r", "--name-only", "HEAD").split())

    def test_hand_staged_csv_in_a_private_records_repo_stays_out(self):
        work = self.ws.make_repo("Family_Budget_Dashboard")
        (work / "statement.csv").write_text("date,amount\n")
        git(work, "add", "statement.csv")
        (work / "notes.md").write_text("made-up\n")
        git(work, "add", "notes.md")
        (work / "app.py").write_text("print('v2')\n")
        for f in ("statement.csv", "notes.md", "app.py"):
            self.make_old(work / f)

        out, _ = self.run_loop()
        self.assertTrue(out["Family_Budget_Dashboard"].sensitive)
        self.assertEqual(committed_by_wip(work), ["app.py"])
        msg = git(work, "log", "-1", "--grep=WIP auto-commit", "--format=%B")
        self.assertNotIn("statement.csv", msg)
        status = git(work, "status", "--porcelain").splitlines()
        self.assertIn("A  statement.csv", status)
        self.assertIn("A  notes.md", status)
        self.assertNotIn("statement.csv", git(work, "ls-tree", "-r", "--name-only", "HEAD").split())

    def test_only_hand_staged_files_left_means_no_commit(self):
        # The only eligible file is a scan hit, so nothing may be committed,
        # even though a person's staged picture is still in the index.
        work = self.ws.make_repo("Only_Held")
        (work / "shot.png").write_bytes(b"\x89PNG")
        git(work, "add", "shot.png")
        (work / "keys.py").write_text("TOKEN = 'pretend'\n")
        for f in ("shot.png", "keys.py"):
            self.make_old(work / f)

        def hit(_repo):
            return [Finding("GENERIC_SECRET", "keys.py", "1")]

        out, _ = self.run_loop(scan=hit)
        self.assertEqual(git(work, "log", "--grep=WIP auto-commit", "--format=%H"), "")
        tree = git(work, "ls-tree", "-r", "--name-only", "HEAD").split()
        self.assertNotIn("shot.png", tree)                  # not even via the README commit
        self.assertNotIn("keys.py", tree)
        self.assertEqual(out["Only_Held"].step, "scan")
        status = git(work, "status", "--porcelain").splitlines()
        self.assertIn("A  shot.png", status)
        self.assertIn("?? keys.py", status)

    def test_scan_hit_in_a_hand_staged_held_file_is_not_touched(self):
        # The scan judges only what the loop commits; a person's staged file it
        # will not commit is neither unstaged nor a reason to stop the push.
        work = self.ws.make_repo("Held_Hit", visibility="public")
        (work / "deck.pdf").write_bytes(b"%PDF")
        git(work, "add", "deck.pdf")
        (work / "app.py").write_text("print('v2')\n")
        for f in ("deck.pdf", "app.py"):
            self.make_old(work / f)

        def hit(_repo):
            return [Finding("GENERIC_SECRET", "deck.pdf", "1")]

        out, _ = self.run_loop(scan=hit)
        self.assertEqual(committed_by_wip(work), ["app.py"])
        self.assertIn("A  deck.pdf", git(work, "status", "--porcelain").splitlines())
        self.assertEqual(out["Held_Hit"].status, "pushed")

    def test_deletions_and_pattern_like_names_are_committed_literally(self):
        work = self.ws.make_repo("Odd_Names", files={"app.py": "x = 1\n", "gone.py": "y = 2\n",
                                                     "a[1].py": "z = 3\n", "a1.py": "w = 4\n"})
        (work / "gone.py").unlink()
        (work / "a[1].py").write_text("z = 30\n")      # 'a[1].py' as a pattern would match a1.py
        (work / "a1.py").write_text("w = 40\n")
        self.make_old(work / "a[1].py")
        set_mtime(work / "a1.py", self.clock() - timedelta(minutes=5))  # too fresh: whole commit waits
        out, _ = self.run_loop()
        self.assertEqual(out["Odd_Names"].committed_files, 0)
        self.make_old(work / "a1.py")
        out, _ = self.run_loop()
        self.assertEqual(sorted(committed_by_wip(work)), ["a1.py", "a[1].py", "gone.py"])
        self.assertEqual(git(work, "status", "--porcelain"), "")

    def test_pattern_like_name_never_stages_a_held_picture(self):
        work = self.ws.make_repo("Star_Name", visibility="public")
        (work / "notes*").write_text("a file really named notes-star\n")
        (work / "notes.png").write_bytes(b"\x89PNG")
        for f in ("notes*", "notes.png"):
            self.make_old(work / f)
        self.run_loop()
        self.assertEqual(committed_by_wip(work), ["notes*"])
        self.assertIn("?? notes.png", git(work, "status", "--porcelain").splitlines())

    def test_refused_commit_leaves_a_persons_own_staging_alone(self):
        work = self.ws.make_repo("Hooked_Commit")
        hook = work / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho 'tests failed' >&2\nexit 1\n")
        hook.chmod(0o755)
        (work / "app.py").write_text("print('mine')\n")
        git(work, "add", "app.py")                      # the person staged this one
        (work / "other.py").write_text("x = 1\n")       # the loop stages this one
        for f in ("app.py", "other.py"):
            self.make_old(work / f)
        out, _ = self.run_loop()
        self.assertEqual(out["Hooked_Commit"].step, "commit")
        status = git(work, "status", "--porcelain").splitlines()
        self.assertIn("M  app.py", status)
        self.assertIn("?? other.py", status)


if __name__ == "__main__":
    unittest.main()

"""Card t_fa6610dd (2): with the 'WIP auto-commit' gone, the loop's only own
commit is its README text and pictures. Whatever a person has staged or left
uncommitted — a picture, a .env, a data file, half-done code — never rides
along in that commit and is never pushed. (Until 2026-12-07 this file tested
how the WIP auto-commit kept hand-staged files out; that commit no longer
exists.)
"""

import unittest

from _loop_fakes import git
from test_loop import LoopTestBase


class StagedByHandTests(LoopTestBase):
    def test_readme_commit_never_carries_hand_staged_files(self):
        work = self.ws.make_repo("Public_Tool", visibility="public")
        before = git(work, "rev-parse", "HEAD")
        (work / "shot.png").write_bytes(b"\x89PNG")
        (work / ".env").write_text("A=1\n")
        (work / "half_done.py").write_text("def todo(:\n")
        git(work, "add", "-f", "shot.png", ".env", "half_done.py")     # a person staged these
        for f in ("shot.png", ".env", "half_done.py"):
            self.make_old(work / f, hours=30)

        out, _ = self.run_loop()
        changed = set(git(work, "diff", "--name-only", before, "HEAD").splitlines())
        self.assertFalse(changed & {"shot.png", ".env", "half_done.py"})
        self.assertLessEqual(set(git(work, "log", "--format=%s", f"{before}..HEAD").splitlines()),
                             {"Update README (ghrp loop)"})
        status = git(work, "status", "--porcelain").splitlines()
        for line in ("A  shot.png", "A  .env", "A  half_done.py"):
            self.assertIn(line, status)                      # still staged, untouched
        origin_tree = git(self.ws.origins / "Public_Tool.git", "ls-tree", "-r", "--name-only", "main").split()
        for name in ("shot.png", ".env", "half_done.py"):
            self.assertNotIn(name, origin_tree)
        # .env is covered by the ignore rules, so only two are counted
        self.assertIn("2 uncommitted file(s) left alone", " ".join(out["Public_Tool"].lines))

    def test_hand_staged_csv_in_a_private_records_repo_stays_out(self):
        work = self.ws.make_repo("Family_Budget_Dashboard")
        (work / "statement.csv").write_text("date,amount\n")
        (work / "app.py").write_text("print('v2')\n")
        git(work, "add", "statement.csv", "app.py")
        for f in ("statement.csv", "app.py"):
            self.make_old(work / f, hours=30)
        out, _ = self.run_loop()
        self.assertTrue(out["Family_Budget_Dashboard"].sensitive)
        self.assertNotIn("statement.csv", git(work, "ls-tree", "-r", "--name-only", "HEAD").split())
        self.assertEqual(git(work, "show", "HEAD:app.py"), "print('hi')")
        status = git(work, "status", "--porcelain").splitlines()
        self.assertIn("A  statement.csv", status)
        self.assertIn("M  app.py", status)

    def test_refused_readme_commit_leaves_a_persons_own_staging_alone(self):
        work = self.ws.make_repo("Hooked_Commit")
        hook = work / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho 'tests failed' >&2\nexit 1\n")
        hook.chmod(0o755)
        head = git(work, "rev-parse", "HEAD")
        (work / "app.py").write_text("print('mine')\n")
        git(work, "add", "app.py")                      # the person staged this one
        out, _ = self.run_loop()
        self.assertIn("README step skipped", " ".join(out["Hooked_Commit"].lines))
        self.assertEqual(git(work, "rev-parse", "HEAD"), head)
        status = git(work, "status", "--porcelain").splitlines()
        self.assertIn("M  app.py", status)
        self.assertNotIn("A  README.md", status)
        self.assertNotIn("M  README.md", status)


if __name__ == "__main__":
    unittest.main()

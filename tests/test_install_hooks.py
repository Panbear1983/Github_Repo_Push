"""The hook installer must write forwarding hooks that the Mac's own shell can run.

Regression test for 2026-12-04: the pre-push forwarder was built with a heredoc
inside "$(...)". macOS ships bash 3.2, which mis-parses a `case` pattern's ")"
inside that construct, so six repos got a pre-push hook with a syntax error
(`/* TARGET=...` and a stray `EOF` / `)` tail) and every push from them failed.
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALLER = REPO_ROOT / "scripts" / "install_hooks.sh"
SYSTEM_BASH = "/bin/bash"  # bash 3.2 on macOS — the shell git actually runs hooks with


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


class ForwardingHookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name).resolve() / "proj"
        self.repo.mkdir()
        _git(self.repo, "init", "-qb", "main")
        _git(self.repo, "config", "user.name", "T")
        _git(self.repo, "config", "user.email", "t@example.com")
        hooks = self.repo / "scripts" / "git-hooks"
        hooks.mkdir(parents=True)
        (hooks / "pre-commit").write_text("#!/bin/bash\nexit 0\n")
        # The tracked pre-push leaves a marker so the test can see it was reached.
        (hooks / "pre-push").write_text('#!/bin/bash\necho "args:$*" > "$(git rev-parse --show-toplevel)/reached"\nexit 0\n')
        for h in hooks.iterdir():
            h.chmod(0o755)
        (self.repo / "README.md").write_text("# proj\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "init", "--no-verify")
        _git(self.repo, "config", "core.hooksPath", "scripts/git-hooks")

    def tearDown(self):
        self.tmp.cleanup()

    def _install(self):
        return subprocess.run([SYSTEM_BASH, str(INSTALLER), str(self.repo)],
                              capture_output=True, text=True, env={**os.environ, "HOME": self.tmp.name})

    def test_forwarded_pre_push_passes_bash_syntax_check(self):
        result = self._install()
        self.assertEqual(result.returncode, 0, result.stderr)
        hook = self.repo / ".git" / "hooks" / "pre-push"
        self.assertTrue(hook.is_file())
        check = subprocess.run([SYSTEM_BASH, "-n", str(hook)], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        text = hook.read_text()
        self.assertIn("  /*) TARGET=", text)
        self.assertFalse(text.rstrip().endswith(")"), "stray heredoc tail left in the hook")

    def test_forwarded_pre_push_reaches_the_tracked_hook(self):
        self._install()
        hook = self.repo / ".git" / "hooks" / "pre-push"
        run = subprocess.run([str(hook), "origin", "https://example.invalid/x.git"],
                             cwd=self.repo, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual((self.repo / "reached").read_text().strip(), "args:origin https://example.invalid/x.git")

    def test_rerun_rewrites_a_previously_broken_forwarder(self):
        self._install()
        hook = self.repo / ".git" / "hooks" / "pre-push"
        broken = hook.read_text().replace("  /*) TARGET=", "  /* TARGET=") + "EOF\n)\n"
        hook.write_text(broken)
        self._install()
        check = subprocess.run([SYSTEM_BASH, "-n", str(hook)], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)


if __name__ == "__main__":
    unittest.main()

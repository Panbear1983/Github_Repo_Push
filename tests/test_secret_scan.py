r"""Tests for the zero-trust secret-scan guardrail (scripts/secret_scan.sh,
scripts/install_hooks.sh, and push-refusal DM alerts).

All test credentials are synthetic and constructed at runtime so this test file
never contains a literal that trips the scanner.
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "secret_scan.sh"
INSTALLER = REPO_ROOT / "scripts" / "install_hooks.sh"


def run_scan(staged_files=(), content="", fmt="text", allow_file=""):
    """Run the scanner on synthetic diff content and return CompletedProcess."""
    env = {
        "STAGED_FILES": "\n".join(staged_files),
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
        "SECRETSCAN_FORMAT": fmt,
    }
    if allow_file:
        env["SECRETSCAN_ALLOW_FILE"] = str(allow_file)
    return subprocess.run(
        ["bash", str(SCRIPT), "printf", "%s", content],
        env=env,
        capture_output=True,
        text=True,
    )


def scan(staged_files, content=""):
    """Run the scanner with the given staged filenames. Returns the exit code."""
    return run_scan(staged_files, content).returncode


class FilenameGuardTests(unittest.TestCase):
    def test_allows_placeholder_templates(self):
        for name in (".env.example", ".env.sample", ".env.template", ".env.dist"):
            with self.subTest(name=name):
                self.assertEqual(scan([name]), 0, f"{name} should be publishable")

    def test_allows_templates_in_subdirectories(self):
        self.assertEqual(scan(["config/.env.example"]), 0)

    def test_blocks_real_env_files(self):
        for name in (".env", ".env.local", ".env.production", "sub/.env"):
            with self.subTest(name=name):
                self.assertEqual(scan([name]), 1, f"{name} must be blocked")

    def test_blocks_env_variants_the_old_pattern_let_through(self):
        for name in (".env.tmp", ".env.test"):
            with self.subTest(name=name):
                self.assertEqual(scan([name]), 1, f"{name} must be blocked")

    def test_blocks_keys_and_credentials(self):
        for name in ("server.pem", "id_rsa", "deploy.key", "credentials/aws", "auth.json",
                     "session_state.json"):
            with self.subTest(name=name):
                self.assertEqual(scan([name]), 1, f"{name} must be blocked")

    def test_allows_ordinary_source(self):
        self.assertEqual(scan(["src/app.py", "README.md", "config/settings.yaml"]), 0)


class ContentGuardTests(unittest.TestCase):
    def test_blocks_exact_alpaca_os_environ_bracket_leak(self):
        # Exact leak form from Alpaca_Paper_Trader/test_script.py that missed name-only regex:
        # os.environ['APCA_API_KEY_ID'] = 'PK...'
        alpaca_id = "PK" + "7F9K2M4N8Q" + "3R5T7V9X"
        alpaca_sec = "mP4qR8sT2vW6xY9z" + "A3bC5dE7fG1hJ4kL8nQ2rS5t"
        diff = (
            "diff --git a/test_script.py b/test_script.py\n"
            "+++ b/test_script.py\n"
            "@@ -0,0 +1,3 @@\n"
            "+import os\n"
            f"+os.environ['APCA_API_KEY_ID'] = '{alpaca_id}'\n"
            f"+os.environ['APCA_API_SECRET_KEY'] = '{alpaca_sec}'\n"
        )
        res = run_scan(["test_script.py"], diff, fmt="tsv")
        self.assertEqual(res.returncode, 1)
        self.assertIn("ALPACA_KEY_ID\t-\ttest_script.py\t2", res.stdout)
        self.assertIn("ALPACA_SECRET\t-\ttest_script.py\t3", res.stdout)
        # Zero-trust output rule: never print the secret value itself
        combined = res.stdout + res.stderr
        self.assertNotIn(alpaca_id, combined)
        self.assertNotIn(alpaca_sec, combined)

    def test_blocks_alpaca_live_ak_key_id(self):
        live_id = "AK" + "9H2J4K6L8M" + "1N3P5Q7R"
        res = run_scan(["live.py"], f"+client = Alpaca('{live_id}')\n", fmt="tsv")
        self.assertEqual(res.returncode, 1)
        self.assertIn("ALPACA_KEY_ID", res.stdout)
        self.assertNotIn(live_id, res.stdout + res.stderr)

    def test_blocks_a_telegram_token_in_an_added_line(self):
        token = "7391826450:AA" + "b9C8d7E6f5G4h3I2j1K0l9M8n7O6p5Q4r"
        res = run_scan(["notes.txt"], f"+TELEGRAM_BOT_TOKEN={token}\n")
        self.assertEqual(res.returncode, 1)
        self.assertIn("TELEGRAM_BOT_TOKEN", res.stdout)
        self.assertNotIn(token, res.stdout + res.stderr)

    def test_blocks_openai_anthropic_and_openrouter_keys(self):
        cases = [
            ("OPENAI_KEY", "sk-proj-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"),
            ("OPENAI_KEY", "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"),
            ("ANTHROPIC_KEY", "sk-ant-" + "api03-9f8e7d6c5b4a3f2e1d0c9b8a7f6e5d4c3b2a"),
            ("OPENROUTER_KEY", "sk-or-" + "v1-9f2ab7c41d8e60b3aa719f2ab7c41d8e"),
        ]
        for expected_type, key in cases:
            with self.subTest(expected_type=expected_type):
                res = run_scan(["cfg.py"], f"+val = '{key}'\n", fmt="tsv")
                self.assertEqual(res.returncode, 1)
                self.assertIn(expected_type, res.stdout)
                self.assertNotIn(key, res.stdout + res.stderr)

    def test_blocks_google_github_brave_slack_aws_stripe_and_private_key(self):
        cases = [
            ("GOOGLE_API_KEY", "AIza" + "SyB1c2D3e4F5g6H7i8J9k0L1m2N3o4P5q6R"),
            ("GOOGLE_OAUTH_SECRET", "GOCSPX-" + "1a2B3c4D5e6F7g8H9i0J1k2L3m4N"),
            ("GITHUB_TOKEN", "ghp_" + "1a2B3c4D5e6F7g8H9i0J1k2L3m4N5o6P7q8R"),
            ("GITHUB_TOKEN", "gho_" + "9z8Y7x6W5v4U3t2S1r0Q9p8O7n6M5l4K3j2I"),
            ("GITHUB_TOKEN", "github_pat_" + "11ABCDEF7391826450_" + "aB1cD2eF3gH4iJ5kL6mN7oP8qR9sT0uV1wX2yZ3"),
            ("BRAVE_API_KEY", "BSA" + "1a2B3c4D5e6F7g8H9i0J1k2L3m4N"),
            ("SLACK_TOKEN", "xoxb-" + "739182645012-987654321098-AbCdEfGhIjKlMnOpQrStUvWx"),
            ("SLACK_WEBHOOK", "https://hooks.slack.com/services/T12345678/B12345678/" + "a1B2c3D4e5F6g7H8i9J0k1L2"),
            ("AWS_ACCESS_KEY", "AKIA" + "J7Q9M2K4N8P3R5T7"),
            ("STRIPE_KEY", "rk_live_" + "51H1a2B3c4D5e6F7g8H9i0J1k2L3m"),
            ("PRIVATE_KEY", "-----BEGIN " + "RSA PRIVATE KEY-----"),
        ]
        for expected_type, token in cases:
            with self.subTest(expected_type=expected_type):
                res = run_scan(["app.py"], f"+{token}\n", fmt="tsv")
                self.assertEqual(res.returncode, 1)
                self.assertIn(expected_type, res.stdout)
                if expected_type != "PRIVATE_KEY":
                    self.assertNotIn(token, res.stdout + res.stderr)

    def test_blocks_generic_high_entropy_assignments_in_dict_bracket_and_var_forms(self):
        secret_val = "".join(["v9X2mK7p", "Q4rT8wZ1", "nB5cF3hJ6kL0"])
        forms = [
            f"+os.environ['CUSTOM_SERVICE_KEY'] = '{secret_val}'\n",
            f'+os.environ["CLIENT_SECRET"] = "{secret_val}"\n',
            f'+cfg = {{"api_token": "{secret_val}"}}\n',
            f"+headers['Authorization'] = 'Bearer {secret_val}'\n",
            f"+WEBHOOK_PASSWD={secret_val}\n",
        ]
        for line in forms:
            with self.subTest(line=line[:30]):
                res = run_scan(["cfg.py"], line, fmt="tsv")
                self.assertEqual(res.returncode, 1)
                self.assertIn("GENERIC_SECRET", res.stdout)
                self.assertNotIn(secret_val, res.stdout + res.stderr)

    def test_blocks_generic_secret_with_json_escaped_quotes_in_notebooks(self):
        # .ipynb stores source lines as JSON strings, so quotes arrive as \" (or \').
        secret_val = "".join(["Zq7Lm2Xv", "9Rt4Kp8W", "c3Hn6Jd1Bf5Gy0Ts4Ue8"])
        forms = [
            '+    "api_key=\\"' + secret_val + '\\"\\n",\n',
            '+    "os.environ[\\"SERVICE_TOKEN\\"] = \\"' + secret_val + '\\"\\n",\n',
            "+    \"client_secret = \\'" + secret_val + "\\'\\n\",\n",
        ]
        for line in forms:
            with self.subTest(line=line[:30]):
                diff = (
                    "diff --git a/nb.ipynb b/nb.ipynb\n+++ b/nb.ipynb\n@@ -0,0 +1,1 @@\n" + line
                )
                res = run_scan(["nb.ipynb"], diff, fmt="tsv")
                self.assertEqual(res.returncode, 1, line[:30])
                self.assertIn("GENERIC_SECRET\t-\tnb.ipynb\t1", res.stdout)
                self.assertNotIn(secret_val, res.stdout + res.stderr)

    def test_notebook_env_lookup_is_not_flagged(self):
        line = '+    "api_key = os.environ[\\"OPENAI_API_KEY\\"]\\n",\n'
        self.assertEqual(scan(["nb.ipynb"], line), 0)

    def test_provider_key_containing_a_template_word_by_chance_is_still_blocked(self):
        # Random keys can contain "test", "here", "todo", "fake" by chance; only the
        # GENERIC_SECRET rule may use that broad word filter.
        cases = [
            ("OPENAI_KEY", "sk-proj-" + "Q7w2E9r4" + "test" + "T1y6U3i8O5p0A2s7D4f9"),
            ("OPENAI_KEY", "sk-" + "Mn4Bv8Cx2Z" + "here" + "6Lk1Jh5Gf9Ds3Ap7Qw0Er"),
            ("GOOGLE_API_KEY", "AIza" + "SyB1c2D3e4F5" + "todo" + "6H7i8J9k0L1m2N3op4Q"),
            ("ANTHROPIC_KEY", "sk-ant-" + "api03-" + "9f8e7d6c" + "fake" + "5b4a3f2e1d0c9b8a7f6e5d"),
        ]
        for expected_type, key in cases:
            with self.subTest(expected_type=expected_type):
                res = run_scan(["cfg.py"], f"+OPENAI_API_KEY={key}\n", fmt="tsv")
                self.assertEqual(res.returncode, 1)
                self.assertIn(expected_type, res.stdout)
                self.assertNotIn(key, res.stdout + res.stderr)

    def test_provider_shaped_templates_are_ignored(self):
        templates = [
            "sk-proj-" + "your_openai_key_goes_in_the_env_file",
            "sk-" + "x" * 40,
            "AIza" + "Sy" + "X" * 33,
            "sk-ant-" + "api03-" + "example" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4",
            # AWS's published documentation key ends in EXAMPLE
            "AKIA" + "IOSFODNN7" + "EXAMPLE",
        ]
        for value in templates:
            with self.subTest(value=value[:12]):
                self.assertEqual(scan(["README.md"], f"+OPENAI_API_KEY={value}\n"), 0)

    def test_ignores_placeholder_values(self):
        self.assertEqual(scan(["notes.txt"], "+TELEGRAM_BOT_TOKEN=your_token_here"), 0)

    def test_ignores_fake_values_written_by_test_fixtures(self):
        for value in ("fake-test-token", "faketoken1234567890", "dummy_api_key_value"):
            with self.subTest(value=value):
                self.assertEqual(scan(["tests/test_x.py"], f"+APIFY_TOKEN={value}"), 0)

    def test_ignores_safe_code_patterns_and_non_secret_key_names(self):
        safe_lines = "\n".join([
            '+API_KEY = os.environ["API_KEY"]',
            '+API_KEY = os.getenv("SERVICE_API_KEY")',
            '+cache_key = "user_profile_9f8e7d6c5b4a3f2e1d"',
            '+primary_key = "acct_9f8e7d6c5b4a3f2e1d0c"',
            '+idempotency_key = "550e8400-e29b-41d4-a716-446655440000"',
            '+token_url = "https://oauth2.googleapis.com/token"',
            '+key_path = "/Users/peter/.ssh/known_hosts"',
            '+max_tokens = 4096',
        ]) + "\n"
        self.assertEqual(scan(["src/app.py"], safe_lines), 0)

    def test_still_blocks_a_realistic_looking_key(self):
        key = "sk-or-" + "v1-" + "9f2ab7c41d8e60b3aa71"
        self.assertEqual(scan(["cfg.py"], f"+OPENROUTER_API_KEY={key}"), 1)


class AllowlistTests(unittest.TestCase):
    def test_inline_secretscan_allow_marker_suppresses_finding(self):
        key = "sk-or-" + "v1-" + "9f2ab7c41d8e60b3aa71"
        line = f"+OPENROUTER_API_KEY={key}  # secretscan:allow\n"
        res = run_scan(["cfg.py"], line)
        self.assertEqual(res.returncode, 0)
        self.assertNotIn(key, res.stdout + res.stderr)
        # An allowed line must not print a BLOCKED verdict (only the suppressed note).
        self.assertNotIn("BLOCKED", res.stdout + res.stderr)
        self.assertIn("allowed by secretscan:allow", res.stdout)

    def test_inline_marker_on_generic_secret_prints_no_blocked_line(self):
        val = "".join(["v9X2mK7p", "Q4rT8wZ1", "nB5cF3hJ6kL0"])
        res = run_scan(["x.py"], f"+SERVICE_TOKEN = '{val}'  # secretscan:allow\n")
        self.assertEqual(res.returncode, 0)
        self.assertNotIn("BLOCKED", res.stdout + res.stderr)
        self.assertNotIn(val, res.stdout + res.stderr)

    def test_repo_secretscan_allow_file_filters_by_type_and_path(self):
        gkey = "AIza" + "SyB1c2D3e4F5g6H7i8J9k0L1m2N3o4P5q6R"
        okey = "sk-or-" + "v1-" + "9f2ab7c41d8e60b3aa71"
        with tempfile.NamedTemporaryFile("w", suffix=".allow", delete=False) as tf:
            tf.write("# Allow Google key in saved HTML fixtures only\n")
            tf.write(r"GOOGLE_API_KEY ^fixtures/.*\.html$" + "\n")
            allow_path = tf.name
        try:
            allowed_diff = (
                "diff --git a/fixtures/form.html b/fixtures/form.html\n"
                "+++ b/fixtures/form.html\n"
                "@@ -0,0 +1,1 @@\n"
                f"+key = '{gkey}'\n"
            )
            self.assertEqual(
                run_scan(["fixtures/form.html"], allowed_diff, allow_file=allow_path).returncode,
                0,
            )
            # Different secret type in the same file is still blocked
            other_type_diff = (
                "diff --git a/fixtures/form.html b/fixtures/form.html\n"
                "+++ b/fixtures/form.html\n"
                "@@ -0,0 +1,1 @@\n"
                f"+key = '{okey}'\n"
            )
            self.assertEqual(
                run_scan(["fixtures/form.html"], other_type_diff, allow_file=allow_path).returncode,
                1,
            )
            # Same Google key in a non-matching path is still blocked
            other_path_diff = (
                "diff --git a/src/app.py b/src/app.py\n"
                "+++ b/src/app.py\n"
                "@@ -0,0 +1,1 @@\n"
                f"+key = '{gkey}'\n"
            )
            self.assertEqual(
                run_scan(["src/app.py"], other_path_diff, allow_file=allow_path).returncode,
                1,
            )
        finally:
            os.unlink(allow_path)


class PreCommitHookInstallerTests(unittest.TestCase):
    def _git(self, repo, *args):
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_scratch_repo_hook_blocks_leak_allows_clean_and_chains_existing_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "scratch_repo"
            repo.mkdir()
            self._git(repo, "init", "-q", "-b", "main")
            self._git(repo, "config", "user.email", "t@example.com")
            self._git(repo, "config", "user.name", "t")

            # Install a pre-existing pre-commit hook that records every invocation.
            hooks_dir = repo / ".git" / "hooks"
            hooks_dir.mkdir(parents=True, exist_ok=True)
            marker_file = repo / "pre_existing_hook_ran.txt"
            pre_hook = hooks_dir / "pre-commit"
            pre_hook.write_text(
                f"#!/bin/bash\necho 'PRE_EXISTING_HOOK_OK'\necho ran >> '{marker_file}'\n"
            )
            pre_hook.chmod(0o755)

            # 1) Run installer once -> INSTALLED; run again -> UNCHANGED (idempotent).
            r1 = subprocess.run(["bash", str(INSTALLER), str(repo)], capture_output=True, text=True)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            self.assertIn("INSTALLED", r1.stdout)

            r2 = subprocess.run(["bash", str(INSTALLER), str(repo)], capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn("UNCHANGED", r2.stdout)

            # 2) Stage a synthetic Alpaca leak -> commit must be BLOCKED, existing hook still runs.
            fake_id = "PK" + "7F9K2M4N8Q" + "3R5T7V9X"
            (repo / "test_script.py").write_text(
                f"import os\nos.environ['APCA_API_KEY_ID'] = '{fake_id}'\n"
            )
            self._git(repo, "add", "test_script.py")
            c_fail = self._git(repo, "commit", "-m", "should block")
            self.assertNotEqual(c_fail.returncode, 0)
            combined = c_fail.stdout + c_fail.stderr
            self.assertIn("PRE_EXISTING_HOOK_OK", combined)
            self.assertIn("ALPACA_KEY_ID", combined)
            self.assertNotIn(fake_id, combined)
            self.assertTrue(marker_file.exists())

            # 3) Replace with clean env lookup -> commit must PASS and existing hook runs again.
            (repo / "test_script.py").write_text(
                "import os\nkey_id = os.environ.get('APCA_API_KEY_ID')\n"
            )
            self._git(repo, "add", "test_script.py")
            c_ok = self._git(repo, "commit", "-m", "clean commit")
            self.assertEqual(c_ok.returncode, 0, c_ok.stderr)
            self.assertIn("PRE_EXISTING_HOOK_OK", c_ok.stdout + c_ok.stderr)
            self.assertEqual(len(marker_file.read_text().splitlines()), 2)

    def test_installer_preserves_tracked_core_hookspath_without_dirtying_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "hookspath_repo"
            repo.mkdir()
            self._git(repo, "init", "-q", "-b", "main")
            self._git(repo, "config", "user.email", "t@example.com")
            self._git(repo, "config", "user.name", "t")

            gh_dir = repo / "scripts" / "git-hooks"
            gh_dir.mkdir(parents=True)
            tracked_hook = gh_dir / "pre-commit"
            tracked_hook.write_text("#!/bin/bash\necho 'TRACKED_HOOKSPATH_RAN'\n")
            tracked_hook.chmod(0o755)
            self._git(repo, "add", "scripts/git-hooks/pre-commit")
            self._git(repo, "commit", "-qm", "add tracked hook")
            self._git(repo, "config", "core.hooksPath", "scripts/git-hooks")

            r = subprocess.run(["bash", str(INSTALLER), str(repo)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            # Working tree must remain completely clean
            status = self._git(repo, "status", "--porcelain").stdout.strip()
            self.assertEqual(status, "")

            # Staged leak is blocked while tracked hook still executes
            fake_key = "sk-or-" + "v1-" + "9f2ab7c41d8e60b3aa719f2ab7c41d8e"
            (repo / "leak.py").write_text(f"KEY = '{fake_key}'\n")
            self._git(repo, "add", "leak.py")
            c_fail = self._git(repo, "commit", "-m", "leak")
            self.assertNotEqual(c_fail.returncode, 0)
            self.assertIn("TRACKED_HOOKSPATH_RAN", c_fail.stdout + c_fail.stderr)
            self.assertIn("OPENROUTER_KEY", c_fail.stdout + c_fail.stderr)
            self.assertNotIn(fake_key, c_fail.stdout + c_fail.stderr)


class PushRefusalAlertTests(unittest.TestCase):
    def test_dm_only_chat_check_and_alert_payload(self):
        from github_repo_push import notify

        self.assertTrue(notify.is_dm_chat("123456789"))
        self.assertFalse(notify.is_dm_chat("-100123456789"))
        self.assertFalse(notify.is_dm_chat("@public_channel"))
        self.assertFalse(notify.is_dm_chat(None))

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            # Group chat ID must be refused even if token is present
            with patch.dict(os.environ, {
                "GHRP_TELEGRAM_BOT_TOKEN": "dummy",
                "GHRP_TELEGRAM_CHAT_ID": "-100999888",
            }):
                with patch("github_repo_push.notify.send") as mock_send:
                    ok = notify.send_secret_alert("DemoRepo", "main", "BLOCKED: possibleALPACA", data_dir)
                    self.assertFalse(ok)
                    mock_send.assert_not_called()

            # Positive user DM chat ID sends alert
            with patch.dict(os.environ, {
                "GHRP_TELEGRAM_BOT_TOKEN": "dummy",
                "GHRP_TELEGRAM_CHAT_ID": "987654321",
            }):
                with patch("github_repo_push.notify.send", return_value=True) as mock_send:
                    ok = notify.send_secret_alert(
                        "Alpaca_Paper_Trader",
                        "main",
                        "BLOCKED: possible ALPACA_KEY_ID in test_script.py line 2 (commit f7b5464)",
                        data_dir,
                    )
                    self.assertTrue(ok)
                    mock_send.assert_called_once()
                    sent_text = mock_send.call_args[0][0]
                    self.assertIn("Alpaca_Paper_Trader (main)", sent_text)
                    self.assertIn("ALPACA_KEY_ID", sent_text)

    def test_syncer_secret_scan_refusal_triggers_dm_alert(self):
        from github_repo_push.git_ops import GitRepo
        from github_repo_push.registry import Registry
        from github_repo_push.syncer import Syncer

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo_dir = base / "SampleRepo"
            repo_dir.mkdir()
            subprocess.run(["git", "-C", str(repo_dir), "init", "-q", "-b", "main"], check=True)
            subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "t@e.com"], check=True)
            subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "t"], check=True)

            fake_id = "PK" + "7F9K2M4N8Q" + "3R5T7V9X"
            (repo_dir / "test_script.py").write_text(
                f"import os\nos.environ['APCA_API_KEY_ID'] = '{fake_id}'\n"
            )
            subprocess.run(["git", "-C", str(repo_dir), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(repo_dir), "commit", "-qm", "leak"], check=True)

            reg = Registry(base / "cfg")
            syncer = Syncer(reg, base / "data")
            with patch("github_repo_push.notify.send_secret_alert") as mock_alert:
                with self.assertRaises(RuntimeError) as ctx:
                    syncer._secret_scan(GitRepo(repo_dir), "main", repo_name="SampleRepo")
                self.assertIn("ALPACA_KEY_ID", str(ctx.exception))
                self.assertNotIn(fake_id, str(ctx.exception))
                mock_alert.assert_called_once()
                args = mock_alert.call_args[0]
                self.assertEqual(args[0], "SampleRepo")
                self.assertEqual(args[1], "main")
                self.assertIn("ALPACA_KEY_ID", args[2])
                self.assertNotIn(fake_id, args[2])


if __name__ == "__main__":
    unittest.main()

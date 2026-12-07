"""The stricter secret scan for repos whose GitHub copy is public
(SECRETSCAN_STRICT=1, card t_fa6610dd). On top of the normal key checks it
blocks personal data and data/document files.

Every personal-data value here is synthetic and assembled at runtime, so this
file (in a public repo that gets the stricter scan itself) never trips it.
"""

import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "secret_scan.sh"


def tw_id(letter: str, eight_digits: str) -> str:
    """A synthetic Taiwan ID with a valid check digit."""
    order = "ABCDEFGHJKLMNPQRSTUVXYWZIO"
    code = order.index(letter) + 10
    total = code // 10 + (code % 10) * 9 + sum(int(d) * (8 - i) for i, d in enumerate(eight_digits))
    return f"{letter}{eight_digits}{(10 - total % 10) % 10}"


def luhn_complete(fifteen: str) -> str:
    for last in "0123456789":
        digits = [int(c) for c in fifteen + last][::-1]
        total = sum(d if i % 2 == 0 else (d * 2 - 9 if d * 2 > 9 else d * 2) for i, d in enumerate(digits))
        if total % 10 == 0:
            return fifteen + last
    raise AssertionError("unreachable")


def scan(lines, staged=(), strict=True, allow_file=None):
    body = "".join(f"+{ln}\n" for ln in lines)
    diff = f"diff --git a/x.py b/x.py\n+++ b/x.py\n@@ -0,0 +1,{len(lines)} @@\n{body}" if lines else ""
    env = {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", "SECRETSCAN_FORMAT": "tsv",
           "STAGED_FILES": "\n".join(staged), "SECRETSCAN_STRICT": "1" if strict else "0"}
    if allow_file:
        env["SECRETSCAN_ALLOW_FILE"] = str(allow_file)
    with tempfile.TemporaryDirectory() as tmp:
        done = subprocess.run(["bash", str(SCRIPT), "printf", "%s", diff], env=env, cwd=tmp,
                              capture_output=True, text=True)
    rows = [r.split("\t") for r in done.stdout.splitlines() if r.strip()]
    return done.returncode, rows


EMAIL = "sam.rivera" + "@" + "fastmail.com"
PHONE = "09" + "28 361 554"
PHONE_INTL = "+886" + " 928-361-554"
CARD = luhn_complete("4539" + "14880343646")
CARD_SPACED = " ".join(CARD[i:i + 4] for i in range(0, 16, 4))
TW_ID = tw_id("F", "22839104")
DESKTOP_PATH = "/Users/" + "sam/" + "Desktop/2025 Tax/return.pdf"
HOME_DOCS = "~/" + "Documents/bank/statement"


class StrictContentTests(unittest.TestCase):
    def test_personal_data_is_blocked_only_by_the_strict_scan(self):
        cases = {
            "EMAIL_ADDRESS": f'OWNER = "{EMAIL}"',
            "PHONE_NUMBER": f'CALL = "{PHONE}"',
            "TW_NATIONAL_ID": f'ID = "{TW_ID}"',
            "CARD_NUMBER": f'PAY = "{CARD_SPACED}"',
            "PRIVATE_FOLDER_PATH": f'SRC = "{DESKTOP_PATH}"',
        }
        for kind, line in cases.items():
            with self.subTest(kind=kind):
                rc, rows = scan([line])
                self.assertEqual(rc, 1)
                self.assertEqual([r[0] for r in rows], [kind])
                self.assertEqual(rows[0][2:], ["x.py", "1"])          # where, never the value
                self.assertEqual(scan([line], strict=False), (0, []))

    def test_international_phone_and_home_shortcut_path(self):
        rc, rows = scan([f'A = "{PHONE_INTL}"', f'B = "cp {HOME_DOCS} ."'])
        self.assertEqual(rc, 1)
        self.assertEqual(sorted(r[0] for r in rows), ["PHONE_NUMBER", "PRIVATE_FOLDER_PATH"])

    def test_no_value_is_ever_printed(self):
        lines = [f'A = "{EMAIL}"', f'B = "{TW_ID}"', f'C = "{CARD}"', f'D = "{PHONE}"']
        body = "".join(f"+{ln}\n" for ln in lines)
        diff = f"diff --git a/x.py b/x.py\n+++ b/x.py\n@@ -0,0 +1,4 @@\n{body}"
        done = subprocess.run(["bash", str(SCRIPT), "printf", "%s", diff], capture_output=True, text=True,
                              env={"PATH": "/usr/bin:/bin", "SECRETSCAN_STRICT": "1"})
        self.assertEqual(done.returncode, 1)
        for value in (EMAIL, TW_ID, CARD, PHONE):
            self.assertNotIn(value, done.stdout + done.stderr)

    def test_everyday_text_that_looks_close_is_not_blocked(self):
        sample_id = "A" + "123456789"                 # the well-known sample ID
        bad_check = TW_ID[:-1] + str((int(TW_ID[-1]) + 1) % 10)
        lines = [
            'git config user.email "t@' + 'example.com"',
            'AUTHOR = "Panbear1983@' + 'users.noreply.github.com"',
            'REMOTE = "git@' + 'github.com:Panbear1983/x.git"',
            'ICON = "logo@' + '2x.png"',
            "    @pytest.fixture",
            "+@pytest.mark.parametrize",                 # a decorator inside a stored .diff
            f'SAMPLE = "{sample_id}"',
            f'NOT_AN_ID = "{bad_check}"',
            'FAKE = "09' + '12345678"',
            f'NOT_A_CARD = "{CARD[:-1]}{(int(CARD[-1]) + 1) % 10}"',
            'TEST_CARD = "4111' + ' 1111 1111 1111"',
            'REPO = "/Users/' + 'sam/GitHub/Github_Repo_Push"',
            "never touch ~/" + "Desktop",
            'DOC = "/Users/' + 'you/Desktop/demo"',
        ]
        self.assertEqual(scan(lines), (0, []))

    def test_normal_key_checks_still_apply_in_strict_mode(self):
        key = "sk-or-" + "v1-" + "a1b2c3d4e5f6a7b8c9d0e1f2"
        rc, rows = scan([f'OPENROUTER_API_KEY = "{key}"'])
        self.assertEqual(rc, 1)
        self.assertEqual(rows[0][0], "OPENROUTER_KEY")


class StrictFilenameTests(unittest.TestCase):
    DATA_FILES = ("data/statement.csv", "Budget.XLSX", "export.numbers", "notes.db", "cache.sqlite3",
                  "bank.ofx", "scan/Report.PDF", "letter.docx", "inbox.mbox", "friends.vcf", "cal.ics",
                  ".netrc", ".npmrc", ".pypirc", ".zsh_history", "cookies.txt", "token.json", "secrets.yaml")

    def test_data_and_document_files_are_blocked_only_by_the_strict_scan(self):
        for name in self.DATA_FILES:
            with self.subTest(name=name):
                rc, rows = scan([], staged=[name])
                self.assertEqual(rc, 1)
                self.assertEqual(rows, [["BLOCKED_FILE", "-", name, "-"]])
                self.assertEqual(scan([], staged=[name], strict=False), (0, []))

    def test_code_docs_and_pictures_pass(self):
        for name in ("src/app.py", "README.md", "config/repos.yaml", "docs/screenshots/card.svg",
                     "docs/img/flow.png", "package.json", "tests/data/profile_readme_golden.md"):
            with self.subTest(name=name):
                self.assertEqual(scan([], staged=[name]), (0, []))

    def test_allow_file_rule_lifts_a_strict_file_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            allow = Path(tmp) / ".secretscan-allow"
            allow.write_text("# demo data meant to be public\nBLOCKED_FILE ^examples/.*\\.csv$\n")
            self.assertEqual(scan([], staged=["examples/demo.csv"], allow_file=allow), (0, []))
            rc, _ = scan([], staged=["data/real.csv"], allow_file=allow)
            self.assertEqual(rc, 1)
            rc, _ = scan([], staged=["examples/.env"], allow_file=allow)   # never liftable
            self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()

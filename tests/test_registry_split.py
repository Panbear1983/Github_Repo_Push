"""The registry in two files (card t_f00beeb9): the tracked, public
config/repos.yaml carries no private repo and no Mac path; the git-ignored
config/repos.local.yaml carries private repos and local overrides.

Also checks the files actually shipped in this repo, so a private name or a
/Users path cannot slip back into the public config unnoticed.
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from github_repo_push import allowlist as allowlist_mod
from github_repo_push.models import RepoConfig
from github_repo_push.registry import Registry

REPO_ROOT = Path(__file__).resolve().parents[1]


def entry(name, **kw):
    data = {"name": name, "remote": f"Panbear1983/{name}", "visibility": "public"}
    data.update(kw)
    return data


class RegistrySplitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.base = root / "GitHub"
        self.config = root / "config"
        self.config.mkdir()
        self.env = mock.patch.dict(os.environ, {"GHRP_REPOS_BASE": str(self.base)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def write(self, filename, repos):
        (self.config / filename).write_text(yaml.dump({"repos": repos}))

    def read(self, filename):
        path = self.config / filename
        return (yaml.safe_load(path.read_text()) or {}).get("repos", []) if path.exists() else None

    def load(self):
        registry = Registry(self.config)
        registry.load()
        return registry

    def test_missing_local_path_means_the_folder_in_github(self):
        self.write("repos.yaml", [entry("Open_Tool")])
        repo = self.load().get_repo("Open_Tool")
        self.assertEqual(repo.local_path, str(self.base / "Open_Tool"))

    def test_both_files_are_read_and_local_overrides_only_its_keys(self):
        self.write("repos.yaml", [entry("Open_Tool", profile_description="Public text")])
        self.write("repos.local.yaml", [
            {"name": "Open_Tool", "local_path": "/elsewhere/Open Tool"},
            entry("Secret_Tool", visibility="private"),
        ])
        registry = self.load()
        self.assertEqual([r.name for r in registry.repos], ["Open_Tool", "Secret_Tool"])
        open_tool = registry.get_repo("Open_Tool")
        self.assertEqual(open_tool.local_path, "/elsewhere/Open Tool")
        self.assertEqual(open_tool.profile_description, "Public text")
        self.assertEqual(registry.source_of("Open_Tool"), "tracked")
        self.assertEqual(registry.source_of("Secret_Tool"), "local")
        self.assertEqual(registry.get_repo("Secret_Tool").local_path, str(self.base / "Secret_Tool"))

    def test_a_new_repo_is_saved_to_the_local_file_never_the_public_one(self):
        self.write("repos.yaml", [entry("Open_Tool")])
        registry = self.load()
        registry.add_repo(RepoConfig(name="Brand_New", local_path=str(self.base / "Brand_New"),
                                     remote="Panbear1983/Brand_New", visibility="private"))
        self.assertEqual([r["name"] for r in self.read("repos.yaml")], ["Open_Tool"])
        local = self.read("repos.local.yaml")
        self.assertEqual([r["name"] for r in local], ["Brand_New"])
        self.assertNotIn("local_path", local[0])  # the default path is not written out
        self.assertEqual(self.load().get_repo("Brand_New").local_path, str(self.base / "Brand_New"))

    def test_saving_never_writes_a_path_into_the_public_file(self):
        # A tracked entry that still carries a path (e.g. hand-edited) has it moved to the local file.
        self.write("repos.yaml", [entry("Open_Tool", local_path="/Users/someone/Projects/Open Tool"),
                                  entry("Plain_Tool", local_path=str(self.base / "Plain_Tool"))])
        registry = self.load()
        registry.save_repos()
        public_text = (self.config / "repos.yaml").read_text()
        self.assertNotIn("/Users/", public_text)
        self.assertNotIn("local_path", public_text)
        self.assertEqual(self.read("repos.local.yaml"),
                         [{"name": "Open_Tool", "local_path": "/Users/someone/Projects/Open Tool"}])
        again = self.load()
        self.assertEqual(again.get_repo("Open_Tool").local_path, "/Users/someone/Projects/Open Tool")
        self.assertEqual(again.get_repo("Plain_Tool").local_path, str(self.base / "Plain_Tool"))

    def test_a_local_override_stays_local_after_a_save(self):
        self.write("repos.yaml", [entry("Open_Tool", enabled=True)])
        self.write("repos.local.yaml", [{"name": "Open_Tool", "enabled": False}])
        registry = self.load()
        self.assertFalse(registry.get_repo("Open_Tool").enabled)
        updated = registry.get_repo("Open_Tool").model_copy(update={"profile_description": "New text"})
        registry.add_repo(updated)
        public = self.read("repos.yaml")[0]
        self.assertTrue(public["enabled"])                       # the public file keeps its own value
        self.assertEqual(public["profile_description"], "New text")
        self.assertEqual(self.read("repos.local.yaml"), [{"name": "Open_Tool", "enabled": False}])
        self.assertFalse(self.load().get_repo("Open_Tool").enabled)

    def test_remove_a_local_repo(self):
        self.write("repos.yaml", [entry("Open_Tool")])
        self.write("repos.local.yaml", [entry("Gone_Tool", visibility="private")])
        registry = self.load()
        self.assertTrue(registry.remove_repo("Gone_Tool"))
        self.assertEqual(self.read("repos.local.yaml"), [])
        self.assertEqual([r.name for r in self.load().repos], ["Open_Tool"])

    def test_no_local_file_is_fine(self):
        self.write("repos.yaml", [entry("Open_Tool")])
        registry = self.load()
        self.assertFalse(registry.has_local_file)
        self.assertEqual([r.name for r in registry.repos], ["Open_Tool"])


class AllowlistLocalFileTests(unittest.TestCase):
    def test_both_allowlist_files_are_read_with_the_same_parser(self):
        with tempfile.TemporaryDirectory() as d:
            main = Path(d) / "loop_allowlist.txt"
            main.write_text("Open_Tool public\n")
            (Path(d) / "loop_allowlist.local.txt").write_text("# private ones\nSecret_Tool\nbad line here\n")
            allow = allowlist_mod.load(main)
        self.assertEqual(allow.entries, {"Open_Tool": True, "Secret_Tool": False})
        self.assertEqual(allow.files_read, ["loop_allowlist.txt", "loop_allowlist.local.txt"])
        self.assertEqual(len(allow.problems), 1)
        self.assertIn("loop_allowlist.local.txt line 3", allow.problems[0])

    def test_only_the_local_file_still_counts(self):
        with tempfile.TemporaryDirectory() as d:
            main = Path(d) / "loop_allowlist.txt"
            (Path(d) / "loop_allowlist.local.txt").write_text("Secret_Tool\n")
            allow = allowlist_mod.load(main)
        self.assertTrue(allow.exists)
        self.assertIn("Secret_Tool", allow)


class ShippedConfigTests(unittest.TestCase):
    """What this public repo actually carries in config/."""

    def test_public_registry_has_no_paths_and_only_public_repos(self):
        text = (REPO_ROOT / "config" / "repos.yaml").read_text(encoding="utf-8")
        self.assertNotIn("/Users/", text)
        self.assertNotIn("local_path", text)
        self.assertNotIn("auto-registered", text)
        repos = yaml.safe_load(text)["repos"]
        self.assertTrue(repos)
        self.assertEqual([r["name"] for r in repos if r.get("visibility") != "public"], [])

    def test_public_allowlist_names_only_public_repos(self):
        allow = allowlist_mod.Allowlist(path=REPO_ROOT / "config" / "loop_allowlist.txt")
        allowlist_mod._read_into(allow, allow.path)
        self.assertTrue(allow.entries)
        self.assertEqual([n for n in allow.names() if not allow.marked_public(n)], [])
        self.assertEqual(allow.problems, [])

    def test_local_files_are_git_ignored(self):
        if not (REPO_ROOT / ".git").exists():
            self.skipTest("not a git checkout")
        for rel in ("config/repos.local.yaml", "config/loop_allowlist.local.txt"):
            result = subprocess.run(["git", "check-ignore", "-q", rel], cwd=REPO_ROOT)
            self.assertEqual(result.returncode, 0, f"{rel} is not git-ignored")


if __name__ == "__main__":
    unittest.main()

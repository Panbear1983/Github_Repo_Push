"""D. Profile page: regenerated when a repo is added (or its description or
visibility changes), pushed through the guarded path, byte-stable otherwise."""

import unittest

import yaml

from _loop_fakes import FakeClock, FakeGitHub, Workspace, git
from github_repo_push import profile_sync, screenshots
from github_repo_push.loop import Loop
from github_repo_push.models import RepoConfig
from github_repo_push.profile_readme import generate_profile_readme
from github_repo_push.registry import Registry
from github_repo_push.syncer import Syncer

INTRO = "# Peter\n\nHand-written intro."


class ProfileLoopTests(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace.create()
        self.clock = FakeClock()
        registry = Registry(self.ws.config_dir)
        registry.load()
        self.live0 = generate_profile_readme(registry.profile_config, manual_section=INTRO)
        self.profile_local = self.ws.make_repo("Panbear1983", files={"README.md": self.live0}, visibility="public")
        self.gh = FakeGitHub(origins=self.ws.origins)

    def tearDown(self):
        self.ws.cleanup()

    def run_loop(self, dry_run=False):
        registry = Registry(self.ws.config_dir)
        registry.load()
        syncer = Syncer(registry, self.ws.data_dir)
        syncer.github_api = self.gh
        return Loop(registry, syncer, self.ws.data_dir, self.ws.reports_dir, self.ws.base,
                    now=self.clock, scan=lambda _r: [], dry_run=dry_run).run()

    def live(self):
        return self.gh.get_readme("Panbear1983")

    def register(self, name, visibility, description="Makes cool things."):
        self.ws.make_repo(name, register=False)          # file:// origin stands in for GitHub
        data = yaml.safe_load((self.ws.config_dir / "repos.yaml").read_text())
        data["repos"].append({"name": name, "local_path": str(self.ws.base / name),
                              "remote": f"Panbear1983/{name}", "visibility": visibility,
                              "profile_section": "Applied Automation", "profile_description": description})
        (self.ws.config_dir / "repos.yaml").write_text(yaml.dump(data))

    def test_profile_readme_regenerated_on_add(self):
        result = self.run_loop()                          # first pass: baseline only
        self.assertIn("first pass", " ".join(result.notes))
        self.assertEqual(self.live(), self.live0)

        self.register("Cool_Tool", "public")
        result = self.run_loop()
        after = self.live()
        new_line = "- [Cool Tool](https://github.com/Panbear1983/Cool_Tool) — Makes cool things."
        self.assertIn(new_line, after)
        # everything else byte-identical: exactly one line was added
        self.assertEqual(after.replace(new_line + "\n", ""), self.live0)
        self.assertIn("Profile page: updated and pushed", " ".join(result.notes))
        # config remembers it, the local copy was fast-forwarded, the hand intro survived
        profile_yaml = (self.ws.config_dir / "profile_readme.yaml").read_text()
        self.assertIn("Cool_Tool", profile_yaml)
        self.assertEqual((self.profile_local / "README.md").read_text(), after)
        self.assertIn("Hand-written intro.", after)

        head = self.ws.origin_head("Panbear1983")
        self.run_loop()                                   # nothing changed: page untouched
        self.assertEqual(self.ws.origin_head("Panbear1983"), head)

    def test_private_repo_never_appears(self):
        self.run_loop()
        head = self.ws.origin_head("Panbear1983")
        self.register("Secret_Project", "private", description="Hidden thing.")
        self.run_loop()
        self.assertEqual(self.ws.origin_head("Panbear1983"), head)
        self.assertNotIn("Secret_Project", self.live())

    def test_hand_edits_on_the_live_page_survive_an_add(self):
        self.run_loop()
        edited = self.live0.replace("## Credentials", "A line Peter typed on github.com.\n\n## Credentials")
        (self.profile_local / "README.md").write_text(edited)
        git(self.profile_local, "commit", "-qam", "hand edit", "--no-verify")
        git(self.profile_local, "push", "-q", "origin", "main")

        self.register("Another_Tool", "public")
        self.run_loop()
        after = self.live()
        self.assertIn("A line Peter typed on github.com.", after)
        self.assertIn("[Another Tool](https://github.com/Panbear1983/Another_Tool)", after)
        # inserted inside its section, right after the existing entry
        lines = after.split("\n")
        existing = next(i for i, ln in enumerate(lines) if "Existing_Tool" in ln)
        self.assertIn("Another_Tool", lines[existing + 1])

    def test_turning_private_takes_it_off_the_page(self):
        self.register("Was_Public", "public")
        self.run_loop()                                   # baseline includes it as public
        data = yaml.safe_load((self.ws.config_dir / "profile_readme.yaml").read_text())
        data["sections"][0]["repos"].append({"name": "Was_Public", "featured": False, "description": "Old."})
        (self.ws.config_dir / "profile_readme.yaml").write_text(yaml.dump(data))
        regs = yaml.safe_load((self.ws.config_dir / "repos.yaml").read_text())
        for r in regs["repos"]:
            if r["name"] == "Was_Public":
                r["visibility"] = "private"
        (self.ws.config_dir / "repos.yaml").write_text(yaml.dump(regs))
        self.run_loop()
        self.assertNotIn("Was_Public", self.live())

    def test_profile_repo_never_gets_readme_blocks(self):
        self.run_loop()
        text = (self.profile_local / "README.md").read_text()
        self.assertNotIn(screenshots.BLOCK_START, text)
        self.assertEqual(text, self.live0)

    def test_dry_run_publishes_nothing(self):
        self.run_loop()
        head = self.ws.origin_head("Panbear1983")
        self.register("Dry_Tool", "public")
        result = self.run_loop(dry_run=True)
        self.assertIn("would update and push", " ".join(result.notes))
        self.assertEqual(self.ws.origin_head("Panbear1983"), head)
        self.assertNotIn("Dry_Tool", (self.ws.config_dir / "profile_readme.yaml").read_text())


class PlanUnitTests(unittest.TestCase):
    def test_auto_registered_public_repo_is_planned_onto_the_page(self):
        ws = Workspace.create()
        try:
            registry = Registry(ws.config_dir)
            registry.load()
            old = profile_sync.registry_snapshot(registry)
            live = generate_profile_readme(registry.profile_config, manual_section=INTRO)
            registry.repos.append(RepoConfig(name="Gem", local_path="/x", remote="Panbear1983/Gem",
                                             visibility="public", profile_section="Applied Automation",
                                             profile_description="Shows token status.",
                                             tags=["auto-registered"]))
            content, notes, _ = profile_sync.plan(registry, old, live)
            self.assertIn("- [Gem](https://github.com/Panbear1983/Gem) — Shows token status.", content)
            self.assertIn("added Gem", notes)
        finally:
            ws.cleanup()


if __name__ == "__main__":
    unittest.main()

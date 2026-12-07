"""Shared fakes for the loop tests: real git repos with file:// origins (the
"fake GitHub" remote), a fake gh API, a fake clock and a fake secret scan."""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import yaml

# Never let a test wake the real Jarvis: the loop's default wake command is
# replaced by a no-op for every test module that uses these fakes.
os.environ["GHRP_LOOP_WAKE_CMD"] = "/usr/bin/true"


def git(cwd, *args, check=True):
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr}")
    return result.stdout.strip()


class FakeClock:
    def __init__(self, start: Optional[datetime] = None):
        self.t = start or datetime(2026, 12, 4, 10, 0, 0).astimezone()

    def __call__(self) -> datetime:
        return self.t

    def advance(self, **kw):
        self.t = self.t + timedelta(**kw)


@dataclass
class FakeRemote:
    name: str
    is_private: bool = True


class FakeGitHub:
    """Stands in for GitHubAPI: knows which repos 'exist' and their visibility;
    records creations; never touches the network."""

    def __init__(self, owner="Panbear1983", repos: Optional[dict] = None, readme: Optional[str] = None,
                 origins: Optional[Path] = None):
        self.owner = owner
        self.repos = dict(repos or {})  # name -> is_private
        self.created: list[tuple[str, str]] = []
        self.readme = readme
        self.origins = origins  # serve get_readme / clone_repo from these bare repos

    def clone_repo(self, name, target):
        if not self.origins:
            return False
        r = subprocess.run(["git", "clone", "-q", f"file://{self.origins / (name + '.git')}", str(target)],
                           capture_output=True, text=True)
        return r.returncode == 0

    def get_repo(self, name):
        if name not in self.repos:
            return None
        return FakeRemote(name, self.repos[name])

    def repo_exists(self, name):
        return name in self.repos

    def create_repo(self, config, source_path=None):
        """Like `gh repo create --source --remote origin`, but the new 'GitHub
        repo' is a local bare repo, so no test ever reaches the real account."""
        self.created.append((config.repo_name, config.visibility))
        self.repos[config.repo_name] = config.visibility != "public"
        if not self.origins or source_path is None:
            raise RuntimeError("fake gh: nowhere to create the repo")
        bare = self.origins / f"{config.repo_name}.git"
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
        subprocess.run(["git", "remote", "add", "origin", f"file://{bare}"], cwd=source_path, check=True)

    def list_repos(self, limit=200):
        return []

    def get_readme(self, name):
        if self.readme is not None or not self.origins:
            return self.readme
        r = subprocess.run(["git", "--git-dir", str(self.origins / f"{name}.git"), "show", "HEAD:README.md"],
                           capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None


def set_mtime(path: Path, when: datetime):
    ts = when.timestamp()
    os.utime(path, (ts, ts))


@dataclass
class Workspace:
    """A temp ~/GitHub with a ghrp config dir, data dir and reports dir."""

    tmp: tempfile.TemporaryDirectory
    base: Path
    config_dir: Path
    data_dir: Path
    reports_dir: Path
    origins: Path
    repos: list = field(default_factory=list)

    @classmethod
    def create(cls, push_rules: Optional[dict] = None):
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name).resolve()
        ws = cls(tmp, root / "GitHub", root / "config", root / "data", root / "reports", root / "origins")
        for d in (ws.base, ws.config_dir, ws.data_dir, ws.reports_dir, ws.origins):
            d.mkdir()
        (ws.config_dir / "repos.yaml").write_text(yaml.dump({"repos": []}))
        rules = {"defaults": {"owner": "Panbear1983", "ignore_patterns": ["*.log", ".env", "__pycache__/"]}}
        if push_rules:
            rules["defaults"].update(push_rules)
        (ws.config_dir / "push_rules.yaml").write_text(yaml.dump(rules))
        (ws.config_dir / "profile_readme.yaml").write_text(yaml.dump({
            "owner": "Panbear1983", "profile_repo": "Panbear1983",
            "sections": [{"name": "Applied Automation", "order": 1, "level": 2, "repos": [
                {"name": "Existing_Tool", "featured": True, "description": "A tool that already exists."}]}],
        }))
        return ws

    def make_repo(self, name: str, files: Optional[dict] = None, origin: bool = True,
                  register: bool = True, visibility: str = "private", branch: str = "main",
                  listed: Optional[bool] = None) -> Path:
        """A real git repo under the temp ~/GitHub. `listed` (default: same as
        `register`) also names it in config/loop_allowlist.txt, the only repos
        the loop touches."""
        work = self.base / name
        work.mkdir()
        git(work, "init", "-qb", branch)
        git(work, "config", "user.name", "T")
        git(work, "config", "user.email", "t@example.com")
        for rel, text in (files or {"app.py": "print('hi')\n", "README.md": f"# {name}\n\nHand-written.\n"}).items():
            p = work / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        git(work, "add", "-A")
        git(work, "commit", "-qm", "init", "--no-verify")
        if origin:
            bare = self.origins / f"{name}.git"
            subprocess.run(["git", "init", "-q", "--bare", "-b", branch, str(bare)], check=True)
            git(work, "remote", "add", "origin", f"file://{bare}")
            git(work, "push", "-q", "-u", "origin", branch)
        if register:
            data = yaml.safe_load((self.config_dir / "repos.yaml").read_text()) or {"repos": []}
            data["repos"].append({
                "name": name, "local_path": str(work), "remote": f"Panbear1983/{name}",
                "default_branch": branch, "push_branch": branch, "visibility": visibility,
            })
            (self.config_dir / "repos.yaml").write_text(yaml.dump(data))
        if (register if listed is None else listed):
            self.allow(name)
        return work

    def allow(self, name: str, public: bool = False) -> None:
        """Add a line to the loop's allowlist file."""
        path = self.config_dir / "loop_allowlist.txt"
        old = path.read_text() if path.exists() else ""
        path.write_text(old + name + (" public" if public else "") + "\n")

    def origin_head(self, name: str, branch: str = "main") -> str:
        return git(self.origins / f"{name}.git", "rev-parse", branch, check=False)

    def cleanup(self):
        self.tmp.cleanup()

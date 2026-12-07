"""Auto-register: every real project under ~/GitHub ends up in the registry.

NOT USED BY `ghrp loop` since 2026-12-07 (card t_fa6610dd): the loop now
touches only the repos named in config/loop_allowlist.txt and never registers
anything on its own. Kept as a library for a deliberate, person-run step.

Each loop pass looks at the folders directly under the base directory and adds
any git repo the registry doesn't know yet. Rules (card t_58047b9c, A):

- skipped: `_archive`, worktree copies (`*-wt`, `.worktrees`, linked worktrees
  whose `.git` is a file), folders that are not git repos (with or without
  spaces in the name), repos with no commits, a detached HEAD, and clones of
  somebody else's GitHub repo;
- new entries are PRIVATE unless GitHub already shows that exact repo as
  public — the registry records what GitHub has, it never makes anything public;
- existing entries are never edited (their public/private setting stays as is);
- the one-line description is generic (built from file types, not file
  contents) for private and sensitive repos, because repos.yaml itself is
  published in this public repo; a repo that is already public on GitHub uses
  its own README's first line, which is public anyway.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from github_repo_push import sensitive
from github_repo_push.git_ops import GitRepo
from github_repo_push.models import RepoConfig
from github_repo_push.readme_gen import find_readme, infer_description, readme_description

AUTO_TAG = "auto-registered"
_GITHUB_URL = re.compile(r"github\.com[:/]+([^/]+)/([^/]+?)(?:\.git)?/?$")


@dataclass
class Skipped:
    folder: str
    reason: str


@dataclass
class RegisterResult:
    added: list[RepoConfig] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)


def github_safe_name(folder: str) -> str:
    """A GitHub-legal repo name for a folder ("OSHA 30 Cert." -> "OSHA-30-Cert")."""
    name = re.sub(r"\s+", "-", folder.strip())
    name = re.sub(r"[^A-Za-z0-9._-]", "", name)
    name = re.sub(r"-{2,}", "-", name)
    return name.strip("-._")


def parse_github_remote(url: Optional[str]) -> Optional[tuple[str, str]]:
    if not url:
        return None
    match = _GITHUB_URL.search(url.strip())
    return (match.group(1), match.group(2)) if match else None


def _skip_reason(item: Path) -> Optional[str]:
    name = item.name
    if name.startswith("."):
        return "hidden folder"
    if name.startswith("_archive"):
        return "archive"
    if name.endswith("-wt") or name == ".worktrees":
        return "worktree copies"
    git_marker = item / ".git"
    if not git_marker.exists():
        return "not a git repo"
    if git_marker.is_file():
        return "linked worktree of another repo"
    return None


def find_candidates(base: Path) -> tuple[list[Path], list[Skipped]]:
    """Git repos directly under `base` that could be registered."""
    found: list[Path] = []
    skipped: list[Skipped] = []
    if not base.is_dir():
        return found, skipped
    for item in sorted(base.iterdir(), key=lambda p: p.name.lower()):
        if not item.is_dir():
            continue
        reason = _skip_reason(item)
        if reason:
            if reason != "hidden folder":
                skipped.append(Skipped(item.name, reason))
            continue
        if GitRepo(item).get_commit_hash("HEAD") is None:
            skipped.append(Skipped(item.name, "no commits yet"))
            continue
        found.append(item)
    return found, skipped


def _description(path: Path, repo_name: str, public: bool, is_sensitive: bool) -> str:
    if public and not is_sensitive:
        readme = find_readme(path)
        if readme is not None:
            line = readme_description(readme.read_text(encoding="utf-8", errors="replace"), repo_name)
            if line:
                line = re.sub(r"\s+", " ", line).strip()
                return line if len(line) <= 160 else line[:157].rstrip() + "..."
    return infer_description(path, repo_name)


def _profile_section(registry, repo_name: str) -> Optional[str]:
    sections = [s.name for s in (registry.profile_config.sections if registry.profile_config else [])]
    guess = registry._infer_profile_section(repo_name)
    if guess in sections:
        return guess
    return "Applied Automation" if "Applied Automation" in sections else (sections[-1] if sections else None)


def auto_register(registry, base: Path, github_api=None, owner: str = "Panbear1983",
                  dry_run: bool = False) -> RegisterResult:
    """Add every unregistered repo under `base` to the registry (saved unless dry_run)."""
    result = RegisterResult()
    candidates, result.skipped = find_candidates(base)

    known_paths = {Path(c.local_path).expanduser().resolve() for c in registry.repos}
    known_names = {c.name.lower() for c in registry.repos}
    known_remotes = {c.repo_name.lower() for c in registry.repos}

    for path in candidates:
        if path.resolve() in known_paths:
            continue
        git_repo = GitRepo(path)
        branch = git_repo.run(["branch", "--show-current"], check=False).stdout.strip()
        if not branch:
            result.skipped.append(Skipped(path.name, "detached HEAD (no branch checked out)"))
            continue

        origin = git_repo.get_remote_url("origin")
        parsed = parse_github_remote(origin)
        if origin and not parsed:
            result.skipped.append(Skipped(path.name, "origin is not on GitHub"))
            continue
        if parsed and parsed[0].lower() != owner.lower():
            result.skipped.append(Skipped(path.name, f"a clone of {parsed[0]}'s repo, not yours"))
            continue
        repo_name = parsed[1] if parsed else github_safe_name(path.name)
        if not repo_name:
            result.skipped.append(Skipped(path.name, "no usable GitHub name"))
            continue
        name = path.name if github_safe_name(path.name) == path.name else repo_name
        if name.lower() in known_names or repo_name.lower() in known_remotes:
            result.skipped.append(Skipped(path.name, f"name {repo_name} already used by another registry entry"))
            continue

        public = False
        if github_api is not None:
            try:
                remote = github_api.get_repo(repo_name)
            except Exception:  # noqa: BLE001 - unknown means private
                remote = None
            public = bool(remote is not None and not remote.is_private)
        is_sensitive = sensitive.is_sensitive_name([name, repo_name, path.name], registry.push_rules)

        config = RepoConfig(
            name=name,
            local_path=str(path),
            remote=f"{owner}/{repo_name}",
            default_branch=branch,
            push_branch=branch,
            visibility="public" if public else "private",
            profile_section=_profile_section(registry, repo_name) if public and not is_sensitive else None,
            profile_featured=False,
            profile_description=_description(path, repo_name, public, is_sensitive),
            tags=[AUTO_TAG],
        )
        result.added.append(config)
        known_paths.add(path.resolve())
        known_names.add(name.lower())
        known_remotes.add(repo_name.lower())
        if not dry_run:
            registry.add_repo(config)
    return result

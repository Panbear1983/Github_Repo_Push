"""Keep the GitHub profile page (Panbear1983/Panbear1983) in step with the registry.

Card t_58047b9c, D: when a repo is added, or a registered repo's description
or visibility changes, the profile page is regenerated from config and pushed
through the guarded path (secret scan before push). Otherwise it is left
byte-for-byte alone.

- Public repos are listed with links; private repos are never listed (no
  config asks for private names), and a repo that turns private in the
  registry is taken off the page.
- If the live page still matches what the config generates, it is regenerated
  in full. If someone hand-edited the live page since (it differs from the
  config's output), only the affected bullet lines are inserted, changed or
  removed, so the hand edits survive.
- The first pass only records what the registry looks like; it publishes
  nothing.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Optional

from github_repo_push.git_ops import GitRepo
from github_repo_push.models import ProfileRepoConfig, ProfileSectionConfig
from github_repo_push.profile_readme import (
    extract_manual_section,
    generate_profile_readme,
    render_entry,
)


def registry_snapshot(registry) -> dict:
    """What the profile page depends on, per GitHub repo name."""
    snap = {}
    for config in registry.repos:
        if not config.enabled:
            continue
        public = config.visibility == "public"
        snap[config.repo_name] = {
            "visibility": config.visibility,
            "description": (config.profile_description or "") if public else "",
            "section": (config.profile_section or "") if public else "",
        }
    return snap


def diff_snapshots(old: dict, new: dict) -> tuple[list[str], list[str], list[str]]:
    """(now public & new to the page, public with a changed description, gone private or removed)."""
    added, changed, removed = [], [], []
    for name, now in new.items():
        before = old.get(name)
        if now["visibility"] == "public":
            if before is None or before["visibility"] != "public":
                added.append(name)
            elif before["description"] != now["description"]:
                changed.append(name)
        elif before is not None and before["visibility"] == "public":
            removed.append(name)
    for name, before in old.items():
        if name not in new and before["visibility"] == "public":
            removed.append(name)
    return sorted(added), sorted(changed), sorted(removed)


def _entries_for(profile_config, repo_name: str) -> list[ProfileRepoConfig]:
    return [r for s in profile_config.sections for r in s.repos if r.name == repo_name]


def apply_to_config(profile_config, registry, added, changed, removed) -> list[str]:
    """Edit the profile config in place. Returns a plain list of what changed."""
    notes = []
    sections = {s.name: s for s in profile_config.sections}
    for name in added:
        if _entries_for(profile_config, name):
            continue  # already on the page (hand-curated entry) — leave it as it is
        config = next(c for c in registry.repos if c.repo_name == name)
        section_name = config.profile_section if config.profile_section in sections else None
        if section_name is None:
            section_name = "Applied Automation" if "Applied Automation" in sections else None
        if section_name is None:
            section = ProfileSectionConfig(name="Other Projects", order=99, level=2)
            profile_config.sections.append(section)
            sections[section.name] = section
            section_name = section.name
        sections[section_name].repos.append(ProfileRepoConfig(
            name=name, title=name.replace("_", " "), featured=False,
            description=config.profile_description or ""))
        notes.append(f"added {name}")
    for name in changed:
        config = next(c for c in registry.repos if c.repo_name == name)
        for entry in _entries_for(profile_config, name):
            if entry.path is None and config.profile_description:
                entry.description = config.profile_description
                notes.append(f"new description for {name}")
    for name in removed:
        for section in profile_config.sections:
            before = len(section.repos)
            section.repos = [r for r in section.repos if r.name != name]
            if len(section.repos) != before:
                notes.append(f"took {name} off the page (no longer public)")
    return notes


def _section_bounds(lines: list[str], section: str) -> Optional[tuple[int, int]]:
    for i, line in enumerate(lines):
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m and m.group(2).strip().lower() == section.lower():
            level = len(m.group(1))
            for j in range(i + 1, len(lines)):
                n = re.match(r"^(#{1,6})\s+", lines[j])
                if n and len(n.group(1)) <= level:
                    return i, j
            return i, len(lines)
    return None


def surgical_update(live: str, owner: str, profile_config, added, changed, removed) -> str:
    """Change only the bullet lines for the affected repos, leaving hand edits alone."""
    lines = live.split("\n")
    for name in removed + changed:
        url = f"https://github.com/{owner}/{name})"
        if name in changed:
            entries = [e for e in _entries_for(profile_config, name) if e.path is None]
            if not entries:
                continue
            new_line = render_entry(owner, entries[0])
            lines = [new_line if (ln.lstrip().startswith("- ") and url in ln) else ln for ln in lines]
        else:
            lines = [ln for ln in lines if not (ln.lstrip().startswith("- ") and url in ln)]
    for name in added:
        if any(f"https://github.com/{owner}/{name})" in ln for ln in lines):
            continue
        section = next((s for s in profile_config.sections if any(r.name == name for r in s.repos)), None)
        entry = next((r for r in _entries_for(profile_config, name)), None)
        if section is None or entry is None:
            continue
        line = render_entry(owner, entry)
        bounds = _section_bounds(lines, section.name)
        if bounds is None:
            anchor = next((i for i, ln in enumerate(lines) if ln.strip() == "## Credentials"), len(lines))
            lines[anchor:anchor] = [f"{'#' * section.level} {section.name}", "", line, ""]
            continue
        start, end = bounds
        bullets = [i for i in range(start + 1, end) if lines[i].lstrip().startswith("- ")]
        at = (bullets[-1] + 1) if bullets else start + 2
        lines.insert(at, line)
    return "\n".join(lines)


def plan(registry, old_snapshot: dict, live: str) -> tuple[Optional[str], list[str], dict]:
    """Work out the new page. Returns (content or None if unchanged, notes, new snapshot).
    Edits registry.profile_config in place (caller saves it only for a real run)."""
    new_snapshot = registry_snapshot(registry)
    added, changed, removed = diff_snapshots(old_snapshot, new_snapshot)
    if not (added or changed or removed):
        return None, [], new_snapshot
    profile_config = registry.profile_config
    before_config = profile_config.model_copy(deep=True)
    notes = apply_to_config(profile_config, registry, added, changed, removed)
    manual = extract_manual_section(live)
    if generate_profile_readme(before_config, manual_section=manual) == live:
        content = generate_profile_readme(profile_config, manual_section=manual)
        how = "regenerated from config"
    else:
        content = surgical_update(live, profile_config.owner, profile_config, added, changed, removed)
        how = "page has hand edits, so only those lines were changed"
    if content == live:
        return None, notes, new_snapshot
    return content, notes + [how], new_snapshot


def publish(syncer, profile_repo: str, content: str) -> None:
    """Clone, write, commit, secret-scan, push — the same guard every push gets."""
    api = syncer.github_api
    with tempfile.TemporaryDirectory(prefix="ghrp-profile-") as tmp:
        clone = Path(tmp) / profile_repo
        if not api.clone_repo(profile_repo, clone):
            raise RuntimeError(f"could not clone {api.owner}/{profile_repo}")
        (clone / "README.md").write_text(content, encoding="utf-8")
        git_repo = GitRepo(clone)
        git_repo.ensure_identity(api.owner, f"{api.owner}@users.noreply.github.com")
        git_repo.run(["add", "--", "README.md"])
        if not git_repo.commit("Update profile README (ghrp loop)"):
            return
        branch = git_repo.current_branch()
        # The profile page is public: it always gets the stricter scan.
        syncer._secret_scan(git_repo, branch, repo_name=profile_repo, strict=True)
        git_repo.push("origin", branch, capture=True)

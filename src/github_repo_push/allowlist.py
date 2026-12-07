"""The loop's allowlist: the ONLY repos `ghrp loop` may touch (card t_fa6610dd,
Peter 2026-12-07).

One plain text file, config/loop_allowlist.txt, one registry name per line:

    # comments start with '#'
    Some_Private_Repo
    Agent_Control_Desk   public

A repo that is not named here is never looked at by the loop: no README
refresh, no picture, no push, no GitHub repo created. A new folder in
~/GitHub is never registered or listed by the loop on its own; a person adds
the line.

`public` marks a repo whose GitHub copy is public; it gets the stricter
secret scan (personal data and data files as well as keys) before every push.
A registry entry with `visibility: public` gets the stricter scan too.

No file, or an empty one, means the loop touches nothing. A line that cannot
be read (an unknown word after the name, two names on one line) is skipped and
reported, so a typo can only ever leave a repo out, never let one in with a
weaker scan.

Two files, one list (card t_f00beeb9): this repo is public, so the tracked
config/loop_allowlist.txt names only public repos; private repos go in the
git-ignored config/loop_allowlist.local.txt, same format. `ghrp drift` (the
09:00 job) reads the same list with this same loader and pushes nothing else.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

ALLOWLIST_FILE = "loop_allowlist.txt"
LOCAL_ALLOWLIST_FILE = "loop_allowlist.local.txt"
PUBLIC_MARK = "public"


@dataclass
class Allowlist:
    path: Path
    exists: bool = False
    entries: dict[str, bool] = field(default_factory=dict)  # name -> marked public
    problems: list[str] = field(default_factory=list)
    files_read: list[str] = field(default_factory=list)     # file names that were found and read

    def __contains__(self, name: object) -> bool:
        return name in self.entries

    def names(self) -> list[str]:
        return list(self.entries)

    def marked_public(self, name: str) -> bool:
        return self.entries.get(name, False)


def path_for(config_dir: Path) -> Path:
    return config_dir / ALLOWLIST_FILE


def local_path_for(path: Path) -> Path:
    """The git-ignored companion file next to the allowlist (card t_f00beeb9):
    loop_allowlist.txt -> loop_allowlist.local.txt. It names the private repos,
    so their names never go into this public repo."""
    return path.with_name(f"{path.stem}.local{path.suffix}")


def strict_scan_for(allow: "Allowlist", config) -> bool:
    """The one rule for the stricter secret scan, shared by `ghrp loop` and
    `ghrp drift`: the allowlist marks the repo public, or the registry says public."""
    return allow.marked_public(config.name) or config.visibility == "public"


def load(path: Path) -> Allowlist:
    """Read the allowlist file and its git-ignored local companion, if present.
    Both use the same line format; a name in either file is on the list."""
    result = Allowlist(path=path)
    for source in (path, local_path_for(path)):
        _read_into(result, source)
    return result


def _read_into(result: Allowlist, path: Path) -> None:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    except OSError as exc:
        result.problems.append(f"could not read {path.name} ({exc.strerror or exc}); no repo is taken from it")
        return
    result.exists = True
    result.files_read.append(path.name)
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        words = line.split()
        name, rest = words[0], words[1:]
        if rest and rest != [PUBLIC_MARK]:
            result.problems.append(f"{path.name} line {number}: '{line}' not understood "
                                   f"(expected a repo name, optionally followed by '{PUBLIC_MARK}') — skipped")
            continue
        if name in result.entries:
            result.entries[name] = result.entries[name] or bool(rest)
            continue
        result.entries[name] = bool(rest)

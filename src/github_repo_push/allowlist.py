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
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

ALLOWLIST_FILE = "loop_allowlist.txt"
PUBLIC_MARK = "public"


@dataclass
class Allowlist:
    path: Path
    exists: bool = False
    entries: dict[str, bool] = field(default_factory=dict)  # name -> marked public
    problems: list[str] = field(default_factory=list)

    def __contains__(self, name: object) -> bool:
        return name in self.entries

    def names(self) -> list[str]:
        return list(self.entries)

    def marked_public(self, name: str) -> bool:
        return self.entries.get(name, False)


def path_for(config_dir: Path) -> Path:
    return config_dir / ALLOWLIST_FILE


def load(path: Path) -> Allowlist:
    result = Allowlist(path=path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return result
    except OSError as exc:
        result.problems.append(f"could not read {path.name} ({exc.strerror or exc}); the loop touches no repo")
        return result
    result.exists = True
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
    return result

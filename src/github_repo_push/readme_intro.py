"""README intro: a managed "what it is / how to run it / status" block.

Card t_58047b9c, C (Peter 2026-12-04): a repo without README.md gets one; a
repo with one keeps every hand-written word, and only the text between the
ghrp markers is ever refreshed — when the repo's code has changed since the
block was last written. Hand-written READMEs that never had the markers are
left exactly as they are (only the pictures block is added, see screenshots).

Everything here is built from the repo's COMMITTED file names and its
registry description — never from file contents — so nothing private can
leak into the text. For repos holding private records even the folder names
are left out.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath
from typing import Optional

from github_repo_push.git_ops import GitRepo

INTRO_START = "<!-- ghrp:intro-start -->"
INTRO_END = "<!-- ghrp:intro-end -->"
_STAMP = re.compile(r"<!-- ghrp:intro-refreshed (\S+) -->")
MANAGED_PATHS = ("README.md", "docs/screenshots")

LANGUAGES = {
    ".py": "Python", ".ipynb": "Jupyter notebooks", ".js": "JavaScript", ".mjs": "JavaScript",
    ".jsx": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".swift": "Swift",
    ".go": "Go", ".rs": "Rust", ".sh": "shell scripts", ".java": "Java", ".kt": "Kotlin",
    ".rb": "Ruby", ".html": "HTML", ".css": "CSS", ".r": "R", ".sql": "SQL", ".c": "C",
    ".cpp": "C++", ".cs": "C#", ".php": "PHP", ".lua": "Lua", ".m": "Objective-C",
}
_ENTRY_SCRIPTS = ("main.py", "app.py", "run.py", "cli.py", "server.py", "bot.py")
_SKIP_DIRS = {"docs/screenshots"}


@dataclass
class RepoFacts:
    title: str
    description: str
    language: Optional[str]
    top_dirs: list[str] = field(default_factory=list)
    run_lines: list[str] = field(default_factory=list)
    has_tests: bool = False
    last_change: Optional[datetime] = None
    private_records: bool = False


def committed_files(git_repo: GitRepo) -> list[str]:
    out = git_repo.run(["ls-tree", "-r", "--name-only", "HEAD"], check=False).stdout
    return [line for line in out.splitlines() if line]


def last_code_change(git_repo: GitRepo) -> Optional[datetime]:
    """Newest commit touching anything except the README and its pictures."""
    out = git_repo.run(["log", "-1", "--format=%cI", "--", ".",
                        ":(exclude)README.md", ":(exclude)docs/screenshots"], check=False).stdout.strip()
    return datetime.fromisoformat(out) if out else None


def _language(files: list[str]) -> Optional[str]:
    counts = Counter(LANGUAGES[PurePosixPath(f).suffix.lower()] for f in files
                     if PurePosixPath(f).suffix.lower() in LANGUAGES)
    return counts.most_common(1)[0][0] if counts else None


def _run_lines(git_repo: GitRepo, files: list[str]) -> list[str]:
    top = {f for f in files if "/" not in f}

    def show(path: str) -> str:
        return git_repo.run(["show", f"HEAD:{path}"], check=False).stdout

    if "pyproject.toml" in top:
        try:
            import tomllib
            data = tomllib.loads(show("pyproject.toml"))
            scripts = list((data.get("project") or {}).get("scripts") or {})
        except Exception:  # noqa: BLE001
            scripts = []
        if scripts:
            return ["pip install -e .", f"{scripts[0]} --help"]
    if "package.json" in top:
        try:
            scripts = (json.loads(show("package.json")).get("scripts") or {})
        except Exception:  # noqa: BLE001
            scripts = {}
        for name in ("start", "dev"):
            if name in scripts:
                return ["npm install", "npm start" if name == "start" else "npm run dev"]
    lines = ["pip install -r requirements.txt"] if "requirements.txt" in top else []
    for script in _ENTRY_SCRIPTS:
        if script in top:
            return lines + [f"python3 {script}"]
    mains = sorted(f for f in files if re.fullmatch(r"src/[^/]+/__main__\.py", f))
    if mains:
        return lines + [f"PYTHONPATH=src python3 -m {mains[0].split('/')[1]}"]
    shells = sorted(f for f in top if f.endswith(".sh"))
    if shells:
        return lines + [f"./{shells[0]}"]
    if "Makefile" in top:
        return lines + ["make"]
    return lines


def collect_facts(git_repo: GitRepo, title: str, description: str, private_records: bool) -> RepoFacts:
    files = committed_files(git_repo)
    dirs = sorted({f.split("/", 1)[0] for f in files if "/" in f
                   and not f.startswith(".") and not any(f.startswith(s + "/") for s in _SKIP_DIRS)})
    if "docs" in dirs and not any(f.startswith("docs/") and not f.startswith("docs/screenshots/") for f in files):
        dirs.remove("docs")
    return RepoFacts(
        title=title,
        description=description,
        language=_language(files),
        top_dirs=[] if private_records else dirs[:6],
        run_lines=_run_lines(git_repo, files),
        has_tests=any(re.match(r"(tests?|spec)/", f) or re.search(r"(^|/)test_[^/]+\.py$", f) for f in files),
        last_change=last_code_change(git_repo),
        private_records=private_records,
    )


def _sentence(text: str) -> str:
    text = re.sub(r"\s+", " ", (text or "").strip())
    if not text:
        return ""
    return text if text[-1] in ".!?" else text + "."


def _join(items: list[str]) -> str:
    items = [f"`{i}`" for i in items]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def intro_block(facts: RepoFacts, refreshed: datetime) -> str:
    first = _sentence(facts.description) or f"{facts.title} is a project in this repository."
    if facts.language and facts.top_dirs:
        second = f"It is written mainly in {facts.language}, and its main folders are {_join(facts.top_dirs)}."
    elif facts.language:
        second = f"It is written mainly in {facts.language}."
    else:
        second = "It is mostly documents and settings rather than code."
    if facts.run_lines:
        how = ["```bash", *facts.run_lines, "```"]
    else:
        how = ["There is no single start command yet; the files in this repository show what each part does."]
    when = f" Last code change: {facts.last_change:%B %Y}." if facts.last_change else ""
    tests = " It has automated tests." if facts.has_tests else " It has no automated tests yet."
    status = (f"Work in progress.{when}{tests} Published automatically by the push tool's loop, "
              "which does not wait for builds or tests to pass.")
    return "\n".join([
        INTRO_START,
        f"<!-- ghrp:intro-refreshed {refreshed.isoformat(timespec='seconds')} -->",
        "## What it is",
        "",
        f"{first} {second}",
        "",
        "## How to run it",
        "",
        *how,
        "",
        "## Status",
        "",
        status,
        INTRO_END,
    ])


def _without_stamp(block: str) -> str:
    return _STAMP.sub("", block)


def extract_intro(text: str) -> Optional[str]:
    start, end = text.find(INTRO_START), text.find(INTRO_END)
    if start == -1 or end == -1 or end < start:
        return None
    return text[start:end + len(INTRO_END)]


def intro_refreshed_at(text: str) -> Optional[datetime]:
    block = extract_intro(text)
    match = _STAMP.search(block or "")
    if not match:
        return None
    try:
        return datetime.fromisoformat(match.group(1))
    except ValueError:
        return None


def refresh_intro(text: str, facts: RepoFacts, now: datetime) -> tuple[str, bool]:
    """Rewrite the managed intro if the code changed since it was written.
    Returns (text, changed). READMEs without the markers are returned as is."""
    current = extract_intro(text)
    if current is None:
        return text, False
    stamp = intro_refreshed_at(text)
    if stamp is not None and facts.last_change is not None and facts.last_change <= stamp:
        return text, False
    fresh = intro_block(facts, now)
    if _without_stamp(fresh) == _without_stamp(current):
        return text, False  # nothing to say that isn't already there
    return text.replace(current, fresh), True


def generated_readme(facts: RepoFacts, now: datetime, pictures_block: str) -> str:
    return "\n".join([
        f"# {facts.title}",
        "",
        intro_block(facts, now),
        "",
        pictures_block,
        "",
        "## Notes",
        "",
        "_Write your own notes here. The push tool only ever changes the text between its "
        "`ghrp` markers above._",
        "",
    ])

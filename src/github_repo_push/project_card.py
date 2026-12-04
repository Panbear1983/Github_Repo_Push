"""Safe fallback picture for every README: a "project map" card.

Card t_58047b9c, E: every repo gets a picture, but Peter's rule (2026-10-15)
wins — pictures must never show real data. This card is drawn from the names
of COMMITTED folders and the README's headline only: no file names, no file
contents, nothing from data folders that were never committed. For repos that
hold private records the headline is the repo name and only the top level of
folders is shown. Folder names that look like they carry numbers (account
numbers, years, ids) are left out everywhere.

Output is a plain SVG (no browser needed, byte-identical for the same input,
so an unchanged repo never gets a new picture).
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import PurePosixPath
from typing import Optional
from xml.sax.saxutils import escape

CARD_NAME = "project-map"
CARD_FILE = f"{CARD_NAME}.svg"
CAPTION = "Project map: the folders in this repository (names only, never file contents or data)."
NOTE = ("> Drawn automatically by the push tool from folder names only — never file contents or data. "
        "Repos with their own demo-data scenes show those instead.")

_SAFE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9 _.+-]{0,39}$")
_DIGITS = re.compile(r"\d{4,}")
MAX_LINES = 28
WIDTH = 760
LINE_H = 22
FONT = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"


def _safe(name: str) -> bool:
    return bool(_SAFE_NAME.match(name)) and not _DIGITS.search(name)


def headline(readme_text: Optional[str], fallback: str) -> str:
    """The README's first '# ' heading as plain text (markdown and emoji removed)."""
    for line in (readme_text or "").splitlines():
        if line.startswith("# "):
            text = line[2:]
            text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
            text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
            text = re.sub(r"[*`<>]", "", text).replace("_", " ")
            text = "".join(ch for ch in text if ch.isprintable() and ord(ch) < 0x2000)
            text = re.sub(r"\s+", " ", text).strip()
            if text and not _DIGITS.search(text):
                return text[:60]
            break
    return fallback


def folder_tree(files: list[str], depth: int) -> list[str]:
    """Indented tree lines for committed folders, e.g. ['src/  (12 files)', '  github_repo_push/']."""
    files = [f for f in files if f != "README.md" and not f.startswith("docs/screenshots/")]
    counts: Counter = Counter()
    children: dict[str, set[str]] = {}
    root_files = 0
    for f in files:
        parts = PurePosixPath(f).parts
        if len(parts) == 1:
            root_files += 1
            continue
        top = parts[0]
        if top.startswith(".") or not _safe(top):
            continue
        counts[top] += 1
        if depth > 1 and len(parts) > 2 and _safe(parts[1]) and not parts[1].startswith("."):
            children.setdefault(top, set()).add(parts[1])
    lines = []
    tops = sorted(counts, key=str.lower)
    for i, top in enumerate(tops):
        last_top = i == len(tops) - 1
        n = counts[top]
        lines.append(f"{'└── ' if last_top else '├── '}{top}/  ({n} file{'s' if n != 1 else ''})")
        kids = sorted(children.get(top, ()), key=str.lower)
        for j, kid in enumerate(kids):
            pipe = "    " if last_top else "│   "
            lines.append(f"{pipe}{'└── ' if j == len(kids) - 1 else '├── '}{kid}/")
    if root_files:
        lines.append(f"+ {root_files} file{'s' if root_files != 1 else ''} at the top level")
    if len(lines) > MAX_LINES:
        hidden = len(lines) - (MAX_LINES - 1)
        lines = lines[:MAX_LINES - 1] + [f"… and {hidden} more"]
    return lines or ["(no folders yet)"]


def render_svg(title: str, tree: list[str], private_records: bool) -> str:
    sub = ("Project map · top-level folders only (this repo holds private records)"
           if private_records else "Project map · folder names only, drawn automatically")
    height = 110 + LINE_H * len(tree) + 20
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}" '
        f'viewBox="0 0 {WIDTH} {height}" role="img" aria-label="{escape(title, {chr(34): "&quot;"})} project map">',
        f'<rect x="0.5" y="0.5" width="{WIDTH - 1}" height="{height - 1}" rx="10" fill="#0d1117" stroke="#30363d"/>',
        '<circle cx="22" cy="20" r="6" fill="#ff5f56"/><circle cx="42" cy="20" r="6" fill="#ffbd2e"/>'
        '<circle cx="62" cy="20" r="6" fill="#27c93f"/>',
        f'<text x="24" y="62" font-family="{FONT}" font-size="20" font-weight="bold" fill="#e6edf3">'
        f'{escape(title)}</text>',
        f'<text x="24" y="86" font-family="{FONT}" font-size="13" fill="#8b949e">{escape(sub)}</text>',
    ]
    y = 118
    for line in tree:
        colour = "#8b949e" if line.startswith(("+", "…", "(")) else "#7ee787"
        out.append(f'<text x="24" y="{y}" font-family="{FONT}" font-size="15" fill="{colour}" '
                   f'xml:space="preserve">{escape(line)}</text>')
        y += LINE_H
    out.append("</svg>")
    return "\n".join(out) + "\n"


def build(files: list[str], readme_text: Optional[str], repo_title: str, private_records: bool) -> str:
    title = repo_title if private_records else headline(readme_text, repo_title)
    return render_svg(title, folder_tree(files, depth=1 if private_records else 2), private_records)

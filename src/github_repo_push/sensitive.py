"""Which repos hold Peter's private records (money, tax, family, travel, jobs).

Peter's rule (2026-10-15, restated 2026-12-04): pictures and READMEs must never
show real data, and his financial records never go online — public OR private
repo. The loop uses this to pick only safe pictures (a folder map or demo-data
scenes), to keep generated README text generic, to hold data-like files out of
automatic commits, and to wait for a one-time check before a repo like this is
put on GitHub for the first time.

The built-in lists below can only be widened by config/push_rules.yaml
(`sensitive_repos`, `sensitive_name_patterns`); config never narrows them.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Iterable

DEFAULT_SENSITIVE_REPOS = frozenset({
    "Alpaca_Paper_Trader",
    "Investment_Strategy_Research_2026",
    "Financial_Reporting_Bot",
    "Family_Budget_Dashboard",
    "CHC_Rental",
    "Kash_Realestate_Property",
    "Kash_Realestate_Property_Database",
    "Travel_Agent",
    "Job_Search_Engine",
    "Company_Scoreboard",
})

# Lower-case fragments; a repo whose name contains one is treated as sensitive.
DEFAULT_SENSITIVE_PATTERNS = (
    "tax", "budget", "financ", "invest", "trader", "trading", "bank", "payroll",
    "salary", "rental", "realestate", "real_estate", "resume", "family",
)

# Pictures, recordings and documents can't be secret-scanned and may show real
# data, so the loop never auto-commits them in ANY repo (Peter's 2026-10-15
# rule: pictures must never show real data). A person commits them on purpose.
MEDIA_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".bmp", ".tif", ".tiff", ".svg",
    ".pdf", ".mov", ".mp4", ".m4v", ".mp3", ".m4a", ".wav", ".aiff", ".ogg", ".opus",
    ".docx", ".doc", ".pptx", ".key", ".pages", ".numbers", ".xlsx", ".xls", ".zip",
})

# In a repo holding private records only source code is auto-committed; notes,
# settings, logs and data wait for a person (a trip log or a weekly report is
# a record, even in Markdown).
CODE_SUFFIXES = frozenset({
    ".py", ".sh", ".bash", ".zsh", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".swift",
    ".go", ".rs", ".rb", ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cs", ".php",
    ".lua", ".css", ".scss", ".html", ".sql", ".r",
})
CODE_NAMES = frozenset({"Makefile", "Dockerfile", ".gitignore", "requirements.txt", "pyproject.toml",
                        "package.json", "setup.cfg", "setup.py"})

# Tag that lets the loop create the GitHub copy of a sensitive repo for the
# first time, once someone has checked its history holds no private records.
PUBLISH_OK_TAG = "publish-ok"


def _rules(push_rules) -> tuple[set[str], tuple[str, ...]]:
    repos = set(DEFAULT_SENSITIVE_REPOS)
    patterns = list(DEFAULT_SENSITIVE_PATTERNS)
    defaults = (getattr(push_rules, "defaults", None) or {}) if push_rules is not None else {}
    repos.update(defaults.get("sensitive_repos") or [])
    patterns.extend(p.lower() for p in (defaults.get("sensitive_name_patterns") or []))
    return repos, tuple(patterns)


def is_sensitive_name(names: Iterable[str], push_rules=None) -> bool:
    repos, patterns = _rules(push_rules)
    for name in names:
        if not name:
            continue
        if name in repos:
            return True
        low = name.lower()
        if any(p in low for p in patterns):
            return True
    return False


def is_sensitive(config, push_rules=None) -> bool:
    """True for a registry entry holding private records (by local name, GitHub
    name or folder name)."""
    names = [config.name, config.repo_name, config.get_full_local_path().name]
    return is_sensitive_name(names, push_rules)


def is_media(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() in MEDIA_SUFFIXES


def is_code(path: str) -> bool:
    p = PurePosixPath(path)
    return p.name in CODE_NAMES or p.suffix.lower() in CODE_SUFFIXES


def hold_reason(path: str, private_records: bool) -> str | None:
    """Why the loop must not auto-commit this file (None = it may)."""
    if is_media(path):
        return "picture/media"
    if private_records and not is_code(path):
        return "not code, in a private-records repo"
    return None


def publish_ok(config) -> bool:
    return PUBLISH_OK_TAG in (config.tags or [])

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

# Files that look like records rather than code. In a sensitive repo the loop
# never auto-commits these; they are listed as "held" for a person to decide.
DATA_LIKE_SUFFIXES = frozenset({
    ".csv", ".tsv", ".xlsx", ".xls", ".xlsm", ".numbers", ".ods", ".json", ".jsonl",
    ".pdf", ".ofx", ".qfx", ".qif", ".parquet", ".pkl", ".pickle", ".feather",
    ".db", ".sqlite", ".sqlite3", ".txt", ".docx", ".doc", ".png", ".jpg", ".jpeg",
    ".heic", ".zip",
})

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


def is_data_like(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() in DATA_LIKE_SUFFIXES


def publish_ok(config) -> bool:
    return PUBLISH_OK_TAG in (config.tags or [])

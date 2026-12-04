"""launchd job for `ghrp loop` — template and install text only.

Jarvis installs and loads the job (card t_58047b9c); ghrp itself never writes
to ~/Library/LaunchAgents or calls launchctl for the loop. `ghrp loop
--install` prints the plist and the exact commands to run.
"""

from __future__ import annotations

import plistlib
import sys
from pathlib import Path
from typing import Optional

LABEL = "com.panbear.ghrp-loop"
INTERVAL_SECONDS = 3600  # hourly: the 2-hour/30-minute commit rule and the 1h/2h/4h retries fit this beat
TEMPLATE = Path(__file__).resolve().parents[2] / "scripts" / "launchd" / f"{LABEL}.plist.template"


def job_path(home: Path) -> str:
    # launchd starts jobs with a bare PATH: gh and git live in Homebrew, hermes in ~/.local/bin.
    return f"{home}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def build_plist(repo_root: Path, python: Optional[str] = None, home: Optional[Path] = None) -> dict:
    home = home or Path.home()
    python = python or sys.executable or "/usr/bin/python3"
    logs = home / "Library" / "Logs"
    return {
        "Label": LABEL,
        "ProgramArguments": [
            "/bin/bash", "-c",
            f"cd '{repo_root}' && PYTHONPATH=src '{python}' -m github_repo_push.cli loop",
        ],
        "EnvironmentVariables": {
            "PATH": job_path(home),
            "HOME": str(home),
            "GIT_TERMINAL_PROMPT": "0",  # never hang on a password prompt
        },
        "StartInterval": INTERVAL_SECONDS,
        "RunAtLoad": False,
        "StandardOutPath": str(logs / f"{LABEL}.out.log"),
        "StandardErrorPath": str(logs / f"{LABEL}.err.log"),
    }


def render(repo_root: Path, python: Optional[str] = None, home: Optional[Path] = None) -> str:
    return plistlib.dumps(build_plist(repo_root, python, home)).decode()


def render_template() -> str:
    """The checked-in template: same job with placeholders for the machine paths."""
    text = render(Path("{{REPO_ROOT}}"), python="{{PYTHON}}", home=Path("{{HOME}}"))
    return text


def install_text(repo_root: Path, python: Optional[str] = None, home: Optional[Path] = None) -> str:
    home = home or Path.home()
    target = home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    return "\n".join([
        f"# ghrp loop launchd job — NOT installed by ghrp. To install, save the plist below as:",
        f"#   {target}",
        "# then load it:",
        f"#   launchctl bootstrap gui/$(id -u) {target}",
        "# check it:   launchctl print gui/$(id -u)/" + LABEL + " | head",
        "# run it now: launchctl kickstart gui/$(id -u)/" + LABEL,
        f"# remove it: launchctl bootout gui/$(id -u)/{LABEL} && rm {target}",
        "",
        render(repo_root, python, home).rstrip(),
    ]) + "\n"

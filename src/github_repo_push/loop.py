"""ghrp loop — the closed commit-and-push loop (card t_58047b9c, Peter 2026-12-04).

Peter: commit and push every repo, even when its build is broken or it "makes
no sense" — "we can come back and fix it later" — with no human in the loop.

One pass:
  1. auto-register every new git repo under ~/GitHub (private by default);
  2. for EVERY registered repo, independently (one failure never stops the
     next):
       a. commit uncommitted work that has sat for 2+ hours with nobody
          touching it for 30 minutes ("WIP auto-commit <date>"), only files
          that pass the ignore rules and the secret scan — a hit stays
          unstaged, is written to reports/, and that repo is not pushed;
       b. push through the normal guarded path (Syncer.push_repo: secret scan
          of every outgoing commit, behind/diverged refusal);
       c. on any failure record data/loop_state.json {repo, step, error,
          first_seen, attempts}; retry after 1h, 2h, 4h, then mark the repo
          "needs-repair" (rechecked daily) and carry on.
     Tests and builds are never run, so they never stop a push. Only a secret
     hit, a network failure or a refused push (hook, behind, diverged) stops
     that single repo.

Nothing here messages anyone except Jarvis (see report section), and the
loop never creates a public GitHub repo or changes an existing one's
visibility.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from github_repo_push import discover, profile_sync, project_card, readme_intro, screenshots, sensitive
from github_repo_push.git_ops import GitRepo
from github_repo_push.ignore import filter_paths
from github_repo_push.models import PushStatus, RepoConfig
from github_repo_push.readme_gen import find_readme, infer_description

MIN_AGE = timedelta(hours=2)          # uncommitted work must be this old ...
QUIET = timedelta(minutes=30)         # ... and untouched for this long
RETRY_DELAYS = (timedelta(hours=1), timedelta(hours=2), timedelta(hours=4))
MAX_RETRIES = len(RETRY_DELAYS)       # then "needs-repair"
REPAIR_RECHECK = timedelta(hours=24)  # a needs-repair repo is tried again once a day
MAX_FILE_BYTES = 50 * 1024 * 1024     # GitHub refuses files over 100 MB; stay well clear
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "secret_scan.sh"


@dataclass
class Finding:
    type: str
    file: str
    line: str = "-"
    commit: str = "-"


@dataclass
class RepoOutcome:
    repo: str
    status: str = "ok"  # ok | pushed | waiting | retrying | needs-repair | held | skipped | disabled
    lines: list[str] = field(default_factory=list)
    committed_files: int = 0
    pushed_commits: int = 0
    step: Optional[str] = None
    error: Optional[str] = None
    sensitive: bool = False

    def note(self, text: str) -> None:
        self.lines.append(text)


@dataclass
class LoopResult:
    dry_run: bool
    registered: list[RepoConfig] = field(default_factory=list)
    skipped_folders: list = field(default_factory=list)
    outcomes: list[RepoOutcome] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def by_status(self, *statuses: str) -> list[RepoOutcome]:
        return [o for o in self.outcomes if o.status in statuses]


class StepFailure(Exception):
    def __init__(self, step: str, error: str):
        super().__init__(error)
        self.step = step
        self.error = error


def one_line(text: Optional[str], limit: int = 220) -> str:
    flat = re.sub(r"\s+", " ", (text or "").strip())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def _age(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes < 120:
        return f"{minutes} min"
    return f"{minutes // 60} h"


# ---- secret scan of the files about to be committed -------------------------

def scan_staged(git_repo: GitRepo) -> list[Finding]:
    """Run the shared scanner over what is staged. Returns findings (never values)."""
    staged = git_repo.run(["diff", "--cached", "--name-only", "--diff-filter=d"], check=False).stdout
    env = os.environ.copy()
    env.update({"STAGED_FILES": staged, "SECRETSCAN_FORMAT": "tsv", "SECRETSCAN_ACTION": "Commit"})
    result = subprocess.run(["bash", str(SCRIPT), "git", "diff", "--cached", "--no-color"],
                            cwd=git_repo.path, env=env, capture_output=True, text=True)
    findings = []
    for row in (result.stdout or "").splitlines():
        parts = row.split("\t")
        if len(parts) == 4 and parts[0] != "SUPPRESSED":
            findings.append(Finding(type=parts[0], commit=parts[1], file=parts[2], line=parts[3]))
    if result.returncode != 0 and not findings:
        raise StepFailure("scan", "secret scan could not run: " + one_line(result.stdout + result.stderr))
    return findings


def hook_syntax_problem(git_repo: GitRepo) -> Optional[str]:
    """`bash -n` on the hooks git will run; the 2026-11-26 pre-push breakage
    showed up only as a failed push, so name it plainly instead."""
    for hook in ("pre-commit", "pre-push"):
        rel = git_repo.run(["rev-parse", "--git-path", f"hooks/{hook}"], check=False).stdout.strip()
        if not rel:
            continue
        path = Path(rel) if Path(rel).is_absolute() else git_repo.path / rel
        if not path.is_file():
            continue
        check = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
        if check.returncode != 0:
            first = (check.stderr or "").strip().splitlines()[:1]
            where = re.search(r"line (\d+)", first[0]) if first else None
            return f"{hook} hook has a shell syntax error" + (f" at line {where.group(1)}" if where else "")
    return None


# ---- report to Jarvis -----------------------------------------------------------

DEFAULT_WAKE = ["hermes", "-p", "orchestrator", "-z"]  # same wake auto_release uses


def report_hour() -> int:
    """Local hour after which the day's one summary goes out (GHRP_LOOP_REPORT_HOUR, default 21)."""
    try:
        return max(0, min(23, int(os.environ.get("GHRP_LOOP_REPORT_HOUR", "21"))))
    except ValueError:
        return 21


def wake_jarvis(message: str) -> bool:
    """Start Jarvis's wake command detached with the message as last argument.
    Override with GHRP_LOOP_WAKE_CMD. True if it started cleanly."""
    import shlex
    raw = os.environ.get("GHRP_LOOP_WAKE_CMD")
    cmd = (shlex.split(raw) if raw else list(DEFAULT_WAKE)) + [message]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return False
    try:
        return proc.wait(timeout=5) == 0
    except subprocess.TimeoutExpired:
        return True  # still working: it started fine


def daily_summary(report: dict, repair: list, held: list) -> str:
    since = report.get("since", "")
    try:
        since = datetime.fromisoformat(since).strftime("%m-%d %H:%M")
    except ValueError:
        pass
    lines = [f"ghrp loop — daily summary for Jarvis (since {since}). Plain report; nothing was sent to anyone else."]
    pushed = report.get("pushed") or {}
    if pushed:
        parts = [f"{name} ({n} commit{'s' if n != 1 else ''})" for name, n in sorted(pushed.items())]
        lines.append(f"Pushed {len(pushed)} repo(s): " + ", ".join(parts) + ".")
    else:
        lines.append("Pushed: nothing new.")
    registered = report.get("registered") or []
    lines.append(f"Auto-registered {len(registered)}: " + ", ".join(registered) + "." if registered
                 else "Auto-registered: none.")
    if repair:
        lines.append(f"Needs repair ({len(repair)}):")
        lines += [f"- {name}: {e.get('step')} — {one_line(e.get('error'), 160)} "
                  f"(failing since {str(e.get('first_seen', ''))[:10]}, {e.get('attempts')} attempts)"
                  for name, e in repair]
    else:
        lines.append("Needs repair: none.")
    if held:
        lines.append("Held before their first upload (private records; check history, then add tag "
                     f"'{sensitive.PUBLISH_OK_TAG}'): " + ", ".join(held) + ".")
    return "\n".join(lines)


def wip_message(when: datetime, files: list[str]) -> str:
    lines = [f"WIP auto-commit {when:%Y-%m-%d %H:%M}", "",
             "Committed by the ghrp loop: these changes sat uncommitted for over 2 hours.", "", "Files:"]
    lines += [f"- {f}" for f in files[:60]]
    if len(files) > 60:
        lines.append(f"- ... and {len(files) - 60} more")
    return "\n".join(lines)


# ---- state -------------------------------------------------------------------

def load_state(data_dir: Path, notes: Optional[list] = None, *, dry_run: bool = False,
               now: Optional[datetime] = None) -> dict:
    """Read data/loop_state.json, never failing on its shape.

    A damaged file (not JSON, not an object, `repos` not an object, entries
    that are not objects, a bad `report` block) must not stop the loop: the
    original file is copied aside as loop_state.json.bak-<time> and the damaged
    part starts fresh, so every repo is simply tried again. Problems inside an
    otherwise readable repo entry (bad dates, bad counts) are handled where the
    entry is used (`_retry_due`, `_attempts`)."""
    notes = notes if notes is not None else []
    path = data_dir / "loop_state.json"
    problems: list[str] = []
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"repos": {}}
    except OSError as exc:
        notes.append(f"loop state: could not read it ({one_line(str(exc), 120)}); starting fresh this pass")
        return {"repos": {}}
    try:
        state = json.loads(raw)
    except ValueError:
        state, problems = {}, ["not valid JSON"]
    if not isinstance(state, dict):
        problems.append(f"top level is a {type(state).__name__}, not an object")
        state = {}
    if not isinstance(state.get("repos", {}), dict):
        problems.append(f"'repos' is {type(state['repos']).__name__}, not an object")
        state["repos"] = {}
    state.setdefault("repos", {})
    for name in [n for n, e in state["repos"].items() if not isinstance(e, dict)]:
        problems.append(f"entry for {name} is not an object")
        del state["repos"][name]
    for key in ("report", "profile_registry"):
        if key in state and not isinstance(state[key], dict):
            problems.append(f"'{key}' is not an object")
            del state[key]
    if problems:
        what = "; ".join(problems)
        if dry_run:
            notes.append(f"loop state is damaged ({what}); a real pass would back it up and start those parts fresh")
        else:
            stamp = (now or datetime.now().astimezone()).strftime("%Y%m%d-%H%M%S")
            backup = path.with_name(f"loop_state.json.bak-{stamp}")
            n = 1
            while backup.exists():
                n += 1
                backup = path.with_name(f"loop_state.json.bak-{stamp}-{n}")
            backup.write_text(raw, encoding="utf-8")
            notes.append(f"loop state was damaged ({what}); backed up to {backup.name}, those parts start fresh")
    return state


def _retry_due(entry: dict) -> tuple[Optional[datetime], Optional[str]]:
    """When a failed repo may be tried again. (None, why) means "now": a
    missing, unreadable or time-zone-less retry time never stops the pass."""
    raw = entry.get("next_retry_at")
    if raw is None:
        return None, "unreadable retry time (missing)"
    try:
        due = datetime.fromisoformat(str(raw))
    except ValueError:
        return None, f"unreadable retry time ({one_line(str(raw), 40)})"
    if due.tzinfo is None:
        return None, f"retry time {one_line(str(raw), 40)} has no time zone"
    return due, None


def _count(value) -> int:
    """A non-negative whole number from a hand-editable state field (junk = 0)."""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _attempts(entry: dict) -> int:
    return _count(entry.get("attempts", 0))


def save_state(data_dir: Path, state: dict) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    target = data_dir / "loop_state.json"
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
    tmp.replace(target)


# ---- the loop ------------------------------------------------------------------

class Loop:
    def __init__(self, registry, syncer, data_dir: Path, reports_dir: Path, base_dir: Path, *,
                 now: Optional[Callable[[], datetime]] = None,
                 scan: Optional[Callable[[GitRepo], list[Finding]]] = None,
                 wake: Optional[Callable[[str], bool]] = None,
                 dry_run: bool = False, echo: Optional[Callable[[str], None]] = None):
        self.registry = registry
        self.syncer = syncer
        self.data_dir = data_dir
        self.reports_dir = reports_dir
        self.base_dir = base_dir
        self.now = now or (lambda: datetime.now().astimezone())
        self.scan = scan or scan_staged
        self.wake = wake or wake_jarvis
        self.dry_run = dry_run
        self.echo = echo or (lambda _line: None)
        # Jarvis gets the report; nobody gets a Telegram alert from inside the scan.
        self.syncer.alerts = False
        self.syncer.capture_push_output = True
        self.syncer.record_history = not dry_run

    # -- helpers --
    def _owner(self) -> str:
        defaults = self.registry.push_rules.defaults if self.registry.push_rules else {}
        return defaults.get("owner", "Panbear1983")

    def _ignore_patterns(self, config: RepoConfig) -> list[str]:
        return self.syncer._ignore_patterns(config)

    def _iso(self, when: datetime) -> str:
        return when.isoformat(timespec="seconds")

    # -- entry point --
    def run(self) -> LoopResult:
        result = LoopResult(dry_run=self.dry_run)
        lock = None
        if not self.dry_run:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            lock = open(self.data_dir / "loop.lock", "w")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                lock.close()
                result.notes.append("Another loop pass is still running; this one did nothing.")
                return result
        try:
            state = load_state(self.data_dir, result.notes, dry_run=self.dry_run, now=self.now())
            self._register(result)
            for config in list(self.registry.repos):
                try:
                    outcome = self._run_repo(config, state)
                except Exception as exc:  # noqa: BLE001 - last guard: one repo never stops the rest
                    outcome = RepoOutcome(config.name, status="retrying", step="unexpected",
                                          error=one_line(f"{type(exc).__name__}: {exc}"))
                    outcome.note(f"FAILED before its steps ran: {outcome.error}")
                result.outcomes.append(outcome)
                self.echo(format_outcome(outcome))
            self._after_repos(result, state)
            state["last_run"] = self._iso(self.now())
            if not self.dry_run:
                save_state(self.data_dir, state)
        finally:
            if lock is not None:
                lock.close()
        return result

    def _register(self, result: LoopResult) -> None:
        try:
            reg = discover.auto_register(self.registry, self.base_dir, self.syncer.github_api,
                                         owner=self._owner(), dry_run=self.dry_run)
        except Exception as exc:  # noqa: BLE001 - registration trouble must not stop pushing
            result.notes.append(f"Auto-register failed this pass: {one_line(str(exc))}")
            return
        result.registered = reg.added
        result.skipped_folders = reg.skipped
        if reg.added and self.dry_run:
            # Show the newcomers in the plan as well (they are not saved in a dry run).
            self.registry.repos.extend(reg.added)

    def _after_repos(self, result: LoopResult, state: dict) -> None:
        """Once per pass, after every repo: the profile page (D) and the report (F)."""
        try:
            self._profile_step(result, state)
        except Exception as exc:  # noqa: BLE001 - never lose the pass over the profile page
            result.notes.append(f"Profile page: failed this pass, will retry — {one_line(str(exc))}")
        try:
            self._report_step(result, state)
        except Exception as exc:  # noqa: BLE001
            result.notes.append(f"Report to Jarvis: failed — {one_line(str(exc))}")

    # -- F: one plain summary a day, to Jarvis only --
    def _report_step(self, result: LoopResult, state: dict) -> None:
        if self.dry_run:
            return
        now = self.now()
        report = state.setdefault("report", {})
        report.setdefault("since", self._iso(now))
        if not isinstance(report.get("pushed"), dict):
            report["pushed"] = {}
        if not isinstance(report.get("registered"), list):
            report["registered"] = []
        pushed = report["pushed"]
        for o in result.outcomes:
            if o.status == "pushed":
                pushed[o.repo] = _count(pushed.get(o.repo, 0)) + o.pushed_commits
        registered = report["registered"]
        registered += [f"{c.name} ({c.visibility})" for c in result.registered]
        held = sorted({o.repo for o in result.outcomes if o.status == "held"})

        today = now.date().isoformat()
        if report.get("last_sent_date") == today or now.hour < report_hour():
            return
        repair = sorted((name, e) for name, e in state["repos"].items() if e.get("status") == "needs-repair")
        if not (pushed or registered or repair or held):
            report["last_sent_date"] = today
            return
        message = daily_summary(report, repair, held)
        if self.wake(message):
            self._save_summary(now, message)
            state["report"] = {"since": self._iso(now), "pushed": {}, "registered": [], "last_sent_date": today}
            result.notes.append("Report to Jarvis: daily summary sent")
        else:
            result.notes.append("Report to Jarvis: could not start the wake command; will try next pass")

    def _save_summary(self, now: datetime, message: str) -> None:
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        (self.reports_dir / f"loop_summary_{now:%Y-%m-%d}.md").write_text(message + "\n", encoding="utf-8")

    def _profile_repo(self) -> str:
        defaults = self.registry.push_rules.defaults if self.registry.push_rules else {}
        return defaults.get("profile_repo", "Panbear1983")

    def _profile_step(self, result: LoopResult, state: dict) -> None:
        old = state.get("profile_registry")
        if old is None:
            # First pass: remember what the registry looked like before this
            # pass's newcomers; nothing already registered gets published.
            old = profile_sync.registry_snapshot(self.registry)
            for config in result.registered:
                old.pop(config.repo_name, None)
            if not self.dry_run:
                state["profile_registry"] = old
            result.notes.append("Profile page: first pass, current registry recorded")
        if profile_sync.registry_snapshot(self.registry) == old:
            return
        profile_repo = self._profile_repo()
        live = self.syncer.github_api.get_readme(profile_repo)
        if live is None:
            result.notes.append("Profile page: could not read it from GitHub; will try next pass")
            return
        content, notes, snapshot = profile_sync.plan(self.registry, old, live)
        summary = "; ".join(notes) or "no visible change"
        if content is None:
            if not self.dry_run:
                state["profile_registry"] = snapshot
            result.notes.append(f"Profile page: already up to date ({summary})")
            return
        if self.dry_run:
            result.notes.append(f"Profile page: would update and push ({summary})")
            return
        self.registry.save_profile()
        profile_sync.publish(self.syncer, profile_repo, content)
        state["profile_registry"] = snapshot
        result.notes.append(f"Profile page: updated and pushed ({summary})")
        # Our push leaves the local copy one commit behind; fast-forward it (refuses if dirty).
        local = next((c for c in self.registry.repos if c.repo_name == profile_repo), None)
        if local is not None and local.get_full_local_path().exists():
            pulled = self.syncer.pull_repo(local)
            if not pulled.success:
                result.notes.append(f"Profile page: local copy not updated — {pulled.message}")

    # -- one repo --
    def _run_repo(self, config: RepoConfig, state: dict) -> RepoOutcome:
        out = RepoOutcome(config.name)
        if not config.enabled:
            out.status = "disabled"
            out.note("disabled in the registry — skipped")
            return out
        try:
            out.sensitive = sensitive.is_sensitive(config, self.registry.push_rules)
        except Exception:  # noqa: BLE001
            out.sensitive = True  # unknown counts as sensitive
        now = self.now()
        entry = state["repos"].get(config.name)
        if entry:
            due, problem = _retry_due(entry)
            label = entry.get("status", "retrying")
            last = f"{entry.get('step')}: {entry.get('error')}"
            if problem:
                out.note(f"loop state: {problem} — treated as due now")
            if due is not None and now < due and not self.dry_run:
                out.status = label if label == "needs-repair" else "waiting"
                out.step, out.error = entry.get("step"), entry.get("error")
                out.note(f"{label} (attempt {entry.get('attempts')}), next try after {due:%m-%d %H:%M} — {last}")
                return out
            out.note(f"last pass failed ({label}, attempt {entry.get('attempts')}) — {last}")
        try:
            self._steps(config, out)
        except StepFailure as failure:
            self._record_failure(state, config, out, failure.step, failure.error)
        except Exception as exc:  # noqa: BLE001 - one repo must never stop the rest
            self._record_failure(state, config, out, "unexpected", one_line(f"{type(exc).__name__}: {exc}"))
        else:
            if entry and not self.dry_run:
                del state["repos"][config.name]
                out.note("recovered — cleared from the repair list")
        return out

    def _record_failure(self, state: dict, config: RepoConfig, out: RepoOutcome, step: str, error: str) -> None:
        out.step, out.error = step, error
        if self.dry_run:
            out.status = "retrying"
            out.note(f"would fail at {step}: {error}")
            return
        now = self.now()
        entry = state["repos"].get(config.name) or {"repo": config.name, "first_seen": self._iso(now), "attempts": 0}
        entry.update(step=step, error=error, last_attempt=self._iso(now))
        entry["attempts"] = _attempts(entry) + 1
        if entry["attempts"] > MAX_RETRIES:
            entry["status"] = "needs-repair"
            entry["next_retry_at"] = self._iso(now + REPAIR_RECHECK)
        else:
            entry["status"] = "retrying"
            entry["next_retry_at"] = self._iso(now + RETRY_DELAYS[entry["attempts"] - 1])
        state["repos"][config.name] = entry
        out.status = entry["status"]
        out.note(f"FAILED at {step}: {error} — {entry['status']} (attempt {entry['attempts']})")

    def _steps(self, config: RepoConfig, out: RepoOutcome) -> None:
        path = config.get_full_local_path()
        if not path.exists():
            raise StepFailure("check", f"folder is missing: {path}")
        git_repo = GitRepo(path)
        if not git_repo.is_repo():
            raise StepFailure("check", "folder is not a git repo")
        if git_repo.get_commit_hash("HEAD") is None:
            out.status = "skipped"
            out.note("no commits yet — skipped")
            return
        busy = git_repo.operation_in_progress()
        if busy:
            out.status = "skipped"
            out.note(f"{busy} is in progress there — left alone this pass")
            return
        branch = git_repo.run(["branch", "--show-current"], check=False).stdout.strip()
        if branch != config.push_branch:
            raise StepFailure("check", f"checked out on '{branch or 'detached HEAD'}', "
                                       f"but the registry pushes '{config.push_branch}'")
        hook_problem = hook_syntax_problem(git_repo)
        if hook_problem:
            out.note(f"warning: {hook_problem}")

        findings = self._commit_step(config, git_repo, out)
        self._readme_step(config, git_repo, out)
        if findings:
            files = sorted({f.file for f in findings})
            raise StepFailure("scan", f"secret scan flagged {', '.join(files[:5])}; "
                                      "left unstaged, finding in reports/, repo not pushed")
        self._push_step(config, git_repo, out, hook_problem)

    def _readme_step(self, config: RepoConfig, git_repo: GitRepo, out: RepoOutcome) -> None:
        """README intro (C) and pictures (E). Never fatal: a README problem is
        noted and the push still happens."""
        try:
            self._readme(config, git_repo, out)
        except Exception as exc:  # noqa: BLE001
            out.note(f"README step skipped: {one_line(str(exc))}")

    def _readme(self, config: RepoConfig, git_repo: GitRepo, out: RepoOutcome) -> None:
        if config.repo_name == self._profile_repo():
            return  # the profile page is written by the profile step, never given README blocks
        root = git_repo.path
        dirty = git_repo.run(["status", "--porcelain", "--", *readme_intro.MANAGED_PATHS],
                             check=False).stdout.strip()
        if dirty:
            out.note("README.md or docs/screenshots has unsaved edits — README left alone this pass")
            return
        now = self.now()
        description = config.profile_description or infer_description(root, config.repo_name)
        facts = readme_intro.collect_facts(git_repo, config.repo_name.replace("_", " "), description,
                                           private_records=out.sensitive)
        existing = find_readme(root)
        readme = existing or (root / "README.md")
        if existing is None:
            text = readme_intro.generated_readme(facts, now, self._pictures_placeholder())
            action = "create README.md (what it is, how to run it, status, screenshots)"
        else:
            original = existing.read_text(encoding="utf-8", errors="replace")
            text, changed = readme_intro.refresh_intro(original, facts, now)
            action = "refresh the README's managed intro (code changed since it was written)" if changed else None
        text, picture_paths, picture_note = self._pictures(config, git_repo, out, text)
        if picture_note:
            out.note(picture_note)
        if existing is not None and text == existing.read_text(encoding="utf-8", errors="replace"):
            text = None
        if text is None and not picture_paths:
            return
        if action:
            out.note(("would " if self.dry_run else "") + action)
        if self.dry_run:
            return
        paths = list(picture_paths)
        if text is not None:
            readme.write_text(text, encoding="utf-8")
            paths.append(readme.name)
        git_repo.run(["add", "-A", "--", *paths])
        if git_repo.run(["diff", "--cached", "--quiet", "--", *paths], check=False).returncode == 0:
            return
        try:
            git_repo.run(["commit", "-q", "-m", "Update README (ghrp loop)", "--", *paths])
        except RuntimeError as exc:
            git_repo.unstage(paths)
            raise RuntimeError(f"README commit refused: {one_line(str(exc))}")
        out.note("README committed")

    def _pictures_placeholder(self) -> str:
        return "\n".join([screenshots.BLOCK_START, "## Screenshots", "",
                          "_Pictures are added here automatically._", screenshots.BLOCK_END])

    def _pictures(self, config: RepoConfig, git_repo: GitRepo, out: RepoOutcome,
                  text: str) -> tuple[str, list[str], Optional[str]]:
        """Pictures for the README (E). Returns (README text, picture paths to commit, note).

        Every repo gets a picture. A repo with its own `.ghrp/screenshots.py`
        that passes the real-data check gets its demo-data scenes; every other
        repo — and every repo holding private records that has no such script —
        gets the project-map card. No approval wait for either: both are
        safe by construction (Peter 2026-12-04; his 2026-10-15 no-real-data
        rule still decides what may be drawn)."""
        kind, problem = choose_pictures(config)
        if problem:
            out.note(f"{problem} — using the project-map card instead")
        if kind == "demo-scenes":
            done = self._scene_pictures(config, text)
            if done is not None:
                return done
        return self._card_pictures(config, git_repo, out, text)

    def _scene_pictures(self, config: RepoConfig, text: str) -> Optional[tuple[str, list[str], str]]:
        label = "demo-data scenes from .ghrp/screenshots.py"
        if self.dry_run:
            waiting = screenshots.load_drafts(self.data_dir, config.name)
            extra = f"; {len(waiting.shots)} waiting picture(s) would be published" if waiting else ""
            return text, [], f"pictures: {label} (retaken when the code changes, published without approval){extra}"
        refreshed = screenshots.refresh(config, self.data_dir)
        if refreshed.status == "error":
            if screenshots._published_paths(screenshots.extract_block(text)):
                return text, [], f"pictures: scene capture failed ({refreshed.message}); kept the published ones"
            return None  # nothing published yet: fall back to the card
        drafts = screenshots.load_drafts(self.data_dir, config.name)
        if not drafts:
            return text, [], f"pictures: {label}, up to date"
        new_text, paths = screenshots.place_drafts(config, drafts, text, note=screenshots.LOOP_NOTE)
        screenshots.discard(self.data_dir, config.name)
        return new_text, paths, f"pictures: published {len(drafts.shots)} {label}"

    def _card_pictures(self, config: RepoConfig, git_repo: GitRepo, out: RepoOutcome,
                       text: str) -> tuple[str, list[str], str]:
        label = "project-map card (folder names only" + (", top level only: private records)" if out.sensitive else ")")
        files = readme_intro.committed_files(git_repo)
        svg = project_card.build(files, text, config.repo_name.replace("_", " "), out.sensitive)
        rel = f"{screenshots.PUBLISHED_DIR.as_posix()}/{project_card.CARD_FILE}"
        target = git_repo.path / rel
        shot = screenshots.Shot(project_card.CARD_NAME, project_card.CAPTION, str(target))
        old_paths = screenshots._published_paths(screenshots.extract_block(text))
        new_text = screenshots.apply_block(text, screenshots.render_block([shot], note=project_card.NOTE))
        svg_changed = not target.exists() or target.read_text(encoding="utf-8", errors="replace") != svg
        if not svg_changed and new_text == text:
            return text, [], f"pictures: {label}, up to date"
        stale = [p for p in old_paths if p != rel and p.startswith(f"{screenshots.PUBLISHED_DIR.as_posix()}/")]
        if self.dry_run:
            return new_text, [rel] if svg_changed else [], f"pictures: would draw the {label}"
        target.parent.mkdir(parents=True, exist_ok=True)
        if svg_changed:
            target.write_text(svg, encoding="utf-8")
        for path in stale:
            (git_repo.path / path).unlink(missing_ok=True)
        return new_text, [rel] + stale, f"pictures: {label}"

    # -- step 1: WIP auto-commit --
    def _commit_step(self, config: RepoConfig, git_repo: GitRepo, out: RepoOutcome) -> list[Finding]:
        dirty = git_repo.list_dirty_files(untracked_all=True)
        if not dirty:
            return []
        allowed, ignored = filter_paths(dirty, self._ignore_patterns(config))
        root = git_repo.path
        keep, held = [], []
        reasons: set[str] = set()
        for rel in allowed:
            p = root / rel
            if rel.endswith("/") or ".worktrees/" in f"/{rel}" or "/.git/" in f"/{rel}":
                held.append(rel)  # a nested repo or worktree folder, never a file of this repo
                reasons.add("nested repo or worktree")
                continue
            why = sensitive.hold_reason(rel, out.sensitive)
            if why:
                held.append(rel)
                reasons.add(why)
                continue
            try:
                if p.is_file() and p.stat().st_size > MAX_FILE_BYTES:
                    held.append(rel)
                    reasons.add("over 50 MB")
                    continue
            except OSError:
                pass
            keep.append(rel)
        if held:
            out.note(f"held back {len(held)} file(s) for a person ({'; '.join(sorted(reasons))}): "
                     f"{', '.join(held[:5])}" + (" ..." if len(held) > 5 else ""))
        if not keep:
            if ignored and not held:
                out.note(f"{len(ignored)} uncommitted file(s), all covered by ignore rules")
            return []

        now = self.now()
        stamps = []
        for rel in keep:
            try:
                stamps.append(datetime.fromtimestamp((root / rel).lstat().st_mtime).astimezone())
            except OSError:
                continue  # a deletion has no timestamp of its own
        if stamps:
            oldest, newest = now - min(stamps), now - max(stamps)
            if oldest < MIN_AGE:
                out.note(f"{len(keep)} uncommitted file(s), oldest {_age(oldest)} old — "
                         "commits once they are 2 hours old")
                return []
            if newest < QUIET:
                out.note(f"{len(keep)} uncommitted file(s), one touched {_age(newest)} ago — "
                         "waiting for 30 quiet minutes")
                return []
        if self.dry_run:
            out.note(f"would auto-commit {len(keep)} file(s) as 'WIP auto-commit {now:%Y-%m-%d %H:%M}' "
                     "after a secret scan")
            return []

        staged_before = set(self._staged_among(git_repo, keep))  # what a person staged themselves
        git_repo.stage_files(keep)
        # Judge only what this commit will hold: a file a person staged by hand
        # that the loop will not commit is neither unstaged nor a push blocker.
        keep_set = set(keep)
        findings = [f for f in self.scan(git_repo) if f.file in keep_set]
        hit_files = sorted({f.file for f in findings})
        if hit_files:
            git_repo.unstage(hit_files)
            self._write_findings(config, findings, "found in uncommitted work; left unstaged")
        candidates = [f for f in keep if f not in hit_files]
        committed = self._staged_among(git_repo, candidates)
        if not committed:
            return findings
        try:
            # `git commit --pathspec-from-file` (same as `git commit -- <paths>`)
            # commits exactly these paths and leaves anything else a person
            # staged (a picture, a .env, a data file in a private-records repo)
            # staged and out of the commit. Paths go in on stdin, NUL-separated
            # and literal, so no file name is read as a pattern and no list is
            # too long for the command line.
            done = subprocess.run(
                ["git", "--literal-pathspecs", "commit", "-q", "-m", wip_message(now, committed),
                 "--pathspec-from-file=-", "--pathspec-file-nul"],
                cwd=git_repo.path, input="\0".join(committed), capture_output=True, text=True)
            if done.returncode != 0:
                raise RuntimeError("git commit failed: " + ((done.stderr or "").strip() or (done.stdout or "").strip()
                                                            or f"exit code {done.returncode}"))
        except RuntimeError as exc:
            # leave the index as we found it: unstage only what the loop staged
            git_repo.unstage([p for p in committed if p not in staged_before])
            raise StepFailure("commit", one_line(str(exc)))
        out.committed_files = len(committed)
        out.note(f"auto-committed {len(committed)} file(s)")
        return findings

    @staticmethod
    def _staged_among(git_repo: GitRepo, paths: list[str]) -> list[str]:
        """Of `paths`, those whose staged content differs from HEAD, in order."""
        staged: set[str] = set()
        for start in range(0, len(paths), 100):
            out = git_repo.run(["--literal-pathspecs", "diff", "--cached", "--name-only", "--no-renames", "-z",
                                "--", *paths[start:start + 100]], check=False).stdout
            staged.update(p for p in out.split("\0") if p)
        return [p for p in paths if p in staged]

    def _write_findings(self, config: RepoConfig, findings: list[Finding], context: str) -> None:
        if self.dry_run or not findings:
            return
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        now = self.now()
        target = self.reports_dir / f"loop_secret_findings_{now:%Y-%m-%d}.md"
        lines = [f"- {now:%Y-%m-%d %H:%M} · {config.name} · {f.type} · {f.file} line {f.line}"
                 + (f" (commit {f.commit})" if f.commit not in ("-", "") else "") + f" · {context}"
                 for f in findings]
        with open(target, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    # -- step 2+3: guarded push --
    def _push_step(self, config: RepoConfig, git_repo: GitRepo, out: RepoOutcome,
                   hook_problem: Optional[str]) -> None:
        push_config = config
        if not git_repo.get_remote_url("origin"):
            try:
                exists = self.syncer.github_api.repo_exists(config.repo_name)
            except Exception as exc:  # noqa: BLE001
                raise StepFailure("push", f"could not reach GitHub: {one_line(str(exc))}")
            if not exists:
                if out.sensitive and not sensitive.publish_ok(config):
                    out.status = "held"
                    out.note("not on GitHub yet; a private-records repo waits for a one-time check of its "
                             f"history before its first upload (then add tag '{sensitive.PUBLISH_OK_TAG}')")
                    return
                if config.visibility != "private":
                    # The loop only ever creates private repos; going public is a person's call.
                    push_config = config.model_copy(update={"visibility": "private"})
                out.note(f"{'would create' if self.dry_run else 'creating'} private GitHub repo "
                         f"{self._owner()}/{config.repo_name}")

        outgoing = self._count_outgoing(git_repo, config.push_branch)
        result = self.syncer.push_repo(push_config, auto_commit=False, skip_profile=True, dry_run=self.dry_run)
        if not result.success:
            error = one_line(result.record.error or result.message)
            if "Secret-scan guardrail" in error:
                detail = (result.record.error or "").splitlines()[1:]
                self._write_findings(config, [Finding(type="OUTGOING", file=one_line(" ".join(detail), 300))],
                                     "found in commits waiting to be pushed; repo not pushed")
                raise StepFailure("scan", error)
            if hook_problem:
                error = f"{hook_problem}; git said: {error}"
            raise StepFailure("push", error)
        status = result.record.status
        if status is PushStatus.SKIPPED:
            out.note("nothing to push")
        elif status is PushStatus.DRY_RUN:
            out.note(f"push: {result.message}" + (f" — {outgoing} commit(s)" if outgoing else ""))
            if hook_problem:
                out.note(f"push will fail until the {hook_problem.split(' hook')[0]} hook is repaired")
        else:
            out.status = "pushed"
            out.pushed_commits = outgoing
            out.note(f"pushed {outgoing} commit(s)")

    def _count_outgoing(self, git_repo: GitRepo, branch: str) -> int:
        ref = f"origin/{branch}"
        rng = f"{ref}..HEAD" if git_repo.get_commit_hash(ref) else "HEAD"
        out = git_repo.run(["rev-list", "--count", rng], check=False).stdout.strip()
        return int(out) if out.isdigit() else 0


def choose_pictures(config: RepoConfig) -> tuple[str, Optional[str]]:
    """'demo-scenes' or 'project-map', plus why a scene script was refused.
    There is no third kind: nothing that could show real data is ever drawn."""
    if screenshots.has_scenes(config):
        problem = screenshots.scene_script_problem(config)
        if problem is None:
            return "demo-scenes", None
        return "project-map", problem
    return "project-map", None


def format_outcome(o: RepoOutcome) -> str:
    tag = " [private records]" if o.sensitive else ""
    head = f"{o.repo}{tag}: {o.status}"
    return "\n".join([head] + [f"    · {line}" for line in o.lines])


def format_result(result: LoopResult) -> str:
    lines = [f"ghrp loop {'DRY RUN — nothing was changed' if result.dry_run else 'pass'}"]
    if result.registered:
        verb = "would register" if result.dry_run else "registered"
        lines.append(f"Auto-register: {verb} {len(result.registered)}: " + ", ".join(
            f"{c.name} ({c.visibility})" for c in result.registered))
    else:
        lines.append("Auto-register: nothing new")
    skipped = [s for s in result.skipped_folders if s.reason not in ("archive",)]
    if skipped:
        lines.append("Folders left out: " + "; ".join(f"{s.folder} ({s.reason})" for s in skipped))
    counts = {}
    for o in result.outcomes:
        counts[o.status] = counts.get(o.status, 0) + 1
    lines.append("Repos: " + ", ".join(f"{n} {s}" for s, n in sorted(counts.items())))
    lines += result.notes
    return "\n".join(lines)

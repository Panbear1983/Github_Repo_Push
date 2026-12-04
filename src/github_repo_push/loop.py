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

from github_repo_push import discover, sensitive
from github_repo_push.git_ops import GitRepo
from github_repo_push.ignore import filter_paths
from github_repo_push.models import PushStatus, RepoConfig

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


def wip_message(when: datetime, files: list[str]) -> str:
    lines = [f"WIP auto-commit {when:%Y-%m-%d %H:%M}", "",
             "Committed by the ghrp loop: these changes sat uncommitted for over 2 hours.", "", "Files:"]
    lines += [f"- {f}" for f in files[:60]]
    if len(files) > 60:
        lines.append(f"- ... and {len(files) - 60} more")
    return "\n".join(lines)


# ---- state -------------------------------------------------------------------

def load_state(data_dir: Path) -> dict:
    try:
        state = json.loads((data_dir / "loop_state.json").read_text())
    except (OSError, ValueError):
        state = {}
    state.setdefault("repos", {})
    return state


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
                 dry_run: bool = False, echo: Optional[Callable[[str], None]] = None):
        self.registry = registry
        self.syncer = syncer
        self.data_dir = data_dir
        self.reports_dir = reports_dir
        self.base_dir = base_dir
        self.now = now or (lambda: datetime.now().astimezone())
        self.scan = scan or scan_staged
        self.dry_run = dry_run
        self.echo = echo or (lambda _line: None)
        # Jarvis gets the report; nobody gets a Telegram alert from inside the scan.
        self.syncer.alerts = False
        self.syncer.capture_push_output = True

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
            state = load_state(self.data_dir)
            self._register(result)
            for config in list(self.registry.repos):
                outcome = self._run_repo(config, state)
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
        """Hook for the steps that run once per pass after every repo."""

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
            due = datetime.fromisoformat(entry["next_retry_at"])
            label = entry.get("status", "retrying")
            last = f"{entry.get('step')}: {entry.get('error')}"
            if now < due and not self.dry_run:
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
        entry["attempts"] = int(entry.get("attempts", 0)) + 1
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
        """README intro + pictures; added by the README/screenshots steps."""

    # -- step 1: WIP auto-commit --
    def _commit_step(self, config: RepoConfig, git_repo: GitRepo, out: RepoOutcome) -> list[Finding]:
        dirty = git_repo.list_dirty_files(untracked_all=True)
        if not dirty:
            return []
        allowed, ignored = filter_paths(dirty, self._ignore_patterns(config))
        root = git_repo.path
        keep, held = [], []
        for rel in allowed:
            p = root / rel
            if out.sensitive and sensitive.is_data_like(rel):
                held.append(rel)
                continue
            try:
                if p.is_file() and p.stat().st_size > MAX_FILE_BYTES:
                    held.append(rel)
                    continue
            except OSError:
                pass
            keep.append(rel)
        if held:
            reason = "data-like files in a private-records repo, or over 50 MB"
            out.note(f"held back {len(held)} file(s) ({reason}): {', '.join(held[:5])}"
                     + (" ..." if len(held) > 5 else ""))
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

        git_repo.stage_files(keep)
        findings = self.scan(git_repo)
        hit_files = sorted({f.file for f in findings})
        if hit_files:
            git_repo.unstage(hit_files)
            self._write_findings(config, findings, "found in uncommitted work; left unstaged")
        committed = [f for f in keep if f not in hit_files]
        if not git_repo.has_staged_changes():
            return findings
        try:
            git_repo.run(["commit", "-q", "-m", wip_message(now, committed)])
        except RuntimeError as exc:
            git_repo.unstage(committed)  # leave the tree exactly as we found it
            raise StepFailure("commit", one_line(str(exc)))
        out.committed_files = len(committed)
        out.note(f"auto-committed {len(committed)} file(s)")
        return findings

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

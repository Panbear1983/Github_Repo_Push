# Github_Repo_Push

Unified repository dashboard and push manager for the Panbear1983 GitHub account.
Consolidates and supersedes [Github_Push_Automator](https://github.com/Panbear1983/Github_Push_Automator) (archived 2026-08-17).

<!-- ghrp:screenshots-start -->
## Screenshots

> Taken automatically from demo data by the push tool's screenshot engine — never from real data.

![Every project at a glance: sync status, uncommitted changes, last push times and open pull requests.](docs/screenshots/1_overview.png)

*Every project at a glance: sync status, uncommitted changes, last push times and open pull requests.*

![Open any project in place to browse its folders and files.](docs/screenshots/2_folder_tree.png)

*Open any project in place to browse its folders and files.*

![Search file and folder names across every project at once.](docs/screenshots/3_search.png)

*Search file and folder names across every project at once.*

<!-- ghrp:screenshots-end -->

## Features

- **Repo Registry**: Config-driven management of all local/remote repos (`config/repos.yaml`)
- **Push Manager**: Systematic push with ignore-pattern staging, secret-scan guardrail, dry-run, and audit logging
- **README Generation**: Creates a README.md for repos that lack one before publishing
- **Profile README**: Maintains `Panbear1983/Panbear1983` — full regeneration from config (byte-identical to the live README) plus a surgical per-entry editor
- **Ad-hoc Push**: `ghrp adhoc` publishes whatever repo you're standing in, registry or not
- **Dashboard**: Textual TUI control panel — sync status, dirty flag, GitHub push dates, plus push/add actions driving the same guarded machinery as the CLI

## Quick Start

```bash
# From the repo root (or install with: pip install -e .)
export PYTHONPATH=src

# List registered repos / check sync status
python3 -m github_repo_push.cli registry-list
python3 -m github_repo_push.cli status-all

# Push a repo (dry-run first; dry-run is strictly read-only)
python3 -m github_repo_push.cli push Alpaca_Paper_Trader --dry-run
python3 -m github_repo_push.cli push Alpaca_Paper_Trader

# Push everything (dirty repos are skipped unless --commit)
python3 -m github_repo_push.cli push-all --dry-run
python3 -m github_repo_push.cli push-all --commit

# Ad-hoc: publish the repo you're standing in
python3 -m github_repo_push.cli adhoc . --description "Short description." --register

# Profile README
python3 -m github_repo_push.cli profile-preview
python3 -m github_repo_push.cli profile-update --push

# Dashboard
./dashboard.sh
```

## Commands

| Command | Description |
|---------|-------------|
| `registry-init` | Scan local + remote, create/refresh `config/repos.yaml` |
| `registry-list` | List registered repos |
| `status-all` | Sync status for every enabled repo |
| `push <repo> [--dry-run] [--force] [-m msg] [--update-profile]` | Push one repo |
| `push-all [--dry-run] [--only-changed] [--commit]` | Push the fleet (dirty repos skipped without `--commit`) |
| `adhoc [path] [--description d] [--visibility v] [--skip-profile] [--register]` | Registry-less push of an arbitrary repo |
| `ensure-readme [path]` | Generate README.md if missing |
| `profile-preview` | Render the profile README to stdout |
| `profile-update [--push]` | Regenerate (and optionally push) the profile README |
| `dashboard` | Launch the Textual TUI control panel |
| `pull <repo>` | Fast-forward a repo from GitHub (refuses on dirty or diverged) |
| `reconcile [--prune]` | Compare the registry with the live GitHub account |
| `profile-suggest <repo> [--apply]` | Claude drafts the repo's profile-page line from its own README |
| `profile-intro [--file f]` | Show or replace the hand-written profile intro |
| `screenshots refresh [repo] [--force]` | Take README pictures from a repo's dashboard on demo data (held as drafts) |
| `screenshots status` | README facts per repo and pictures waiting for approval |
| `screenshots approve <repo>` / `discard <repo>` | Publish or throw away a repo's waiting pictures |
| `loop [--dry-run] [--install] [--base DIR]` | The closed loop: register new repos, commit stale work, push every repo, keep READMEs, pictures and the profile page current (see below) |

### The closed loop (`ghrp loop`)

Peter, 2026-12-04: commit and push every repo, even when its build is broken
or it "makes no sense" — "we can come back and fix it later" — with no human
in the loop. One pass, run hourly by launchd:

1. **Auto-register.** Every git repo directly under `~/GitHub` that the
   registry doesn't know yet is added, **private** unless GitHub already
   shows that exact repo as public. Skipped: `_archive`, worktree copies
   (`*-wt`, `.worktrees`, linked worktrees), folders that aren't repos, repos
   with no commits, a detached HEAD, non-GitHub origins and clones of other
   people's repos. Existing entries are never edited; nothing is ever made
   public. Private repos get a generic description (repos.yaml is public).
2. **Every repo on its own** (one failure never stops the next):
   - **WIP auto-commit** when uncommitted work is 2+ hours old and nothing
     was touched for 30 minutes: `WIP auto-commit <date>` listing the files.
     Ignore rules apply; the files about to be committed are secret-scanned
     first and a hit is unstaged, written to `reports/loop_secret_findings_<date>.md` (type,
     file, line — never the value) and that repo is not pushed. Never
     auto-committed: pictures/recordings/office files (they can't be scanned
     and may show real data), nested repos/worktrees, files over 50 MB, and in
     repos holding private records anything that isn't source code. The commit
     holds exactly the files that passed (`git commit --pathspec-from-file`,
     names taken literally) and its message lists exactly those; anything a
     person staged by hand that the rules hold back stays staged and out of it.
   - **README** (never fatal): a missing README.md is created with *What it
     is* (two plain sentences), *How to run it*, *Status* and *Screenshots*.
     An existing README keeps every hand-written word; only text between
     `<!-- ghrp:intro-start/end -->` is refreshed, and only when the code
     changed since its `refreshed` stamp. A README with unsaved edits is left
     alone. The profile repo is never given these blocks.
   - **Pictures for every README**, never real data (Peter's 2026-10-15
     rule): the repo's own `.ghrp/screenshots.py` demo-data scenes if it
     passes the real-data check (no `.env`, environment variables, home-folder
     or `/Users` paths, databases, CSV/Excel, keychain, network, or ghrp's real
     registry), otherwise a **project-map card** (`docs/screenshots/project-map.svg`)
     drawn from committed folder names and the README headline only — for
     repos holding private records, the repo name and top-level folders only.
     Both are published without waiting for approval.
   - **Push** through the same guarded path as `push`: secret scan of every
     outgoing commit, behind/diverged refused, never forced. Tests and builds
     are never run, so they never block a push. A repo with no GitHub copy is
     created **private**; a repo holding private records waits for a one-time
     history check before its first upload (add the tag `publish-ok`).
   - **Failures** (hook error, refused push, network, scan hit) are recorded in
     `data/loop_state.json` as `{repo, step, error, first_seen, attempts}`,
     retried after 1 h, 2 h and 4 h, then marked **needs-repair** and rechecked
     once a day; success clears the entry. A hook with a shell syntax error is
     named as such. A damaged state file never stops a pass: an unreadable
     file is copied to `data/loop_state.json.bak-<time>` and starts fresh, and
     an entry with a missing, unreadable or time-zone-less retry time is
     simply tried now (noted on that repo).
3. **Profile page.** When a public repo is added, a public repo's description
   changes, or a repo turns private in the registry, `Panbear1983/Panbear1983`
   is updated (regenerated from config if the live page still matches it,
   otherwise only the affected lines change so hand edits survive) and pushed
   after the same secret scan. Private repos are never listed. No registry
   change, no push. The first pass only records the registry.
4. **Report.** Once a day after 21:00 (`GHRP_LOOP_REPORT_HOUR`) Jarvis — and
   only Jarvis — is woken with one plain summary (`hermes -p orchestrator -z`,
   override `GHRP_LOOP_WAKE_CMD`): repos pushed, auto-registered,
   needs-repair with the error on one line, held. Copy in
   `reports/loop_summary_<date>.md`. No Telegram.

```bash
PYTHONPATH=src python3 -m github_repo_push.cli loop --dry-run   # per-repo plan, changes nothing
PYTHONPATH=src python3 -m github_repo_push.cli loop --install   # prints the launchd job + commands; installs nothing
```

The launchd job (`com.panbear.ghrp-loop`, hourly) is installed by Jarvis from
the `--install` text; the checked-in template is
`scripts/launchd/com.panbear.ghrp-loop.plist.template`. The 09:00 drift job is
separate and unchanged.

### Dashboard

Rows stream in as repo states arrive (parallel fetch, progress in the header).
Columns: Repo, Status, Dirty (uncommitted worktree), Local/Remote Branch,
Size, **GitHub Push** (the account's real `pushedAt`) and **ghrp Push** (this
tool's audit log). Key bindings:

| Key | Action |
|-----|--------|
| `p` | Push the selected repo — confirm modal shows what will be committed/skipped, with a Dry-run option |
| `u` | Pull the selected repo (fast-forward only) |
| `a` | Add a repo to GitHub without the browser: pick an unregistered local folder (or type a path), choose visibility, and it registers, `gh repo create`s, and pushes |
| `o` | Open pull requests on the selected repo |
| `i` | Draft the selected repo's profile-page description with Claude; edit, then apply |
| `e` | Edit the protected intro at the top of the profile page |
| `s` | README screenshots: README facts, pictures waiting for approval (open / approve + push / discard), or take new ones |
| `enter` | Expand a repo's folders in place, or reveal a file in Finder |
| `/` | Search file and folder names across every repo |
| `r` | Refresh all rows (also re-reads the registry) |
| `q` | Quit |

All dashboard actions run the same `Syncer` path as the CLI, so ignore
patterns, the secret scan, and branch protections always apply; outcomes are
appended to the audit log and shown in the log pane.

### README screenshots

A repo opts in by adding `.ghrp/screenshots.py`, which drives that repo's own
dashboard on **demo data only** and saves one picture per scene (this repo's
script is the reference). The engine turns them into PNGs and holds them as
drafts outside the repo. The daily drift job retakes pictures only when a
repo's committed content changed, keeps them only if they differ from what's
published, and lists anything waiting in its report — it never publishes.
Approving (dashboard `s`, or `screenshots approve`) writes `docs/screenshots/`
and a marked block in README.md, commits exactly those paths, and pushes
through the normal guarded path. Nothing outside the marked block is touched.

## Configuration

Canonical config lives in this repo's `config/` directory:

- `repos.yaml` — the registry: local path, remote, branches, per-repo ignore patterns, profile metadata, `enabled` flag
- `profile_readme.yaml` — profile README sections/entries (titles, sub-path links, heading levels, preambles); mirrors the live README
- `push_rules.yaml` — global defaults: owner, commit message template, global ignore patterns, protected branches

Runtime data (append-only `push_history.jsonl` audit log) lives in
`~/.hermes/profiles/orchestrator/github_repo_push/data/`.

Overrides: `GHRP_CONFIG_DIR`, `GHRP_DATA_DIR`.

## Zero-Trust Secret Policy (Standing Rule)

Every repository under `~/GitHub` (public and private) follows a zero-trust credential rule:

1. **Keys only in `.env` (gitignored)**: Real API keys, tokens, passwords, and webhook URLs live exclusively in a gitignored `.env` file (or an external secret store outside the repo). Only placeholder templates (`.env.example`, `.env.sample`, `.env.template`, `.env.dist`) may be tracked.
2. **Code reads environment variables**: Code and scripts read credentials via `os.environ` / `os.getenv` at runtime — never hardcode or assign keys in source files (e.g. `os.environ['APCA_API_KEY_ID'] = 'PK...'` is forbidden).
3. **No keys in code, tests, or docs**: Never commit real or live-shaped credentials in code, tests, notebooks, or documentation. Tests that exercise secret scanning build synthetic fake values at runtime.
4. **Four-layer enforcement**:
   - **Shared value-based + generic scanner (`scripts/secret_scan.sh`)**: Dependency-free (`bash` + `grep` + `awk`) scanner matching provider token shapes (Alpaca `PK`/`AK` IDs and 40-char secrets near `APCA`/`ALPACA`, Telegram bot tokens, OpenAI `sk-`, Anthropic `sk-ant-`, OpenRouter `sk-or-v1-`, Google `AIza`/`GOCSPX-`, GitHub `ghp_`/`gho_`/`github_pat_`, Brave `BSA...`, Slack, Discord, Stripe, AWS `AKIA`/`ASIA`, private keys), generic high-entropy assignments (`os.environ[...] = '...'`, dict/bracket forms, standard assignments), and blocked staged filenames. Reports only `TYPE`, `file`, `line`, and `commit` — never the secret value. Supports inline `secretscan:allow` and per-repo `.secretscan-allow`.
   - **Fleet pre-commit hook (`scripts/install_hooks.sh`)**: Idempotently installs a `pre-commit` hook (`git diff --cached`) across all git repos under `~/GitHub` while chaining and preserving any existing hooks (`core.hooksPath`, `.git/hooks/pre-commit`, and worktrees).
   - **Per-commit push scan + DM alert**: `ghrp` scans every outgoing commit (`git log -p`) on push and sends a DM-only Telegram alert to Peter if a push is refused.
   - **Standing agent template (`docs/template/AGENTS_CLAUDE_TEMPLATE.md`)**: Drop-in standing rule template for new and existing repositories' `AGENTS.md` and `CLAUDE.md` files.

## Safety model

- **Dry-run never mutates**: no staging, no commits, no remote creation.
- **Ignore patterns are enforced**: staging is file-by-file; `.env`, DBs, caches, logs never enter a commit made by this tool.
- **Secret scan + DM alert**: pushes run `scripts/secret_scan.sh` per commit (`git log -p`) over the outgoing range for all repos and are blocked on a hit, sending a DM-only Telegram alert to Peter with the zero-secret finding location.
- **Pre-commit hook across `~/GitHub`**: `scripts/install_hooks.sh` wires `scripts/secret_scan.sh` into every local repo's `pre-commit` hook while chaining pre-existing hooks.
- **No blind fleet commits**: `push-all` skips dirty worktrees unless `--commit` is explicit.
- **Diverged/behind refusal**: pushes are refused when local is behind or diverged unless `--force` (uses `--force-with-lease`).
- **Profile fidelity**: the generator's output is locked byte-identical to the live profile README by a golden test.
- **Screenshots, safe by construction**: pictures can't be scanned for secrets, so scenes use demo data (and a scene script that reaches for real data is refused) or are a folder-names-only project map. Manual `screenshots refresh` / drift drafts still wait for an explicit approve; the loop publishes safe pictures directly.
- **Loop never goes public**: auto-registered repos are private unless GitHub already says public, repos the loop creates on GitHub are always private, and repos holding private records wait for a one-time check before their first upload.

## Layout

```
config/                      # canonical config (version-controlled)
docs/template/               # standing zero-trust secret rule template (AGENTS_CLAUDE_TEMPLATE.md)
scripts/secret_scan.sh       # shared value-based + generic secret scanner (bash + grep + awk)
scripts/install_hooks.sh     # idempotent pre-commit hook installer for ~/GitHub repos
src/github_repo_push/
  cli.py                     # click CLI (flat commands listed above)
  models.py                  # pydantic models
  registry.py                # registry + profile/push-rules config load/save
  syncer.py                  # push workflow + audit history
  git_ops.py                 # git wrapper
  github_api.py              # gh CLI wrapper
  ignore.py                  # ignore-pattern staging filter
  readme_gen.py              # target-repo README generation (ported)
  profile_markdown.py        # surgical profile-entry editor (ported)
  profile_readme.py          # full profile README generation
  profile_ai.py              # Claude-drafted profile descriptions
  screenshots.py             # README screenshot engine (drafts, approve, stats, real-data check)
  loop.py                    # `ghrp loop`: the closed commit-and-push loop
  loop_routine.py            # launchd template / --install text for the loop
  discover.py                # auto-register repos under ~/GitHub
  sensitive.py               # which repos hold private records; what the loop never auto-commits
  readme_intro.py            # managed README intro (what / how to run / status)
  project_card.py            # folder-names-only project-map picture
  profile_sync.py            # profile page follows registry changes
  tui_app.py                 # Textual dashboard
.ghrp/screenshots.py         # this repo's own demo-data screenshot scenes
  dashboard.py               # dashboard data aggregation
scripts/launchd/             # launchd template for the loop
tests/                       # unittest suite incl. profile golden test
dashboard.sh                 # TUI launcher (PYTHONPATH wrapper)
```

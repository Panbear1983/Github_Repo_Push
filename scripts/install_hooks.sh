#!/bin/bash
# Idempotent installer for the zero-trust pre-commit secret-scan hook across ~/GitHub.
#
# Usage:
#   install_hooks.sh [root_or_repo_dir]
#
# Behavior:
#   - If given a single git repository (or worktree), installs/verifies the hook in it.
#   - Otherwise iterates every subdirectory under the root directory (default: ~/GitHub),
#     skipping non-git directories (while also discovering nested git worktrees such as
#     Travel_Agent-wt/*).
#   - Runs scripts/secret_scan.sh on staged changes (git diff --cached --no-color).
#   - Preserves and chains any existing pre-commit hook (never overwrites):
#       * Existing untracked pre-commit hook -> moved to pre-commit.pre-secretscan and chained.
#       * Existing core.hooksPath pointing to tracked in-repo hooks (e.g. scripts/git-hooks) ->
#         preserved untouched (working tree stays clean), recorded in local git config
#         secretscan.chainedHooksPath, core.hooksPath redirected to .git/hooks, and all
#         executable hooks in the tracked hooks directory are chained.
#       * Existing core.hooksPath pointing to an untracked custom hooks directory ->
#         installed directly in that hooks directory (chaining any existing pre-commit)
#         as well as in the common .git/hooks directory.
#       * Git worktrees -> resolved via --git-common-dir so the shared hooks directory
#         protects the main worktree and every linked worktree.
#   - Re-running is a no-op when already installed.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
SCANNER_PATH="$SCRIPT_DIR/secret_scan.sh"
MARKER="# GHRP_ZERO_TRUST_SECRET_SCAN_HOOK"
TARGET_ROOT="${1:-$HOME/GitHub}"

if [ ! -f "$SCANNER_PATH" ]; then
  echo "ERROR: secret_scan.sh not found at $SCANNER_PATH" >&2
  exit 1
fi

build_hook_content() {
  cat <<EOF
#!/bin/bash
$MARKER
# Zero-trust pre-commit secret scan hook installed by Github_Repo_Push/scripts/install_hooks.sh.
# Chains any pre-existing pre-commit hook first, then scans staged additions.
set -uo pipefail

HOOK_DIR="\$(cd "\$(dirname "\${BASH_SOURCE[0]}")" && pwd -P)"

# 1) Chain preserved pre-existing hook in the same hooks directory, if any.
if [ -x "\$HOOK_DIR/pre-commit.pre-secretscan" ]; then
  "\$HOOK_DIR/pre-commit.pre-secretscan" "\$@" || exit \$?
fi

# 2) Chain original core.hooksPath/pre-commit if core.hooksPath was redirected from a tracked dir.
CHAINED_HP="\$(git config --local --get secretscan.chainedHooksPath 2>/dev/null || true)"
if [ -n "\$CHAINED_HP" ]; then
  TOP="\$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
  case "\$CHAINED_HP" in
    /*) CHAINED_HOOK="\$CHAINED_HP/pre-commit" ;;
    *)  CHAINED_HOOK="\$TOP/\$CHAINED_HP/pre-commit" ;;
  esac
  if [ -x "\$CHAINED_HOOK" ] && [ ! "\$CHAINED_HOOK" -ef "\$HOOK_DIR/pre-commit" ]; then
    "\$CHAINED_HOOK" "\$@" || exit \$?
  fi
fi

# 3) Run the shared zero-trust value + generic secret scanner on staged changes.
SCANNER="$SCANNER_PATH"
if [ ! -f "\$SCANNER" ]; then
  echo "secret-scan pre-commit: scanner missing at \$SCANNER (refusing commit)" >&2
  exit 1
fi

export STAGED_FILES="\$(git diff --cached --name-only --diff-filter=d)"
export SECRETSCAN_ACTION="Commit"
exec bash "\$SCANNER" git diff --cached --no-color
EOF
}

HOOK_CONTENT="$(build_hook_content)"

write_hook_into_dir() {
  local hooks_dir="$1"
  local hook_file="$hooks_dir/pre-commit"
  local backup_file="$hooks_dir/pre-commit.pre-secretscan"
  local changed=0
  local note=""

  mkdir -p "$hooks_dir"

  if [ -f "$hook_file" ] || [ -L "$hook_file" ]; then
    if grep -qF "$MARKER" "$hook_file" 2>/dev/null; then
      local current
      current="$(cat "$hook_file")"
      if [ "$current" != "$HOOK_CONTENT" ]; then
        printf '%s\n' "$HOOK_CONTENT" > "$hook_file"
        chmod +x "$hook_file"
        changed=1
      elif [ ! -x "$hook_file" ]; then
        chmod +x "$hook_file"
        changed=1
      fi
    else
      if [ ! -e "$backup_file" ]; then
        mv "$hook_file" "$backup_file"
        chmod +x "$backup_file" 2>/dev/null || true
      fi
      printf '%s\n' "$HOOK_CONTENT" > "$hook_file"
      chmod +x "$hook_file"
      changed=1
      note="chained-existing"
    fi
  else
    printf '%s\n' "$HOOK_CONTENT" > "$hook_file"
    chmod +x "$hook_file"
    changed=1
  fi

  if [ -x "$backup_file" ] && [ -z "$note" ]; then
    note="chained-existing"
  fi

  if [ "$changed" -eq 1 ]; then
    echo "changed:${note:-installed}"
  else
    echo "unchanged:${note:-installed}"
  fi
}

# The forwarder text lives in its own function on purpose. Building it with a
# heredoc inside "$(...)" breaks on macOS's bash 3.2: the ")" of the case
# pattern "/*)" closes the command substitution early, which on 2026-11-26
# wrote six pre-push hooks with a syntax error (and a stray "EOF" / ")" tail).
build_forwarder_content() {
  local bname="$1"
  cat <<EOF
#!/bin/bash
$MARKER
# Pass-through wrapper for tracked $bname hook.
TOP="\$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
CHAINED_HP="\$(git config --local --get secretscan.chainedHooksPath 2>/dev/null || true)"
[ -n "\$CHAINED_HP" ] || exit 0
case "\$CHAINED_HP" in
  /*) TARGET="\$CHAINED_HP/$bname" ;;
  *)  TARGET="\$TOP/\$CHAINED_HP/$bname" ;;
esac
if [ -x "\$TARGET" ]; then
  exec "\$TARGET" "\$@"
fi
EOF
}

ensure_other_tracked_hooks_forwarded() {
  local src_hp_dir="$1"
  local dst_hooks_dir="$2"
  local changed=0
  [ -d "$src_hp_dir" ] || return 0
  for h in "$src_hp_dir"/*; do
    [ -f "$h" ] && [ -x "$h" ] || continue
    local bname
    bname="$(basename "$h")"
    case "$bname" in
      pre-commit|_*.sh|*.sample) continue ;;
    esac
    local dst="$dst_hooks_dir/$bname"
    local fwd_content
    fwd_content="$(build_forwarder_content "$bname")"
    if [ ! -f "$dst" ]; then
      printf '%s\n' "$fwd_content" > "$dst"
      chmod +x "$dst"
      changed=1
    elif grep -qF "$MARKER" "$dst" 2>/dev/null; then
      if [ "$(cat "$dst")" != "$fwd_content" ]; then
        printf '%s\n' "$fwd_content" > "$dst"
        chmod +x "$dst"
        changed=1
      fi
    fi
  done
  return $changed
}

install_for_repo() {
  local repo_path="$1"
  local label="$2"
  local top common_dir abs_common_dir common_hooks_dir hp abs_hp_dir

  top="$(git -C "$repo_path" rev-parse --show-toplevel 2>/dev/null)" || return 1
  common_dir="$(git -C "$repo_path" rev-parse --git-common-dir 2>/dev/null)" || return 1
  case "$common_dir" in
    /*) abs_common_dir="$common_dir" ;;
    *)  abs_common_dir="$(cd "$repo_path" && cd "$common_dir" && pwd -P)" ;;
  esac
  common_hooks_dir="$abs_common_dir/hooks"

  hp="$(git -C "$repo_path" config --local --get core.hooksPath 2>/dev/null || true)"
  local config_changed=0
  local extra_note=""

  if [ -n "$hp" ]; then
    case "$hp" in
      /*) abs_hp_dir="$hp" ;;
      *)  abs_hp_dir="$top/$hp" ;;
    esac
    if [ -d "$abs_hp_dir" ] && [ "$(cd "$abs_hp_dir" && pwd -P)" != "$(mkdir -p "$common_hooks_dir" && cd "$common_hooks_dir" && pwd -P)" ]; then
      # Check whether pre-commit in core.hooksPath is tracked by git.
      if [ -f "$abs_hp_dir/pre-commit" ] && git -C "$top" ls-files --error-unmatch "$abs_hp_dir/pre-commit" >/dev/null 2>&1; then
        # Tracked in-repo hook: preserve untouched so working tree stays clean,
        # record in secretscan.chainedHooksPath, and redirect hooks to .git/hooks.
        git -C "$repo_path" config --local secretscan.chainedHooksPath "$hp"
        git -C "$repo_path" config --local --unset core.hooksPath
        ensure_other_tracked_hooks_forwarded "$abs_hp_dir" "$common_hooks_dir" || config_changed=1
        config_changed=1
        extra_note="chained-hooksPath:$hp"
      else
        # Untracked custom hooksPath directory: install directly into it (chaining any existing hook).
        local hp_res
        hp_res="$(write_hook_into_dir "$abs_hp_dir")"
        case "$hp_res" in
          changed:*) config_changed=1 ;;
        esac
        extra_note="hooksPath:$hp"
      fi
    fi
  fi

  local existing_chained_hp
  existing_chained_hp="$(git -C "$repo_path" config --local --get secretscan.chainedHooksPath 2>/dev/null || true)"
  if [ -n "$existing_chained_hp" ]; then
    local abs_existing_hp
    case "$existing_chained_hp" in
      /*) abs_existing_hp="$existing_chained_hp" ;;
      *)  abs_existing_hp="$top/$existing_chained_hp" ;;
    esac
    ensure_other_tracked_hooks_forwarded "$abs_existing_hp" "$common_hooks_dir" || config_changed=1
    [ -z "$extra_note" ] && extra_note="chained-hooksPath:$existing_chained_hp"
  fi

  local res state detail
  res="$(write_hook_into_dir "$common_hooks_dir")"
  state="${res%%:*}"
  detail="${res#*:}"
  [ -n "$extra_note" ] && detail="$extra_note"

  if [ -f "$repo_path/.git" ]; then
    detail="worktree->$(basename "$(dirname "$abs_common_dir")") (${detail})"
  fi

  if [ "$state" = "changed" ] || [ "$config_changed" -eq 1 ]; then
    printf 'INSTALLED  %-56s [%s]\n' "$label" "$detail"
    INSTALLED_COUNT=$((INSTALLED_COUNT + 1))
  else
    printf 'UNCHANGED  %-56s [%s]\n' "$label" "$detail"
    UNCHANGED_COUNT=$((UNCHANGED_COUNT + 1))
  fi
}

INSTALLED_COUNT=0
UNCHANGED_COUNT=0
SKIPPED_COUNT=0
WORKTREE_COUNT=0

# Single-repo mode if TARGET_ROOT itself has a .git directory/file and no child git repos are being scanned,
# or if TARGET_ROOT is not ~/GitHub and has .git.
if [ -e "$TARGET_ROOT/.git" ] && [ "$(cd "$TARGET_ROOT" && pwd -P)" != "$(cd "$HOME/GitHub" 2>/dev/null && pwd -P || echo '')" ]; then
  install_for_repo "$TARGET_ROOT" "$(basename "$TARGET_ROOT")"
  printf 'Summary: %d installed, %d unchanged, %d skipped\n' "$INSTALLED_COUNT" "$UNCHANGED_COUNT" "$SKIPPED_COUNT"
  exit 0
fi

for d in "$TARGET_ROOT"/*/; do
  [ -d "$d" ] || continue
  d="${d%/}"
  name="$(basename "$d")"
  if [ -e "$d/.git" ]; then
    install_for_repo "$d" "$name"
  else
    # Check whether this non-git container directory holds git worktrees (e.g. Travel_Agent-wt/*).
    found_wt=0
    for sub in "$d"/*/; do
      [ -d "$sub" ] || continue
      sub="${sub%/}"
      if [ -f "$sub/.git" ]; then
        found_wt=1
        WORKTREE_COUNT=$((WORKTREE_COUNT + 1))
        install_for_repo "$sub" "$name/$(basename "$sub")"
      fi
    done
    if [ "$found_wt" -eq 0 ]; then
      printf 'SKIPPED    %-56s [not a git repository]\n' "$name"
      SKIPPED_COUNT=$((SKIPPED_COUNT + 1))
    else
      printf 'CONTAINER  %-56s [worktree container: handled linked worktrees above]\n' "$name"
      SKIPPED_COUNT=$((SKIPPED_COUNT + 1))
    fi
  fi
done

printf '\nSummary: %d installed, %d unchanged (%d active git targets incl. %d worktrees), %d non-git dirs skipped\n' \
  "$INSTALLED_COUNT" "$UNCHANGED_COUNT" "$((INSTALLED_COUNT + UNCHANGED_COUNT))" "$WORKTREE_COUNT" "$SKIPPED_COUNT"

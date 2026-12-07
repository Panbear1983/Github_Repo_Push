#!/bin/bash
# Secret scanner shared by ghrp pushes, the pre-commit hook in every ~/GitHub repo
# and the one-off history sweep. Dependency-free: bash + grep + awk only.
#
# Usage:  secret_scan.sh <diff-source-command...>
#   the args are a command that prints a diff (or `git log -p`) on stdout, e.g.
#     secret_scan.sh git log -p --no-color origin/main..HEAD     (ghrp push)
#     secret_scan.sh git diff --cached --no-color                 (pre-commit)
#   Only ADDED lines (starting with "+") are inspected.
#
# Environment:
#   STAGED_FILES          newline-separated paths; enables the blocked-filename guard
#   SECRETSCAN_FORMAT     "text" (default, for humans) or "tsv" (TYPE<TAB>commit<TAB>file<TAB>line)
#   SECRETSCAN_ALLOW_FILE allowlist path (default: <repo top>/.secretscan-allow)
#   SECRETSCAN_ACTION     word used in the verdict line ("Push" by default, "Commit" in the hook)
#   SECRETSCAN_STRICT     "1" = the stricter scan for repos whose GitHub copy is public
#                         (`ghrp loop`, card t_fa6610dd). On top of everything below it also
#                         blocks personal data (e-mail address, Taiwan ID number, Taiwan mobile
#                         number, payment card number, a path into a Mac's private folders such
#                         as /Users/<name>/Desktop) and data/document files (spreadsheets,
#                         databases, PDFs, mail, calendar, contact and bank-export files,
#                         .netrc/.npmrc/.pypirc, shell history, cookie and token files).
#                         A data file that is meant to be public needs a rule
#                         `BLOCKED_FILE <path-regex>` in .secretscan-allow.
#
# NEVER PRINTS A SECRET. A finding is reported as TYPE + file + line (+ commit),
# never the matched text or the line around it. Exits 1 when anything is found.
#
# Allowlisting a false positive (both are visible in review, so use sparingly):
#   - put the marker  secretscan:allow  anywhere on the offending line, or
#   - add a rule to .secretscan-allow at the repo root, one per line:
#         <path-regex>            skip every finding in files matching the regex
#         <TYPE> <path-regex>     skip only that finding type in those files
#     e.g.   GOOGLE_API_KEY ^saved_pages/.*\.html$

set -uo pipefail
FORMAT="${SECRETSCAN_FORMAT:-text}"
ACTION="${SECRETSCAN_ACTION:-Push}"
if [ "$FORMAT" = "text" ] && [ -t 1 ]; then RED=$'\033[1;31m'; NC=$'\033[0m'; else RED=""; NC=""; fi

# ---- filenames that must never be committed or pushed --------------------
# Every .env variant is blocked (.env, .env.local, .env.bak, .env.tmp, ...).
# Placeholder-only templates (.env.example etc.) are carved out by ALLOWED_FILES.
BLOCKED_FILES='(^|/)\.env($|\.)|(^|/)[^/]*\.pem$|(^|/)[^/]*\.key$|(^|/)id_rsa|(^|/)credentials(/|$)|(^|/)auth\.json$|(^|/)session_state\.json$'
ALLOWED_FILES='(^|/)\.env\.(example|sample|template|dist)$'
# Strict scan only (public repos): files that usually hold records, not code.
# Matched case-insensitively.
STRICT_BLOCKED_FILES='\.(csv|tsv|xlsx|xlsm|xls|numbers|ods|db|sqlite|sqlite3|ofx|qfx|qif|pdf|docx|doc|pages|eml|msg|mbox|vcf|ics|har|pcap|p12|pfx|kdbx|keychain|keychain-db)$|(^|/)\.(netrc|npmrc|pypirc|pgpass)$|(^|/)\.[a-z]*_history$|(^|/)cookies?\.(txt|json|sqlite)$|(^|/)(tokens?|secrets?)\.(json|ya?ml|toml|txt)$'
STRICT="${SECRETSCAN_STRICT:-0}"
[ "$STRICT" = "1" ] || STRICT=0

if [ -z "${SECRETSCAN_ALLOW_FILE:-}" ]; then
  top="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
  SECRETSCAN_ALLOW_FILE="$top/.secretscan-allow"
fi
[ -f "$SECRETSCAN_ALLOW_FILE" ] || SECRETSCAN_ALLOW_FILE=""

# A strict-only file block can be lifted by a `BLOCKED_FILE <path-regex>` rule
# in the allow file (visible in review). The always-blocked names above cannot.
strict_file_allowed() {
  [ -n "$SECRETSCAN_ALLOW_FILE" ] || return 1
  LC_ALL=C awk -v f="$1" '
    { sub(/\r$/, ""); sub(/^[ \t]+/, ""); sub(/[ \t]+$/, "") }
    /^BLOCKED_FILE[ \t]+/ { re = $0; sub(/^BLOCKED_FILE[ \t]+/, "", re); if (re != "" && f ~ re) { ok = 1; exit } }
    END { exit ok ? 0 : 1 }' "$SECRETSCAN_ALLOW_FILE"
}

fail=0

blocked_file() {
  if [ "$FORMAT" = "tsv" ]; then
    printf 'BLOCKED_FILE\t-\t%s\t-\n' "$1"
  else
    echo "${RED}BLOCKED file (never commit/push $2): $1${NC}"
  fi
  fail=1
}

# 1) filename guard (a filename is not a secret, so it is safe to print)
if [ -n "${STAGED_FILES:-}" ]; then
  while IFS= read -r f; do
    [ -z "$f" ] && continue
    printf '%s\n' "$f" | grep -qE "$ALLOWED_FILES" && continue
    if printf '%s\n' "$f" | grep -qE "$BLOCKED_FILES"; then
      blocked_file "$f" "secrets or personal data"
    elif [ "$STRICT" = "1" ] && printf '%s\n' "$f" | grep -qiE "$STRICT_BLOCKED_FILES" \
         && ! strict_file_allowed "$f"; then
      blocked_file "$f" "data or document files to a public repo"
    fi
  done <<< "$(printf '%s\n' "$STAGED_FILES" | sort -u)"
fi

# 2) content guard

# The awk program avoids single quotes; \047 is a single quote inside its strings.
read -r -d '' AWK_PROG <<'AWK'
function add_rule(type, re, bnd) { NR_RULES++; RTYPE[NR_RULES] = type; RRE[NR_RULES] = re; RBND[NR_RULES] = bnd }
function spaces(n,   s) { s = ""; while (n-- > 0) s = s " "; return s }
function entropy(s,   n, i, c, cnt, h, p) {
  n = length(s); if (n == 0) return 0
  split("", cnt)
  for (i = 1; i <= n; i++) { c = substr(s, i, 1); cnt[c]++ }
  h = 0
  for (c in cnt) { p = cnt[c] / n; h -= p * log(p) / log(2) }
  return h
}
function distinct(s,   i, seen, k, c) {
  split("", seen); k = 0
  for (i = 1; i <= length(s); i++) { c = substr(s, i, 1); if (!(c in seen)) { seen[c] = 1; k++ } }
  return k
}
function count_re(s, re,   n) { n = 0; while (match(s, re)) { n++; s = substr(s, RSTART + RLENGTH) } return n }
# boundary classes: what may NOT touch the match on either side
function bad_edge(ch, bnd) {
  if (ch == "") return 0
  if (bnd == "alnum")  return ch ~ /[A-Za-z0-9]/
  if (bnd == "word")   return ch ~ /[A-Za-z0-9_-]/
  if (bnd == "b64")    return ch ~ /[A-Za-z0-9+\/]/
  if (bnd == "digit")  return ch ~ /[0-9]/
  return 0
}
# Broad placeholder filter: used ONLY for GENERIC_SECRET, where the value has no
# provider shape and a word like "test" or "here" is a strong hint of a template.
function placeholder(v,   lv) {
  lv = tolower(v)
  if (lv ~ /(your|example|sample|placeholder|changeme|change_me|xxxx|dummy|fake|synthetic|redacted|replace|insert|test|todo|here|0123456789|1234567890|<|>|\$|\{|\*\*\*)/) return 1
  if (distinct(v) < 6) return 1
  return 0
}
# Narrow template filter for provider-shaped values (sk-..., AIza..., PK...).
# A random key can contain "test" or "here" by chance, so only skip when the value
# is clearly a template: masked (xxxx, ***), a counting run, too few distinct
# characters, or a body (after the provider prefix) that starts with a template word.
# Characters like < > $ { cannot occur inside these patterns, so a value such as
# sk-<your key> never matches in the first place.
function template_value(v,   lv, body) {
  lv = tolower(v)
  if (distinct(v) < 6) return 1
  if (lv ~ /(xxxx|\*\*\*|0123456789|1234567890)/) return 1
  if (lv ~ /example$/) return 1   # vendor docs end sample keys in EXAMPLE (AWS: AKIA...EXAMPLE)
  body = lv
  sub(/^(sk-ant-(api[0-9]+-)?|sk-or-v1-|sk-(proj|svcacct|admin)-|sk-|(sk|rk)_live_|github_pat_|gh[pousr]_|aiza(sy)?|gocspx-|bsa|xox[abeprs]-|akia|asia|pk|ak|[0-9]+:)/, "", body)
  if (body ~ /^[_-]?(your|example|sample|placeholder|changeme|change_me|replace|insert|dummy|fake|redacted)/) return 1
  return 0
}
# extra per-type sanity checks on the matched value
function value_ok(type, v, lc) {
  if (template_value(v)) return 0
  if (type == "ALPACA_KEY_ID") {
    # real key ids mix letters and digits; plain upper-case words do not
    return count_re(substr(v, 3), "[0-9]") >= 2 && count_re(substr(v, 3), "[A-Z]") >= 4
  }
  if (type == "ALPACA_SECRET") {
    if (lc !~ /(apca|alpaca)/) return 0
    return v ~ /[0-9]/ && v ~ /[A-Z]/ && v ~ /[a-z]/ && entropy(v) >= 4.0
  }
  if (type == "AWS_ACCESS_KEY") return count_re(v, "[0-9]") >= 1
  if (type == "EMAIL_ADDRESS") return email_ok(v)
  if (type == "TW_NATIONAL_ID") return v != "A123456789" && twid_ok(v)
  if (type == "PHONE_NUMBER") return digits_ok(v)
  if (type == "CARD_NUMBER") return luhn_ok(v)
  if (type == "PRIVATE_FOLDER_PATH") return tolower(v) !~ /^\/users\/(you|your[a-z_-]*|user|username|name|me|example|someone|x)\//
  return 1
}
# ---- strict scan (public repos) helpers -----------------------------------
function email_ok(v,   lv, at, lp, domain) {
  lv = tolower(v); at = index(lv, "@")
  lp = substr(lv, 1, at - 1); domain = substr(lv, at + 1)
  if (domain ~ /(^|\.)(example\.(com|org|net)|example|invalid|test|localhost|local)$/) return 0
  if (domain ~ /(^|\.)noreply\.github\.com$/) return 0
  if (domain ~ /\.(png|jpe?g|gif|svg|webp|ico|py|js|mjs|ts|tsx|md|json|ya?ml|txt|lock|css|html?|sh|toml|cfg|ini|swift|go|rs|rb|java|kt|cpp)$/) return 0
  if (lp ~ /^(git|noreply|no-reply|donotreply|do-not-reply|you|your|yourname|your[._-]name|name|user|username|someone|me|email|mail|foo|bar|test|john[._-]doe|jane[._-]doe)$/) return 0
  return 1
}
# Taiwan national ID / resident certificate: letter + 9 digits with a check digit
function twid_ok(v,   order, code, i, sum) {
  order = "ABCDEFGHJKLMNPQRSTUVXYWZIO"   # letter codes 10..35 in this order
  code = index(order, substr(v, 1, 1)) + 9
  if (code < 10) return 0
  sum = int(code / 10) + (code % 10) * 9
  for (i = 2; i <= 9; i++) sum += substr(v, i, 1) * (10 - i)
  sum += substr(v, 10, 1)
  return sum % 10 == 0
}
function digits_ok(v,   d) {
  d = v; gsub(/[^0-9]/, "", d)
  if (d ~ /(12345678|23456789|0000000|1111111|2222222|3333333|4444444|5555555|6666666|7777777|8888888|9999999)/) return 0
  return 1
}
function luhn_ok(v,   d, i, n, sum, dig, alt) {
  d = v; gsub(/[^0-9]/, "", d); n = length(d); sum = 0; alt = 0
  for (i = n; i >= 1; i--) {
    dig = substr(d, i, 1) + 0
    if (alt) { dig *= 2; if (dig > 9) dig -= 9 }
    sum += dig; alt = !alt
  }
  return sum % 10 == 0
}
function allowed(type, file,   i) {
  for (i = 1; i <= NALLOW; i++) {
    if (ATYPE[i] != "*" && ATYPE[i] != type) continue
    if (file ~ APATH[i]) return 1
  }
  return 0
}
function report(type) {
  if (allowed(type, FILE)) { SUPPRESSED++; return }
  key = type SUBSEP COMMIT SUBSEP FILE SUBSEP LINENO_NEW
  if (key in SEEN) return
  SEEN[key] = 1
  FOUND++
  if (FMT == "quiet") return   # line carries secretscan:allow: count it, print nothing
  if (FMT == "tsv") {
    printf "%s\t%s\t%s\t%s\n", type, (COMMIT == "" ? "-" : COMMIT), (FILE == "" ? "(input)" : FILE), LINENO_NEW
  } else if (FOUND <= 25) {
    printf "%sBLOCKED: possible %s in %s line %s%s%s\n", RED, type, (FILE == "" ? "(input)" : FILE), LINENO_NEW, (COMMIT == "" ? "" : " (commit " COMMIT ")"), NC
  }
}
function scan_chunk(chunk,   i) {
  if (length(chunk) >= 512 && chunk !~ /[^A-Za-z0-9+\/]/) return
  if (chunk !~ FAST_PRE) return
  LC = tolower(chunk)
  if (LC ~ /secretscan:allow/) {
    WORK = chunk
    SAVEFMT = FMT; FMT = "quiet"; SAVEFOUND = FOUND
    for (i = 1; i <= NR_RULES; i++) scan_rule(i)
    scan_generic()
    SUPPRESSED += FOUND - SAVEFOUND; FOUND = SAVEFOUND; FMT = SAVEFMT
  } else {
    WORK = chunk
    for (i = 1; i <= NR_RULES; i++) scan_rule(i)
    scan_generic()
  }
}
# looser rules do not report the same value twice
function scan_rule(i,   off, rest, st, ln, v, before, after) {
  if (RTYPE[i] == "ALPACA_SECRET" && LC !~ /(apca|alpaca)/) return
  off = 0
  while (1) {
    rest = substr(WORK, off + 1)
    if (!match(rest, RRE[i])) break
    st = off + RSTART; ln = RLENGTH
    v = substr(WORK, st, ln)
    before = (st > 1) ? substr(WORK, st - 1, 1) : ""
    after = substr(WORK, st + ln, 1)
    if (!bad_edge(before, RBND[i]) && !bad_edge(after, RBND[i]) && value_ok(RTYPE[i], v, LC)) {
      report(RTYPE[i])
      WORK = substr(WORK, 1, st - 1) spaces(ln) substr(WORK, st + ln)
    }
    off = st + ln - 1
  }
}
# key-like name assigned a long, high-entropy literal (any language / config form)
function scan_generic(   lc, m, M, st, rest, off, name, nameq, sep, v, vstart, quoted, before, after, nlen, lv, st2) {
  off = 0
  lc = tolower(WORK)
  while (1) {
    rest = substr(lc, off + 1)
    if (!match(rest, GEN)) break
    st = off + RSTART
    m = substr(lc, st, RLENGTH); M = substr(WORK, st, RLENGTH)
    off = st + RLENGTH - 1
    before = (st > 1) ? substr(WORK, st - 1, 1) : ""
    if (before ~ /[A-Za-z0-9_.\/-]/) continue
    match(m, "^" NAMERE); nlen = RLENGTH
    name = substr(m, 1, nlen)
    nameq = substr(m, nlen + 1, 2) ~ /^\\?["\047`]/
    if (!match(M, "[A-Za-z0-9_+/~.-]+={0,2}$")) continue
    vstart = RSTART; v = substr(M, vstart, RLENGTH)
    quoted = substr(m, vstart - 1, 1) ~ /["\047`]/ || substr(m, 1, vstart - 1) ~ /["\047`](bearer|token|basic)[ \t]+$/
    match(substr(m, nlen + 1, vstart - nlen - 1), /(:=|=>|=|:)/); sep = substr(m, nlen + RSTART, RLENGTH)
    after = substr(WORK, st + length(m), 1)
    if (name ~ NAMEX) continue
    if (!quoted) {
      # unquoted: only shell/.env  NAME=value  (no spaces) or yaml  name: value
      if (sep == "=" && substr(m, nlen + 1) !~ /^["\047`]?\]?=[^ \t=]/) continue
      if (sep == ":" && nameq) continue
      if (sep != "=" && sep != ":") continue
      if (after ~ /[(\[]/) continue
    }
    if (length(v) < 16) continue
    if (v !~ /[0-9]/ || v !~ /[A-Za-z]/) continue
    lv = tolower(v)
    if (lv ~ /^(https?|\/|\.\/|~|\.\.)/) continue
    if (v ~ /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/) continue  # UUID
    if (v ~ /^[A-Z][A-Z0-9]*(_[A-Z0-9]+)+$/) continue                 # an env var NAME, not a value
    if (v ~ /^[a-z][a-z0-9]*(_[a-z0-9]+)+$/) continue                 # snake_case identifier
    if (v ~ /^[a-z][a-z0-9]*(-[a-z0-9]+)+$/) continue                 # kebab words
    if (v !~ /^eyJ/ && v ~ /^[A-Za-z_][A-Za-z0-9_-]{0,24}(\.[A-Za-z0-9_-]{1,24})+\.?$/) continue   # dotted attribute / storage path
    if (placeholder(v)) continue
    if (entropy(v) < 3.0 || (length(v) < 20 && entropy(v) < 3.3)) continue
    report("GENERIC_SECRET")
    st2 = st + vstart - 1
    WORK = substr(WORK, 1, st2 - 1) spaces(length(v)) substr(WORK, st2 + length(v))
  }
}
BEGIN {
  FOUND = 0; SUPPRESSED = 0; NALLOW = 0; NR_RULES = 0
  COMMIT = ""; FILE = ""; LINENO_NEW = "?"; IN_HEADER = 0
  # ---- value patterns, most specific first --------------------------------
  add_rule("PRIVATE_KEY",         "-----BEGIN [A-Z ]*PRIVATE KEY( BLOCK)?-----", "")
  add_rule("ANTHROPIC_KEY",       "sk-ant-[A-Za-z0-9_-]{32,}", "word")
  add_rule("OPENROUTER_KEY",      "sk-or-v1-[A-Za-z0-9]{20,}", "word")
  add_rule("OPENAI_KEY",          "sk-(proj|svcacct|admin)-[A-Za-z0-9_-]{20,}", "word")
  add_rule("OPENAI_KEY",          "sk-[A-Za-z0-9]{32,}", "word")
  add_rule("STRIPE_KEY",          "(sk|rk)_live_[A-Za-z0-9]{20,}", "word")
  add_rule("GITHUB_TOKEN",        "github_pat_[A-Za-z0-9_]{50,}", "word")
  add_rule("GITHUB_TOKEN",        "gh[pousr]_[A-Za-z0-9]{36}", "word")
  add_rule("GOOGLE_API_KEY",      "AIza[0-9A-Za-z_-]{35}", "word")
  add_rule("GOOGLE_OAUTH_SECRET", "GOCSPX-[A-Za-z0-9_-]{28}", "word")
  add_rule("TELEGRAM_BOT_TOKEN",  "[0-9]{8,10}:[A-Za-z0-9_-]{35}", "word")
  add_rule("SLACK_TOKEN",         "xox[abeprs]-[A-Za-z0-9-]{10,}", "word")
  add_rule("SLACK_WEBHOOK",       "hooks\\.slack\\.com/services/T[A-Z0-9]+/B[A-Z0-9]+/[A-Za-z0-9]{20,}", "")
  add_rule("DISCORD_WEBHOOK",     "discord(app)?\\.com/api/webhooks/[0-9]+/[A-Za-z0-9_-]{50,}", "")
  add_rule("BRAVE_API_KEY",       "BSA[A-Za-z0-9_-]{25,32}", "word")
  add_rule("AWS_ACCESS_KEY",      "(AKIA|ASIA)[0-9A-Z]{16}", "alnum")
  add_rule("ALPACA_KEY_ID",       "(PK|AK)[A-Z0-9]{18,24}", "alnum")
  add_rule("ALPACA_SECRET",       "[A-Za-z0-9/+]{40,48}", "b64")
  FAST_PRE = "(PRIVATE KEY|sk-|rk_live_|github_pat_|gh[pousr]_|AIza|GOCSPX-|[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]:[A-Za-z0-9_-]|xox[abeprs]-|hooks\\.slack\\.com|discord|BSA[A-Za-z0-9_-]|AKIA[0-9A-Z]|ASIA[0-9A-Z]|PK[A-Z0-9][A-Z0-9][A-Z0-9]|AK[A-Z0-9][A-Z0-9][A-Z0-9]|[Aa][Pp][Cc][Aa]|[Aa][Ll][Pp][Aa][Cc][Aa]|[Kk][Ee][Yy]|[Ss][Ee][Cc][Rr][Ee][Tt]|[Tt][Oo][Kk][Ee][Nn]|[Pp][Aa][Ss][Ss][Ww]|[Pp][Ww][Dd]|[Cc][Rr][Ee][Dd][Ee][Nn][Tt][Ii][Aa][Ll]|[Aa][Uu][Tt][Hh][Oo][Rr][Ii][Zz][Aa][Tt][Ii][Oo][Nn])"
  # ---- strict scan only (public repos): personal data -----------------------
  if (STRICT == 1) {
    add_rule("EMAIL_ADDRESS",       "[A-Za-z0-9][A-Za-z0-9._%+-]*@[A-Za-z0-9-]+(\\.[A-Za-z0-9-]+)*\\.[A-Za-z][A-Za-z]+", "")
    add_rule("TW_NATIONAL_ID",      "[A-Z][1289][0-9]{8}", "alnum")
    add_rule("PHONE_NUMBER",        "\\+886[ -]?9[0-9]{2}[ -]?[0-9]{3}[ -]?[0-9]{3}", "digit")
    add_rule("PHONE_NUMBER",        "09[0-9]{2}[ -]?[0-9]{3}[ -]?[0-9]{3}", "digit")
    add_rule("CARD_NUMBER",         "3[47][0-9]{2}[ -]?[0-9]{6}[ -]?[0-9]{5}", "digit")
    add_rule("CARD_NUMBER",         "[3-6][0-9]{3}[ -]?[0-9]{4}[ -]?[0-9]{4}[ -]?[0-9]{4}", "digit")
    add_rule("PRIVATE_FOLDER_PATH", "/Users/[A-Za-z0-9._-]+/(Desktop|Documents|Downloads|Pictures|Movies|Music|Library/Mobile Documents|Library/Messages|Library/Mail)", "")
    add_rule("PRIVATE_FOLDER_PATH", "~/(Desktop|Documents|Downloads)/[^ \t\"\047`]", "")
    FAST_PRE = substr(FAST_PRE, 1, length(FAST_PRE) - 1) "|@|09[0-9][0-9]|886|[A-Z][1289][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]|[3-6][0-9][0-9][0-9][ -]?[0-9][0-9][0-9][0-9]|/Users/|~/)"
  }
  # ---- generic: key-like name = long high-entropy literal -------------------
  NAMERE = "(key|secret|token|passw(or)?d|pwd|credential|authorization)[a-z0-9_-]{0,24}|[a-z0-9_][a-z0-9_-]{0,24}(key|secret|token|passw(or)?d|pwd|credential|authorization)[a-z0-9_-]{0,24}"
  # a quote may be JSON-escaped (\" or \') as in .ipynb source lines
  GEN = "(" NAMERE ")" "(\\\\?[\"\047`])?\\]?[ \t]*(:=|=>|=|:)[ \t]*(f|b|r|u)?(\\\\?[\"\047`])?((bearer|token|basic)[ \t]+)?[a-z0-9_+/~.-]{16,128}={0,2}"
  # names that contain a key word but are not credentials
  NAMEX = "((cache|sort|primary|foreign|partition|idempotency|dedupe?|hot|row|lookup|map|storage|panel|state|doc|p|object|s3|redis|i18n|translation|react|list|unique|group|composite|shortcut|keyboard|monkey|turkey|donkey|jockey|hockey|whisky|whiskey|next|prev|page|cursor|continuation|sync|csrf|xsrf)[_.-]?(key|token)s?|keyword|(max|num|n|total|count)[_.-]?tokens?|tokens?[_.-]?(count|limit|usage|len|length|budget|max|type|types)|[_.-](path|file|filename|dir|url|uri|name|names|type|len|length|size|count|header|prefix|field|env|var|limit|hash|sha|digest|fingerprint|policy|rotation|expires?|expiry|ttl)$)"
  # ---- allowlist ------------------------------------------------------------
  if (ALLOWFILE != "") {
    while ((getline ln < ALLOWFILE) > 0) {
      sub(/\r$/, "", ln); sub(/^[ \t]+/, "", ln); sub(/[ \t]+$/, "", ln)
      if (ln == "" || ln ~ /^#/) continue
      if (match(ln, /^([A-Z][A-Z0-9_]+|\*)[ \t]+/)) {
        t = substr(ln, 1, RLENGTH); gsub(/[ \t]/, "", t)
        NALLOW++; ATYPE[NALLOW] = t; APATH[NALLOW] = substr(ln, RLENGTH + 1)
      } else {
        NALLOW++; ATYPE[NALLOW] = "*"; APATH[NALLOW] = ln
      }
    }
    close(ALLOWFILE)
  }
}
/^-/ { next }
/^ / { if (LINENO_NEW != "?") LINENO_NEW++; next }
/^commit [0-9a-f]{7,40}/ { COMMIT = substr($2, 1, 7); next }
/^diff --git / { IN_HEADER = 1; FILE = ""; next }
IN_HEADER && /^\+\+\+ / {
  sub(/\r$/, "")
  f = substr($0, 5)
  if (f ~ /^"/) { f = substr(f, 2); sub(/"$/, "", f) }
  sub(/^b\//, "", f)
  FILE = f
  next
}
/^@@ / {
  IN_HEADER = 0
  if (match($0, /\+[0-9]+/)) LINENO_NEW = substr($0, RSTART + 1, RLENGTH - 1) + 0
  else LINENO_NEW = "?"
  next
}
IN_HEADER { next }
/^\+/ {
  if (FILE ~ /(^|\/)\.secretscan-allow$/) { if (LINENO_NEW != "?") LINENO_NEW++; next }
  if ($0 ~ /^\+[ \t]*"image\/(png|jpeg|jpg|gif|webp|svg\+xml)"[ \t]*:/) { if (LINENO_NEW != "?") LINENO_NEW++; next }
  elen = length($0)
  if (elen <= 2048) {
    if ($0 !~ FAST_PRE) { if (LINENO_NEW != "?") LINENO_NEW++; next }
    sub(/\r$/, "")
    scan_chunk(substr($0, 2))
  } else {
    for (pos = 2; pos <= elen; pos += 1920) {
      scan_chunk(substr($0, pos, 2048))
    }
  }
  if (LINENO_NEW != "?") LINENO_NEW++
  next
}
/^ / { if (LINENO_NEW != "?") LINENO_NEW++; next }
END {
  if (FMT == "text" && FOUND > 25) printf "%s... and %d more finding(s)%s\n", RED, FOUND - 25, NC
  if (SUPPRESSED > 0 && FMT != "tsv") printf "note: %d finding(s) allowed by secretscan:allow markers or .secretscan-allow\n", SUPPRESSED
  if (SUPPRESSED > 0 && FMT == "tsv") printf "SUPPRESSED\t-\t-\t%d\n", SUPPRESSED > "/dev/stderr"
  exit (FOUND > 0) ? 1 : 0
}
AWK

"$@" 2>/dev/null | LC_ALL=C awk -v FMT="$FORMAT" -v RED="$RED" -v NC="$NC" -v ALLOWFILE="$SECRETSCAN_ALLOW_FILE" -v STRICT="$STRICT" "$AWK_PROG"
codes=("${PIPESTATUS[@]}")
src_rc=${codes[0]}; awk_rc=${codes[1]}
if [ "$src_rc" -ne 0 ]; then
  echo "${RED}secret-scan: could not read what to scan (command exited $src_rc) - refusing rather than passing unscanned.${NC}"
  fail=1
fi
[ "$awk_rc" -ne 0 ] && fail=1

if [ "$fail" -ne 0 ]; then
  if [ "$FORMAT" != "tsv" ]; then
    echo "${RED}--> $ACTION aborted by secret-scan guardrail. Nothing secret was printed above, only where it is.${NC}"
    echo "    Fix: move the key to a gitignored .env and read it from the environment."
    echo "    False positive? add 'secretscan:allow' to that line, or a rule to .secretscan-allow."
  fi
  exit 1
fi
exit 0

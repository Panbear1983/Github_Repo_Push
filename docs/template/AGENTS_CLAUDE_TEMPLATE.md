# Standing Zero-Trust Secret Rules Template (for AGENTS.md & CLAUDE.md)

Copy or merge the section below into every repository's `AGENTS.md` and `CLAUDE.md`.

---

## Zero-Trust Secret Policy (Standing Rule)

1. **Keys only in `.env` (gitignored)**:
   - All API keys, bot tokens, OAuth client secrets, webhook URLs, private keys, and credentials MUST live exclusively in a gitignored `.env` file (or an external runtime secret store outside the repository).
   - Never commit `.env`, `.env.*` (except placeholder templates `.env.example`, `.env.sample`, `.env.template`, `.env.dist`), `*.pem`, `*.key`, `id_rsa`, `credentials/`, `auth.json`, or `session_state.json`.
2. **Code reads environment variables**:
   - Application code, scripts, and notebooks must read secrets from the environment at runtime (`os.environ["KEY"]` / `os.getenv("KEY")` / `process.env.KEY`).
   - Never hardcode or assign real keys in source files — including setting environment keys in code such as `os.environ['APCA_API_KEY_ID'] = 'PK...'`.
3. **No keys in code, tests, or docs**:
   - Never place real or live-shaped keys in source code, unit tests, fixtures, markdown documentation, or commit messages.
   - Tests that exercise secret detection or authentication must construct obviously fake synthetic values at runtime (or use placeholder strings like `your_token_here` / `dummy_api_key_value`).
4. **Never print secret values**:
   - Logs, error messages, test outputs, and alerts must never print secret values. Report only the credential type, file path, line number, and commit hash.
5. **Pre-commit & push guardrails**:
   - Every repository under `~/GitHub` runs `/Users/peter/GitHub/Github_Repo_Push/scripts/secret_scan.sh` in its `pre-commit` hook (`scripts/install_hooks.sh`) and per-commit during `ghrp` pushes.
   - Do not bypass hooks with `--no-verify`. If a legitimate non-secret triggers a false positive, mark the line with `secretscan:allow` or add a narrow `<TYPE> <path-regex>` rule to `.secretscan-allow` at the repository root.

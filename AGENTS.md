# AGENTS.md — Repository Rules for `meeting-panel`

Follow these rules in every session working on this repository.

## Security & Secrets
- **Never commit secrets or local databases:** `.env`, `meetings.db`, `*.db`, and `.coverage` must stay untracked.
- **Env-only credentials:** Read `SECRET_KEY`, `ADMIN_PASSWORD`, `ADMIN_PASSWORD_HASH`, `GMAIL_USER`, `GMAIL_APP_PASSWORD`, and `TELEGRAM_BOT_TOKEN` exclusively from environment variables. Never log or flash secret values.
- **Production fail-fast:** Keep `validate_production_config()` enforced when `RENDER` or `FLASK_ENV=production` is set.
- **Auth on every admin route:** Every route except `/`, `/login`, and `/healthz` must be decorated with `@login_required`.
- **CSRF on every POST form:** Every `<form method="post">` must include `<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">`.
- **Strict CSP (no inline JS):** Keep all JavaScript in `static/js/` and use `data-confirm` instead of inline `onsubmit` handlers.
- **Parameterized SQL only:** Never interpolate user input into SQL strings. Only static column names or named placeholder lists may be formatted.
- **Sanitize single-line & header fields:** Strip `\r`/`\n` with `strip_header_newlines()` before storing titles, emails, or setting email headers.
- **Cancelled meetings:** Never allow notification sending for meetings with `status == 'cancelled'`.

## Testing & Verification
- **Never send real notifications in tests:** Always inject fakes (`smtp_cls`, `urlopen_fn`) and isolate SQLite via `DATABASE_PATH` / `tmp_path`.
- **Run the `run-tests` skill before committing:** Execute `bash .agents/skills/run-tests/scripts/test.sh` and confirm `ruff`, `pytest --cov`, and `bandit` all pass.

## Workflow & Docs
- **Branch naming:** Use `feat/<topic>`, `fix/<topic>`, or `chore/<topic>` branches and open a PR against `main`.
- **Keep docs in sync:** Whenever routes, env vars, or files change, update `README.md` and `.env.example` in the same PR.

---
name: run-tests
description: Run the meeting-panel lint, security, and pytest coverage suite locally using the same checks enforced in GitHub Actions CI. Use before committing or opening a pull request.
---

# Run Tests & Quality Checks (`meeting-panel`)

Use this skill to validate any change to `meeting-panel` with the exact checks run by `.github/workflows/ci.yml`.

## Procedure

1. From the repository root, run the bundled verification script:
   ```bash
   bash .agents/skills/run-tests/scripts/test.sh
   ```
   The script automatically:
   - Creates `.venv` (if missing) and installs `requirements-dev.txt`.
   - Runs `ruff check .` (linting).
   - Runs `pytest --cov=app --cov-report=term-missing --cov-fail-under=70`.
   - Runs `bandit -q -r app.py` (static security scan).
2. If any check fails:
   - Report the failing command and exact `file:line` diagnostics.
   - Fix the underlying issue (never silence linters or weaken tests without justification).
   - Re-run `bash .agents/skills/run-tests/scripts/test.sh` until all checks exit `0`.
3. Confirm `git status` shows no stray `meetings.db` or `.coverage` artifacts.

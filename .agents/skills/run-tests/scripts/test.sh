#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
cd "$REPO_ROOT"

if [[ ! -x ".venv/bin/python" ]]; then
    python3 -m venv .venv
fi

.venv/bin/pip install -q -r requirements-dev.txt

echo "==> ruff check"
.venv/bin/ruff check .

echo "==> pytest with coverage"
.venv/bin/pytest --cov=app --cov=db --cov-report=term-missing --cov-fail-under=70

echo "==> bandit security scan"
.venv/bin/bandit -q -r app.py db.py

echo "All checks passed."

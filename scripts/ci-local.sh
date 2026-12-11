#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${repo_dir}"

uv run python scripts/check_versions.py
uv run ruff check .
uv run ruff format --check .
uv run pytest
uv run python scripts/build_release.py
# The backfill runs from its own group (see README); check that group alone can start it.
uv run --isolated --frozen --no-default-groups --group backfill \
  python scripts/backfill_from_postgres.py --help > /dev/null
uvx rumdl --config .rumdl.toml check .

#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${repo_dir}"

uv run python scripts/check_versions.py
uv run ruff check .
uv run ruff format --check .
uv run pytest
uv run python scripts/build_release.py
uvx rumdl --config .rumdl.toml check .

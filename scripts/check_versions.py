#!/usr/bin/env python3
"""Validate synchronized calendar versions and print the canonical tag."""

from __future__ import annotations

import argparse
import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "custom_components/clickhouse_recorder/manifest.json"
VERSION = re.compile(
    r"^(?P<year>\d{4})\.(?P<month>0[1-9]|1[0-2])\.(?P<day>0[1-9]|[12]\d|3[01])(?:\.(?P<sequence>[1-9]\d*))?$"
)


def validate() -> str:
    """Validate the versions and return the release tag."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if project["version"] != manifest["version"]:
        message = "pyproject.toml and integration manifest versions differ"
        raise SystemExit(message)
    if not VERSION.fullmatch(manifest["version"]):
        message = "Version does not follow the calendar-version policy"
        raise SystemExit(message)
    return f"v{manifest['version']}"


def main() -> None:
    """Run version validation."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", action="store_true")
    tag = validate()
    print(tag if parser.parse_args().tag else f"versions valid: {tag}")


if __name__ == "__main__":
    main()

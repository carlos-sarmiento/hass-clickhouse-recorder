#!/usr/bin/env python3
"""Build the release ZIP with the integration contents at the archive root."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "custom_components/clickhouse_recorder"
OUTPUT = ROOT / "clickhouse_recorder.zip"


def build() -> None:
    """Create a deterministic ZIP."""
    version = json.loads((SOURCE / "manifest.json").read_text(encoding="utf-8"))["version"]
    year, month, day, *_sequence = version.split(".")
    timestamp = (int(year), int(month), int(day), 0, 0, 0)
    files = sorted(
        path
        for path in SOURCE.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
    )
    with zipfile.ZipFile(OUTPUT, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for source in files:
            info = zipfile.ZipInfo(source.relative_to(SOURCE).as_posix(), date_time=timestamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, source.read_bytes())


if __name__ == "__main__":
    build()

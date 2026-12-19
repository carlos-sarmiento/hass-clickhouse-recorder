"""Durable on-disk queue of insert batches waiting for ClickHouse.

Every batch is written here before it is sent, so a ClickHouse outage or a
Home Assistant restart only delays rows instead of losing them. All methods
perform blocking file I/O and must run in the executor.
"""

from __future__ import annotations

import gzip
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import meteorjson

from .const import TABLES

# Spooled rows hold every recorded state and event, so only Home Assistant's
# own user may read them, whatever the process umask.
_DIRECTORY_MODE = 0o700
_FILE_MODE = 0o600

_SUFFIX = ".jsonl.gz"
_TMP_SUFFIX = ".tmp"
_QUARANTINE = "quarantine"


@dataclass(frozen=True, slots=True)
class Segment:
    """One spooled batch of rows for a single table."""

    path: Path
    sequence: int
    table: str
    rows: int
    size: int

    @property
    def name(self) -> str:
        """Return the segment name, which doubles as its insert dedup token."""
        return self.path.name.removesuffix(_SUFFIX)

    @classmethod
    def parse(cls, path: Path) -> Segment | None:
        """Parse a segment file name of the form <sequence>.<table>.<rows>."""
        if not path.name.endswith(_SUFFIX):
            return None
        sequence, _, rest = path.name.removesuffix(_SUFFIX).partition(".")
        table, _, rows = rest.partition(".")
        if not (sequence.isdigit() and table in TABLES and rows.isdigit()):
            return None
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            return None
        return cls(path, int(sequence), table, int(rows), size)


@dataclass(frozen=True, slots=True)
class SpoolStats:
    """Totals across every pending segment."""

    segments: int
    rows: int
    bytes: int


class Spool:
    """Ordered directory of gzip-compressed JSONEachRow segments."""

    def __init__(self, directory: Path) -> None:
        """Initialize the spool rooted at directory."""
        self.directory = directory
        self._last_sequence = 0

    def prepare(self) -> None:
        """Create the directory and discard writes interrupted by a crash."""
        self.directory.parent.mkdir(mode=_DIRECTORY_MODE, parents=True, exist_ok=True)
        self.directory.mkdir(mode=_DIRECTORY_MODE, exist_ok=True)
        # Tighten spools created by earlier versions under the default umask.
        self.directory.chmod(_DIRECTORY_MODE)
        quarantine = self.directory / _QUARANTINE
        if quarantine.is_dir():
            quarantine.chmod(_DIRECTORY_MODE)
            for path in quarantine.glob(f"*{_SUFFIX}"):
                path.chmod(_FILE_MODE)
        for path in self.directory.glob(f"*{_TMP_SUFFIX}"):
            path.unlink(missing_ok=True)
        for path in self.directory.glob(f"*{_SUFFIX}"):
            path.chmod(_FILE_MODE)
        existing = self.segments()
        if existing:
            self._last_sequence = existing[-1].sequence

    def write(self, table: str, rows: Iterable[dict[str, Any]]) -> Segment | None:
        """Persist rows as a new segment and return it."""
        lines = [meteorjson.dumps(row) for row in rows]
        if not lines:
            return None
        payload = gzip.compress(b"\n".join(lines) + b"\n", compresslevel=6)
        # Names sort in write order even if the wall clock steps backwards.
        self._last_sequence = max(time.time_ns(), self._last_sequence + 1)
        final = self.directory / f"{self._last_sequence:020d}.{table}.{len(lines)}{_SUFFIX}"
        temporary = final.with_name(final.name + _TMP_SUFFIX)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _FILE_MODE)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(final)
        return Segment(final, self._last_sequence, table, len(lines), len(payload))

    def segments(self) -> list[Segment]:
        """Return pending segments, oldest first."""
        found = (Segment.parse(path) for path in self.directory.glob(f"*{_SUFFIX}"))
        return sorted((segment for segment in found if segment), key=lambda s: s.sequence)

    def stats(self) -> SpoolStats:
        """Return totals for every pending segment."""
        pending = self.segments()
        return SpoolStats(
            segments=len(pending),
            rows=sum(segment.rows for segment in pending),
            bytes=sum(segment.size for segment in pending),
        )

    @staticmethod
    def read(segment: Segment) -> bytes:
        """Return the compressed payload of a segment."""
        return segment.path.read_bytes()

    @staticmethod
    def delete(segment: Segment) -> None:
        """Remove a segment after ClickHouse accepted it."""
        segment.path.unlink(missing_ok=True)

    def quarantine(self, segment: Segment) -> Path:
        """Move a segment ClickHouse keeps rejecting out of the queue."""
        target_directory = self.directory / _QUARANTINE
        target_directory.mkdir(mode=_DIRECTORY_MODE, exist_ok=True)
        target = target_directory / segment.path.name
        segment.path.replace(target)
        return target

    def enforce_limit(self, max_bytes: int) -> int:
        """Delete the oldest segments until the spool fits; return rows dropped."""
        pending = self.segments()
        total = sum(segment.size for segment in pending)
        dropped = 0
        # The newest segment always survives so recent data keeps flowing.
        for segment in pending[:-1]:
            if total <= max_bytes:
                break
            self.delete(segment)
            total -= segment.size
            dropped += segment.rows
        return dropped

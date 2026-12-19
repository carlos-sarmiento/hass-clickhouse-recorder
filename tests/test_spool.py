"""Tests for the on-disk spool."""

from __future__ import annotations

import gzip
import os
import stat
from pathlib import Path

import meteorjson

from custom_components.clickhouse_recorder.spool import Spool


def _rows(count: int) -> list[dict[str, int]]:
    return [{"n": n} for n in range(count)]


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_spool_is_private_whatever_the_umask(tmp_path: Path) -> None:
    previous = os.umask(0o022)
    try:
        spool = Spool(tmp_path / "clickhouse_recorder" / "entry")
        spool.prepare()
        segment = spool.write("states", _rows(1))
        target = spool.quarantine(spool.write("events", _rows(1)))
    finally:
        os.umask(previous)
    assert _mode(tmp_path / "clickhouse_recorder") == 0o700
    assert _mode(spool.directory) == 0o700
    assert _mode(segment.path) == 0o600
    assert _mode(target.parent) == 0o700
    assert _mode(target) == 0o600


def test_prepare_tightens_an_existing_spool(tmp_path: Path) -> None:
    spool = Spool(tmp_path)
    spool.prepare()
    segment = spool.write("states", _rows(1))
    quarantined = spool.quarantine(spool.write("events", _rows(1)))
    for path in (tmp_path, quarantined.parent):
        path.chmod(0o755)
    for path in (segment.path, quarantined):
        path.chmod(0o644)

    Spool(tmp_path).prepare()
    assert _mode(tmp_path) == 0o700
    assert _mode(quarantined.parent) == 0o700
    assert _mode(segment.path) == 0o600
    assert _mode(quarantined) == 0o600


def test_segments_for_unknown_tables_are_ignored(tmp_path: Path) -> None:
    spool = Spool(tmp_path)
    spool.prepare()
    (tmp_path / "00000000000000000001.states;DROP TABLE x.1.jsonl.gz").write_bytes(b"x")
    (tmp_path / "00000000000000000002.system.1.jsonl.gz").write_bytes(b"x")
    assert spool.segments() == []


def test_write_round_trips_rows(tmp_path: Path) -> None:
    spool = Spool(tmp_path)
    spool.prepare()
    segment = spool.write("states", _rows(3))
    assert segment is not None
    assert segment.table == "states"
    assert segment.rows == 3
    lines = gzip.decompress(Spool.read(segment)).splitlines()
    assert [meteorjson.loads(line) for line in lines] == _rows(3)
    assert spool.write("states", []) is None


def test_segments_are_ordered_and_survive_restart(tmp_path: Path) -> None:
    spool = Spool(tmp_path)
    spool.prepare()
    first = spool.write("states", _rows(1))
    second = spool.write("events", _rows(2))
    (tmp_path / "00000000000000000001.states.1.jsonl.gz.tmp").write_bytes(b"partial")

    reopened = Spool(tmp_path)
    reopened.prepare()
    assert [s.name for s in reopened.segments()] == [first.name, second.name]
    assert not list(tmp_path.glob("*.tmp"))
    third = reopened.write("states", _rows(1))
    assert third.sequence > second.sequence
    stats = reopened.stats()
    assert (stats.segments, stats.rows) == (3, 4)


def test_enforce_limit_drops_oldest_but_keeps_newest(tmp_path: Path) -> None:
    spool = Spool(tmp_path)
    spool.prepare()
    for _ in range(4):
        spool.write("states", _rows(100))
    newest = spool.segments()[-1]
    assert spool.enforce_limit(0) == 300
    assert spool.segments() == [newest]


def test_quarantine_removes_segment_from_queue(tmp_path: Path) -> None:
    spool = Spool(tmp_path)
    spool.prepare()
    segment = spool.write("events", _rows(1))
    target = spool.quarantine(segment)
    assert target.parent == tmp_path / "quarantine"
    assert target.exists()
    assert spool.segments() == []

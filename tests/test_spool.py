"""Tests for the on-disk spool."""

from __future__ import annotations

import gzip
from pathlib import Path

import meteorjson

from custom_components.clickhouse_recorder.spool import Spool


def _rows(count: int) -> list[dict[str, int]]:
    return [{"n": n} for n in range(count)]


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

#!/usr/bin/env python3
"""Copy history from the official recorder's PostgreSQL database into ClickHouse.

Rows are produced in exactly the shape the integration writes, one UTC day at
a time. Completed days are recorded in a state file so an interrupted run
resumes where it stopped; re-sending a day is harmless because both tables
deduplicate identical rows.

Credentials come from the environment, never the command line:

    HA_POSTGRES_DSN       postgresql://user:password@host:5432/database
    CLICKHOUSE_URL        https://clickhouse.example.com
    CLICKHOUSE_USER       defaults to home_assistant
    CLICKHOUSE_PASSWORD
    CLICKHOUSE_DATABASE   defaults to home_assistant

By default the copy stops where the integration's own live rows begin, so
the two never overlap.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import orjson
import psycopg
from ulid_transform import bytes_to_ulid_or_none

BATCH_ROWS = 200_000
ORIGINS = {0: "LOCAL", 1: "REMOTE"}

STATES_SQL = """
SELECT m.entity_id, s.state, a.shared_attrs, s.attributes_id,
       s.last_changed_ts, s.last_updated_ts, s.origin_idx,
       s.context_id_bin, s.context_user_id_bin, s.context_parent_id_bin
FROM states s
JOIN states_meta m ON m.metadata_id = s.metadata_id
LEFT JOIN state_attributes a ON a.attributes_id = s.attributes_id
WHERE s.last_updated_ts >= %s AND s.last_updated_ts < %s
"""

EVENTS_SQL = """
SELECT t.event_type, d.shared_data, e.origin_idx, e.time_fired_ts,
       e.context_id_bin, e.context_user_id_bin, e.context_parent_id_bin
FROM events e
JOIN event_types t ON t.event_type_id = e.event_type_id
LEFT JOIN event_data d ON d.data_id = e.data_id
WHERE e.time_fired_ts >= %s AND e.time_fired_ts < %s
"""


def _timestamp(value: float) -> str:
    return datetime.fromtimestamp(value, UTC).strftime("%Y-%m-%d %H:%M:%S.%f")


def _uuid_hex(value: bytes | None) -> str:
    try:
        return uuid.UUID(bytes=value).hex if value else ""
    except ValueError:
        return ""


def _context(row: tuple[Any, ...]) -> dict[str, str]:
    context_id, user_id, parent_id = row
    return {
        "context_id": bytes_to_ulid_or_none(context_id) or "",
        "context_user_id": _uuid_hex(user_id),
        "context_parent_id": bytes_to_ulid_or_none(parent_id) or "",
    }


def state_rows(cursor: psycopg.Cursor) -> Iterator[dict[str, Any]]:
    """Yield states rows in the integration's format."""
    for row in cursor:
        entity_id, state, attrs, attributes_id, changed, updated, origin = row[:7]
        # The official recorder stores a removed entity as an empty state
        # with neither attributes nor a separate last_changed.
        removed = (state or "") == "" and attributes_id is None and changed is None
        yield {
            "entity_id": entity_id,
            "state": state or "",
            "attributes": attrs or "{}",
            "removed": removed,
            "last_changed": _timestamp(changed if changed is not None else updated),
            "last_updated": _timestamp(updated),
            "origin": ORIGINS.get(origin, "LOCAL"),
            **_context(row[7:]),
        }


def event_rows(cursor: psycopg.Cursor) -> Iterator[dict[str, Any]]:
    """Yield events rows in the integration's format."""
    for row in cursor:
        event_type, data, origin, fired = row[:4]
        yield {
            "event_type": event_type,
            "data": data or "{}",
            "origin": ORIGINS.get(origin, "LOCAL"),
            "time_fired": _timestamp(fired),
            **_context(row[4:]),
        }


class ClickHouse:
    """Blocking ClickHouse HTTP client for the backfill."""

    def __init__(self) -> None:
        self.url = os.environ["CLICKHOUSE_URL"].rstrip("/") + "/"
        self.database = os.environ.get("CLICKHOUSE_DATABASE", "home_assistant")
        credentials = (
            f"{os.environ.get('CLICKHOUSE_USER', 'home_assistant')}:"
            f"{os.environ['CLICKHOUSE_PASSWORD']}"
        )
        self.headers = {"Authorization": "Basic " + base64.b64encode(credentials.encode()).decode()}

    def post(
        self, params: dict[str, str], body: bytes, headers: dict[str, str] | None = None
    ) -> str:
        query = urllib.parse.urlencode({"database": self.database, **params})
        request = urllib.request.Request(  # noqa: S310 - URL comes from the operator
            f"{self.url}?{query}", data=body, headers={**self.headers, **(headers or {})}
        )
        with urllib.request.urlopen(request, timeout=600) as response:  # noqa: S310
            return response.read().decode()

    def scalar(self, sql: str) -> str:
        return self.post({}, sql.encode()).strip()

    def insert(self, table: str, rows: list[dict[str, Any]], token: str) -> None:
        payload = gzip.compress(b"\n".join(orjson.dumps(row) for row in rows) + b"\n", 6)
        self.post(
            {
                "query": f"INSERT INTO {table} FORMAT JSONEachRow",
                "insert_deduplication_token": token,
                # Parse and write the backfill at the lowest CPU priority so
                # live Home Assistant inserts and the host stay responsive.
                "os_thread_priority": "19",
            },
            payload,
            {"Content-Encoding": "gzip"},
        )


def copy_day(
    dsn: str, clickhouse: ClickHouse, day: date, until: float, renice_command: str | None
) -> tuple[int, int]:
    """Copy one UTC day of states and events; return the row counts."""
    start = datetime.combine(day, datetime.min.time(), UTC).timestamp()
    end = min(start + 86_400, until)
    counts = []
    with psycopg.connect(dsn, autocommit=False) as connection:
        if renice_command:
            # Lower the CPU priority of the PostgreSQL backend serving this
            # connection, which runs on the database host, not here.
            backend_pid = connection.execute("SELECT pg_backend_pid()").fetchone()[0]
            command = [part.format(pid=backend_pid) for part in shlex.split(renice_command)]
            subprocess.run(command, check=True, capture_output=True)
        # Look attributes and event data up by index; a hash join would scan
        # the entire (very large) attributes table for every day.
        connection.execute("SET enable_hashjoin = off")
        connection.execute("SET enable_mergejoin = off")
        for table, sql, convert in (
            ("states", STATES_SQL, state_rows),
            ("events", EVENTS_SQL, event_rows),
        ):
            count = 0
            with connection.cursor(name=f"backfill_{table}") as cursor:
                cursor.itersize = 20_000
                cursor.execute(sql, (start, end))
                batch: list[dict[str, Any]] = []
                for row in convert(cursor):
                    batch.append(row)
                    if len(batch) == BATCH_ROWS:
                        clickhouse.insert(table, batch, f"backfill.{table}.{day}.{count}")
                        count += len(batch)
                        batch = []
                if batch:
                    clickhouse.insert(table, batch, f"backfill.{table}.{day}.{count}")
                    count += len(batch)
            counts.append(count)
    return counts[0], counts[1]


def main() -> None:
    """Run the backfill."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--since", type=date.fromisoformat, help="first UTC day to copy")
    parser.add_argument(
        "--until",
        type=datetime.fromisoformat,
        help="stop before this UTC time (default: first live row in ClickHouse)",
    )
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--state-file", type=Path, default=Path("backfill-state.json"))
    parser.add_argument(
        "--renice-command",
        help="command that lowers the priority of PostgreSQL backend {pid}, "
        "e.g. 'ssh db docker exec postgres renice -n 19 -p {pid}'",
    )
    arguments = parser.parse_args()

    dsn = os.environ["HA_POSTGRES_DSN"]
    clickhouse = ClickHouse()

    if arguments.until:
        until = arguments.until.replace(tzinfo=arguments.until.tzinfo or UTC).timestamp()
    else:
        first_live = clickhouse.scalar(
            "SELECT toUnixTimestamp64Micro(min(last_updated)) FROM states WHERE last_updated > 0"
        )
        if first_live in ("", "0"):
            sys.exit("ClickHouse has no live rows yet; pass --until explicitly")
        until = int(first_live) / 1_000_000
    if arguments.since:
        since = arguments.since
    else:
        with psycopg.connect(dsn) as connection:
            first = connection.execute("SELECT min(last_updated_ts) FROM states").fetchone()[0]
        since = datetime.fromtimestamp(first, UTC).date()

    done: set[str] = set()
    if arguments.state_file.exists():
        done = set(json.loads(arguments.state_file.read_text()))
    last_day = datetime.fromtimestamp(until, UTC).date()
    days = [
        since + timedelta(days=offset)
        for offset in range((last_day - since).days + 1)
        if str(since + timedelta(days=offset)) not in done
    ]
    print(
        f"Copying {len(days)} days before {_timestamp(until)} UTC with {arguments.workers} workers"
    )

    started = time.monotonic()
    totals = [0, 0]
    # Separate processes: row conversion is CPU-bound Python, so threads would
    # serialize on the interpreter lock.
    with ProcessPoolExecutor(arguments.workers) as pool:
        futures = {
            pool.submit(copy_day, dsn, clickhouse, day, until, arguments.renice_command): day
            for day in days
        }
        for finished, future in enumerate(as_completed(futures), 1):
            day = futures[future]
            states, events = future.result()
            totals[0] += states
            totals[1] += events
            # The last (partial) day is never marked done so a later run with
            # a later --until can extend it.
            if (
                datetime.combine(day + timedelta(days=1), datetime.min.time(), UTC).timestamp()
                <= until
            ):
                done.add(str(day))
                arguments.state_file.write_text(json.dumps(sorted(done)))
            elapsed = time.monotonic() - started
            print(
                f"[{finished}/{len(days)}] {day}: {states:,} states, {events:,} events "
                f"({sum(totals) / elapsed:,.0f} rows/s overall)",
                flush=True,
            )
    print(f"Done: {totals[0]:,} states and {totals[1]:,} events")


if __name__ == "__main__":
    main()

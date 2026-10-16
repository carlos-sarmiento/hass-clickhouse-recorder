"""Constants for the ClickHouse Recorder integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "clickhouse_recorder"

CONF_DATABASE: Final = "database"
CONF_EXCLUDE_DOMAINS: Final = "exclude_domains"
CONF_EXCLUDE_ENTITY_GLOBS: Final = "exclude_entity_globs"
CONF_EXCLUDE_EVENT_TYPES: Final = "exclude_event_types"
CONF_MAX_SPOOL_MB: Final = "max_spool_mb"

DEFAULT_DATABASE: Final = "home_assistant"
DEFAULT_USERNAME: Final = "home_assistant"
DEFAULT_MAX_SPOOL_MB: Final = 2048

STATES_TABLE: Final = "states"
EVENTS_TABLE: Final = "events"
TABLES: Final = (STATES_TABLE, EVENTS_TABLE)

# Buffered rows are written to the on-disk spool on this cadence, or sooner
# when a buffer reaches MAX_BUFFER_ROWS.
FLUSH_INTERVAL: Final = timedelta(seconds=5)
MAX_BUFFER_ROWS: Final = 10_000

# Diagnostic entities refresh on this cadence so they do not flood the
# recorders they report on.
STATS_INTERVAL: Final = timedelta(seconds=60)

RETRY_INITIAL_SECONDS: Final = 5.0
RETRY_MAX_SECONDS: Final = 300.0
REQUEST_TIMEOUT_SECONDS: Final = 60.0

# A segment that ClickHouse rejects this many times while the server is
# otherwise healthy is moved aside so it cannot block the queue forever.
MAX_SEGMENT_ATTEMPTS: Final = 3

SPOOL_DIRECTORY: Final = "clickhouse_recorder"

SIGNAL_STATS_UPDATED: Final = f"{DOMAIN}_stats_updated"

ISSUE_ROWS_DROPPED: Final = "rows_dropped"
ISSUE_SEGMENT_QUARANTINED: Final = "segment_quarantined"

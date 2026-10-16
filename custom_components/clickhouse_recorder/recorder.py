"""Mirror Home Assistant states and events into ClickHouse."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_ENTITY_ID,
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_STATE_CHANGED,
    MATCH_ALL,
)
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .clickhouse import ClickHouseClient, ClickHouseConnectionError, ClickHouseError
from .const import (
    DOMAIN,
    EVENTS_TABLE,
    FLUSH_INTERVAL,
    ISSUE_ROWS_DROPPED,
    ISSUE_SEGMENT_QUARANTINED,
    MAX_BUFFER_ROWS,
    MAX_SEGMENT_ATTEMPTS,
    RETRY_INITIAL_SECONDS,
    RETRY_MAX_SECONDS,
    SIGNAL_STATS_UPDATED,
    STATES_TABLE,
    STATS_INTERVAL,
    TABLES,
)
from .rows import event_row, state_row
from .spool import Segment, Spool, SpoolStats

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class RecorderStats:
    """Counters exposed through the diagnostic entities."""

    connected: bool | None = None
    server_version: str | None = None
    rows_written: int = 0
    rows_dropped: int = 0
    backlog_rows: int = 0
    backlog_bytes: int = 0
    last_write: datetime | None = None


class ClickHouseRecorder:
    """Buffer events, spool them to disk, and ship the spool to ClickHouse."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: ClickHouseClient,
        spool: Spool,
        entity_filter: Callable[[str], bool],
        exclude_event_types: set[str],
        max_spool_bytes: int,
    ) -> None:
        """Initialize the recorder."""
        self.hass = hass
        self.entry = entry
        self.stats = RecorderStats()
        self._client = client
        self._spool = spool
        self._entity_filter = entity_filter
        self._exclude_event_types = exclude_event_types
        self._max_spool_bytes = max_spool_bytes
        self._buffers: dict[str, list[dict[str, Any]]] = {table: [] for table in TABLES}
        self._flush_lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._schema_ready = False
        self._attempts: dict[str, int] = {}
        self._unsubscribers: list[CALLBACK_TYPE] = []
        self._sender: asyncio.Task[None] | None = None
        self._stats_dirty = True

    async def async_start(self) -> None:
        """Recover the spool and begin recording."""
        await self.hass.async_add_executor_job(self._spool.prepare)
        self._apply_spool_stats(await self.hass.async_add_executor_job(self._spool.stats))
        self._unsubscribers = [
            self.hass.bus.async_listen(MATCH_ALL, self._async_on_event),
            self.hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_FINAL_WRITE, self._async_on_final_write
            ),
            async_track_time_interval(
                self.hass, self._async_on_flush_timer, FLUSH_INTERVAL, name=f"{DOMAIN} flush"
            ),
            async_track_time_interval(
                self.hass, self._async_on_stats_timer, STATS_INTERVAL, name=f"{DOMAIN} stats"
            ),
        ]
        self._sender = self.entry.async_create_background_task(
            self.hass, self._async_send_loop(), f"{DOMAIN} sender"
        )

    async def async_stop(self) -> None:
        """Stop recording and persist anything still buffered."""
        for unsubscribe in self._unsubscribers:
            unsubscribe()
        self._unsubscribers = []
        await self.async_flush()
        if self._sender:
            self._sender.cancel()
            await asyncio.gather(self._sender, return_exceptions=True)
            self._sender = None

    @callback
    def _async_on_event(self, event: Event) -> None:
        if event.event_type in self._exclude_event_types:
            return
        entity_id = event.data.get(ATTR_ENTITY_ID)
        if isinstance(entity_id, str) and not self._entity_filter(entity_id):
            return
        if event.event_type == EVENT_STATE_CHANGED:
            buffer = self._buffers[STATES_TABLE]
            buffer.append(state_row(event))
        else:
            buffer = self._buffers[EVENTS_TABLE]
            buffer.append(event_row(event))
        if len(buffer) == MAX_BUFFER_ROWS:
            self.entry.async_create_task(self.hass, self.async_flush(), eager_start=False)

    async def _async_on_final_write(self, _event: Event) -> None:
        await self.async_flush()

    async def _async_on_flush_timer(self, _now: datetime) -> None:
        await self.async_flush()

    @callback
    def _async_on_stats_timer(self, _now: datetime) -> None:
        if self._stats_dirty:
            self._stats_dirty = False
            async_dispatcher_send(self.hass, f"{SIGNAL_STATS_UPDATED}_{self.entry.entry_id}")

    async def async_flush(self) -> None:
        """Move buffered rows into the durable spool."""
        async with self._flush_lock:
            batches = {table: rows for table, rows in self._buffers.items() if rows}
            if not batches:
                return
            self._buffers = {table: [] for table in TABLES}
            for table, rows in batches.items():
                try:
                    await self.hass.async_add_executor_job(self._spool.write, table, rows)
                except OSError:
                    _LOGGER.exception("Could not spool %d %s rows; they are lost", len(rows), table)
                    self._record_dropped(len(rows))
            dropped = await self.hass.async_add_executor_job(
                self._spool.enforce_limit, self._max_spool_bytes
            )
            if dropped:
                _LOGGER.error(
                    "ClickHouse backlog exceeded its size limit; dropped the %d oldest rows",
                    dropped,
                )
                self._record_dropped(dropped)
            self._apply_spool_stats(await self.hass.async_add_executor_job(self._spool.stats))
        self._wake.set()

    def _record_dropped(self, rows: int) -> None:
        self.stats.rows_dropped += rows
        self._stats_dirty = True
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{ISSUE_ROWS_DROPPED}_{self.entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_ROWS_DROPPED,
            translation_placeholders={"rows": str(self.stats.rows_dropped)},
        )

    def _apply_spool_stats(self, spool_stats: SpoolStats) -> None:
        self.stats.backlog_rows = spool_stats.rows
        self.stats.backlog_bytes = spool_stats.bytes
        self._stats_dirty = True

    @callback
    def _set_connected(self, connected: bool) -> None:
        if self.stats.connected is not connected:
            self.stats.connected = connected
            # Connectivity changes are published immediately; counters wait
            # for the stats timer.
            self._stats_dirty = False
            async_dispatcher_send(self.hass, f"{SIGNAL_STATS_UPDATED}_{self.entry.entry_id}")

    async def _async_send_loop(self) -> None:
        delay = RETRY_INITIAL_SECONDS
        while True:
            segments = await self.hass.async_add_executor_job(self._spool.segments)
            if not segments:
                self._wake.clear()
                await self._wake.wait()
                continue
            try:
                await self._async_send(segments)
            except ClickHouseConnectionError as err:
                _LOGGER.warning("ClickHouse unreachable, retrying in %.0fs: %s", delay, err)
            except ClickHouseError as err:
                _LOGGER.warning("ClickHouse rejected a write, retrying in %.0fs: %s", delay, err)
            else:
                delay = RETRY_INITIAL_SECONDS
                continue
            self._set_connected(False)
            await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_MAX_SECONDS)

    async def _async_send(self, segments: list[Segment]) -> None:
        if not self._schema_ready:
            self.stats.server_version = await self._client.ping()
            await self._client.ensure_schema()
            self._schema_ready = True
        for segment in segments:
            payload = await self.hass.async_add_executor_job(self._spool.read, segment)
            try:
                await self._client.insert(segment.table, payload, segment.name)
            except ClickHouseError as err:
                if err.is_auth_failure or not await self._async_rejected_segment(segment, err):
                    raise
                continue
            await self.hass.async_add_executor_job(self._spool.delete, segment)
            self._attempts.pop(segment.name, None)
            self.stats.rows_written += segment.rows
            self.stats.backlog_rows = max(0, self.stats.backlog_rows - segment.rows)
            self.stats.backlog_bytes = max(0, self.stats.backlog_bytes - segment.size)
            self.stats.last_write = dt_util.utcnow()
            self._stats_dirty = True
            self._set_connected(True)

    async def _async_rejected_segment(self, segment: Segment, err: ClickHouseError) -> bool:
        """Quarantine a segment the healthy server keeps rejecting.

        Returns True when the segment was moved aside and sending can continue.
        """
        try:
            await self._client.ping()
        except ClickHouseConnectionError, ClickHouseError:
            return False
        attempts = self._attempts.get(segment.name, 0) + 1
        self._attempts[segment.name] = attempts
        if attempts < MAX_SEGMENT_ATTEMPTS:
            return False
        target = await self.hass.async_add_executor_job(self._spool.quarantine, segment)
        self._attempts.pop(segment.name, None)
        self.stats.backlog_rows = max(0, self.stats.backlog_rows - segment.rows)
        self.stats.backlog_bytes = max(0, self.stats.backlog_bytes - segment.size)
        _LOGGER.error("Quarantined %s after repeated rejection: %s", target, err)
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{ISSUE_SEGMENT_QUARANTINED}_{self.entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_SEGMENT_QUARANTINED,
            translation_placeholders={"path": str(target.parent)},
        )
        return True

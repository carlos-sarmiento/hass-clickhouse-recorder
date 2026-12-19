"""End-to-end tests of recording through the spool."""

from __future__ import annotations

import asyncio
import gzip
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock, patch

import meteorjson
import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.clickhouse_recorder.clickhouse import (
    ClickHouseConnectionError,
    ClickHouseError,
)
from custom_components.clickhouse_recorder.const import (
    CONF_EXCLUDE_DOMAINS,
    CONF_EXCLUDE_ENTITY_GLOBS,
    CONF_EXCLUDE_EVENT_TYPES,
    DOMAIN,
)


@pytest.fixture(autouse=True)
def fast_retries() -> None:
    with (
        patch("custom_components.clickhouse_recorder.recorder.RETRY_INITIAL_SECONDS", 0.01),
        patch("custom_components.clickhouse_recorder.recorder.RETRY_MAX_SECONDS", 0.01),
    ):
        yield


async def _until(predicate: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.01)


def _inserted(clickhouse: AsyncMock, table: str) -> list[dict]:
    rows: list[dict] = []
    for call in clickhouse.insert.await_args_list:
        if call.args[0] == table:
            rows.extend(
                meteorjson.loads(line) for line in gzip.decompress(call.args[1]).splitlines()
            )
    return rows


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_states_and_events_reach_clickhouse(
    hass: HomeAssistant, config_entry: MockConfigEntry, spool_dir: Path, clickhouse: AsyncMock
) -> None:
    await _setup(hass, config_entry)
    hass.states.async_set("sensor.pool_ph", "7.4", {"unit_of_measurement": "pH"})
    hass.bus.async_fire("doorbell_pressed", {"button": "front"})
    await hass.async_block_till_done()
    await config_entry.runtime_data.async_flush()

    await _until(lambda: not list(spool_dir.glob("*.jsonl.gz")))
    states = [
        row for row in _inserted(clickhouse, "states") if row["entity_id"] == "sensor.pool_ph"
    ]
    assert [row["state"] for row in states] == ["7.4"]
    events = [
        row for row in _inserted(clickhouse, "events") if row["event_type"] == "doorbell_pressed"
    ]
    assert meteorjson.loads(events[0]["data"]) == {"button": "front"}
    clickhouse.ensure_schema.assert_awaited_once()
    assert config_entry.runtime_data.stats.connected is True
    assert hass.states.get("binary_sensor.clickhouse_recorder_connected").state == "on"


async def test_healthy_backlog_stays_quiet(
    hass: HomeAssistant, config_entry: MockConfigEntry, spool_dir: Path, clickhouse: AsyncMock
) -> None:
    await _setup(hass, config_entry)
    backlog_changes: list[str] = []
    hass.bus.async_listen(
        "state_changed",
        lambda event: (
            backlog_changes.append(event.data["entity_id"])
            if "backlog" in event.data["entity_id"]
            else None
        ),
    )
    for value in range(5):
        hass.states.async_set("sensor.busy", str(value))
        await hass.async_block_till_done()
        await config_entry.runtime_data.async_flush()
        await _until(lambda: not list(spool_dir.glob("*.jsonl.gz")))
    await hass.async_block_till_done()

    assert backlog_changes == []
    assert hass.states.get("sensor.clickhouse_recorder_backlog_rows").state == "0"


async def test_backlog_survives_outage_and_restart(
    hass: HomeAssistant, config_entry: MockConfigEntry, spool_dir: Path, clickhouse: AsyncMock
) -> None:
    clickhouse.insert.side_effect = ClickHouseConnectionError("down")
    await _setup(hass, config_entry)
    hass.states.async_set("sensor.during_outage", "1")
    await hass.async_block_till_done()
    await config_entry.runtime_data.async_flush()
    await _until(lambda: config_entry.runtime_data.stats.connected is False)
    assert config_entry.runtime_data.stats.backlog_rows > 0

    # Restart Home Assistant's view of the integration while ClickHouse is down.
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    pending = sorted(path.name for path in spool_dir.glob("*.jsonl.gz"))
    assert pending

    clickhouse.insert.reset_mock(side_effect=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await _until(lambda: not list(spool_dir.glob("*.jsonl.gz")))
    tokens = [call.args[2] for call in clickhouse.insert.await_args_list]
    assert tokens[: len(pending)] == [name.removesuffix(".jsonl.gz") for name in pending]
    assert "sensor.during_outage" in {row["entity_id"] for row in _inserted(clickhouse, "states")}
    await _until(lambda: config_entry.runtime_data.stats.backlog_rows == 0)
    assert config_entry.runtime_data.stats.connected is True


async def test_final_write_spools_buffered_rows(
    hass: HomeAssistant, config_entry: MockConfigEntry, spool_dir: Path, clickhouse: AsyncMock
) -> None:
    clickhouse.insert.side_effect = ClickHouseConnectionError("down")
    await _setup(hass, config_entry)
    hass.states.async_set("sensor.last_words", "bye")
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    spooled = b"".join(gzip.decompress(path.read_bytes()) for path in spool_dir.glob("*.jsonl.gz"))
    assert b"sensor.last_words" in spooled


async def test_rejected_segment_is_quarantined(
    hass: HomeAssistant, config_entry: MockConfigEntry, spool_dir: Path, clickhouse: AsyncMock
) -> None:
    clickhouse.insert.side_effect = ClickHouseError(400, 27, "Cannot parse input")
    await _setup(hass, config_entry)
    hass.states.async_set("sensor.poison", "x")
    await hass.async_block_till_done()
    await config_entry.runtime_data.async_flush()

    await _until(lambda: not list(spool_dir.glob("*.jsonl.gz")))
    assert list((spool_dir / "quarantine").glob("*.jsonl.gz"))
    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"segment_quarantined_{config_entry.entry_id}"
    )
    assert issue is not None


async def test_backlog_limit_drops_oldest_rows(
    hass: HomeAssistant, config_entry: MockConfigEntry, spool_dir: Path, clickhouse: AsyncMock
) -> None:
    clickhouse.insert.side_effect = ClickHouseConnectionError("down")
    await _setup(hass, config_entry)
    recorder = config_entry.runtime_data
    recorder._max_spool_bytes = 0
    for value in range(3):
        hass.states.async_set("sensor.counter", str(value))
        await hass.async_block_till_done()
        await recorder.async_flush()

    assert recorder._rows_dropped > 0
    assert recorder.stats.backlog_rows > 0
    assert len(list(spool_dir.glob("*.jsonl.gz"))) == 1
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"rows_dropped_{config_entry.entry_id}")
    assert issue is not None


async def test_filters(hass: HomeAssistant, spool_dir: Path, clickhouse: AsyncMock) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "url": "https://clickhouse.example.com",
            "username": "ha",
            "password": "pw",
            "database": "db",
            "verify_ssl": True,
        },
        options={
            CONF_EXCLUDE_DOMAINS: ["light"],
            CONF_EXCLUDE_ENTITY_GLOBS: ["sensor.bermuda_*"],
            CONF_EXCLUDE_EVENT_TYPES: ["noisy_event"],
        },
    )
    await _setup(hass, entry)
    hass.states.async_set("light.kitchen", "on")
    hass.states.async_set("sensor.bermuda_tag_distance", "2.1")
    hass.states.async_set("sensor.kept", "1")
    hass.bus.async_fire("noisy_event")
    hass.bus.async_fire("kept_event")
    await hass.async_block_till_done()
    await entry.runtime_data.async_flush()
    await _until(lambda: not list(spool_dir.glob("*.jsonl.gz")))

    entities = {row["entity_id"] for row in _inserted(clickhouse, "states")}
    assert "sensor.kept" in entities
    assert not entities & {"light.kitchen", "sensor.bermuda_tag_distance"}
    event_types = {row["event_type"] for row in _inserted(clickhouse, "events")}
    assert "kept_event" in event_types
    assert "noisy_event" not in event_types


async def test_remove_entry_deletes_spool(
    hass: HomeAssistant, config_entry: MockConfigEntry, spool_dir: Path, clickhouse: AsyncMock
) -> None:
    await _setup(hass, config_entry)
    assert spool_dir.is_dir()
    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert not spool_dir.exists()


async def test_plain_http_to_another_host_raises_a_repair_issue(
    hass: HomeAssistant, spool_dir: Path, clickhouse: AsyncMock
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "url": "http://192.168.1.20:8123",
            "username": "ha",
            "password": "pw",
            "database": "db",
            "verify_ssl": True,
        },
    )
    await _setup(hass, entry)
    # Recording is not interrupted.
    hass.states.async_set("sensor.lan", "1")
    await hass.async_block_till_done()
    await entry.runtime_data.async_flush()
    await _until(lambda: not list(spool_dir.glob("*.jsonl.gz")))
    assert "sensor.lan" in {row["entity_id"] for row in _inserted(clickhouse, "states")}

    issue_id = f"credentials_in_clear_{entry.entry_id}"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING

    # Moving to https clears the issue on the next setup.
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "url": "https://clickhouse.example.com"}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_https_and_loopback_raise_no_transport_issue(
    hass: HomeAssistant, config_entry: MockConfigEntry, spool_dir: Path, clickhouse: AsyncMock
) -> None:
    await _setup(hass, config_entry)
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, f"credentials_in_clear_{config_entry.entry_id}")
        is None
    )

"""End-to-end tests against a real ClickHouse server.

Run a disposable server and set CLICKHOUSE_TEST_URL (plus optionally
CLICKHOUSE_TEST_USER, CLICKHOUSE_TEST_PASSWORD, CLICKHOUSE_TEST_DATABASE) to
enable these tests. The recorder tables in that database are dropped.
"""

from __future__ import annotations

import asyncio
import gzip
import os
from collections.abc import AsyncGenerator
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

import meteorjson
import pytest
import pytest_socket
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.clickhouse_recorder.clickhouse import ClickHouseClient
from custom_components.clickhouse_recorder.const import DOMAIN

URL = os.environ.get("CLICKHOUSE_TEST_URL")
pytestmark = pytest.mark.skipif(not URL, reason="CLICKHOUSE_TEST_URL is not set")

DATA = {
    "url": URL or "",
    "username": os.environ.get("CLICKHOUSE_TEST_USER", "home_assistant"),
    "password": os.environ.get("CLICKHOUSE_TEST_PASSWORD", ""),
    "database": os.environ.get("CLICKHOUSE_TEST_DATABASE", "home_assistant"),
    "verify_ssl": False,
}


@pytest.fixture(autouse=True)
def allow_clickhouse_host(socket_enabled: None) -> None:
    """Let the tests reach the server; the harness only allows 127.0.0.1.

    This must run after socket_enabled restores the real socket class, so the
    allow-list applies to it rather than to the guarded replacement.
    """
    pytest_socket.socket_allow_hosts(["127.0.0.1", urlparse(URL).hostname or "127.0.0.1"])


@pytest.fixture
async def client(hass: HomeAssistant) -> AsyncGenerator[ClickHouseClient]:
    client = ClickHouseClient(
        async_get_clientsession(hass, False),
        DATA["url"],
        DATA["username"],
        DATA["password"],
        DATA["database"],
    )
    for table in ("states", "events"):
        await client.query(f"DROP TABLE IF EXISTS {table} SYNC")
    yield client


async def _scalar(client: ClickHouseClient, sql: str) -> str:
    return (await client.query(sql)).strip()


async def test_recording_round_trip(
    hass: HomeAssistant, client: ClickHouseClient, tmp_path: Path
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data=DATA)
    entry.add_to_hass(hass)
    with patch(
        "custom_components.clickhouse_recorder.spool_directory", return_value=tmp_path / "spool"
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        hass.states.async_set("sensor.pool_ph", "7.41", {"unit_of_measurement": "pH"})
        hass.states.async_set("sensor.pool_ph", "7.43", {"unit_of_measurement": "pH"})
        hass.states.async_set("binary_sensor.door", "on")
        hass.states.async_remove("binary_sensor.door")
        hass.bus.async_fire("doorbell_pressed", {"button": "front"})
        await hass.async_block_till_done()
        await entry.runtime_data.async_flush()
        async with asyncio.timeout(10):
            while list((tmp_path / "spool").glob("*.jsonl.gz")):
                await asyncio.sleep(0.05)

    assert (
        await _scalar(
            client,
            "SELECT groupArray(state_numeric) FROM (SELECT state_numeric FROM states "
            "WHERE entity_id = 'sensor.pool_ph' ORDER BY last_updated)",
        )
        == "[7.41,7.43]"
    )
    assert (
        await _scalar(
            client,
            "SELECT JSONExtractString(attributes, 'unit_of_measurement') FROM states "
            "WHERE entity_id = 'sensor.pool_ph' LIMIT 1",
        )
        == "pH"
    )
    assert (
        await _scalar(
            client,
            "SELECT groupArray(removed) FROM (SELECT removed FROM states "
            "WHERE entity_id = 'binary_sensor.door' ORDER BY last_updated)",
        )
        == "[false,true]"
    )
    assert (
        await _scalar(
            client,
            "SELECT domain FROM states WHERE entity_id = 'binary_sensor.door' LIMIT 1",
        )
        == "binary_sensor"
    )
    assert (
        await _scalar(
            client,
            "SELECT JSONExtractString(data, 'button') FROM events "
            "WHERE event_type = 'doorbell_pressed'",
        )
        == "front"
    )
    await hass.config_entries.async_unload(entry.entry_id)


async def test_resent_segment_is_not_duplicated(client: ClickHouseClient) -> None:
    await client.ensure_schema()
    row = {
        "entity_id": "sensor.retry",
        "state": "1",
        "attributes": "{}",
        "removed": False,
        "last_changed": "2026-10-16 12:00:00.000001",
        "last_updated": "2026-10-16 12:00:00.000001",
        "origin": "LOCAL",
        "context_id": "ctx",
        "context_user_id": "",
        "context_parent_id": "",
    }
    payload = gzip.compress(meteorjson.dumps(row) + b"\n")
    for _ in range(3):
        await client.insert("states", payload, "00000000000000000001.states.1")
    assert (
        await _scalar(client, "SELECT count() FROM states WHERE entity_id = 'sensor.retry'") == "1"
    )

"""Tests for the ClickHouse HTTP client."""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.clickhouse_recorder.clickhouse import (
    ClickHouseClient,
    ClickHouseConnectionError,
    ClickHouseError,
    sends_credentials_in_clear,
)

URL = "https://clickhouse.example.com/"


def _client(hass: HomeAssistant) -> ClickHouseClient:
    return ClickHouseClient(
        async_get_clientsession(hass), "https://clickhouse.example.com", "ha", "pw", "db"
    )


async def test_insert_sends_compressed_rows_with_dedup_token(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(URL, text="")
    await _client(hass).insert("states", b"gzipped", "0001.states.1")
    _method, url, data, headers = aioclient_mock.mock_calls[0]
    assert url.query["query"] == "INSERT INTO `states` FORMAT JSONEachRow"
    assert url.query["database"] == "db"
    assert url.query["insert_deduplication_token"] == "0001.states.1"
    assert data == b"gzipped"
    assert headers["Content-Encoding"] == "gzip"
    assert headers["X-ClickHouse-User"] == "ha"
    assert headers["X-ClickHouse-Key"] == "pw"


@pytest.mark.parametrize("table", ["system.users", "states FORMAT CSV; --", "", "STATES"])
async def test_insert_refuses_unknown_tables(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, table: str
) -> None:
    aioclient_mock.post(URL, text="")
    with pytest.raises(ValueError, match="unknown table"):
        await _client(hass).insert(table, b"gzipped", "0001.x.1")
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    ("url", "in_clear"),
    [
        ("https://clickhouse.example.com", False),
        ("https://192.168.1.20:8443", False),
        ("http://127.0.0.1:8123", False),
        ("http://127.0.0.2:8123", False),
        ("http://[::1]:8123", False),
        ("http://localhost:8123", False),
        ("http://192.168.1.20:8123", True),
        ("http://clickhouse.lan:8123", True),
        ("HTTP://clickhouse.lan:8123", True),
    ],
)
def test_sends_credentials_in_clear(url: str, in_clear: bool) -> None:
    assert sends_credentials_in_clear(url) is in_clear


async def test_error_carries_clickhouse_code(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(
        URL,
        status=403,
        text="Code: 516. DB::Exception: Authentication failed",
        headers={"X-ClickHouse-Exception-Code": "516"},
    )
    with pytest.raises(ClickHouseError) as err:
        await _client(hass).ping()
    assert err.value.code == 516
    assert err.value.is_auth_failure


async def test_unreachable_server(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.post(URL, exc=TimeoutError())
    with pytest.raises(ClickHouseConnectionError):
        await _client(hass).ping()

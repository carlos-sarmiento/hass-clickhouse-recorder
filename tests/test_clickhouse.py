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
    assert url.query["query"] == "INSERT INTO states FORMAT JSONEachRow"
    assert url.query["database"] == "db"
    assert url.query["insert_deduplication_token"] == "0001.states.1"
    assert data == b"gzipped"
    assert headers["Content-Encoding"] == "gzip"
    assert headers["X-ClickHouse-User"] == "ha"
    assert headers["X-ClickHouse-Key"] == "pw"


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

"""Tests for the config and options flows."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.clickhouse_recorder.clickhouse import (
    ClickHouseConnectionError,
    ClickHouseError,
)
from custom_components.clickhouse_recorder.const import CONF_MAX_SPOOL_MB, DOMAIN

from .conftest import ENTRY_DATA


@pytest.fixture
def flow_client() -> AsyncMock:
    with patch(
        "custom_components.clickhouse_recorder.config_flow.ClickHouseClient", autospec=True
    ) as client_class:
        yield client_class.return_value


async def test_user_flow_creates_entry(
    hass: HomeAssistant, flow_client: AsyncMock, spool_dir: Path, clickhouse: AsyncMock
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["description_placeholders"] == {
        "example_url": "https://clickhouse.example.com:8443"
    }
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ENTRY_DATA)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == ENTRY_DATA
    flow_client.ensure_schema.assert_awaited_once()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ClickHouseConnectionError("down"), "cannot_connect"),
        (ClickHouseError(403, 516, "Authentication failed"), "invalid_auth"),
        (ClickHouseError(500, 497, "Not enough privileges"), "schema_failed"),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant, flow_client: AsyncMock, error: Exception, expected: str
) -> None:
    flow_client.ensure_schema.side_effect = error
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ENTRY_DATA)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected}


async def test_duplicate_is_rejected(
    hass: HomeAssistant, config_entry: MockConfigEntry, flow_client: AsyncMock
) -> None:
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ENTRY_DATA)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure_updates_password(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    flow_client: AsyncMock,
    spool_dir: Path,
    clickhouse: AsyncMock,
) -> None:
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**ENTRY_DATA, "password": "rotated"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data["password"] == "rotated"
    await hass.async_block_till_done()


async def test_options_flow(
    hass: HomeAssistant, config_entry: MockConfigEntry, spool_dir: Path, clickhouse: AsyncMock
) -> None:
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "exclude_domains": ["light"],
            "exclude_entity_globs": [],
            "exclude_event_types": [],
            CONF_MAX_SPOOL_MB: 512,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert config_entry.options[CONF_MAX_SPOOL_MB] == 512
    assert config_entry.runtime_data._max_spool_bytes == 512 * 1024 * 1024

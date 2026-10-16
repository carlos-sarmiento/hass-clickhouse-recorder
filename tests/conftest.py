"""Shared fixtures."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME, CONF_VERIFY_SSL
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.clickhouse_recorder.const import CONF_DATABASE, DOMAIN

pytest_plugins = "pytest_homeassistant_custom_component"

ENTRY_DATA = {
    CONF_URL: "https://clickhouse.example.com",
    CONF_USERNAME: "home_assistant",
    CONF_PASSWORD: "secret",
    CONF_DATABASE: "home_assistant",
    CONF_VERIFY_SSL: True,
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load the integration from custom_components."""


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """Return a config entry for the default test server."""
    return MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id="https://clickhouse.example.com/home_assistant",
    )


@pytest.fixture
def spool_dir(tmp_path: Path) -> Generator[Path]:
    """Redirect the spool into a temporary directory."""
    with patch(
        "custom_components.clickhouse_recorder.spool_directory",
        return_value=tmp_path / "spool",
    ):
        yield tmp_path / "spool"


@pytest.fixture
def clickhouse() -> Generator[AsyncMock]:
    """Replace the ClickHouse client used by the integration."""
    with patch(
        "custom_components.clickhouse_recorder.ClickHouseClient", autospec=True
    ) as client_class:
        client = client_class.return_value
        client.ping.return_value = "26.9.1.1"
        yield client

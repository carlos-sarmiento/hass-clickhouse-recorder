"""Record Home Assistant states and events into ClickHouse."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entityfilter import (
    CONF_EXCLUDE_DOMAINS as FILTER_EXCLUDE_DOMAINS,
)
from homeassistant.helpers.entityfilter import (
    CONF_EXCLUDE_ENTITY_GLOBS as FILTER_EXCLUDE_ENTITY_GLOBS,
)
from homeassistant.helpers.entityfilter import convert_filter

from .clickhouse import ClickHouseClient, sends_credentials_in_clear
from .const import (
    CONF_DATABASE,
    CONF_EXCLUDE_DOMAINS,
    CONF_EXCLUDE_ENTITY_GLOBS,
    CONF_EXCLUDE_EVENT_TYPES,
    CONF_MAX_SPOOL_MB,
    DEFAULT_MAX_SPOOL_MB,
    DOMAIN,
    ISSUE_CREDENTIALS_IN_CLEAR,
    SPOOL_DIRECTORY,
)
from .recorder import ClickHouseRecorder
from .spool import Spool

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]

type ClickHouseRecorderConfigEntry = ConfigEntry[ClickHouseRecorder]


def spool_directory(hass: HomeAssistant, entry: ConfigEntry) -> Path:
    """Return the spool directory owned by a config entry."""
    return Path(hass.config.path(".storage", SPOOL_DIRECTORY, entry.entry_id))


def _async_check_transport(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Warn, without refusing to record, when the password travels unencrypted.

    Plain http to another machine is allowed so existing LAN setups keep
    working, but it is surfaced as a repair issue until the entry moves to
    https or a loopback address.
    """
    issue_id = f"{ISSUE_CREDENTIALS_IN_CLEAR}_{entry.entry_id}"
    if not sends_credentials_in_clear(entry.data[CONF_URL]):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    _LOGGER.warning(
        "%s is plain http; the ClickHouse password is sent unencrypted. Use https",
        entry.data[CONF_URL],
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_CREDENTIALS_IN_CLEAR,
        translation_placeholders={"url": entry.data[CONF_URL]},
    )


async def async_setup_entry(hass: HomeAssistant, entry: ClickHouseRecorderConfigEntry) -> bool:
    """Start recording.

    Setup never waits for ClickHouse: while it is unreachable rows are spooled
    to disk and sent once it returns.
    """
    _async_check_transport(hass, entry)
    client = ClickHouseClient(
        async_get_clientsession(hass, entry.data[CONF_VERIFY_SSL]),
        entry.data[CONF_URL],
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        entry.data[CONF_DATABASE],
    )
    options = entry.options
    entity_filter = convert_filter(
        {
            "include_domains": [],
            "include_entities": [],
            "include_entity_globs": [],
            FILTER_EXCLUDE_DOMAINS: options.get(CONF_EXCLUDE_DOMAINS, []),
            "exclude_entities": [],
            FILTER_EXCLUDE_ENTITY_GLOBS: options.get(CONF_EXCLUDE_ENTITY_GLOBS, []),
        }
    )
    recorder = ClickHouseRecorder(
        hass,
        entry,
        client,
        Spool(spool_directory(hass, entry)),
        entity_filter,
        set(options.get(CONF_EXCLUDE_EVENT_TYPES, [])),
        int(options.get(CONF_MAX_SPOOL_MB, DEFAULT_MAX_SPOOL_MB)) * 1024 * 1024,
    )
    await recorder.async_start()
    entry.runtime_data = recorder
    entry.async_on_unload(recorder.async_stop)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ClickHouseRecorderConfigEntry) -> bool:
    """Stop recording; buffered rows stay spooled for the next start."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the spool of a removed entry, including unsent rows."""
    ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_CREDENTIALS_IN_CLEAR}_{entry.entry_id}")
    await hass.async_add_executor_job(shutil.rmtree, spool_directory(hass, entry), True)

"""Base entity for ClickHouse Recorder diagnostics."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity, EntityCategory, EntityDescription

from .const import DOMAIN, SIGNAL_STATS_UPDATED
from .recorder import ClickHouseRecorder


class ClickHouseRecorderEntity(Entity):
    """Entity that reflects the recorder statistics."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, recorder: ClickHouseRecorder, description: EntityDescription) -> None:
        """Initialize the entity."""
        self.recorder = recorder
        self.entity_description = description
        entry = recorder.entry
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="ClickHouse Recorder",
            manufacturer="ClickHouse",
            entry_type=DeviceEntryType.SERVICE,
            sw_version=recorder.stats.server_version,
        )

    async def async_added_to_hass(self) -> None:
        """Refresh whenever the recorder publishes new statistics."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{SIGNAL_STATS_UPDATED}_{self.recorder.entry.entry_id}",
                self.async_write_ha_state,
            )
        )

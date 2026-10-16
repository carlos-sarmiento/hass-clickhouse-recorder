"""Connectivity sensor for ClickHouse Recorder."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ClickHouseRecorderConfigEntry
from .entity import ClickHouseRecorderEntity

CONNECTED = BinarySensorEntityDescription(
    key="connected",
    translation_key="connected",
    device_class=BinarySensorDeviceClass.CONNECTIVITY,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ClickHouseRecorderConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the connectivity sensor."""
    async_add_entities([ClickHouseConnectedSensor(entry.runtime_data, CONNECTED)])


class ClickHouseConnectedSensor(ClickHouseRecorderEntity, BinarySensorEntity):
    """Whether the last write to ClickHouse succeeded."""

    @property
    def is_on(self) -> bool | None:
        """Return the connectivity state, unknown until the first attempt."""
        return self.recorder.stats.connected

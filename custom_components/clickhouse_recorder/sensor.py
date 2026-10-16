"""Diagnostic sensors for ClickHouse Recorder."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfInformation
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ClickHouseRecorderConfigEntry
from .entity import ClickHouseRecorderEntity
from .recorder import RecorderStats


@dataclass(frozen=True, kw_only=True)
class RecorderSensorDescription(SensorEntityDescription):
    """Describe a recorder statistic."""

    value: Callable[[RecorderStats], int | datetime | None]


SENSORS = (
    RecorderSensorDescription(
        key="backlog_rows",
        translation_key="backlog_rows",
        native_unit_of_measurement="rows",
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda stats: stats.backlog_rows,
    ),
    RecorderSensorDescription(
        key="backlog_size",
        translation_key="backlog_size",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.MEBIBYTES,
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda stats: stats.backlog_bytes,
    ),
    RecorderSensorDescription(
        key="rows_written",
        translation_key="rows_written",
        native_unit_of_measurement="rows",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value=lambda stats: stats.rows_written,
    ),
    RecorderSensorDescription(
        key="rows_dropped",
        translation_key="rows_dropped",
        native_unit_of_measurement="rows",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value=lambda stats: stats.rows_dropped,
    ),
    RecorderSensorDescription(
        key="last_write",
        translation_key="last_write",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda stats: stats.last_write,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ClickHouseRecorderConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the diagnostic sensors."""
    async_add_entities(
        ClickHouseRecorderSensor(entry.runtime_data, description) for description in SENSORS
    )


class ClickHouseRecorderSensor(ClickHouseRecorderEntity, SensorEntity):
    """A recorder statistic."""

    entity_description: RecorderSensorDescription

    @property
    def native_value(self) -> int | datetime | None:
        """Return the statistic."""
        return self.entity_description.value(self.recorder.stats)

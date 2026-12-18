"""Convert Home Assistant events into ClickHouse rows."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

import meteorjson
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import Context, Event
from homeassistant.helpers.json import json_encoder_default

_LOGGER = logging.getLogger(__name__)


def format_timestamp(value: datetime) -> str:
    """Format a UTC datetime for a ClickHouse DateTime64(6, 'UTC') column."""
    return value.strftime("%Y-%m-%d %H:%M:%S.%f")


def to_json(value: Any) -> str:
    """Serialize a mapping, falling back to strings for unsupported values."""
    try:
        # Home Assistant's json_bytes options, called on meteorjson directly so
        # rows never depend on which "orjson" module is installed (upstream
        # orjson is affected by CVE-2026-120506). Home Assistant ships meteorjson.
        encoded = meteorjson.dumps(
            value, default=json_encoder_default, option=meteorjson.OPT_NON_STR_KEYS
        )
        return encoded.decode("utf-8")
    except TypeError, ValueError:
        _LOGGER.debug("Falling back to lossy JSON for %r", value)
        return json.dumps(value, default=str)


def _context_columns(context: Context) -> dict[str, str]:
    return {
        "context_id": context.id or "",
        "context_user_id": context.user_id or "",
        "context_parent_id": context.parent_id or "",
    }


def state_row(event: Event) -> dict[str, Any]:
    """Build a states row from a state_changed event."""
    new_state = event.data["new_state"]
    if new_state is None:
        # Matches the official recorder: a removed entity is recorded as an
        # empty state stamped with the time the removal was fired.
        fired = format_timestamp(event.time_fired)
        return {
            "entity_id": event.data[ATTR_ENTITY_ID],
            "state": "",
            "attributes": "{}",
            "removed": True,
            "last_changed": fired,
            "last_updated": fired,
            "origin": event.origin.value,
            **_context_columns(event.context),
        }
    return {
        "entity_id": new_state.entity_id,
        "state": new_state.state,
        "attributes": to_json(new_state.attributes),
        "removed": False,
        "last_changed": format_timestamp(new_state.last_changed),
        "last_updated": format_timestamp(new_state.last_updated),
        "origin": event.origin.value,
        **_context_columns(new_state.context),
    }


def event_row(event: Event) -> dict[str, Any]:
    """Build an events row from any other event."""
    return {
        "event_type": event.event_type,
        "data": to_json(event.data),
        "origin": event.origin.value,
        "time_fired": format_timestamp(event.time_fired),
        **_context_columns(event.context),
    }

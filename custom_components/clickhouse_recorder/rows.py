"""Convert Home Assistant events into ClickHouse rows."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

import meteorjson
from homeassistant.const import ATTR_ENTITY_ID, MATCH_ALL, EntityStateAttribute
from homeassistant.core import Context, Event, State
from homeassistant.helpers.json import json_encoder_default

_LOGGER = logging.getLogger(__name__)

# Attributes the official recorder never stores for any entity
# (homeassistant.components.recorder.const.ALL_DOMAIN_EXCLUDE_ATTRS), plus the
# two that carry short-lived credentials: camera access tokens, and entity
# pictures, which for cameras, media players and images are proxy URLs with a
# token in the query string. Those two are dropped for every entity, also for
# ones whose integration does not list them as unrecorded.
ALWAYS_UNRECORDED_ATTRIBUTES: frozenset[str] = frozenset(
    {
        EntityStateAttribute.ATTRIBUTION,
        EntityStateAttribute.RESTORED,
        EntityStateAttribute.SUPPORTED_FEATURES,
        EntityStateAttribute.ENTITY_PICTURE,
        "access_token",
    }
)

# Attributes kept when an entity marks all of its attributes unrecorded with
# MATCH_ALL (homeassistant.components.recorder.db_schema._MATCH_ALL_KEEP).
MATCH_ALL_KEEP_ATTRIBUTES: frozenset[str] = frozenset(
    {
        EntityStateAttribute.DEVICE_CLASS,
        EntityStateAttribute.UNIT_OF_MEASUREMENT,
        EntityStateAttribute.FRIENDLY_NAME,
        "state_class",
    }
)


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


def recorded_attributes(state: State) -> dict[str, Any]:
    """Return the attributes the official recorder would store for a state.

    Mirrors StateAttributes.shared_attrs_bytes_from_event: the entity's own
    unrecorded attributes (Entity._unrecorded_attributes and its component's
    _entity_component_unrecorded_attributes, which reach the state through
    state_info) are dropped on top of the attributes no entity records.
    """
    unrecorded: frozenset[str] = frozenset()
    if state.state_info:
        unrecorded = state.state_info["unrecorded_attributes"]
    if MATCH_ALL in unrecorded:
        return {
            key: value
            for key, value in state.attributes.items()
            if key in MATCH_ALL_KEEP_ATTRIBUTES
        }
    return {
        key: value
        for key, value in state.attributes.items()
        if key not in ALWAYS_UNRECORDED_ATTRIBUTES and key not in unrecorded
    }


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
        "attributes": to_json(recorded_attributes(new_state)),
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

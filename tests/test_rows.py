"""Tests for event to row conversion."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from homeassistant.components.recorder.db_schema import StateAttributes
from homeassistant.const import MATCH_ALL
from homeassistant.core import Context, Event, EventOrigin, State
from homeassistant.helpers import json as ha_json

from custom_components.clickhouse_recorder import rows
from custom_components.clickhouse_recorder.rows import event_row, format_timestamp, state_row

FIRED = datetime(2026, 10, 16, 12, 0, 1, 250000, tzinfo=UTC)


def test_format_timestamp_keeps_microseconds() -> None:
    assert format_timestamp(FIRED) == "2026-10-16 12:00:01.250000"


def test_state_row() -> None:
    context = Context(user_id="user-1", parent_id="parent-1")
    changed = datetime(2026, 10, 16, 11, 0, tzinfo=UTC)
    state = State(
        "sensor.pool_ph",
        "7.42",
        {"unit_of_measurement": "pH", "since": changed},
        last_changed=changed,
        last_updated=FIRED,
        context=context,
    )
    row = state_row(
        Event(
            "state_changed",
            {"entity_id": "sensor.pool_ph", "old_state": None, "new_state": state},
            EventOrigin.local,
            FIRED.timestamp(),
            context,
        )
    )
    assert row == {
        "entity_id": "sensor.pool_ph",
        "state": "7.42",
        "attributes": '{"unit_of_measurement":"pH","since":"2026-10-16T11:00:00+00:00"}',
        "removed": False,
        "last_changed": "2026-10-16 11:00:00.000000",
        "last_updated": "2026-10-16 12:00:01.250000",
        "origin": "LOCAL",
        "context_id": context.id,
        "context_user_id": "user-1",
        "context_parent_id": "parent-1",
    }


def test_removed_state_row() -> None:
    row = state_row(
        Event(
            "state_changed",
            {"entity_id": "light.gone", "old_state": None, "new_state": None},
            EventOrigin.remote,
            FIRED.timestamp(),
        )
    )
    assert row["entity_id"] == "light.gone"
    assert row["state"] == ""
    assert row["removed"] is True
    assert row["last_updated"] == row["last_changed"] == "2026-10-16 12:00:01.250000"
    assert row["origin"] == "REMOTE"
    assert row["context_user_id"] == ""


def _changed(state: State) -> Event:
    return Event(
        "state_changed",
        {"entity_id": state.entity_id, "old_state": None, "new_state": state},
        time_fired_timestamp=FIRED.timestamp(),
    )


def test_state_row_drops_tokens_and_always_unrecorded_attributes() -> None:
    state = State(
        "camera.porch",
        "idle",
        {
            "access_token": "abc123",
            "entity_picture": "/api/camera_proxy/camera.porch?token=abc123",
            "attribution": "Data provided by someone",
            "restored": True,
            "supported_features": 3,
            "friendly_name": "Porch",
        },
    )
    assert rows.meteorjson.loads(state_row(_changed(state))["attributes"]) == {
        "friendly_name": "Porch"
    }


@pytest.mark.parametrize(
    ("unrecorded", "expected"),
    [
        (
            # MediaPlayerEntity's own list includes entity_picture.
            frozenset({"media_position", "entity_picture"}),
            {
                "friendly_name": "Den",
                "device_class": "tv",
                "state_class": "measurement",
                "volume_level": 0.4,
            },
        ),
        (
            frozenset({MATCH_ALL}),
            {"friendly_name": "Den", "device_class": "tv", "state_class": "measurement"},
        ),
    ],
)
def test_state_row_honours_entity_unrecorded_attributes(
    unrecorded: frozenset[str], expected: dict[str, object]
) -> None:
    state = State(
        "media_player.den",
        "playing",
        {
            "friendly_name": "Den",
            "device_class": "tv",
            "state_class": "measurement",
            "volume_level": 0.4,
            "media_position": 12,
            "entity_picture": "/api/media_player_proxy/media_player.den?token=t",
        },
        state_info={"unrecorded_attributes": unrecorded},
    )
    event = _changed(state)
    recorded = rows.meteorjson.loads(state_row(event)["attributes"])
    assert recorded == expected
    # Same result as the official recorder's own attribute filter.
    assert recorded == rows.meteorjson.loads(
        StateAttributes.shared_attrs_bytes_from_event(event, None)
    )


def test_event_row_survives_unserializable_data() -> None:
    row = event_row(
        Event(
            "custom_event", {"value": object(), "count": 2}, time_fired_timestamp=FIRED.timestamp()
        )
    )
    assert row["event_type"] == "custom_event"
    assert row["time_fired"] == "2026-10-16 12:00:01.250000"
    assert '"count": 2' in row["data"]
    assert "object object" in row["data"]


def test_to_json_matches_home_assistant_without_its_serializer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    value = {
        "when": FIRED,
        "tags": {"only"},
        1: "non-string key",
        "nested": [[1, 2], [3.5]],
    }
    expected = ha_json.json_bytes(value).decode("utf-8")

    # rows must serialize with meteorjson itself, not Home Assistant's json_bytes.
    def fail(_value: object) -> bytes:
        raise AssertionError("rows must not call Home Assistant's json_bytes")

    monkeypatch.setattr(ha_json, "json_bytes", fail)
    assert rows.to_json(value) == expected

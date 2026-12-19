# ClickHouse Recorder

ClickHouse Recorder is a Home Assistant custom integration that writes every
state change and event into ClickHouse, alongside the official recorder. The
official recorder keeps serving Home Assistant's history, logbook, and
statistics from its own database, which can then use a short retention window.
ClickHouse keeps the complete long-term history for analysis.

## How it works

1. The integration listens to every event on the Home Assistant event bus,
   the same way the official recorder does. `state_changed` events become rows
   in `states`; every other event becomes a row in `events`. Like the
   official recorder, `states` leaves out the attributes Home Assistant marks
   as unrecorded (see [Attributes that are not recorded](#attributes-that-are-not-recorded)).
2. Rows are buffered in memory and written to an on-disk spool every two
   seconds (or every 10,000 rows) under
   `<config>/.storage/clickhouse_recorder/<entry_id>/`.
3. A background sender ships each spooled batch to ClickHouse immediately, in
   order, and deletes it only after ClickHouse accepts it. New rows are
   therefore queryable within about two seconds.

When ClickHouse is unreachable, the spool grows on disk and drains
automatically once the server returns, including across Home Assistant
restarts. Shutdown flushes the in-memory buffer to the spool, so an orderly
restart loses nothing; a crash can lose at most the last few seconds.

Every batch is inserted with a deduplication token equal to its spool file
name, and both tables use `ReplacingMergeTree`. A batch that is re-sent after a
timeout or crash is therefore not duplicated.

The integration never makes setup wait for ClickHouse, so Home Assistant starts
normally while the database is down.

## Compatibility

| Component      | Supported value               |
| -------------- | ----------------------------- |
| Home Assistant | 2026.12.2 or newer            |
| ClickHouse     | 24.8 or newer, HTTP interface |

## Quick start

You need Home Assistant 2026.12.2 or newer and Docker for a local ClickHouse.

1. Start ClickHouse with a database and user for the integration:

   ```shell
   docker run -d --name clickhouse -p 8123:8123 \
     -e CLICKHOUSE_DB=home_assistant \
     -e CLICKHOUSE_USER=home_assistant \
     -e CLICKHOUSE_PASSWORD=change-me \
     clickhouse/clickhouse-server
   ```

2. Copy the integration into your Home Assistant configuration directory:

   ```shell
   git clone https://github.com/carlos-sarmiento/hass-clickhouse-recorder.git
   cp -r hass-clickhouse-recorder/custom_components/clickhouse_recorder \
     /path/to/homeassistant/config/custom_components/
   ```

   Alternatively, add `https://github.com/carlos-sarmiento/hass-clickhouse-recorder`
   to HACS as a custom repository of type **Integration** and install it
   from there once a release is published.

3. Restart Home Assistant, then add **ClickHouse Recorder** from
   **Settings → Devices & services → Add integration**. Enter
   `http://<docker-host>:8123` as the URL, `home_assistant` as the username
   and database, and the password from step 1.

4. Check that rows arrive:

   ```shell
   docker exec clickhouse clickhouse-client \
     --user home_assistant --password change-me -d home_assistant \
     -q 'SELECT entity_id, state, last_updated FROM states ORDER BY last_updated DESC LIMIT 5'
   ```

## ClickHouse requirements

Create a database and a user that may create tables in it. The integration
creates its own tables on first connect.

```sql
CREATE DATABASE home_assistant;
CREATE USER home_assistant IDENTIFIED WITH sha256_password BY '...';
GRANT ALL ON home_assistant.* TO home_assistant;
```

Use the ClickHouse HTTP interface URL over https, for example
`https://clickhouse.example.com` behind a TLS-terminating proxy, or
ClickHouse's own HTTPS port (`https://host:8443`). The username and password
travel in request headers with every write, so plain http exposes them to
anyone on the network path.

Plain `http://` is still accepted, because it is the only option for some
setups. To a loopback address such as `http://127.0.0.1:8123` it is fine. To
any other host the integration records normally but logs a warning and raises
a repair issue until the URL is changed to https with **Reconfigure**.

## Options

| Option                    | Default  | Effect                                    |
| ------------------------- | -------- | ----------------------------------------- |
| Excluded domains          | none     | Entity domains that are not recorded      |
| Excluded entity patterns  | none     | Entity ID globs such as `sensor.*_rssi`   |
| Excluded event types      | none     | Event types that are not recorded         |
| Maximum backlog on disk   | 2048 MiB | Spool size before the oldest rows drop    |

The filters are independent of the official recorder's `exclude` settings.
ClickHouse can keep noisy entities that the official recorder excludes, or the
other way around.

When the spool exceeds its limit, the oldest batches are discarded and a
repair issue reports how many rows were lost.

### Attributes that are not recorded

`states.attributes` holds the same attributes the official recorder stores:

- `attribution`, `restored` and `supported_features` are never recorded.
- `entity_picture` and `access_token` are never recorded. For cameras, media
  players and images they carry short-lived access tokens.
- Each entity's own unrecorded attributes are left out, for example a media
  player's position or a light's supported color modes. An entity that marks
  all its attributes unrecorded keeps only `device_class`,
  `unit_of_measurement`, `friendly_name` and `state_class`.

## Entities

The integration adds one service device with three diagnostic entities. They
update as soon as their value changes and stay unchanged while ClickHouse is
healthy, so they add nothing to either recorder in normal operation.

| Entity       | Meaning                                                    |
| ------------ | ---------------------------------------------------------- |
| Connected    | Whether the last write to ClickHouse succeeded             |
| Backlog rows | Rows waiting on disk because ClickHouse is not taking them |
| Backlog size | Size of that waiting backlog                               |

Rows discarded because the backlog overflowed are reported in the Home
Assistant log and as a repair issue.

## Schema

`states` has one row per state change:

| Column              | Type                     | Notes                               |
| ------------------- | ------------------------ | ----------------------------------- |
| `entity_id`         | `LowCardinality(String)` | Sorting key                         |
| `domain`            | `LowCardinality(String)` | Materialized from `entity_id`       |
| `state`             | `String`                 | Raw state                           |
| `state_numeric`     | `Nullable(Float64)`      | Materialized; `NULL` if not numeric |
| `attributes`        | `String`                 | JSON object                         |
| `removed`           | `Bool`                   | Entity was removed                  |
| `last_changed`      | `DateTime64(6, 'UTC')`   |                                     |
| `last_updated`      | `DateTime64(6, 'UTC')`   | Sorting key and monthly partition   |
| `origin`            | `LowCardinality(String)` | `LOCAL` or `REMOTE`                 |
| `context_id`        | `String`                 |                                     |
| `context_user_id`   | `String`                 | Empty when not set                  |
| `context_parent_id` | `String`                 | Empty when not set                  |
| `inserted_at`       | `DateTime64(3, 'UTC')`   | Arrival time in ClickHouse          |

`events` has `event_type`, `data` (JSON), `origin`, `time_fired`, the context
columns, and `inserted_at`, partitioned by month of `time_fired`.

Example queries:

```sql
-- Hourly average of a sensor over the last year
SELECT toStartOfHour(last_updated) AS hour, avg(state_numeric) AS value
FROM states
WHERE entity_id = 'sensor.outdoor_temperature'
  AND last_updated > now() - INTERVAL 1 YEAR
GROUP BY hour
ORDER BY hour;

-- Busiest entities this week
SELECT entity_id, count() AS changes
FROM states
WHERE last_updated > now() - INTERVAL 7 DAY
GROUP BY entity_id
ORDER BY changes DESC
LIMIT 20;

-- An attribute over time
SELECT last_updated, JSONExtractFloat(attributes, 'temperature') AS setpoint
FROM states
WHERE entity_id = 'climate.living_room'
ORDER BY last_updated;
```

Duplicates are removed by background merges. Add `FINAL` after the table name
when a query must be exact before merges finish.

## Backfill existing history

`scripts/backfill_from_postgres.py` copies history from the official
recorder's PostgreSQL database into the same tables, one UTC day at a time.
Pass `--until` as the moment the integration started recording, so copied and
live rows never overlap. Finished days are recorded in a state file so the copy
can resume, and re-running it is safe.

```shell
export HA_POSTGRES_DSN=postgresql://...
export CLICKHOUSE_URL=https://clickhouse.example.com
export CLICKHOUSE_PASSWORD=...
uv run --group backfill python scripts/backfill_from_postgres.py \
  --until 2026-10-17T04:53:18Z --workers 3
```

The copy reads the recorder database while Home Assistant keeps writing to it.
Keep the worker count low on a busy server. Inserts run at the lowest ClickHouse
thread priority. With `--renice-command`, each day's PostgreSQL backend is also
lowered in priority; `{pid}` is replaced by the backend's process ID inside the
database container, for example
`--renice-command 'ssh db docker exec postgres renice -n 19 -p {pid}'`.
Niceness only affects CPU; disk reads still compete with Home Assistant.

## Troubleshooting

- **Connected is off.** ClickHouse is unreachable or rejecting the
  credentials. Rows are being kept in the spool; check the Home Assistant log
  for the exact error.
- **Repair issue about rejected rows.** ClickHouse refused the same batch
  three times while otherwise healthy. The batch was moved to the spool's
  `quarantine` directory so newer rows keep flowing. Fix the cause and insert
  the file manually with
  `INSERT INTO <table> FORMAT JSONEachRow` and `Content-Encoding: gzip`.
- **Removing the integration** deletes its spool, including rows that were
  never sent.

## Development

```shell
uv sync --group dev --group homeassistant
./scripts/ci-local.sh
```

Tests in `tests/test_live_clickhouse.py` run against a real server when
`CLICKHOUSE_TEST_URL` is set, and are skipped otherwise. They drop and
recreate the recorder tables in the target database.

The project uses calendar versions. `pyproject.toml` and `manifest.json` use
`YYYY.MM.DD[.N]`; release tags use `vYYYY.MM.DD[.N]`.
`scripts/build_release.py` builds `clickhouse_recorder.zip`, the release
asset HACS installs.

## Security

Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

## License

Copyright (C) 2026 Carlos G. Sarmiento.

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU Affero General Public License as published by the Free
Software Foundation, either version 3 of the License, or (at your option) any
later version. See [LICENSE](LICENSE).

ClickHouse is a trademark of ClickHouse, Inc. This project is not affiliated
with, endorsed by, or sponsored by ClickHouse, Inc. or the Home Assistant
project.

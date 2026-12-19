"""Minimal ClickHouse HTTP interface client."""

from __future__ import annotations

from ipaddress import ip_address
from typing import Final

import aiohttp
from yarl import URL

from .const import EVENTS_TABLE, REQUEST_TIMEOUT_SECONDS, STATES_TABLE, TABLES

# REQUIRED_PASSWORD and AUTHENTICATION_FAILED
AUTH_ERROR_CODES: Final = frozenset({194, 516})

SCHEMA: Final = (
    f"""
    CREATE TABLE IF NOT EXISTS {STATES_TABLE}
    (
        entity_id LowCardinality(String),
        domain LowCardinality(String) MATERIALIZED splitByChar('.', entity_id)[1],
        state String CODEC(ZSTD(3)),
        state_numeric Nullable(Float64) MATERIALIZED toFloat64OrNull(state),
        attributes String CODEC(ZSTD(3)),
        removed Bool DEFAULT false,
        last_changed DateTime64(6, 'UTC') CODEC(DoubleDelta, ZSTD(1)),
        last_updated DateTime64(6, 'UTC') CODEC(DoubleDelta, ZSTD(1)),
        origin LowCardinality(String),
        context_id String CODEC(ZSTD(3)),
        context_user_id String CODEC(ZSTD(3)),
        context_parent_id String CODEC(ZSTD(3)),
        inserted_at DateTime64(3, 'UTC') DEFAULT now64(3) CODEC(DoubleDelta, ZSTD(1))
    )
    ENGINE = ReplacingMergeTree
    PARTITION BY toYYYYMM(last_updated)
    ORDER BY (entity_id, last_updated)
    SETTINGS non_replicated_deduplication_window = 1000
    """,
    f"""
    CREATE TABLE IF NOT EXISTS {EVENTS_TABLE}
    (
        event_type LowCardinality(String),
        data String CODEC(ZSTD(3)),
        origin LowCardinality(String),
        time_fired DateTime64(6, 'UTC') CODEC(DoubleDelta, ZSTD(1)),
        context_id String CODEC(ZSTD(3)),
        context_user_id String CODEC(ZSTD(3)),
        context_parent_id String CODEC(ZSTD(3)),
        inserted_at DateTime64(3, 'UTC') DEFAULT now64(3) CODEC(DoubleDelta, ZSTD(1))
    )
    ENGINE = ReplacingMergeTree
    PARTITION BY toYYYYMM(time_fired)
    ORDER BY (event_type, time_fired, context_id, cityHash64(data))
    SETTINGS non_replicated_deduplication_window = 1000
    """,
)


class ClickHouseError(Exception):
    """ClickHouse answered the request with an error."""

    def __init__(self, status: int, code: int | None, message: str) -> None:
        """Store the HTTP status and ClickHouse exception code."""
        super().__init__(f"ClickHouse HTTP {status} (code {code}): {message}")
        self.status = status
        self.code = code

    @property
    def is_auth_failure(self) -> bool:
        """Return whether the credentials were rejected."""
        return self.code in AUTH_ERROR_CODES or self.status in (401, 403)


class ClickHouseConnectionError(Exception):
    """ClickHouse could not be reached."""


def sends_credentials_in_clear(url: str) -> bool:
    """Return whether requests to url carry the password unencrypted off this host."""
    try:
        parsed = URL(url)
    except ValueError:
        return False
    if parsed.scheme != "http":
        return False
    host = parsed.host or ""
    if host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        return not ip_address(host).is_loopback
    except ValueError:
        return True


class ClickHouseClient:
    """Run queries and inserts through the ClickHouse HTTP interface."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        url: str,
        username: str,
        password: str,
        database: str,
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._url = url.rstrip("/") + "/"
        self._database = database
        self._headers = {"X-ClickHouse-User": username, "X-ClickHouse-Key": password}

    async def _post(
        self,
        params: dict[str, str],
        body: bytes,
        headers: dict[str, str] | None = None,
    ) -> str:
        try:
            async with self._session.post(
                self._url,
                params={"database": self._database, **params},
                data=body,
                headers={**self._headers, **(headers or {})},
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS),
            ) as response:
                text = await response.text()
                if response.status != 200:
                    code = response.headers.get("X-ClickHouse-Exception-Code")
                    raise ClickHouseError(
                        response.status,
                        int(code) if code and code.isdigit() else None,
                        text.strip()[:500],
                    )
                return text
        except (aiohttp.ClientError, TimeoutError) as err:
            raise ClickHouseConnectionError(str(err) or type(err).__name__) from err

    async def query(self, sql: str) -> str:
        """Run a statement and return the raw response body."""
        return await self._post({}, sql.encode())

    async def ping(self) -> str:
        """Verify connectivity and credentials; return the server version."""
        return (await self.query("SELECT version()")).strip()

    async def ensure_schema(self) -> None:
        """Create the recorder tables when they do not exist."""
        for statement in SCHEMA:
            await self.query(statement)

    async def insert(self, table: str, gzipped_rows: bytes, dedup_token: str) -> None:
        """Insert a gzip-compressed JSONEachRow payload exactly once per token."""
        # The table name comes from a spool file name; only the recorder's own
        # tables may ever be interpolated into the statement.
        if table not in TABLES:
            raise ValueError(f"Refusing to insert into unknown table {table!r}")
        await self._post(
            {
                "query": f"INSERT INTO `{table}` FORMAT JSONEachRow",
                "insert_deduplicate": "1",
                "insert_deduplication_token": dedup_token,
            },
            gzipped_rows,
            {"Content-Encoding": "gzip"},
        )

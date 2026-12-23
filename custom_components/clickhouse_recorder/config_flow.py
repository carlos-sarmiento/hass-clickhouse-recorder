"""Config flow for ClickHouse Recorder."""

from __future__ import annotations

import logging
from typing import Any

import probatio
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME, CONF_VERIFY_SSL
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .clickhouse import ClickHouseClient, ClickHouseConnectionError, ClickHouseError
from .const import (
    CONF_DATABASE,
    CONF_EXCLUDE_DOMAINS,
    CONF_EXCLUDE_ENTITY_GLOBS,
    CONF_EXCLUDE_EVENT_TYPES,
    CONF_MAX_SPOOL_MB,
    DEFAULT_DATABASE,
    DEFAULT_MAX_SPOOL_MB,
    DEFAULT_USERNAME,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

# hassfest rejects literal URLs in strings.json, so the form text takes this as a placeholder.
_EXAMPLE_URL = "https://clickhouse.example.com:8443"

_LIST_SELECTOR = SelectSelector(SelectSelectorConfig(options=[], multiple=True, custom_value=True))


def _connection_schema(defaults: dict[str, Any]) -> probatio.Schema:
    return probatio.Schema(
        {
            probatio.Required(CONF_URL, default=defaults.get(CONF_URL, "")): TextSelector(
                TextSelectorConfig(type=TextSelectorType.URL)
            ),
            probatio.Required(
                CONF_USERNAME, default=defaults.get(CONF_USERNAME, DEFAULT_USERNAME)
            ): TextSelector(),
            probatio.Required(CONF_PASSWORD): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
            probatio.Required(
                CONF_DATABASE, default=defaults.get(CONF_DATABASE, DEFAULT_DATABASE)
            ): TextSelector(),
            probatio.Required(
                CONF_VERIFY_SSL, default=defaults.get(CONF_VERIFY_SSL, True)
            ): BooleanSelector(),
        }
    )


class ClickHouseRecorderConfigFlow(ConfigFlow, domain=DOMAIN):
    """Collect and verify the ClickHouse connection."""

    VERSION = 1

    async def _async_validate(self, data: dict[str, Any]) -> dict[str, str]:
        client = ClickHouseClient(
            async_get_clientsession(self.hass, data[CONF_VERIFY_SSL]),
            data[CONF_URL],
            data[CONF_USERNAME],
            data[CONF_PASSWORD],
            data[CONF_DATABASE],
        )
        try:
            await client.ping()
            await client.ensure_schema()
        except ClickHouseConnectionError:
            return {"base": "cannot_connect"}
        except ClickHouseError as err:
            if err.is_auth_failure:
                return {"base": "invalid_auth"}
            _LOGGER.warning("ClickHouse refused to create the recorder tables: %s", err)
            return {"base": "schema_failed"}
        return {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Configure a new ClickHouse destination."""
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(
                f"{user_input[CONF_URL].rstrip('/')}/{user_input[CONF_DATABASE]}"
            )
            self._abort_if_unique_id_configured()
            errors = await self._async_validate(user_input)
            if not errors:
                return self.async_create_entry(
                    title=f"{user_input[CONF_DATABASE]} @ {user_input[CONF_URL]}",
                    data=user_input,
                )
        return self.async_show_form(
            step_id="user",
            data_schema=_connection_schema(user_input or {}),
            errors=errors,
            description_placeholders={"example_url": _EXAMPLE_URL},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the connection of an existing entry."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(
                f"{user_input[CONF_URL].rstrip('/')}/{user_input[CONF_DATABASE]}"
            )
            self._abort_if_unique_id_mismatch()
            errors = await self._async_validate(user_input)
            if not errors:
                return self.async_update_reload_and_abort(entry, data=user_input)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_connection_schema(user_input or dict(entry.data)),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> ClickHouseRecorderOptionsFlow:
        """Return the options flow."""
        return ClickHouseRecorderOptionsFlow()


class ClickHouseRecorderOptionsFlow(OptionsFlowWithReload):
    """Choose what is recorded and how much backlog may accumulate."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Edit the options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        options = self.config_entry.options
        schema = probatio.Schema(
            {
                probatio.Optional(
                    CONF_EXCLUDE_DOMAINS, default=options.get(CONF_EXCLUDE_DOMAINS, [])
                ): _LIST_SELECTOR,
                probatio.Optional(
                    CONF_EXCLUDE_ENTITY_GLOBS, default=options.get(CONF_EXCLUDE_ENTITY_GLOBS, [])
                ): _LIST_SELECTOR,
                probatio.Optional(
                    CONF_EXCLUDE_EVENT_TYPES, default=options.get(CONF_EXCLUDE_EVENT_TYPES, [])
                ): _LIST_SELECTOR,
                probatio.Required(
                    CONF_MAX_SPOOL_MB,
                    default=options.get(CONF_MAX_SPOOL_MB, DEFAULT_MAX_SPOOL_MB),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=64,
                        max=65536,
                        step=64,
                        unit_of_measurement="MiB",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

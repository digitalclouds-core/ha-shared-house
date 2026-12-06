"""Config and options flows for Shared House."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import probatio as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.selector import DateSelector, ObjectSelector, TextSelector
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CHANGEOVER,
    CONF_GROUPS,
    CONF_MEMBERS,
    CONF_REMINDERS,
    CONF_WEEK_ANCHOR,
    DEFAULT_CHANGEOVER,
    DEFAULT_GROUPS,
    DOMAIN,
)
from .reminders import DEFAULT_REMINDERS, parse_reminders
from .roster import RosterError, _date, parse_chores, parse_groups, parse_members


def _next_monday() -> str:
    today = dt_util.now().date()
    return (today + timedelta(days=(7 - today.weekday()) % 7)).isoformat()


class SharedHouseConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                title=user_input["name"],
                data={CONF_WEEK_ANCHOR: user_input[CONF_WEEK_ANCHOR]},
                options={CONF_MEMBERS: [], CONF_GROUPS: DEFAULT_GROUPS, CONF_CHANGEOVER: DEFAULT_CHANGEOVER},
            )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required("name", default="Shared House"): TextSelector(),
                    vol.Required(CONF_WEEK_ANCHOR, default=_next_monday()): DateSelector(),
                }
            ),
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SharedHouseOptionsFlow()


class SharedHouseOptionsFlow(OptionsFlow):
    def _current(self) -> dict[str, Any]:
        return {**self.config_entry.data, **self.config_entry.options}

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=["members", "groups", "settings"])

    async def _edit(
        self,
        step_id: str,
        key: str,
        parse: Callable[[Any], Any],
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        current = self._current()
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            value = user_input.get(key) or []
            try:
                parse(value)
            except RosterError as err:
                errors["base"] = "invalid"
                placeholders["error"] = str(err)
            else:
                return self.async_create_entry(data={**self.config_entry.options, key: value})
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Optional(key): ObjectSelector()}),
                {key: (user_input or {}).get(key, current.get(key, []))},
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_members(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        current = self._current()
        changeover = current.get(CONF_CHANGEOVER, DEFAULT_CHANGEOVER)

        def parse(value: Any) -> None:
            members = parse_members(value, changeover)
            parse_reminders(current.get(CONF_REMINDERS), {m.id for m in members})

        return await self._edit("members", CONF_MEMBERS, parse, user_input)

    async def async_step_groups(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._edit("groups", CONF_GROUPS, parse_groups, user_input)

    async def async_step_settings(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        current = self._current()
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            try:
                _date(user_input[CONF_WEEK_ANCHOR], "week_anchor")
                parse_chores(user_input.get(CONF_CHANGEOVER) or [], "changeover")
                members = parse_members(current.get(CONF_MEMBERS, []))
                parse_reminders(user_input.get(CONF_REMINDERS), {m.id for m in members})
            except RosterError as err:
                errors["base"] = "invalid"
                placeholders["error"] = str(err)
            else:
                return self.async_create_entry(
                    data={
                        **self.config_entry.options,
                        CONF_WEEK_ANCHOR: user_input[CONF_WEEK_ANCHOR],
                        CONF_CHANGEOVER: user_input.get(CONF_CHANGEOVER) or [],
                        CONF_REMINDERS: user_input.get(CONF_REMINDERS) or {},
                    }
                )
        return self.async_show_form(
            step_id="settings",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_WEEK_ANCHOR): DateSelector(),
                        vol.Optional(CONF_CHANGEOVER): ObjectSelector(),
                        vol.Optional(CONF_REMINDERS): ObjectSelector(),
                    }
                ),
                {
                    CONF_WEEK_ANCHOR: current[CONF_WEEK_ANCHOR],
                    CONF_CHANGEOVER: current.get(CONF_CHANGEOVER, DEFAULT_CHANGEOVER),
                    CONF_REMINDERS: {**DEFAULT_REMINDERS, **current.get(CONF_REMINDERS, {})},
                },
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

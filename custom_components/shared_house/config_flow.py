"""Setup, settings and the member / group / chore forms for Shared House."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import probatio as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    DateSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TimeSelector,
)
from homeassistant.util import dt as dt_util

from .const import CONF_REMINDERS, CONF_WEEK_ANCHOR, DEFAULT_CHANGEOVER, DEFAULT_GROUPS, DOMAIN
from .model import (
    CHANGEOVER,
    CONDITIONS,
    SENSOR,
    SUB_CHORE,
    SUB_GROUP,
    SUB_MEMBER,
    chore_subentry,
    subentries_from_v1,
    validate,
)
from .reminders import DEFAULT_REMINDERS, parse_reminders
from .roster import WEEKDAYS, RosterError, _slug

OWN = "__own__"
NONE = "__none__"
ROTATES = "__rotates__"
END = "__end__"
FREQUENCIES = ("daily", "weekly", "fortnightly", "monthly", "as_needed", SENSOR)


def _next_monday() -> str:
    today = dt_util.now().date()
    return (today + timedelta(days=(7 - today.weekday()) % 7)).isoformat()


def _select(
    options: list[SelectOptionDict] | list[str], key: str | None = None, custom: bool = False
) -> SelectSelector:
    config = SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN, custom_value=custom)
    if key:
        config["translation_key"] = key
    return SelectSelector(config)


def _number(minimum: float, maximum: float, step: float = 1, unit: str | None = None) -> NumberSelector:
    config = NumberSelectorConfig(min=minimum, max=maximum, step=step, mode=NumberSelectorMode.BOX)
    if unit:
        config["unit_of_measurement"] = unit
    return NumberSelector(config)


def _subs(entry: ConfigEntry, kind: str) -> list[dict[str, Any]]:
    return [dict(s.data) for s in entry.subentries.values() if s.subentry_type == kind]


def _unit_options(entry: ConfigEntry, exclude_member: str | None = None) -> list[SelectOptionDict]:
    names: dict[str, list[str]] = {}
    labels: dict[str, str] = {}
    for m in _subs(entry, SUB_MEMBER):
        if m["id"] == exclude_member:
            continue
        unit = m.get("unit") or m["id"]
        names.setdefault(unit, []).append(m["name"])
        if m.get("unit_name"):
            labels[unit] = m["unit_name"]
    return [SelectOptionDict(value=u, label=labels.get(u) or " & ".join(n)) for u, n in names.items()]


class SharedHouseConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 2

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                title=user_input["name"],
                data={CONF_WEEK_ANCHOR: user_input[CONF_WEEK_ANCHOR]},
                options={},
                subentries=subentries_from_v1([], DEFAULT_GROUPS, DEFAULT_CHANGEOVER),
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

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry: ConfigEntry) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUB_MEMBER: MemberFlow, SUB_GROUP: GroupFlow, SUB_CHORE: ChoreFlow}


class SharedHouseOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=["schedule", "reminders"])

    async def async_step_schedule(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data={**self.config_entry.options, **user_input})
        current = {**self.config_entry.data, **self.config_entry.options}
        return self.async_show_form(
            step_id="schedule",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Required(CONF_WEEK_ANCHOR): DateSelector()}),
                {CONF_WEEK_ANCHOR: current[CONF_WEEK_ANCHOR]},
            ),
        )

    async def async_step_reminders(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        members = _subs(self.config_entry, SUB_MEMBER)
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            reminders = {
                key: (None if user_input[key] == NONE else user_input[key])
                if key == "escalate_to"
                else int(user_input[key])
                if key in ("nudge_after", "escalate_after", "snooze")
                else user_input[key]
                for key in DEFAULT_REMINDERS
            }
            try:
                parse_reminders(reminders, {m["id"] for m in members})
            except RosterError as err:
                errors["base"] = "invalid"
                placeholders["error"] = str(err)
            else:
                return self.async_create_entry(data={**self.config_entry.options, CONF_REMINDERS: reminders})
        current = {**DEFAULT_REMINDERS, **self.config_entry.options.get(CONF_REMINDERS, {})}
        current["escalate_to"] = current["escalate_to"] or NONE
        who = [SelectOptionDict(value=NONE, label="Nobody")] + [
            SelectOptionDict(value=m["id"], label=m["name"]) for m in members
        ]
        schema = vol.Schema(
            {
                vol.Required("digest"): TimeSelector(),
                vol.Required("default_due"): TimeSelector(),
                vol.Required("nudge_after"): _number(5, 720, unit="min"),
                vol.Required("escalate_after"): _number(15, 1440, unit="min"),
                vol.Required("escalate_to"): _select(who),
                vol.Required("quiet_start"): TimeSelector(),
                vol.Required("quiet_end"): TimeSelector(),
                vol.Required("snooze"): _number(5, 480, unit="min"),
            }
        )
        return self.async_show_form(
            step_id="reminders",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or current),
            errors=errors,
            description_placeholders=placeholders,
        )


class _Flow(ConfigSubentryFlow):
    """Shared add/edit plumbing: collect into self._data, validate the whole house, save."""

    kind: str

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._errors: dict[str, str] = {}
        self._placeholders: dict[str, str] = {"error": ""}

    @property
    def _is_new(self) -> bool:
        return self.source == "user"

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        self._data = dict(self._get_reconfigure_subentry().data)
        return await self.async_step_user()

    def _title(self) -> str:
        return self._data["name"]

    def _unique_id(self) -> str:
        return self._data["id"]

    async def _save(self, show: Any) -> SubentryFlowResult:
        entry = self._get_entry()
        replace = None if self._is_new else self._get_reconfigure_subentry().subentry_id
        clash = any(
            s.unique_id == self._unique_id() and s.subentry_id != replace and s.subentry_type == self.kind
            for s in entry.subentries.values()
        )
        error = "That id is already taken; use a different name" if clash else None
        error = error or validate(entry, replace, self.kind, self._data)
        if error:
            self._errors = {"base": "invalid"}
            self._placeholders = {"error": error}
            return await show()
        if self._is_new:
            return self.async_create_entry(title=self._title(), data=self._data, unique_id=self._unique_id())
        return self.async_update_and_abort(
            entry, self._get_reconfigure_subentry(), title=self._title(), data=self._data, unique_id=self._unique_id()
        )

    def _form(self, step_id: str, schema: vol.Schema) -> SubentryFlowResult:
        errors, self._errors = self._errors, {}
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, self._data),
            errors=errors,
            description_placeholders=self._placeholders,
        )


class MemberFlow(_Flow):
    kind = SUB_MEMBER

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            data = dict(user_input)
            data["id"] = self._data.get("id") or _slug(data["name"])
            data["unit"] = "" if data.get("unit") in (None, OWN, data["id"]) else data["unit"]
            data["notify_target"] = "" if data.get("notify_target") in (None, NONE) else data["notify_target"]
            if data.get("residency") != "alternate_weeks":
                data.pop("home_from", None)
            self._data = data
            return await self._save(self.async_step_user)
        entry = self._get_entry()
        units = [SelectOptionDict(value=OWN, label="Just them")] + _unit_options(entry, self._data.get("id"))
        phones = [SelectOptionDict(value=NONE, label="No reminders")] + [
            SelectOptionDict(value=f"notify.{service}", label=service.removeprefix("mobile_app_").replace("_", " "))
            for service in sorted(self.hass.services.async_services_for_domain("notify"))
            if service.startswith("mobile_app_")
        ]
        self._data.setdefault("unit", OWN)
        self._data["unit"] = self._data["unit"] or OWN
        self._data["notify_target"] = self._data.get("notify_target") or NONE
        schema = vol.Schema(
            {
                vol.Required("name"): TextSelector(),
                vol.Optional("person"): EntitySelector(EntitySelectorConfig(domain="person")),
                vol.Required("unit"): _select(units, custom=True),
                vol.Optional("unit_name"): TextSelector(),
                vol.Required("residency", default="always"): _select(["always", "alternate_weeks"], "residency"),
                vol.Optional("home_from"): DateSelector(),
                vol.Required("notify_target"): _select(phones),
                vol.Required("notify", default=True): BooleanSelector(),
            }
        )
        return self._form("user", schema)


class GroupFlow(_Flow):
    kind = SUB_GROUP

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            data = dict(user_input)
            data["id"] = self._data.get("id") or _slug(data["name"])
            data["weight"] = int(data["weight"])
            data["owner"] = "" if data.get("owner") in (None, ROTATES) else data["owner"]
            self._data = data
            return await self._save(self.async_step_user)
        owners = [SelectOptionDict(value=ROTATES, label="Rotates between everyone")] + _unit_options(self._get_entry())
        self._data.setdefault("weight", 1)
        self._data["owner"] = self._data.get("owner") or ROTATES
        schema = vol.Schema(
            {
                vol.Required("name"): TextSelector(),
                vol.Required("weight"): _number(1, 10),
                vol.Required("owner"): _select(owners),
            }
        )
        return self._form("user", schema)


class ChoreFlow(_Flow):
    kind = SUB_CHORE

    def _title(self) -> str:
        return chore_subentry(self._data, self._group_name())["title"]

    def _unique_id(self) -> str:
        return f"{self._data['group']}:{self._data['id']}"

    def _group_name(self) -> str:
        if self._data["group"] == CHANGEOVER:
            return "Changeover"
        groups = {g["id"]: g["name"] for g in _subs(self._get_entry(), SUB_GROUP)}
        return groups.get(self._data["group"], self._data["group"])

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            self._data |= user_input
            self._data["id"] = self._data.get("id") or _slug(user_input["name"])
            if self._data["group"] == CHANGEOVER:
                return await self._save(self.async_step_user)
            return await self.async_step_timing()
        groups = [SelectOptionDict(value=g["id"], label=g["name"]) for g in _subs(self._get_entry(), SUB_GROUP)]
        groups.append(SelectOptionDict(value=CHANGEOVER, label="Changeover day (part-time residents)"))
        self._data.setdefault("frequency", "weekly")
        schema = vol.Schema(
            {
                vol.Required("group"): _select(groups),
                vol.Required("name"): TextSelector(),
                vol.Required("frequency"): _select(list(FREQUENCIES), "frequency"),
                vol.Optional("done"): TextSelector(),
            }
        )
        return self._form("user", schema)

    async def async_step_timing(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        freq = self._data["frequency"]
        if user_input is not None or freq == "as_needed":
            data = {k: v for k, v in self._data.items() if k in ("id", "group", "name", "frequency", "done")}
            data |= user_input or {}
            if data.get("weekday") in (None, END):
                data.pop("weekday", None)
            for key in ("day", "hold"):
                if key in data:
                    data[key] = int(data[key])
            self._data = data
            return await self._save(self.async_step_timing)
        fields: dict[Any, Any] = {}
        if freq == SENSOR:
            self._data.setdefault("condition", "on")
            self._data.setdefault("window", 12)
            self._data.setdefault("hold", 10)
            fields = {
                vol.Required("sensors"): EntitySelector(EntitySelectorConfig(multiple=True)),
                vol.Required("condition"): _select(list(CONDITIONS), "condition"),
                vol.Optional("normal"): TextSelector(),
                vol.Optional("value"): _number(-100000, 100000, step=0.1),
                vol.Optional("labels"): TextSelector(),
                vol.Required("window"): _number(1, 168, unit="h"),
                vol.Required("hold"): _number(0, 240, unit="min"),
            }
        else:
            if freq == "fortnightly":
                self._data.setdefault("week", "1")
                fields[vol.Required("week")] = _select(["1", "2"], "week")
            if freq == "monthly":
                self._data.setdefault("day", 1)
                fields[vol.Required("day")] = _number(1, 28)
            if freq in ("weekly", "fortnightly", "monthly"):
                self._data["weekday"] = self._data.get("weekday") or END
                fields[vol.Required("weekday")] = _select([END, *WEEKDAYS], "weekday")
            fields[vol.Optional("due")] = TimeSelector()
        return self._form("timing", vol.Schema(fields))

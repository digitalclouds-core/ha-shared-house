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
from .jobs import ANNOUNCE, CATEGORIES, DEFAULT_JOB_SETTINGS, PERIODS, PRICING, PRIORITIES, REPEATS
from .model import (
    CHANGEOVER,
    CONDITIONS,
    CONF_JOBS,
    SENSOR,
    SUB_GROUP,
    SUB_JOB,
    SUB_MEMBER,
    subentries_from_v1,
    subentry_title,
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


def _multi(options: list[SelectOptionDict]) -> SelectSelector:
    return SelectSelector(SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST, multiple=True))


def _who_options(entry: ConfigEntry) -> list[SelectOptionDict]:
    """Units, plus the individual members of shared units."""
    members = _subs(entry, SUB_MEMBER)
    shared = {u for u in (m.get("unit") for m in members) if u and sum(x.get("unit") == u for x in members) > 1}
    individuals = [SelectOptionDict(value=m["id"], label=m["name"]) for m in members if m.get("unit") in shared]
    return _unit_options(entry) + individuals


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
    VERSION = 4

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
        return {SUB_MEMBER: MemberFlow, SUB_GROUP: GroupFlow, SUB_JOB: JobFlow}


class SharedHouseOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=["schedule", "reminders", "jobs"])

    async def async_step_jobs(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self.config_entry
        if user_input is not None:
            jobs = {**user_input, "approver": None if user_input["approver"] == NONE else user_input["approver"]}
            jobs["claim_days"] = int(jobs["claim_days"])
            return self.async_create_entry(data={**entry.options, CONF_JOBS: jobs})
        current = {**DEFAULT_JOB_SETTINGS, **entry.options.get(CONF_JOBS, {})}
        current["approver"] = current["approver"] or NONE
        who = [SelectOptionDict(value=NONE, label="Same as escalation")] + [
            SelectOptionDict(value=m["id"], label=m["name"]) for m in _subs(entry, SUB_MEMBER)
        ]
        schema = vol.Schema(
            {
                vol.Required("rate"): _number(0, 500, 0.5, "$/h"),
                vol.Required("auto_approve_below"): _number(0, 1000, 1, "$"),
                vol.Required("approver"): _select(who),
                vol.Required("claim_days"): _number(1, 60, unit="days"),
                vol.Required("chores_first"): BooleanSelector(),
                vol.Required("announce", default="urgent"): _select(list(ANNOUNCE), "announce"),
                vol.Optional("no_credit"): _multi(_unit_options(entry)),
            }
        )
        return self.async_show_form(step_id="jobs", data_schema=self.add_suggested_values_to_schema(schema, current))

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
        return subentry_title(self.kind, self._data)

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
        error = error or validate(entry, {replace: (self.kind, self._data)})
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
                for key in ("home_from", "leaves_at", "arrives_at"):
                    data.pop(key, None)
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
                vol.Optional("leaves_at"): TimeSelector(),
                vol.Optional("arrives_at"): TimeSelector(),
                vol.Required("notify_target"): _select(phones),
                vol.Required("notify", default=True): BooleanSelector(),
            }
        )
        return self._form("user", schema)


class GroupFlow(_Flow):
    """A chore group: its details, plus a menu to add, edit or remove its chores."""

    kind = SUB_GROUP

    def __init__(self) -> None:
        super().__init__()
        self._chore: dict[str, Any] = {}
        self._index: int | None = None

    @property
    def _changeover(self) -> bool:
        return bool(self._data.get(CHANGEOVER))

    def _details_schema(self) -> vol.Schema:
        owners = [SelectOptionDict(value=ROTATES, label="Rotates between everyone")] + _unit_options(self._get_entry())
        return vol.Schema(
            {
                vol.Required("name"): TextSelector(),
                vol.Required("weight"): _number(1, 10),
                vol.Required("owner"): _select(owners),
            }
        )

    def _apply_details(self, user_input: dict[str, Any]) -> None:
        self._data |= user_input
        self._data["id"] = self._data.get("id") or _slug(user_input["name"])
        self._data["weight"] = int(user_input["weight"])
        self._data["owner"] = "" if user_input.get("owner") in (None, ROTATES) else user_input["owner"]
        self._data.setdefault("chores", [])

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            self._apply_details(user_input)
            return await self._save(self.async_step_user)
        self._data.setdefault("weight", 1)
        self._data["owner"] = self._data.get("owner") or ROTATES
        return self._form("user", self._details_schema())

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        self._data = {**self._get_reconfigure_subentry().data}
        self._data["chores"] = [dict(c) for c in self._data.get("chores") or ()]
        options = [] if self._changeover else ["details"]
        options.append("add_chore")
        if self._data["chores"]:
            options += ["edit_chore", "remove_chores"]
        return self.async_show_menu(step_id="reconfigure", menu_options=options)

    async def async_step_details(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            self._apply_details(user_input)
            return await self._save(self.async_step_details)
        self._data["owner"] = self._data.get("owner") or ROTATES
        return self._form("details", self._details_schema())

    def _chore_options(self) -> list[SelectOptionDict]:
        return [SelectOptionDict(value=str(i), label=c["name"]) for i, c in enumerate(self._data["chores"])]

    async def async_step_add_chore(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        self._chore, self._index = {"frequency": "weekly"}, None
        return await self.async_step_chore()

    async def async_step_edit_chore(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            self._index = int(user_input["chore"])
            self._chore = dict(self._data["chores"][self._index])
            return await self.async_step_chore()
        return self.async_show_form(
            step_id="edit_chore", data_schema=vol.Schema({vol.Required("chore"): _select(self._chore_options())})
        )

    async def async_step_remove_chores(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            drop = {int(i) for i in user_input["chores"]}
            self._data["chores"] = [c for i, c in enumerate(self._data["chores"]) if i not in drop]
            return await self._save(self.async_step_remove_chores)
        config = SelectSelectorConfig(options=self._chore_options(), multiple=True, mode=SelectSelectorMode.LIST)
        return self.async_show_form(
            step_id="remove_chores", data_schema=vol.Schema({vol.Required("chores"): SelectSelector(config)})
        )

    async def async_step_chore(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            self._chore |= user_input
            if self._changeover or self._chore["frequency"] == "as_needed":
                return await self._store_chore(self.async_step_chore)
            return await self.async_step_timing()
        fields: dict[Any, Any] = {vol.Required("name"): TextSelector()}
        if not self._changeover:
            fields[vol.Required("frequency")] = _select(list(FREQUENCIES), "frequency")
        fields[vol.Optional("done")] = TextSelector()
        errors, self._errors = self._errors, {}
        return self.async_show_form(
            step_id="chore",
            data_schema=self.add_suggested_values_to_schema(vol.Schema(fields), self._chore),
            errors=errors,
            description_placeholders=self._placeholders,
        )

    async def async_step_timing(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        chore = self._chore
        freq = chore["frequency"]
        if user_input is not None:
            kept = {k: v for k, v in chore.items() if k in ("id", "name", "frequency", "done")}
            self._chore = kept | user_input
            if self._chore.get("weekday") in (None, END):
                self._chore.pop("weekday", None)
            for key in ("day", "hold"):
                if key in self._chore:
                    self._chore[key] = int(self._chore[key])
            return await self._store_chore(self.async_step_timing)
        fields: dict[Any, Any] = {}
        if freq == SENSOR:
            chore.setdefault("condition", "on")
            chore.setdefault("window", 12)
            chore.setdefault("hold", 10)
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
                chore["week"] = str(chore.get("week", "1"))
                fields[vol.Required("week")] = _select(["1", "2"], "week")
            if freq == "monthly":
                chore.setdefault("day", 1)
                fields[vol.Required("day")] = _number(1, 28)
            if freq in ("weekly", "fortnightly", "monthly"):
                chore["weekday"] = chore.get("weekday") or END
                fields[vol.Required("weekday")] = _select([END, *WEEKDAYS], "weekday")
            fields[vol.Optional("due")] = TimeSelector()
            if freq == "daily":
                fields[vol.Optional("early_from")] = TimeSelector()
                fields[vol.Optional("early_remind")] = TimeSelector()
        errors, self._errors = self._errors, {}
        return self.async_show_form(
            step_id="timing",
            data_schema=self.add_suggested_values_to_schema(vol.Schema(fields), chore),
            errors=errors,
            description_placeholders=self._placeholders,
        )

    async def _store_chore(self, show: Any) -> SubentryFlowResult:
        chore = self._chore
        if self._changeover:
            chore = {k: v for k, v in chore.items() if k in ("id", "name", "done")}
        chore["id"] = chore.get("id") or _slug(chore["name"])
        chores = list(self._data["chores"])
        if any(c["id"] == chore["id"] for i, c in enumerate(chores) if i != self._index):
            self._errors = {"base": "invalid"}
            self._placeholders = {"error": f"This group already has a chore called '{chore['name']}'"}
            return await show()
        if self._index is None:
            chores.append(chore)
        else:
            chores[self._index] = chore
        self._data["chores"] = chores
        return await self._save(show)


class JobFlow(_Flow):
    """A paid house job: what it is and what it's worth, then when it comes up."""

    kind = SUB_JOB

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            self._data = {k: v for k, v in self._data.items() if k not in ("value", "hours", "eligible", "done")}
            self._data |= user_input
            self._data.setdefault("id", _slug(user_input["name"]))
            return await self.async_step_schedule()
        schema = vol.Schema(
            {
                vol.Required("name"): TextSelector(),
                vol.Optional("done"): TextSelector(),
                vol.Required("category", default="maintenance"): _select(list(CATEGORIES), "category"),
                vol.Required("priority", default="normal"): _select(list(PRIORITIES), "priority"),
                vol.Required("pricing", default="fixed"): _select(list(PRICING), "pricing"),
                vol.Optional("value"): _number(0, 10000, 0.5, "$"),
                vol.Optional("hours"): _number(0, 200, 0.25, "h"),
                vol.Optional("eligible"): _multi(_who_options(self._get_entry())),
            }
        )
        return self._form("user", schema)

    async def async_step_schedule(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            keep = {k: v for k, v in self._data.items() if k not in ("start", "deadline", "due_within")}
            self._data = keep | user_input
            if "interval" in self._data:
                self._data["interval"] = int(self._data["interval"])
            if self._data.get("due_within"):
                self._data["due_within"] = int(self._data["due_within"])
            return await self._save(self.async_step_user)
        schema = vol.Schema(
            {
                vol.Required("repeat", default="once"): _select(list(REPEATS), "repeat"),
                vol.Required("interval", default=1): _number(1, 365),
                vol.Required("period", default="months"): _select(list(PERIODS), "period"),
                vol.Optional("start"): DateSelector(),
                vol.Optional("deadline"): DateSelector(),
                vol.Optional("due_within"): _number(1, 365, unit="days"),
            }
        )
        return self._form("schedule", schema)
